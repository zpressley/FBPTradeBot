import os
import asyncio
from datetime import datetime, date, timezone
from zoneinfo import ZoneInfo
import threading
import sys
import json
from collections import deque
import time
import traceback
import re
import shutil
import logging

import discord
from discord.ext import commands, tasks
from fastapi import FastAPI, Depends, HTTPException, Header, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import uvicorn
from dotenv import load_dotenv

import fbp_db
from auction_manager import AuctionManager
from draft.draft_manager import DraftManager
from draft.prospect_database import ProspectDatabase
from draft.pick_validator import PickValidator
from draft.board_manager import BoardManager, set_board_commit_fn
from draft.draft_manager import set_draft_commit_fn
from pad.pad_processor import (
    PadSubmissionPayload,
    PadAlreadySubmittedError,
    PadResult,
    apply_pad_submission,
    announce_pad_submission_to_discord,
    load_managers_config,
)
from admin.admin_processor import (
    AdminPlayerUpdatePayload,
    AdminWBAdjustmentPayload,
    AdminDeletePlayerPayload,
    AdminMergePlayersPayload,
    apply_admin_player_update,
    apply_admin_wb_adjustment,
    apply_admin_delete_player,
    apply_admin_merge_players,
)
from self_service.contract_purchase_processor import (
    ContractPurchasePayload,
    apply_contract_purchase,
)
from api_admin_bulk import router as admin_bulk_router, set_bulk_bot_reference, set_bulk_commit_fn
from api_draft_pool import router as draft_pool_router
from api_draft_pick_request import router as draft_pick_router, set_bot_reference
from api_buyin import router as buyin_router, set_buyin_bot_reference, set_buyin_commit_fn
from api_team_planner import router as team_planner_router, set_team_planner_commit_fn
from api_trade import router as trade_router, set_trade_bot_reference, set_trade_commit_fn
from api_settings import router as settings_router, set_settings_commit_fn
from api_notes import router as notes_router, set_notes_commit_fn
from api_upid import router as upid_router, set_upid_commit_fn
from api_manager_players import (
    router as manager_players_router,
    set_manager_players_bot_reference,
    set_manager_players_commit_fn,
)
from api_client_log import router as client_log_router
from api_league import router as league_router
from api_trades import router as trades_db_router
from api_rater import router as rater_router
from api_draft import router as draft_db_router
from api_lineups import router as lineups_router
from commands.auction import set_auction_commit_fn
from data_lock import DATA_LOCK

# Load environment variables
load_dotenv()


class _SuppressTradePollAccessLogs(logging.Filter):
    """Drop high-frequency trade poll access logs from uvicorn.access."""

    _blocked_tokens = (
        "\"GET /api/trade/inbox HTTP/1.1\"",
        "\"GET /api/trade/queue HTTP/1.1\"",
    )

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        return not any(token in msg for token in self._blocked_tokens)


_access_log_filter_configured = False


def _configure_access_log_filter() -> None:
    """Install access-log filter once so trade poll requests don't spam logs."""
    global _access_log_filter_configured
    if _access_log_filter_configured:
        return
    try:
        logging.getLogger("uvicorn.access").addFilter(_SuppressTradePollAccessLogs())
        _access_log_filter_configured = True
        print("✅ Access log filter enabled for trade poll endpoints")
    except Exception as exc:
        print(f"⚠️ Failed to configure access log filter: {exc}")


def configure_git() -> None:
    """Configure git identity and remote for deployments.

    Safe to run everywhere. If git is not installed (or not on PATH), logs and
    continues.
    """
    if shutil.which("git") is None:
        print("⚠️ git not found on PATH — commit/push disabled until git is installed")
        return

    try:
        import subprocess

        email = os.getenv("GIT_USER_EMAIL", "bot@fbp.com")
        name = os.getenv("GIT_USER_NAME", "FBP Bot")

        subprocess.run(["git", "config", "--global", "user.email", email], check=True)
        subprocess.run(["git", "config", "--global", "user.name", name], check=True)

        token = os.getenv("GITHUB_TOKEN")
        if token:
            print("✅ Git token detected; git push will use token URL when available")
        else:
            print("⚠️ GITHUB_TOKEN not set — git push will likely fail (set GITHUB_TOKEN in Railway/Render)")
    except Exception as exc:
        print(f"❌ Git configuration error: {exc}")


# Configure git once on process start (safe no-op locally)
configure_git()

# ---- Commit Queue for Batching ----
# This prevents concurrent git operations from colliding
_commit_queue = deque()
_commit_queue_lock = threading.Lock()
_commit_worker_thread = None
_commit_worker_running = False

def _new_commit_request(
    file_paths: list[str],
    message: str,
    snapshots: dict[str, bytes],
    *,
    wait_event: threading.Event | None = None,
    result_holder: dict[str, bool] | None = None,
) -> dict:
    return {
        "files": list(file_paths or []),
        "message": message,
        "snapshots": snapshots,
        "wait_event": wait_event,
        "result_holder": result_holder,
    }

def _start_commit_worker():
    """Start background thread that processes commit queue."""
    global _commit_worker_thread, _commit_worker_running
    if _commit_worker_thread is not None and _commit_worker_thread.is_alive():
        return
    
    _commit_worker_running = True
    _commit_worker_thread = threading.Thread(target=_commit_worker_loop, daemon=True)
    _commit_worker_thread.start()
    print("✅ Commit queue worker started")

def _commit_worker_loop():
    """Background worker that batches and commits changes every few seconds."""
    batch_interval = 3.0  # seconds
    
    while _commit_worker_running:
        time.sleep(batch_interval)
        
        # Collect pending commits
        pending = []
        with _commit_queue_lock:
            while _commit_queue:
                pending.append(_commit_queue.popleft())
        
        if not pending:
            continue
        
        # Batch all files, messages, and snapshots.
        # Later queue entries override earlier ones for the same file,
        # so the final snapshot reflects the most recent write.
        all_files = set()
        all_snapshots: dict[str, bytes] = {}
        messages = []
        for req in pending:
            files = req.get("files") or []
            msg = req.get("message") or ""
            snapshots = req.get("snapshots") or {}
            all_files.update(files)
            all_snapshots.update(snapshots)
            messages.append(msg)
        
        # Create batched commit message
        if len(messages) == 1:
            commit_msg = messages[0]
        else:
            commit_msg = f"Batch commit: {len(messages)} operations\n\n" + "\n".join(f"- {m}" for m in messages[:10])
            if len(messages) > 10:
                commit_msg += f"\n... and {len(messages) - 10} more"
        
        # Execute the commit with pre-saved snapshots. Retry a bounded number
        # of times before giving up — a single transient git/network failure
        # (which happens periodically on Railway) used to silently drop the
        # whole batch, which is how trade acceptances got lost.
        #
        # Note: _execute_git_commit's own push step (_push_with_retry) now
        # loops its own rejected-push recovery internally (up to 5 attempts)
        # since that's the far more common failure mode here — this repo
        # has multiple independent writers (this worker, the daily GitHub
        # Action, occasional direct pushes) racing to push to the same
        # main branch. Kept this outer retry at 2 (not higher) so the two
        # layers can't compound into an excessively long wait for callers
        # that block on wait=True (e.g. the auction resolve flow).
        max_attempts = 2
        retry_delay_seconds = 2.0
        commit_ok = False
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                commit_ok = _execute_git_commit(list(all_files), commit_msg, file_snapshots=all_snapshots)
                last_exc = None
                if commit_ok:
                    if attempt > 1:
                        print(f"✅ Batch commit succeeded on retry {attempt}/{max_attempts}")
                    break
                print(f"⚠️ Batch commit returned failure (attempt {attempt}/{max_attempts})")
            except Exception as exc:
                last_exc = exc
                commit_ok = False
                print(f"⚠️ Batch commit failed (attempt {attempt}/{max_attempts}): {exc}")
            if attempt < max_attempts:
                time.sleep(retry_delay_seconds)

        if not commit_ok:
            # Final, unrecoverable-for-now failure. Make this loud and
            # specific in the logs since nothing else surfaces it — the
            # requests waiting on wait_event will get a False result, but
            # fire-and-forget callers (wait=False) will never know unless
            # they read logs.
            print(
                f"🔥 COMMIT_WORKER_GIVE_UP after {max_attempts} attempts — "
                f"messages lost from git: {messages} | last_error={last_exc}"
            )

        for req in pending:
            wait_event = req.get("wait_event")
            if wait_event is None:
                continue
            result_holder = req.get("result_holder")
            if isinstance(result_holder, dict):
                result_holder["success"] = bool(commit_ok)
            wait_event.set()

def _execute_git_commit(file_paths: list[str], message: str, *, file_snapshots: dict[str, bytes] | None = None) -> bool:
    """Execute a single git commit + push operation (called by worker thread).

    ``file_snapshots`` contains file contents captured at queue time so that
    bootstrap / retry resets cannot lose data written by concurrent endpoints.
    """
    import subprocess

    if shutil.which("git") is None:
        raise RuntimeError("git not found on PATH")

    repo_root = REPO_ROOT
    if not repo_root or not os.path.isdir(repo_root):
        raise RuntimeError(f"REPO_ROOT does not exist: {repo_root}")

    def _ts() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def _redact(s: str) -> str:
        token = os.getenv("GITHUB_TOKEN") or ""
        return s.replace(token, "***") if token and s else s

    def _log(msg: str, data: dict | None = None) -> None:
        try:
            if data is None:
                print(f"[{_ts()}] {msg}")
            else:
                print(f"[{_ts()}] {msg} {json.dumps(data, default=str)}")
        except Exception:
            print(f"[{_ts()}] {msg}")

    def _safe_cmd(cmd: list[str]) -> list[str]:
        # Avoid leaking GITHUB_TOKEN in logs (it can be embedded in remote URLs)
        return [_redact(str(part)) for part in (cmd or [])]

    def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
        _log("GIT_CMD", {"cmd": _safe_cmd(cmd)})
        return subprocess.run(
            cmd,
            check=check,
            cwd=repo_root,
            capture_output=True,
            text=True,
        )

    token = os.getenv("GITHUB_TOKEN")
    remote_url = None
    if token:
        repo = os.getenv("GITHUB_REPO", "zpressley/FBPTradeBot")
        username = os.getenv("GITHUB_USER", "x-access-token")
        remote_url = f"https://{username}:{token}@github.com/{repo}.git"

    push_cmd = ["git", "push", remote_url, "HEAD:main"] if remote_url else ["git", "push"]
    fetch_remote = remote_url if remote_url else "origin"

    # De-dupe but preserve order
    seen = set()
    file_paths = [p for p in (file_paths or []) if p and not (p in seen or seen.add(p))]

    # Only stage files that exist (avoid git add pathspec errors)
    existing_paths = [p for p in file_paths if os.path.exists(os.path.join(repo_root, p))]
    missing_paths = [p for p in file_paths if p not in existing_paths]

    _log(
        "GIT_COMMIT_START",
        {
            "repo_root": repo_root,
            "message_head": (message or "").splitlines()[0] if message else "",
            "file_count": len(file_paths),
            "existing_files": existing_paths,
            "missing_files": missing_paths,
        },
    )

    # If the build system provided source without a .git directory (common on some
    # platforms), bootstrap a git repo so commit/push can work.
    if not os.path.isdir(os.path.join(repo_root, ".git")):
        if not token:
            raise RuntimeError(
                "No .git directory found and GITHUB_TOKEN is not set — cannot bootstrap git repo"
            )

        init_remote = remote_url or f"https://github.com/{os.getenv('GITHUB_REPO', 'zpressley/FBPTradeBot')}.git"

        # Use queue-time snapshots (preferred) or fall back to reading disk.
        saved_files: dict[str, bytes] = dict(file_snapshots or {})
        for p in existing_paths:
            if p in saved_files:
                continue  # already have a snapshot from queue time
            try:
                full = os.path.join(repo_root, p)
                with open(full, "rb") as f:
                    saved_files[p] = f.read()
            except Exception:
                continue

        _log(
            "GIT_BOOTSTRAP",
            {
                "repo_root": repo_root,
                "has_git_dir": False,
                "remote": _redact(init_remote),
                "snapshot_count": len(saved_files),
            },
        )

        _run(["git", "init"])
        _run(["git", "remote", "remove", "origin"], check=False)
        _run(["git", "remote", "add", "origin", init_remote])
        _run(["git", "fetch", "origin", "main"])
        _run(["git", "checkout", "-f", "-B", "main", "FETCH_HEAD"])

        # Restore snapshotted file contents (survives checkout -f)
        for rel, blob in saved_files.items():
            try:
                full = os.path.join(repo_root, rel)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "wb") as f:
                    f.write(blob)
            except Exception:
                pass

    # Best-effort: ensure we are on main (avoid detached HEAD from prior failures)
    try:
        _run(["git", "checkout", "main"], check=False)
    except Exception:
        pass


    def _stage_and_commit() -> bool:
        """Return True if a commit was created."""
        if existing_paths:
            _run(["git", "add", *existing_paths])

        staged = _run(["git", "diff", "--cached", "--name-only"], check=False)
        staged_files = [ln.strip() for ln in (staged.stdout or "").splitlines() if ln.strip()]
        if not staged_files:
            _log("GIT_NOOP", {"reason": "nothing staged to commit"})
            return False

        try:
            _run(["git", "commit", "-m", message])
        except subprocess.CalledProcessError as exc:
            combined = _redact(((exc.stdout or "") + "\n" + (exc.stderr or "")).strip())
            if "nothing to commit" in combined.lower():
                _log("GIT_NOOP", {"reason": "nothing to commit after staging"})
                return False
            _log("GIT_COMMIT_FAILED", {"code": exc.returncode, "output": combined[-1500:]})
            raise

        return True

    def _is_retryable_push_error(exc: subprocess.CalledProcessError) -> tuple[bool, str]:
        combined = _redact(((exc.stdout or "") + "\n" + (exc.stderr or "")).strip())
        retryable = any(
            s in combined.lower()
            for s in [
                "fetch first",
                "non-fast-forward",
                "updates were rejected",
                "rejected",
            ]
        )
        return retryable, combined

    def _push_with_retry(saved_files: dict[str, bytes] | None = None) -> None:
        """Push, recovering from a rejected (non-fast-forward) push by
        fetching + hard-resetting to the new remote tip and reapplying.

        This repo has multiple independent writers pushing to the same
        main branch (this worker, the daily GitHub Action pipeline, and
        occasionally a human/agent pushing local commits directly) — none
        of them coordinate beyond "fetch immediately before pushing", so a
        rejected push is an expected, recurring event rather than a rare
        edge case. A single recovery attempt only wins the race if nothing
        else pushes again in the (short but non-zero) window between the
        reset and the retry push; under heavier concurrent write activity
        that single attempt can itself lose the race, which is what
        previously surfaced as "persistence failed, will retry" to callers
        that wait on this (e.g. the Sunday auction resolve) even though
        the underlying operation was one more attempt away from success.
        Looping the recovery (instead of trying it once) resolves that
        within this single call far more often, instead of pushing the
        retry out to the caller's own, much slower, retry cadence.
        """
        try:
            _run(push_cmd)
            _log("GIT_PUSH_OK")
            return
        except subprocess.CalledProcessError as exc:
            retryable, combined = _is_retryable_push_error(exc)
            if not retryable:
                _log("GIT_PUSH_FAILED", {"code": exc.returncode, "output": combined[-2000:]})
                raise
            _log("GIT_PUSH_RETRY", {"reason": "non-fast-forward", "attempt": 1, "output": combined[-1200:]})

        # Conflict-resistant retry, looped: a rejected push here almost
        # always means another writer landed a commit on main between our
        # last fetch and our push attempt. Each iteration:
        # - Snapshots ALL data/*.json files (not just this batch's files)
        #   so concurrent writes from other endpoints are preserved
        # - Fetches remote main and hard-resets local main to it
        # - Restores ALL data files from the fresh snapshot, then
        #   overwrites with this batch's own intended changes
        # - Commits + attempts to push again
        #
        # IMPORTANT: Hold DATA_LOCK during the reset+restore+commit so no
        # API endpoint reads stale (post-reset, pre-restore) data from disk.
        if saved_files is None:
            # Prefer queue-time snapshots; fall back to current disk.
            saved_files = dict(file_snapshots or {})
            for p in existing_paths:
                if p in saved_files:
                    continue
                try:
                    full = os.path.join(repo_root, p)
                    with open(full, "rb") as f:
                        saved_files[p] = f.read()
                except Exception:
                    continue

        max_reset_retries = 5
        last_exc: subprocess.CalledProcessError | None = None
        for attempt in range(1, max_reset_retries + 1):
            with DATA_LOCK:
                # Snapshot ALL data JSON files before reset so concurrent
                # writes from other endpoints are not lost.
                import glob as _glob
                full_data_snapshot: dict[str, bytes] = {}
                data_dir = os.path.join(repo_root, "data")
                if os.path.isdir(data_dir):
                    for json_path in _glob.glob(os.path.join(data_dir, "*.json")):
                        rel = os.path.relpath(json_path, repo_root)
                        try:
                            with open(json_path, "rb") as fh:
                                full_data_snapshot[rel] = fh.read()
                        except Exception:
                            pass
                _log("GIT_FULL_DATA_SNAPSHOT", {"file_count": len(full_data_snapshot), "attempt": attempt})

                # Best-effort cleanup of any interrupted operations
                subprocess.run(["git", "rebase", "--abort"], cwd=repo_root, capture_output=True, text=True)
                subprocess.run(["git", "merge", "--abort"], cwd=repo_root, capture_output=True, text=True)
                subprocess.run(["git", "cherry-pick", "--abort"], cwd=repo_root, capture_output=True, text=True)
                subprocess.run(["git", "checkout", "main"], cwd=repo_root, capture_output=True, text=True)

                _run(["git", "fetch", fetch_remote, "main"])
                _run(["git", "reset", "--hard", "FETCH_HEAD"])

                # Restore ALL data files from pre-reset snapshot first.
                # This ensures no concurrent writes are lost.
                for rel, blob in full_data_snapshot.items():
                    try:
                        full = os.path.join(repo_root, rel)
                        os.makedirs(os.path.dirname(full), exist_ok=True)
                        with open(full, "wb") as f:
                            f.write(blob)
                    except Exception as wexc:
                        _log("GIT_RESTORE_FILE_FAILED", {"path": rel, "error": str(wexc)})

                # Then overwrite with batch-specific snapshots (these are
                # the most recent versions of the files this batch cares
                # about, captured at queue time).
                for rel, blob in (saved_files or {}).items():
                    try:
                        full = os.path.join(repo_root, rel)
                        os.makedirs(os.path.dirname(full), exist_ok=True)
                        with open(full, "wb") as f:
                            f.write(blob)
                    except Exception as wexc:
                        _log("GIT_RESTORE_FILE_FAILED", {"path": rel, "error": str(wexc)})

                # Re-stage + commit while still holding the lock.
                # Only stage the files this batch is responsible for —
                # restored snapshot files stay on disk but are NOT staged
                # (they'll be committed by their own future batch).
                if existing_paths:
                    _run(["git", "add", *existing_paths])

                staged = _run(["git", "diff", "--cached", "--name-only"], check=False)
                if not (staged.stdout or "").strip():
                    _log("GIT_NOOP", {"reason": "retry produced no staged changes", "attempt": attempt})
                    return

                _run(["git", "commit", "-m", message])

            # Push outside the lock (network I/O can be slow)
            try:
                _run(push_cmd)
                _log("GIT_PUSH_OK", {"after": "hard-reset-reapply", "attempt": attempt})
                return
            except subprocess.CalledProcessError as exc:
                retryable, combined = _is_retryable_push_error(exc)
                last_exc = exc
                if not retryable:
                    _log("GIT_PUSH_FAILED", {"code": exc.returncode, "output": combined[-2000:], "attempt": attempt})
                    raise
                _log(
                    "GIT_PUSH_RETRY",
                    {"reason": "non-fast-forward", "attempt": attempt + 1, "output": combined[-1200:]},
                )
                time.sleep(min(1.0 * attempt, 5.0))

        # Exhausted all reset-and-retry attempts — surface the last error
        # so the caller (and its own, much slower, retry cadence) takes
        # over from here.
        _log("GIT_PUSH_RETRY_EXHAUSTED", {"attempts": max_reset_retries})
        if last_exc is not None:
            raise last_exc

    try:
        did_commit = _stage_and_commit()
        if not did_commit:
            # Important: a prior batch may have created local commits that
            # still need to be pushed. Treat push failure as a real failure.
            try:
                _run(push_cmd)
                _log("GIT_PUSH_OK", {"reason": "no-new-commit"})
                return True
            except subprocess.CalledProcessError as exc:
                combined = _redact(((exc.stdout or "") + "\n" + (exc.stderr or "")).strip())
                _log("GIT_PUSH_FAILED", {"code": exc.returncode, "output": combined[-2000:]})
                return False

        _push_with_retry()
        _log("GIT_BATCH_COMMIT_PUSH_OK")
        return True

    except subprocess.CalledProcessError as exc:
        combined = _redact(((exc.stdout or "") + "\n" + (exc.stderr or "")).strip())
        _log("GIT_OP_FAILED", {"code": exc.returncode, "output": combined[-2000:]})
        return False

    except Exception as exc:
        _log("GIT_OP_FAILED", {"error": str(exc)})
        return False

ET = ZoneInfo("US/Eastern")
PROSPECT_DRAFT_SEASON = 2026
SEASON_DATES_PATH = "config/season_dates.json"

# Draft endpoints are polled frequently by the website. Mark responses as
# explicitly uncacheable so any intermediate proxies/CDNs don't serve stale
# draft state.
_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _json_no_store(payload: dict) -> JSONResponse:
    return JSONResponse(content=payload, headers=_NO_STORE_HEADERS)

# PAD (Prospect Allocation Day) config
PAD_SEASON = PROSPECT_DRAFT_SEASON
PAD_TEST_MODE = os.getenv("PAD_TEST_MODE", "false").lower() == "true"
PAD_TEST_CHANNEL_ID = int(os.getenv("PAD_TEST_CHANNEL_ID", "0"))  # test PAD announcements
PAD_LIVE_PAD_CHANNEL_ID = int(os.getenv("PAD_LIVE_PAD_CHANNEL_ID", "0"))  # live PAD announcements

TEST_AUCTION_CHANNEL_ID = 1197200421639438537  # test channel for auction logs
ADMIN_LOG_CHANNEL_ID = 1079466810375688262  # channel for admin change notifications
TRANSACTION_LOG_CHANNEL_ID = 1089979265619083444  # Trades channel
ADMIN_TASKS_CHANNEL_ID = 875594022033436683  # daily processing summary tasks
PROSPECT_MOVES_CHANNEL_ID = 1486083067784331445  # prospect call-ups, send-downs, contract purchases
AUCTION_CHANNEL_ID = 1351376690319851520  # auction OB/CB bids, match/forfeit
FREE_AGENCY_CHANNEL_ID = 1486083376766255114  # Yahoo keeper adds/drops

def _resolve_repo_root() -> str:
    """Resolve the repo root for git operations.

    Render historically used /opt/render/project/src. Railway/Nixpacks typically
    runs from the app directory (often /app). We prefer an explicit REPO_ROOT if
    provided; otherwise choose a reasonable existing directory.
    """
    env_root = os.getenv("REPO_ROOT")
    if env_root and os.path.isdir(env_root):
        return env_root

    candidates = [
        os.getcwd(),
        os.path.dirname(os.path.abspath(__file__)),
        "/app",
        "/opt/render/project/src",
    ]

    # Prefer a directory that actually has a .git folder.
    for c in candidates:
        if c and os.path.isdir(c) and os.path.isdir(os.path.join(c, ".git")):
            return c

    for c in candidates:
        if c and os.path.isdir(c):
            return c

    return os.getcwd()


# Repo root used for git operations (override via env)
REPO_ROOT = _resolve_repo_root()

# ---- Discord Bot Setup ----
TOKEN = os.getenv("DISCORD_TOKEN")
API_KEY = os.getenv("BOT_API_KEY")  # for FastAPI authentication
PORT = int(os.getenv("PORT", 8000))

if not TOKEN:
    print("❌ DISCORD_TOKEN not set in environment")
    sys.exit(1)

# Write credentials from environment (for Render deployment)
google_creds = os.getenv("GOOGLE_CREDS_JSON")
if google_creds:
    with open("google_creds.json", "w") as f:
        f.write(google_creds)
    print("✅ Google credentials written")

yahoo_token = os.getenv("YAHOO_TOKEN_JSON")
if yahoo_token:
    with open("token.json", "w") as f:
        f.write(yahoo_token)
    print("✅ Yahoo token written")

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)

@bot.event
async def on_ready():
    print(f"✅ Bot is online as {bot.user}")
    print(f"   Connected to {len(bot.guilds)} guild(s)")

    # Allow web pick request API to access the running bot instance
    try:
        set_bot_reference(bot)
    except Exception as exc:
        print(f"⚠️ Failed to set bot reference for draft pick API: {exc}")
    
    # Allow bulk admin API to send Discord notifications and commit/push
    try:
        set_bulk_bot_reference(bot)
        set_bulk_commit_fn(_commit_and_push)
    except Exception as exc:
        print(f"⚠️ Failed to set bot reference for bulk admin API: {exc}")
    
    # Allow buy-in API to send Discord notifications and commit/push
    try:
        set_buyin_bot_reference(bot)
        set_buyin_commit_fn(_commit_and_push)
    except Exception as exc:
        print(f"⚠️ Failed to set bot reference for buy-in API: {exc}")

    # Allow trade API to send Discord messages and commit/push trade persistence
    try:
        set_trade_bot_reference(bot)
        set_trade_commit_fn(_commit_and_push)
    except Exception as exc:
        print(f"⚠️ Failed to set bot reference for trade API: {exc}")
    # Allow manager player API to send Discord approval cards + logs
    try:
        set_manager_players_bot_reference(bot)
        set_manager_players_commit_fn(_commit_and_push)
    except Exception as exc:
        print(f"⚠️ Failed to set bot reference for manager player API: {exc}")


    # Allow settings API to commit/push team_colors.json updates
    try:
        set_settings_commit_fn(_commit_and_push)
    except Exception as exc:
        print(f"⚠️ Failed to set commit fn for settings API: {exc}")

    # Allow auction cog to commit phase changes
    try:
        set_auction_commit_fn(_commit_and_push)
    except Exception as exc:
        print(f"⚠️ Failed to set commit fn for auction cog: {exc}")
    
    # Start the 9 AM ET roster sync batched message task
    if not roster_sync_batch_tick.is_running():
        roster_sync_batch_tick.start()
        print("   ✅ Roster sync batch task started (9 AM ET daily)")

    # Start live standings refresh (every 15 min during game hours)
    if not standings_refresh_tick.is_running():
        standings_refresh_tick.start()
        print("   ✅ Standings refresh task started (every 15 min, noon–1 AM ET)")
    
    # Start hourly trade expiry sweep (flips stale trades to 'expired')
    if not trade_expiry_sweep_tick.is_running():
        trade_expiry_sweep_tick.start()
        print("   ✅ Trade expiry sweep task started (hourly)")

    # Start Friday/Saturday IP min reminder DMs
    if not ip_min_reminder_tick.is_running():
        ip_min_reminder_tick.start()
        print("   ✅ IP min reminder task started (Fri/Sat 9 AM ET)")

    # Standings staleness watch: DISABLED 2026-08-09 per Zach -- it re-alerted
    # every 6h for a known, already-being-worked incident (Yahoo access
    # application pending) with no way to snooze/ack, which is just noise
    # once you know about it. Left in place (not deleted) in case it's worth
    # reviving later with a "once per incident" or much longer interval
    # instead of a fixed re-alert window. See _alert_standings_stale() and
    # standings_stale_watch_tick() below.
    # if not standings_stale_watch_tick.is_running():
    #     standings_stale_watch_tick.start()
    #     print("   ✅ Standings staleness watch started (every 30 min)")

    await bot.change_presence(
        activity=discord.Activity(
            type=discord.ActivityType.watching,
            name="FBP League | /help for commands"
        )
    )

@bot.event
async def setup_hook():
    extensions = [
        "commands.trade",
        "commands.roster",
        "commands.player",
        "commands.standings",
        "commands.draft",
        "commands.board"
    ]
    
    for ext in extensions:
        try:
            await bot.load_extension(ext)
            print(f"   ✅ Loaded: {ext}")
        except Exception as e:
            print(f"   ⚠️ Failed to load {ext}: {e}")
    
    # Auction commands (optional)
    try:
        await bot.load_extension("commands.auction")
        print(f"   ✅ Loaded: commands.auction")
    except Exception as exc:
        print(f"   ⚠️ Failed to load auction commands: {exc}")

    # Spec 03 scheduler jobs (the loop does nothing unless FBP_LEAGUE_DB is on)
    try:
        await bot.load_extension("commands.league_jobs")
        print(f"   ✅ Loaded: commands.league_jobs")
    except Exception as exc:
        print(f"   ⚠️ Failed to load league jobs: {exc}")

    # The notifications outbox sender (does nothing unless FBP_LEAGUE_DB is on)
    try:
        await bot.load_extension("commands.notifications")
        print(f"   ✅ Loaded: commands.notifications")
    except Exception as exc:
        print(f"   ⚠️ Failed to load notifications: {exc}")
    
    print("🔄 Syncing slash commands...")
    try:
        await asyncio.wait_for(bot.tree.sync(), timeout=10)
        print("✅ Slash commands synced")
    except asyncio.TimeoutError:
        print("⚠️ Slash command sync timed out (10s) — using previously synced commands")
    except Exception as exc:
        print(f"⚠️ Slash command sync failed: {exc} — using previously synced commands")

# ---- FastAPI Web Server ----
app = FastAPI()

# ── TEST MODE: enable CORS so the local website can reach the local API. ──
# When DraftCommands.TEST_MODE is flipped back to False, the middleware is
# still present but harmless (production traffic goes through the Cloudflare
# Worker which adds its own CORS headers).
from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add exception handler to log validation errors
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    """Log validation errors for debugging"""
    print(f"❌ Validation error on {request.method} {request.url.path}")
    print(f"   Errors: {exc.errors()}")
    return JSONResponse(
        status_code=422,
        content={"detail": exc.errors()},
    )

# Include admin bulk operations router
app.include_router(admin_bulk_router)
# Prospect draft pool and web pick request routers
app.include_router(draft_pool_router)
app.include_router(draft_pick_router)
# Buy-in purchase/refund router
app.include_router(buyin_router)
# Team Planner save/load router (open roster planner, no login wall)
app.include_router(team_planner_router)
# Trade portal router
app.include_router(trade_router)
# Settings router (team colors)
app.include_router(settings_router)
# Manager notes router
app.include_router(notes_router)
# UPID database management router
app.include_router(upid_router)
# Manager player add/edit router
app.include_router(manager_players_router)
# Browser (fbp-hub) client-error logging — see api_client_log.py
app.include_router(client_log_router)
# 2027 league settings and roster legality (every route answers 503 unless FBP_LEAGUE_DB is on)
app.include_router(league_router)
# Trade portal on Postgres (specs/05). Same flag and login as the league routes.
app.include_router(trades_db_router)
# The player rater for draft rankings (migration 0018)
app.include_router(rater_router)
# The draft room on Postgres (specs/04)
app.include_router(draft_db_router)
# The team page and daily lineups on Postgres (specs/07)
app.include_router(lineups_router)


# After the cutover (FBP_LEAGUE_DB on) Postgres holds the contracts and WizBucks. These older forms
# still write the JSON files, so a save through one would look like it worked and never reach the real
# record. They answer 409 until each is rebuilt on the database (Zach, 2026-12-11). Withdrawing or
# rejecting a trade offer stays open: it moves nothing.
LEGACY_WRITES_CLOSED_AFTER_CUTOVER = {
    "/api/pad/submit", "/api/kap/submit", "/api/manager/contract-purchase",
    "/api/buyin/purchase", "/api/buyin/refund",
    "/api/trade/submit", "/api/trade/accept", "/api/trade/admin/approve",
}
LEGACY_CLOSED_MESSAGE = ("This form is closed while the league moves to its new system. Nothing was saved or "
                         "charged. It reopens when its window is set on the league calendar.")


@app.middleware("http")
async def mark_database_activity(request, call_next):
    """Any write through the API may have queued a DM or changed a public page (league/activity.py)."""
    response = await call_next(request)
    if request.method != "GET" and request.url.path.startswith("/api/"):
        from league import activity

        activity.wrote()
    return response


@app.middleware("http")
async def close_legacy_writes_after_cutover(request, call_next):
    if (request.method == "POST" and request.url.path in LEGACY_WRITES_CLOSED_AFTER_CUTOVER
            and fbp_db.league_enabled()):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=409, content={"detail": LEGACY_CLOSED_MESSAGE, "closed": True})
    return await call_next(request)


# Health check
@app.get("/")
def health():
    bot_status = "connected" if bot.is_ready() else "connecting"
    return {
        "status": "ok",
        "bot": str(bot.user) if bot.user else "Not connected",
        "bot_status": bot_status,
        "guilds": len(bot.guilds) if bot.is_ready() else 0
    }

@app.get("/health")
def detailed_health():
    """Detailed health check for monitoring"""
    return {
        "status": "ok",
        "discord_bot": {
            "connected": bot.is_ready(),
            "user": str(bot.user) if bot.user else None,
            "guilds": len(bot.guilds) if bot.is_ready() else 0,
            "latency_ms": round(bot.latency * 1000, 2) if bot.is_ready() else None
        },
        "server": {
            "port": PORT,
            "pid": os.getpid()
        }
    }


# ---- API auth helpers ----

def verify_api_key(x_api_key: str | None = Header(default=None)) -> bool:
    """Simple API key gate for Cloudflare Worker → bot API traffic.

    In TEST MODE (DraftCommands.TEST_MODE == True), allows unauthenticated
    requests so the local website can hit the local bot API directly without
    the Cloudflare Worker injecting X-API-Key.
    """
    # TEST MODE bypass: allow unauthenticated access for local testing
    if not x_api_key:
        try:
            cog = bot.get_cog('DraftCommands')
            if cog and getattr(cog, 'TEST_MODE', False):
                return True
        except Exception:
            pass

    if not API_KEY:
        print("❌ API request received but BOT_API_KEY is not configured in environment")
        raise HTTPException(status_code=500, detail="BOT_API_KEY not configured")

    if not x_api_key or x_api_key != API_KEY:
        print("❌ API request with missing or invalid X-API-Key header")
        raise HTTPException(status_code=401, detail="Invalid API key")

    return True


def _api_key_is_valid(x_api_key: str | None) -> bool:
    """A genuinely valid Worker key. Deliberately ignores the TEST_MODE bypass in
    verify_api_key: Spec 02 says the API trusts the manager's team header "only
    when X-API-Key is valid", so an unauthenticated TEST_MODE request must never
    be able to claim a team."""
    return bool(API_KEY) and bool(x_api_key) and x_api_key == API_KEY


def verified_team(
    x_fbp_team: str | None = Header(default=None, alias="X-FBP-Team"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> str:
    """The logged-in manager's team, as forwarded by the Cloudflare Worker.

    Spec 02, "API": team identity comes from the Worker's verified login, never
    from the request body. The header is trusted only behind a valid API key.
    """
    if not _api_key_is_valid(x_api_key):
        raise HTTPException(status_code=401, detail="Invalid API key")
    team = (x_fbp_team or "").strip().upper()
    if not team:
        raise HTTPException(status_code=401, detail="Missing X-FBP-Team header")
    return team


def verified_team_optional(
    x_fbp_team: str | None = Header(default=None, alias="X-FBP-Team"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> str | None:
    """Like verified_team, but the header is optional.

    Spec 02's GET /api/auction/current includes the manager's balance only "if
    the Worker passes the manager's team", so no header is fine -- but a header
    that is present is still only trusted behind a valid API key.
    """
    if not (x_fbp_team or "").strip():
        return None
    if not _api_key_is_valid(x_api_key):
        raise HTTPException(status_code=401, detail="Invalid API key")
    return x_fbp_team.strip().upper()


def _auction_service():
    """The Spec 02 service, imported lazily so a process with the flag off never
    needs psycopg or a DATABASE_URL."""
    from auction import service as auction_service

    return auction_service


def _auction_http(exc: Exception) -> HTTPException:
    """Map an auction/league error onto a status code.

    NotAdmin subclasses BidError, so it has to be tested first.
    """
    from auction.service import NotAdmin
    from auction.rules import BidError
    from league.actions import RuleError

    if isinstance(exc, NotAdmin):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (BidError, RuleError)):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    raise exc


class BidRequest(BaseModel):
    team: str
    prospect_id: str
    amount: int
    bid_type: str  # "OB" or "CB"


class MatchRequest(BaseModel):
    team: str
    prospect_id: str
    decision: str  # "match" or "forfeit"
    source: str = "web"  # or "discord"

class AdminAuctionAddBidRequest(BaseModel):
    admin: str
    team: str
    prospect_id: str
    amount: int
    bid_type: str  # "OB" or "CB"


class AdminAuctionRemoveBidRequest(BaseModel):
    admin: str
    bid_id: str


class AdminAuctionUpdateBidAmountRequest(BaseModel):
    admin: str
    bid_id: str
    amount: int
class AdminAuctionResolveNowRequest(BaseModel):
    admin: str = "admin"
    announce_discord: bool = True


class ProspectValidateRequest(BaseModel):
    team: str
    player: str


class BoardUpdateRequest(BaseModel):
    team: str
    board: list[str]


# ---- Draft schedule helpers ----

def load_season_dates() -> dict:
    """Load season date configuration from config/season_dates.json."""
    with open(SEASON_DATES_PATH, "r") as f:
        return json.load(f)


def in_fantasy_season(today: date | None = None) -> bool:
    """True from week_1_start through playoffs_end in config/season_dates.json.

    Yahoo standings and the weekly IP reminder only mean something in that
    stretch. Outside it the ticks below do nothing (Zach, 2026-12-25).
    """
    try:
        dates = load_season_dates()
        start = date.fromisoformat(dates["week_1_start"])
        end = date.fromisoformat(dates["playoffs_end"])
    except Exception:
        return False
    today = today or datetime.now(tz=ET).date()
    return start <= today <= end


def get_draft_date(draft_type: str) -> date | None:
    """Return the scheduled calendar date for a given draft type.

    Draft type → date key mapping:
      - "keeper"   → season_dates["keeper_draft"]
      - "prospect" → season_dates["prospect_draft"]
    """
    data = load_season_dates()
    if draft_type == "keeper":
        key = "keeper_draft"
    elif draft_type == "prospect":
        key = "prospect_draft"
    else:
        return None

    raw = data.get(key)
    if not raw:
        return None
    # Dates are stored as YYYY-MM-DD; interpret in ET.
    return datetime.fromisoformat(raw).date()


def compute_draft_status(draft_type: str, state: dict) -> str:
    """Compute high-level draft status.

    Returns one of: 'pre_draft', 'draft_day', 'active_draft', 'post_draft'.

    Priority:
      1) If DraftManager.state.status is 'active' or 'paused' → 'active_draft'.
      2) Else compare today's date to the scheduled draft date.
    """
    raw_state = state.get("status", "not_started")
    today = datetime.now(tz=ET).date()
    draft_date = get_draft_date(draft_type)

    # Bot state has priority
    if raw_state in ("active", "paused"):
        return "active_draft"

    # Calendar-based states
    if draft_date:
        if today < draft_date:
            return "pre_draft"
        elif today == draft_date:
            return "draft_day"
        else:
            return "post_draft"

    # No configured date: treat completed as post_draft, otherwise pre_draft.
    if raw_state == "completed":
        return "post_draft"
    return "pre_draft"


def _normalize_clock_started_at_to_et(raw: str | None) -> str | None:
    """Return a timezone-aware ISO timestamp in US/Eastern for the website.

    Draft state currently persists timer_started_at as a naive ISO timestamp.
    Browsers interpret naive ISO timestamps as *local time*, which causes the
    draft clock to appear "in the future" for users outside the bot's timezone.

    This function normalizes the API field only (no state mutation):
    - If raw has no tzinfo, assume it is UTC.
    - Convert to US/Eastern and return ISO with an explicit offset.
    """
    if not raw:
        return None

    try:
        s = str(raw).strip()
        # datetime.fromisoformat doesn't accept trailing 'Z'
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"

        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(ET).isoformat()
    except Exception:
        # Fall back to the raw value if parsing fails.
        return str(raw)


def build_draft_payload(draft_type: str) -> dict:
    """Build unified draft payload for keeper or prospect draft.

    Important: the prospect draft currently uses a separate season
    constant (PROSPECT_DRAFT_SEASON) so that Discord + API both read
    from the same state file (e.g. data/draft_state_prospect_2025.json).
    """
    season_dates = load_season_dates()
    configured_season = season_dates.get("season_year")

    # Use the prospect-specific season for prospect drafts so that the
    # website sees the same state that the Discord bot is mutating.
    if draft_type == "prospect":
        season = PROSPECT_DRAFT_SEASON
    else:
        season = configured_season

    # If the running draft cog has TEST_MODE enabled, the API should also
    # read from the test state file so the website reflects the test draft.
    test_mode = False
    try:
        cog = bot.get_cog('DraftCommands')
        if cog and getattr(cog, 'TEST_MODE', False):
            test_mode = True
    except Exception:
        pass

    mgr = DraftManager(draft_type=draft_type, season=season, test_mode=test_mode)
    state = mgr.state
    order = mgr.draft_order
    current_pick = mgr.get_current_pick()

    status = compute_draft_status(draft_type, state)
    draft_date = get_draft_date(draft_type)

    total_rounds = max((p["round"] for p in order), default=0)
    draft_order_teams = [p["team"] for p in order]

    picks = []
    for rec in state.get("picks_made", []):
        picks.append(
            {
                "pick_number": rec.get("pick"),
                "round": rec.get("round"),
                "team": rec.get("team"),
                "player_name": rec.get("player", ""),
                "position": rec.get("position", ""),
                "mlb_team": rec.get("mlb_team", ""),
                "picked_at": rec.get("timestamp"),
                "upid": rec.get("upid", ""),
                # 0-based overall index into draft_order (stable even if
                # per-round pick numbers reset each round).
                "pick_index": rec.get("pick_index"),
            }
        )

    # Clock duration can vary per pick (forklift mode). Persisted by the bot as
    # state.timer_duration_seconds.
    pick_clock_seconds = state.get("timer_duration_seconds") or 240

    # Forklift teams are stored separately so admins can toggle them without
    # mutating draft_state.
    forklift_teams = []
    try:
        forklift_path = f"data/forklift_mode_{draft_type}_{season}.json"
        if os.path.exists(forklift_path):
            with open(forklift_path, "r", encoding="utf-8") as f:
                forklift_state = json.load(f) or {}
            forklift_teams = list((forklift_state.get("forklift_teams") or []))
    except Exception:
        forklift_teams = []

    current_pick_index = state.get("current_pick_index")
    try:
        current_pick_index_int = int(current_pick_index) if current_pick_index is not None else None
    except Exception:
        current_pick_index_int = None

    current_pick_overall = (current_pick_index_int + 1) if (current_pick and current_pick_index_int is not None) else None

    return {
        "draft_id": f"fbp_{draft_type}_draft_{season}",
        "draft_type": draft_type,
        "season": season,
        "test_mode": bool(getattr(mgr, "test_mode", False)),
        "status": status,  # pre_draft | draft_day | active_draft | post_draft
        # Raw DraftManager.state.status so the website can distinguish paused vs active.
        "raw_status": state.get("status", "not_started"),
        "scheduled_date": draft_date.isoformat() if draft_date else None,
        "last_updated": state.get("last_updated"),
        # 0-based index of the current pick in the canonical draft_order list.
        "current_pick_index": current_pick_index_int,
        # 1-based overall pick number for display (stable even when per-round
        # pick numbers reset each round).
        "current_pick_overall": current_pick_overall,
        "current_round": current_pick["round"] if current_pick else None,
        "current_pick": current_pick["pick"] if current_pick else None,
        "current_team": current_pick["team"] if current_pick else None,
        "total_rounds": total_rounds,
        "pick_clock_seconds": int(pick_clock_seconds),
        "clock_started_at": _normalize_clock_started_at_to_et(state.get("timer_started_at")),
        "forklift_teams": forklift_teams,
        "draft_order": draft_order_teams,
        "picks": picks,
    }


def _get_prospect_draft_components():
    """Factory for prospect-draft components (fresh per request)."""
    draft_manager = DraftManager(draft_type="prospect", season=PROSPECT_DRAFT_SEASON)
    db = ProspectDatabase(season=PROSPECT_DRAFT_SEASON, draft_type="prospect")
    validator = PickValidator(db, draft_manager)
    return draft_manager, db, validator


async def _send_auction_log_message(content: str) -> None:
    """Post an auction log message to the auction portal channel."""
    try:
        channel = bot.get_channel(AUCTION_CHANNEL_ID)
        if channel is None:
            try:
                channel = await bot.fetch_channel(AUCTION_CHANNEL_ID)
            except Exception:
                channel = None
        if channel is None:
            print(f"⚠️ Auction log channel not found: {AUCTION_CHANNEL_ID}")
            return
        await channel.send(content)
    except Exception as exc:
        print(f"⚠️ Failed to send auction log message: {exc}")


async def _send_admin_log_message(content: str) -> None:
    """Post an admin change notification to the admin log channel."""
    try:
        channel = bot.get_channel(ADMIN_LOG_CHANNEL_ID)
        if channel is None:
            try:
                channel = await bot.fetch_channel(ADMIN_LOG_CHANNEL_ID)
            except Exception:
                channel = None
        if channel is None:
            print(f"⚠️ Admin log channel not found: {ADMIN_LOG_CHANNEL_ID}")
            return
        await channel.send(content)
    except Exception as exc:
        print(f"⚠️ Failed to send admin log message: {exc}")


async def _send_transaction_log_message(content: str) -> None:
    """Post a manager transaction notification to the transactions channel."""
    try:
        channel = bot.get_channel(TRANSACTION_LOG_CHANNEL_ID)
        if channel:
            await channel.send(content)
    except Exception as exc:
        print(f"⚠️ Failed to send transaction log message: {exc}")


async def _send_admin_tasks_message(content: str) -> None:
    """Post a daily processing task summary to the admin tasks channel."""
    try:
        channel = bot.get_channel(ADMIN_TASKS_CHANNEL_ID)
        if channel:
            await channel.send(content)
    except Exception as exc:
        print(f"⚠️ Failed to send admin tasks message: {exc}")


def _schedule_bot_coro(coro) -> None:
    """Schedule a coroutine on the Discord bot loop from any thread."""
    try:
        loop = getattr(bot, "loop", None)
        if loop is None or loop.is_closed():
            print("⚠️ Discord bot loop unavailable; skipping scheduled coroutine")
            return

        fut = asyncio.run_coroutine_threadsafe(coro, loop)

        def _done_callback(done_fut):
            try:
                done_fut.result()
            except Exception as exc:
                print(f"⚠️ Scheduled Discord coroutine failed: {exc}")

        fut.add_done_callback(_done_callback)
    except Exception as exc:
        print(f"⚠️ Failed to schedule Discord coroutine: {exc}")


def _commit_and_push(
    file_paths: list[str],
    message: str,
    *,
    wait: bool = False,
    timeout_seconds: float = 20.0,
) -> bool:
    """Queue a commit operation for batching.

    Instead of committing immediately, add to queue processed by background worker.
    This prevents concurrent git operations from colliding.

    IMPORTANT: File contents are snapshotted NOW (at queue time) so that
    concurrent git operations (checkout -f, reset --hard) during commit
    processing cannot erase pending changes from other endpoints.
    """
    # Snapshot file contents immediately while they're correct on disk.
    snapshots: dict[str, bytes] = {}
    for p in (file_paths or []):
        try:
            full = os.path.join(REPO_ROOT, p)
            if os.path.exists(full):
                with open(full, "rb") as fh:
                    snapshots[p] = fh.read()
        except Exception:
            pass

    wait_event: threading.Event | None = None
    result_holder: dict[str, bool] | None = None
    if wait:
        wait_event = threading.Event()
        result_holder = {"success": False}

    req = _new_commit_request(
        file_paths,
        message,
        snapshots,
        wait_event=wait_event,
        result_holder=result_holder,
    )

    with _commit_queue_lock:
        _commit_queue.append(req)

    # Render visibility: log enqueued operations so we can correlate later git failures.
    try:
        head = (message or "").splitlines()[0] if message else ""
        print(
            "🧾 Commit queued",
            {
                "message": head,
                "file_count": len(file_paths or []),
                "files": list(file_paths or [])[:10],
            },
        )
    except Exception:
        pass

    if not wait:
        return True

    if wait_event is None:
        return False

    if not wait_event.wait(timeout_seconds):
        print(
            "⚠️ Commit acknowledgement timed out",
            {
                "message": (message or "").splitlines()[0] if message else "",
                "timeout_seconds": timeout_seconds,
            },
        )
        return False

    return bool((result_holder or {}).get("success"))


# Set commit functions at module level so API write operations work even
# when the Discord bot hasn't connected (e.g. Cloudflare rate-limit).
# Bot references stay in on_ready() since they need the connected bot.
try:
    set_settings_commit_fn(_commit_and_push)
except Exception:
    pass

try:
    set_notes_commit_fn(_commit_and_push)
except Exception:
    pass

try:
    set_trade_commit_fn(_commit_and_push)
except Exception:
    pass

try:
    set_bulk_commit_fn(_commit_and_push)
except Exception:
    pass

try:
    set_buyin_commit_fn(_commit_and_push)
except Exception:
    pass
try:
    set_team_planner_commit_fn(_commit_and_push)
except Exception:
    pass
try:
    set_manager_players_commit_fn(_commit_and_push)
except Exception:
    pass

try:
    set_upid_commit_fn(_commit_and_push)
except Exception:
    pass


try:
    set_board_commit_fn(_commit_and_push)
except Exception:
    pass

try:
    set_draft_commit_fn(_commit_and_push)
except Exception:
    pass

try:
    set_auction_commit_fn(_commit_and_push)
except Exception:
    pass


def _resolve_prospect_name(prospect_id):
    """Resolve a UPID to a player name for readable Discord messages."""
    try:
        with open("data/combined_players.json", "r", encoding="utf-8") as f:
            players = json.load(f)
        for p in players:
            if str(p.get("upid", "")) == str(prospect_id):
                return p.get("name", prospect_id)
    except Exception:
        pass
    return str(prospect_id)


def _player_profile_link(prospect_id, prospect_name=None):
    """Return a Discord markdown link to the FBP Hub player profile."""
    from urllib.parse import quote
    name = prospect_name or _resolve_prospect_name(prospect_id)
    url = f"https://zpressley.github.io/fbp-hub/player-profile.html?upid={quote(str(prospect_id))}"
    return f"[{name}]({url})"


@app.get("/api/auction/current")
async def get_current_auction(
    authorized: bool = Depends(verify_api_key),
    team: str | None = Depends(verified_team_optional),
):
    """Return the current auction state for API consumers.

    With FBP_AUCTION_DB on this is **read only** (Spec 02 bug 4): one read-only
    repeatable-read snapshot from auction.service.get_board, no state save and no
    git commit anywhere in the path.
    """
    if fbp_db.auction_enabled():
        service = _auction_service()
        try:
            with fbp_db.connection() as conn:
                return service.get_board(
                    conn,
                    datetime.now(tz=ET),
                    fbp_db.auction_calendar(),
                    team=team,
                    priority_source=fbp_db.priority_order,
                )
        except Exception as exc:
            raise _auction_http(exc)

    manager = AuctionManager()
    now = datetime.now(tz=ET)
    old_state = manager._load_json(manager.auction_file) or {}
    with DATA_LOCK:
        state = manager._load_or_initialize_auction(now)
        # Override with the actual computed phase (respects schedule gating)
        computed_phase = manager.get_current_phase(now).value
        if state.get("phase") != computed_phase:
            state["phase"] = computed_phase
            manager._save_auction_state(state)

    if (
        old_state.get("week_start") != state.get("week_start")
        or old_state.get("phase") != state.get("phase")
    ):
        _commit_and_push(
            ["data/auction_current.json"],
            f"Auction state sync: week {state.get('week_start')} phase {state.get('phase')}",
        )
    return state


@app.get("/api/auction/prospects")
async def search_auction_prospects(q: str = "", authorized: bool = Depends(verify_api_key)):
    """Prospects that can take an originating bid, by name, for the auction page's search.

    Database auction only (FBP_AUCTION_DB); read only. The 2026 page searches
    combined_players.json and never calls this.
    """
    if not fbp_db.auction_enabled():
        raise HTTPException(status_code=404, detail="The database auction is not switched on.")
    service = _auction_service()
    try:
        with fbp_db.connection() as conn:
            return {"prospects": service.search_prospects(conn, q)}
    except Exception as exc:
        raise _auction_http(exc)


@app.post("/api/auction/bid")
async def api_place_bid(
    payload: BidRequest,
    authorized: bool = Depends(verify_api_key),
    verified: str | None = Depends(verified_team_optional),
):
    """Place an OB or CB bid from the website via Cloudflare Worker.

    With FBP_AUCTION_DB on the team comes from the Worker's verified login
    (X-FBP-Team), never from the request body (Spec 02, "API"), and the write is
    one transaction in auction.service.place_bid with no git push.
    """
    if fbp_db.auction_enabled():
        if not verified:
            raise HTTPException(status_code=401, detail="Missing X-FBP-Team header")
        service = _auction_service()
        try:
            with fbp_db.connection() as conn:
                result = service.place_bid(
                    conn,
                    verified,
                    payload.prospect_id,
                    payload.bid_type,
                    payload.amount,
                    "web",
                    datetime.now(tz=ET),
                    fbp_db.auction_calendar(),
                    priority_source=fbp_db.priority_order,
                )
        except Exception as exc:
            raise _auction_http(exc)

        # After the commit, never inside the transaction (Spec 02, step 5).
        is_ob = str(payload.bid_type).upper() == "OB"
        header = "📣 Originating Bid Posted" if is_ob else "⚔️ Challenging Bid Placed"
        _schedule_bot_coro(_send_auction_log_message(
            f"{header}\n\n"
            f"🏷️ Team: {verified}\n"
            f"💰 Bid: ${payload.amount}\n"
            f"🧢 Player: {_player_profile_link(payload.prospect_id)}\n\n"
            f"Source: Website Portal"
        ))
        return result

    manager = AuctionManager()
    with DATA_LOCK:
        result = manager.place_bid(
            team=payload.team,
            prospect_id=payload.prospect_id,
            amount=payload.amount,
            bid_type=payload.bid_type,
        )

        if result.get("success"):
            _commit_and_push(
                ["data/auction_current.json"],
                f"Auction bid: {payload.bid_type} ${payload.amount} on {payload.prospect_id} by {payload.team}",
            )

    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Unknown error"))
    bid = result.get("bid", {})
    is_ob = bid.get("bid_type", payload.bid_type) == "OB"
    prospect_name = _resolve_prospect_name(bid.get("prospect_id", payload.prospect_id))
    player_link = _player_profile_link(bid.get("prospect_id", payload.prospect_id), prospect_name)
    header = "📣 Originating Bid Posted" if is_ob else "⚔️ Challenging Bid Placed"
    content = (
        f"{header}\n\n"
        f"🏷️ Team: {bid.get('team', payload.team)}\n"
        f"💰 Bid: ${bid.get('amount', payload.amount)}\n"
        f"🧢 Player: {player_link}\n\n"
        f"Source: Website Portal"
    )
    _schedule_bot_coro(_send_auction_log_message(content))

    return result


@app.get("/api/admin/auction/bids")
async def api_admin_auction_bids(
    authorized: bool = Depends(verify_api_key),
    verified: str | None = Depends(verified_team_optional),
):
    """Return the current week's auction bids for admin tooling.

    With FBP_AUCTION_DB on this is the read-only board (every bid is public per
    Spec 02, "Visibility"), so it needs no admin check and writes nothing.
    """
    if fbp_db.auction_enabled():
        service = _auction_service()
        try:
            with fbp_db.connection() as conn:
                board = service.get_board(
                    conn,
                    datetime.now(tz=ET),
                    fbp_db.auction_calendar(),
                    team=verified,
                    priority_source=fbp_db.priority_order,
                )
        except Exception as exc:
            raise _auction_http(exc)
        bids = [
            dict(bid, prospect_id=prospect["upid"], prospect_name=prospect["name"])
            for prospect in board["prospects"]
            for bid in prospect["bids"]
        ]
        return {
            "success": True,
            "week_start": board["week_start"],
            "phase": board["phase"],
            "bids": bids,
        }

    manager = AuctionManager()
    now = datetime.now(tz=ET)
    with DATA_LOCK:
        state = manager._load_or_initialize_auction(now)
        phase = manager.get_current_phase(now).value
        listing = manager.admin_list_bids(now=now)

    bids = listing.get("bids", [])
    enriched_bids = []
    for bid in bids:
        b = dict(bid)
        b["prospect_name"] = _resolve_prospect_name(b.get("prospect_id", ""))
        enriched_bids.append(b)

    return {
        "success": True,
        "week_start": state.get("week_start"),
        "phase": phase,
        "bids": enriched_bids,
    }


@app.post("/api/admin/auction/bids/add")
async def api_admin_auction_add_bid(
    payload: AdminAuctionAddBidRequest,
    authorized: bool = Depends(verify_api_key),
    verified: str | None = Depends(verified_team_optional),
):
    """Admin: add an auction bid directly.

    With FBP_AUCTION_DB on the actor is the Worker's verified team, not
    payload.admin, and auction.service checks teams.role = 'admin' (403).
    """
    if fbp_db.auction_enabled():
        if not verified:
            raise HTTPException(status_code=401, detail="Missing X-FBP-Team header")
        service = _auction_service()
        try:
            with fbp_db.connection() as conn:
                return service.place_bid(
                    conn,
                    payload.team,
                    payload.prospect_id,
                    payload.bid_type,
                    payload.amount,
                    "admin",
                    datetime.now(tz=ET),
                    fbp_db.auction_calendar(),
                    priority_source=fbp_db.priority_order,
                    actor=verified,
                )
        except Exception as exc:
            raise _auction_http(exc)

    manager = AuctionManager()
    with DATA_LOCK:
        result = manager.admin_add_bid(
            admin=payload.admin,
            team=payload.team,
            prospect_id=payload.prospect_id,
            amount=payload.amount,
            bid_type=payload.bid_type,
        )
        if result.get("success"):
            bid = result.get("bid", {})
            _commit_and_push(
                ["data/auction_current.json"],
                f"Auction admin add bid: {bid.get('bid_type', payload.bid_type)} ${bid.get('amount', payload.amount)} on {bid.get('prospect_id', payload.prospect_id)} by {bid.get('team', payload.team)}",
            )

    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Unknown error"))

    bid = result.get("bid", {})
    prospect_name = _resolve_prospect_name(bid.get("prospect_id", payload.prospect_id))
    _schedule_bot_coro(
        _send_admin_log_message(
            f"🛠️ **Auction Admin Add Bid**\n"
            f"Admin: `{payload.admin}`\n"
            f"Team: `{bid.get('team', payload.team)}`\n"
            f"Bid: `${bid.get('amount', payload.amount)}` `{bid.get('bid_type', payload.bid_type)}`\n"
            f"Prospect: {prospect_name}"
        )
    )

    return result


@app.post("/api/admin/auction/bids/remove")
async def api_admin_auction_remove_bid(
    payload: AdminAuctionRemoveBidRequest,
    authorized: bool = Depends(verify_api_key),
    verified: str | None = Depends(verified_team_optional),
):
    """Admin: remove an auction bid by bid_id.

    With FBP_AUCTION_DB on this sets removed_at; nothing is ever deleted.
    """
    if fbp_db.auction_enabled():
        if not verified:
            raise HTTPException(status_code=401, detail="Missing X-FBP-Team header")
        service = _auction_service()
        try:
            with fbp_db.connection() as conn:
                return service.admin_remove_bid(conn, payload.bid_id, verified)
        except Exception as exc:
            raise _auction_http(exc)

    manager = AuctionManager()
    with DATA_LOCK:
        result = manager.admin_remove_bid(
            admin=payload.admin,
            bid_id=payload.bid_id,
        )
        if result.get("success"):
            removed_bid = result.get("removed_bid", {})
            _commit_and_push(
                ["data/auction_current.json"],
                f"Auction admin remove bid: {removed_bid.get('bid_id', payload.bid_id)}",
            )

    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Unknown error"))

    removed_bid = result.get("removed_bid", {})
    prospect_name = _resolve_prospect_name(removed_bid.get("prospect_id", ""))
    _schedule_bot_coro(
        _send_admin_log_message(
            f"🧹 **Auction Admin Remove Bid**\n"
            f"Admin: `{payload.admin}`\n"
            f"Bid ID: `{removed_bid.get('bid_id', payload.bid_id)}`\n"
            f"Team: `{removed_bid.get('team', '')}`\n"
            f"Prospect: {prospect_name}\n"
            f"Amount: `${removed_bid.get('amount', '')}` `{removed_bid.get('bid_type', '')}`"
        )
    )

    return result


@app.post("/api/admin/auction/bids/update-amount")
async def api_admin_auction_update_amount(
    payload: AdminAuctionUpdateBidAmountRequest,
    authorized: bool = Depends(verify_api_key),
):
    """Admin: update a bid amount by bid_id.

    GAP FOR ZACH: Spec 02's service list has no "edit a bid amount" action --
    only admin_remove_bid and admin_set_priority -- and an edit cannot be
    composed here from remove + add, because that would be two transactions
    where the rebuild rules require one. So with FBP_AUCTION_DB on this route
    refuses and points the admin at the two actions the spec does define.
    """
    if fbp_db.auction_enabled():
        raise HTTPException(
            status_code=501,
            detail=(
                "Editing a bid amount is not part of Spec 02's auction service. "
                "Remove the bid and add a replacement instead."
            ),
        )

    manager = AuctionManager()
    with DATA_LOCK:
        result = manager.admin_update_bid_amount(
            admin=payload.admin,
            bid_id=payload.bid_id,
            amount=payload.amount,
        )
        if result.get("success"):
            bid = result.get("bid", {})
            previous = result.get("previous_amount")
            _commit_and_push(
                ["data/auction_current.json"],
                f"Auction admin update bid amount: {bid.get('bid_id', payload.bid_id)} ${previous} -> ${bid.get('amount', payload.amount)}",
            )

    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Unknown error"))

    bid = result.get("bid", {})
    prospect_name = _resolve_prospect_name(bid.get("prospect_id", ""))
    _schedule_bot_coro(
        _send_admin_log_message(
            f"✏️ **Auction Admin Update Bid Amount**\n"
            f"Admin: `{payload.admin}`\n"
            f"Bid ID: `{bid.get('bid_id', payload.bid_id)}`\n"
            f"Team: `{bid.get('team', '')}`\n"
            f"Prospect: {prospect_name}\n"
            f"Amount: `${result.get('previous_amount', '')}` → `${bid.get('amount', payload.amount)}`"
        )
    )

    return result

@app.post("/api/admin/auction/resolve-now")
async def api_admin_auction_resolve_now(
    payload: AdminAuctionResolveNowRequest | None = None,
    authorized: bool = Depends(verify_api_key),
    verified: str | None = Depends(verified_team_optional),
):
    """Admin: resolve the current auction week immediately.

    Spec 02 keeps this as the manual button that calls service.resolve_week.
    Resolution is one transaction and idempotent, so pressing it twice is safe;
    force=True is how an admin resolves before Sun 10:00am ET.
    """
    if fbp_db.auction_enabled():
        if not verified:
            raise HTTPException(status_code=401, detail="Missing X-FBP-Team header")
        service = _auction_service()
        now = datetime.now(tz=ET)
        calendar = fbp_db.auction_calendar()
        try:
            from auction import rules as auction_rules

            week_start = auction_rules.phase_for(now, calendar).week_start
            with fbp_db.connection() as conn:
                result = service.resolve_week(
                    conn, week_start, verified, now, calendar=calendar, force=True
                )
        except Exception as exc:
            raise _auction_http(exc)

        announce = payload.announce_discord if payload is not None else True
        if announce and result.get("announce"):
            _schedule_bot_coro(_send_auction_log_message(result["announce"]))
            try:
                with fbp_db.connection() as conn:
                    service.mark_announced(conn, week_start)
            except Exception as exc:  # the resolution stands; only the post failed
                print(f"Auction resolved but mark_announced failed: {exc}")
        return result

    manager = AuctionManager()
    now = datetime.now(tz=ET)
    week_key = manager._monday_for_date(now.date()).isoformat()  # type: ignore[attr-defined]
    actor = ((payload.admin if payload else "admin") or "admin").strip()
    announce_discord = payload.announce_discord if payload is not None else True
    persistence_confirmed = False

    with DATA_LOCK:
        result = manager.resolve_week(now=now)
        status = result.get("status", "")
        winners = result.get("winners", {}) or {}
        if status in {"resolved", "already_resolved"}:
            persistence_confirmed = _commit_and_push(
                [
                    "data/combined_players.json",
                    "data/wizbucks.json",
                    "data/wizbucks_transactions.json",
                    "data/auction_current.json",
                    "data/player_log.json",
                ],
                f"Auction admin resolve-now: week of {week_key}",
                wait=True,
                timeout_seconds=60.0,
            )
        elif status == "no_bids":
            persistence_confirmed = True

    if announce_discord:
        if status == "resolved":
            if persistence_confirmed:
                if winners:
                    lines = ["🏁 **Auction Resolved — Transactions Applied**", ""]
                    for pid, info in winners.items():
                        name = info.get("name", _resolve_prospect_name(pid))
                        lines.append(f"✅ **{info['team']}** → {_player_profile_link(pid, name)} (${info['amount']} WB)")
                    bot.loop.create_task(_send_auction_log_message("\n".join(lines)))
                else:
                    bot.loop.create_task(
                        _send_auction_log_message("🏁 **Auction Resolved**\nNo winners recorded for this week.")
                    )
            else:
                bot.loop.create_task(
                    _send_auction_log_message(
                        "⚠️ **Auction Resolution Pending Persistence**\n"
                        "Resolution ran, but transactions are **not yet confirmed** because persistence failed."
                    )
                )
        elif status == "no_bids":
            bot.loop.create_task(_send_auction_log_message("🏁 **Auction Resolve (Manual)**\nNo bids to resolve this week."))

    bot.loop.create_task(
        _send_admin_log_message(
            f"🛠️ **Auction Resolve Now**\n"
            f"Admin: `{actor}`\n"
            f"Week: `{week_key}`\n"
            f"Status: `{status}`\n"
            f"Winners: `{len(winners)}`\n"
            f"Persistence: `{'ok' if persistence_confirmed else 'pending'}`"
        )
    )

    return {
        "success": True,
        "status": status,
        "week_start": week_key,
        "winners": winners,
        "persistence_confirmed": persistence_confirmed,
    }

@app.post("/api/auction/match")
async def api_record_match(
    payload: MatchRequest,
    authorized: bool = Depends(verify_api_key),
    verified: str | None = Depends(verified_team_optional),
):
    """Record an explicit Match / Forfeit decision from OB manager.

    With FBP_AUCTION_DB on the team comes from X-FBP-Team, not the body, and the
    decision is one transaction in auction.service.record_decision.
    """
    if fbp_db.auction_enabled():
        if not verified:
            raise HTTPException(status_code=401, detail="Missing X-FBP-Team header")
        service = _auction_service()
        try:
            with fbp_db.connection() as conn:
                result = service.record_decision(
                    conn,
                    verified,
                    payload.prospect_id,
                    payload.decision,
                    "web",
                    datetime.now(tz=ET),
                    fbp_db.auction_calendar(),
                )
        except Exception as exc:
            raise _auction_http(exc)

        announce = result.get("announce")
        if announce:
            _schedule_bot_coro(_send_auction_log_message(announce))
        return result

    manager = AuctionManager()
    with DATA_LOCK:
        result = manager.record_match(
            team=payload.team,
            prospect_id=payload.prospect_id,
            decision=payload.decision,
            source=payload.source,
        )

        if result.get("success"):
            _commit_and_push(
                ["data/auction_current.json"],
                f"Auction match: {payload.decision} on {payload.prospect_id} by {payload.team}",
            )
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Unknown error"))

    match = result.get("match", {})
    decision = match.get("decision", payload.decision)
    prospect_name = _resolve_prospect_name(match.get("prospect_id", payload.prospect_id))
    emoji = "✅" if decision == "match" else "🚫"
    content = (
        f"{emoji} **OB Decision**\n"
        f"Team: `{match.get('team', payload.team)}`\n"
        f"Prospect: {prospect_name}\n"
        f"Decision: `{decision}` (via Website Portal)"
    )
    bot.loop.create_task(_send_auction_log_message(content))
    return result


# ---- Prospect Draft APIs ----

@app.get("/api/draft/prospect/state")
async def get_prospect_draft_state(
    authorized: bool = Depends(verify_api_key),
):
    """Expose current prospect-draft state for the web UI."""
    draft_manager, _, _ = _get_prospect_draft_components()
    state = draft_manager.state
    current_pick = draft_manager.get_current_pick()

    return {
        "current_pick": current_pick,
        "status": state.get("status"),
        "draft_type": state.get("draft_type"),
        "season": state.get("season"),
        "current_pick_index": state.get("current_pick_index"),
        "team_slots": state.get("team_slots"),
        "picks_made": state.get("picks_made"),
    }


@app.post("/api/draft/prospect/validate")
async def api_validate_prospect_pick(
    payload: ProspectValidateRequest,
    authorized: bool = Depends(verify_api_key),
):
    """Validate a prospective pick for the current prospect draft."""
    draft_manager, _, validator = _get_prospect_draft_components()
    summary = validator.get_validation_summary(payload.team, payload.player)
    return summary


# ---- PAD APIs ----


@app.post("/api/pad/submit")
async def api_pad_submit(
    payload: PadSubmissionPayload,
    authorized: bool = Depends(verify_api_key),
):
    """Apply a single PAD submission from the website.

    The Worker forwards website PAD submissions here with X-API-Key. We
    delegate to pad.pad_processor.apply_pad_submission, which handles
    validation, data updates, and draft-order rebuilds. This endpoint
    also schedules a Discord announcement task.
    """
    print(
        "📥 Incoming PAD submission",
        {
            "team": payload.team,
            "season": payload.season,
            "expected_season": PAD_SEASON,
            "test_mode": PAD_TEST_MODE,
        },
    )

    if payload.season != PAD_SEASON:
        print("❌ PAD season mismatch", {"payload_season": payload.season, "PAD_SEASON": PAD_SEASON})
        raise HTTPException(status_code=400, detail="Season mismatch for PAD")

    # Live-test escape hatch mirrors the behavior in pad_processor: allow
    # a specific team to exercise the full PAD flow (including Discord)
    # without mutating JSON files or committing to Git.
    live_test_team = os.getenv("PAD_LIVE_TEST_TEAM")
    is_live_test = (not PAD_TEST_MODE) and bool(live_test_team) and live_test_team.upper() == payload.team.upper()

    try:
        result = apply_pad_submission(payload, PAD_TEST_MODE)
    except PadAlreadySubmittedError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        # Validation / data-shape problems we want to surface clearly.
        print("❌ PAD ValueError while processing submission:")
        try:
            print("   payload=", payload.model_dump())
        except Exception:
            print("   (failed to dump payload)")
        print(f"   error={e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # pragma: no cover - defensive
        import traceback
        print("❌ PAD processing error (unexpected exception):")
        try:
            print("   payload=", payload.model_dump())
        except Exception:
            print("   (failed to dump payload)")
        print(f"   PAD_TEST_MODE={PAD_TEST_MODE}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="PAD processing error")

    # Auto-commit PAD data files back to GitHub so the
    # bot repo (and downstream FBP Hub sync) stay in sync.
    if PAD_TEST_MODE:
        # Test mode: commit to *_test.json variants so we can safely
        # exercise the full git commit/push flow without touching
        # live data files.
        core_files = [
            "data/combined_players_test.json",
            "data/wizbucks_test.json",
            "data/player_log_test.json",
        ]
        _commit_and_push(
            core_files,
            f"PAD TEST: {result.team} submission ({result.season})",
        )
    elif not is_live_test:
        core_files = [
            "data/combined_players.json",
            "data/wizbucks.json",
            "data/player_log.json",
            "data/pad_submissions_2026.json",
            "data/draft_order_2026.json",
            "data/wizbucks_transactions.json",
        ]
        _commit_and_push(
            core_files,
            f"PAD: {result.team} submission ({result.season})",
        )
    else:
        # Live-test team: do not commit any data changes; this path is
        # for exercising the Discord announcement only.
        pass

    # Fire-and-forget Discord announcement; channel selection happens
    # inside the announce helper based on PAD_TEST_MODE.
    try:
        bot.loop.create_task(announce_pad_submission_to_discord(result, bot))
    except RuntimeError:
        # In unit tests / non-bot contexts, bot.loop may not be running.
        pass

    return {
        "ok": True,
        "timestamp": result.timestamp,
        "team": result.team,
        "season": result.season,
        "wb_spent": result.wb_spent,
        "wb_remaining": result.wb_remaining,
    }


# ---- Manager Self-Service APIs ----


@app.post("/api/manager/contract-purchase")
async def api_manager_contract_purchase(
    payload: ContractPurchasePayload,
    authorized: bool = Depends(verify_api_key),
):
    """Manager self-service contract purchase (DC→PC/BC, PC→BC).

    This is the endpoint used by the dashboard "BUY CONTRACTS" modal.

    Side-effects:
      * Updates player contract_type (only)
      * Deducts WizBucks
      * Appends wizbucks_transactions ledger entry
      * Appends player_log snapshot
    """

    try:
        result = apply_contract_purchase(payload, test_mode=False)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # pragma: no cover - defensive
        print("❌ Contract purchase error:", e)
        raise HTTPException(status_code=500, detail="Contract purchase error")

    core_files = [
        "data/combined_players.json",
        "data/wizbucks.json",
        "data/player_log.json",
        "data/wizbucks_transactions.json",
    ]

    player_name = (result.get("player") or {}).get("name") or payload.upid
    upgrade_cost = result.get("cost")
    commit_msg = f"Contract purchase: {player_name} ({payload.team})"

    # Snapshot + queue commit IMMEDIATELY so concurrent push-retries
    # (git reset --hard) cannot erase our changes before snapshot.
    try:
        _commit_and_push(core_files, commit_msg)
    except Exception as exc:
        print("⚠️ Contract purchase git commit/push failed:", exc)

    # Discord notification (non-blocking; actual push happens in background worker)
    try:
        player_rec = result.get("player") or {}
        player_team = player_rec.get("team") or ""
        player_pos = player_rec.get("position") or ""
        manager_name = player_rec.get("manager") or payload.team
        timestamp = datetime.now(tz=ET).strftime("%Y-%m-%d %I:%M %p ET")

        discord_msg = (
            f"**Contract Purchase: {player_rec.get('contract_type') or payload.new_contract_type}**\n"
            f"Player: {player_name} ({player_team} - {player_pos})\n"
            f"Manager: {manager_name}\n"
            f"{timestamp}"
        )
        ch = bot.get_channel(PROSPECT_MOVES_CHANNEL_ID)
        if ch:
            bot.loop.create_task(ch.send(discord_msg))
    except Exception as exc:
        print("⚠️ Failed to send contract purchase Discord message:", exc)

    return {
        "player": result.get("player"),
        "wizbucks_balance": result.get("wizbucks_balance"),
        "cost": result.get("cost"),
    }


# ---- Admin APIs ----


@app.post("/api/admin/update-player")
async def api_admin_update_player(
    payload: AdminPlayerUpdatePayload,
    authorized: bool = Depends(verify_api_key),
):
    """Apply a single admin player update and persist to JSON.

    This endpoint is designed to be called by the Cloudflare Worker that
    fronts the FBP Hub admin portal. It mirrors the PAD pattern by routing
    all data mutation through a pure helper and then committing core data
    files back to Git.
    """
    try:
        with DATA_LOCK:
            result = apply_admin_player_update(payload, test_mode=False)

            core_files = [
                "data/combined_players.json",
                "data/wizbucks.json",
                "data/player_log.json",
            ]
            commit_msg = f"Admin update: {result['player'].get('name', payload.upid)}"

            # Snapshot + queue commit while still holding DATA_LOCK so
            # no concurrent reset/write can erase this update before
            # snapshot capture.
            try:
                _commit_and_push(core_files, commit_msg)
            except Exception as exc:
                print("⚠️ Admin update git commit/push failed:", exc)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # pragma: no cover - defensive
        print("❌ Admin update error:", e)
        raise HTTPException(status_code=500, detail="Admin update error")

    # Discord notification (non-blocking; actual push happens in background worker)
    try:
        player_name = result['player'].get('name', 'Unknown')
        upid = result['player'].get('upid', payload.upid)

        def _fmt(v):
            if v is None or v == "":
                return "∅"
            s = str(v)
            return s if len(s) <= 60 else (s[:57] + "...")

        change_lines = []
        changes = result.get("changes") or {}
        for field in sorted(changes.keys()):
            ch = changes.get(field) or {}
            before = _fmt(ch.get("from"))
            after = _fmt(ch.get("to"))
            if before == after:
                continue
            change_lines.append(f"- `{field}`: {before} → {after}")

        wb_before = result.get("wizbucks_balance_before")
        wb_after = result.get("wizbucks_balance")
        if wb_before is not None and wb_after is not None and wb_before != wb_after:
            change_lines.append(f"- `wizbucks`: {wb_before} → {wb_after}")

        max_lines = 12
        more = 0
        if len(change_lines) > max_lines:
            more = len(change_lines) - max_lines
            change_lines = change_lines[:max_lines]

        changes_block = "\n".join(change_lines) if change_lines else "- (no changes detected)"
        if more:
            changes_block += f"\n- (+{more} more)"

        discord_msg = (
            f"📝 **Admin Update**\n\n"
            f"👤 Player: **{player_name}** (UPID {upid})\n"
            f"🔎 Changes:\n{changes_block}\n"
            f"💾 Source: Website Admin Portal"
        )
        bot.loop.create_task(_send_admin_log_message(discord_msg))
    except Exception as exc:
        print("⚠️ Admin update Discord notification failed:", exc)

    return result


@app.post("/api/admin/delete-player")
async def api_admin_delete_player(
    payload: AdminDeletePlayerPayload,
    authorized: bool = Depends(verify_api_key),
):
    """Delete a player from combined_players and log the deletion."""
    try:
        with DATA_LOCK:
            result = apply_admin_delete_player(payload, test_mode=False)

            core_files = [
                "data/combined_players.json",
                "data/player_log.json",
            ]
            commit_msg = f"Admin delete: {result['player'].get('name', payload.upid)}"

            try:
                _commit_and_push(core_files, commit_msg)
            except Exception as exc:
                print("⚠️ Admin delete git commit/push failed:", exc)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # pragma: no cover - defensive
        print("❌ Admin delete player error:", e)
        raise HTTPException(status_code=500, detail="Admin delete player error")

    try:
        player_name = result['player'].get('name', 'Unknown')
        upid = result.get('upid', payload.upid)
        discord_msg = (
            f"🗑️ **Admin Delete**\n\n"
            f"👤 Player: **{player_name}** (UPID {upid})\n"
            f"💾 Source: Website Admin Portal"
        )
        bot.loop.create_task(_send_admin_log_message(discord_msg))
    except Exception as exc:
        print("⚠️ Admin delete Discord notification failed:", exc)

    return result


@app.post("/api/admin/merge-players")
async def api_admin_merge_players(
    payload: AdminMergePlayersPayload,
    authorized: bool = Depends(verify_api_key),
):
    """Merge two players: source fields fill target's missing values, source is deleted."""
    try:
        with DATA_LOCK:
            result = apply_admin_merge_players(payload, test_mode=False)

            core_files = [
                "data/combined_players.json",
                "data/player_log.json",
            ]
            commit_msg = f"Admin merge: {result.get('source_upid')} -> {result.get('target_upid')}"

            try:
                _commit_and_push(core_files, commit_msg)
            except Exception as exc:
                print("⚠️ Admin merge git commit/push failed:", exc)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # pragma: no cover - defensive
        print("❌ Admin merge players error:", e)
        raise HTTPException(status_code=500, detail="Admin merge players error")

    try:
        source_name = result.get('source_name', 'Unknown')
        target_name = result.get('target_name', 'Unknown')
        source_upid = result.get('source_upid', '?')
        target_upid = result.get('target_upid', '?')
        discord_msg = f"🔀 **Admin Merge**\n\n📥 Kept: **{target_name}** (UPID {target_upid})\n🗑️ Deleted: **{source_name}** (UPID {source_upid})\n💾 Source: Website Admin Portal"
        bot.loop.create_task(_send_admin_log_message(discord_msg))
    except Exception as exc:
        print("⚠️ Admin merge Discord notification failed:", exc)

    return result


@app.post("/api/admin/wizbucks-adjustment")
async def api_admin_wizbucks_adjustment(
    payload: AdminWBAdjustmentPayload,
    authorized: bool = Depends(verify_api_key),
):
    """Apply a manual WizBucks adjustment and persist to wizbucks data files."""
    try:
        with DATA_LOCK:
            result = apply_admin_wb_adjustment(payload, test_mode=False)

            core_files = [
                "data/wizbucks.json",
                "data/wizbucks_transactions.json",
            ]
            commit_msg = f"Admin WB: {result['team']} {result['amount']} ({result['installment']})"

            try:
                _commit_and_push(core_files, commit_msg)
            except Exception as exc:
                print("⚠️ Admin WB git commit/push failed:", exc)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # pragma: no cover - defensive
        print("❌ Admin WB adjustment error:", e)
        raise HTTPException(status_code=500, detail="Admin WB adjustment error")

    try:
        team = result['team']
        amount = result['amount']
        installment = result['installment']
        new_balance = result.get('new_balance', 'N/A')
        sign = '+' if amount >= 0 else ''
        discord_msg = f"💰 **Admin WizBucks Adjustment**\n\n🏆 Team: **{team}**\n💸 Amount: **{sign}{amount}**\n📅 Installment: {installment}\n📊 New Balance: {new_balance}\n💾 Source: Website Admin Portal"
        bot.loop.create_task(_send_admin_log_message(discord_msg))
    except Exception as exc:
        print("⚠️ Admin WB Discord notification failed:", exc)

    return result


@app.get("/api/admin/player-log")
async def api_admin_player_log(
    limit: int = 50,
    update_type: str | None = None,
    authorized: bool = Depends(verify_api_key),
):
    """Return recent player_log entries for the admin portal.

    Entries are ordered newest-first, optionally filtered by update_type and
    truncated by limit.
    """
    try:
        with open("data/player_log.json", "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            data = []
    except FileNotFoundError:
        data = []

    # Newest first
    data = list(reversed(data))

    if update_type:
        data = [rec for rec in data if rec.get("update_type") == update_type]

    if limit and limit > 0:
        data = data[:limit]

    return data


@app.get("/api/admin/wizbucks-balances")
async def api_admin_wizbucks_balances(
    authorized: bool = Depends(verify_api_key),
):
    """Return current WizBucks balances keyed by FBP team abbreviation.

    Uses managers.json to map abbreviations to franchise display names used
    as keys in wizbucks.json.
    """
    try:
        with open("data/wizbucks.json", "r", encoding="utf-8") as f:
            wizbucks = json.load(f)
        if not isinstance(wizbucks, dict):
            wizbucks = {}
    except FileNotFoundError:
        wizbucks = {}

    managers_cfg = load_managers_config() or {}
    teams_meta = managers_cfg.get("teams") or {}

    balances: dict[str, int] = {}
    for abbr, meta in teams_meta.items():
        if not isinstance(meta, dict):
            continue
        name = meta.get("name")
        if not name:
            continue
        if name in wizbucks:
            try:
                balances[abbr] = int(wizbucks.get(name, 0))
            except Exception:
                continue

    return {"balances": balances}


# ---- Daily Processing Summary ----

def _load_json_safe(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if data is not None else default
    except FileNotFoundError:
        return default
    except Exception:
        return default


def _is_wb_item(item: str) -> bool:
    if not isinstance(item, str):
        return False
    s = item.lower()
    return "wb" in s


def _parse_wb_amount(item: str) -> int:
    import re
    try:
        m = re.search(r"(\d+)", item)
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def _extract_name(raw: str) -> str:
    # Best-effort: strip leading position codes and trailing brackets
    try:
        name = raw
        # Remove leading positions like "OF ", "SP ", etc.
        if " " in name:
            parts = name.split(" ", 1)
            if len(parts[0]) <= 3 and parts[0].isalpha():
                name = parts[1]
        # Truncate at first bracket
        if "[" in name:
            name = name.split("[")[0].strip()
        return name.strip()
    except Exception:
        return raw


def _build_processing_summary_lines(effective_on: date) -> list[str]:
    today_iso = effective_on.isoformat()
    lines: list[str] = []
    header = f"🗓️ Processing Tasks for {today_iso} (6:00 AM ET)"
    lines.append(header)
    lines.append("")

    # Pending trades scheduled for today
    trades = _load_json_safe("data/pending_trades.json", default=[])
    todays = [t for t in trades if isinstance(t, dict) and t.get("effective_on") == today_iso and t.get("status") in ("approved_awaiting_processing", "scheduled")]

    if todays:
        lines.append("🔁 Trades to Apply:")
        for t in todays:
            teams = [str(x) for x in (t.get("teams") or [])]
            assets = t.get("assets") or {}
            trade_id = t.get("trade_id") or "(no id)"
            lines.append(f"• Trade {trade_id}: {' ↔ '.join(teams) if teams else ''}")
            # Player moves and WB transfers
            # Assume assets lists what each team RECEIVES
            # Player moves
            for team, received in (assets.items() if isinstance(assets, dict) else []):
                other = [tt for tt in teams if tt != team]
                recv_players = [it for it in received if isinstance(it, str) and not _is_wb_item(it)]
                for p in recv_players:
                    pname = _extract_name(p)
                    src = other[0] if len(other) == 1 else (other or ["?"])[0]
                    lines.append(f"   - Move {pname}: {src} → {team}")
            # WB ledger
            for team, received in (assets.items() if isinstance(assets, dict) else []):
                for it in received:
                    if isinstance(it, str) and _is_wb_item(it):
                        amt = _parse_wb_amount(it)
                        if amt > 0:
                            if len(teams) == 2:
                                counter = [tt for tt in teams if tt != team][0]
                                lines.append(f"   - WB: Credit {team} +${amt}, Debit {counter} -${amt}")
                            else:
                                lines.append(f"   - WB: Credit {team} +${amt} (counterparty debit)")
        lines.append("")
    else:
        lines.append("🔁 Trades to Apply: none")
        lines.append("")

    # Draft picks moved via trades (optional 'picks' array on trade)
    moved_picks = []
    for t in todays:
        for p in (t.get("picks") or []):
            moved_picks.append(p)
    if moved_picks:
        lines.append("📋 Draft Pick Transfers:")
        for p in moved_picks:
            try:
                draft = p.get("draft") or "keeper"
                rnd = p.get("round")
                pickn = p.get("pick")
                src = p.get("from_team") or p.get("original_team") or "?"
                dst = p.get("to_team") or "?"
                lines.append(f"• {draft.title()} R{rnd} P{pickn}: {src} → {dst}")
            except Exception:
                continue
        lines.append("")

    # Keeper draft overlay reminder (no base-file mutation)
    lines.append("🧩 Keeper Draft Overlay:")
    lines.append("• Do NOT modify data/draft_order_2026.json (prospect base).")
    lines.append("• Append keeper picks to data/keeper_draft_picks_2026.json and rebuild data/draft_order_2026_mock.json.")
    lines.append("")

    # Final admin checklist
    lines.append("✅ Admin Checklist:")
    lines.append("• Apply Yahoo roster moves for all player transfers above.")
    lines.append("• Record WizBucks ledger entries (credit/debit as listed).")
    lines.append("• Update draft picks if any transfers are listed.")
    lines.append("• Rebuild keeper mock draft order file after any KAP outcomes.")

    return lines


@app.post("/api/admin/daily-processing-summary")
async def api_admin_daily_processing_summary(
    effective_on: str | None = None,
    authorized: bool = Depends(verify_api_key),
):
    """Build and post a daily processing task summary to the admin tasks channel.

    - effective_on: YYYY-MM-DD in ET. Defaults to today (America/New_York).
    """
    try:
        if effective_on:
            target_date = datetime.fromisoformat(effective_on).date()
        else:
            target_date = datetime.now(tz=ET).date()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid effective_on date")

    lines = _build_processing_summary_lines(target_date)
    content = "\n".join(lines)

    # Post to Discord (fire-and-forget)
    try:
        bot.loop.create_task(_send_admin_tasks_message(content))
    except RuntimeError:
        # If loop isn't running (tests), skip posting
        pass

    return {
        "ok": True,
        "effective_on": target_date.isoformat(),
        "preview": content[:800]
    }


# ---- PAD Discord test helper ----


@app.post("/api/admin/pad-retro-discord/{team}")
async def api_admin_pad_retro_discord(
    team: str,
    authorized: bool = Depends(verify_api_key),
):
    """Replay a real PAD submission to Discord for a given team.

    This constructs a PadResult from existing data files (pad_submissions,
    wizbucks, player_log) and sends it to the live PAD channel. It does NOT
    mutate any JSON files or perform any git operations.
    """

    team_abbr = team.upper()

    # Load PAD submissions for slots + metadata
    try:
        with open("data/pad_submissions_2026.json", "r", encoding="utf-8") as f:
            submissions = json.load(f)
        if not isinstance(submissions, dict):
            submissions = {}
    except FileNotFoundError:
        submissions = {}

    rec = submissions.get(team_abbr)
    if not rec:
        raise HTTPException(status_code=404, detail=f"No PAD submission found for team {team_abbr}")

    season = int(rec.get("season", PAD_SEASON))
    timestamp = rec.get("timestamp") or datetime.now(tz=ET).isoformat()
    dc_slots = int(rec.get("dc_slots", 0))
    bc_slots = int(rec.get("bc_slots", 0))
    wb_spent = int(rec.get("wb_total_spend", 0))

    # Derive WizBucks remaining from wizbucks.json + managers.json mapping.
    wb_remaining = 0
    try:
        with open("data/wizbucks.json", "r", encoding="utf-8") as f:
            wizbucks = json.load(f)
        if not isinstance(wizbucks, dict):
            wizbucks = {}
    except FileNotFoundError:
        wizbucks = {}

    managers_cfg = load_managers_config() or {}
    teams_meta = managers_cfg.get("teams") or {}
    meta = teams_meta.get(team_abbr) or {}
    franchise_name = meta.get("name")
    if franchise_name and isinstance(wizbucks, dict):
        try:
            wb_remaining = int(wizbucks.get(franchise_name, 0))
        except Exception:
            wb_remaining = 0

    # Use player_log.json to reconstruct which prospects were DC/PC/BC vs dropped.
    dc_players = []
    pc_players = []
    bc_players = []
    dropped = []

    owner_name = franchise_name or team_abbr

    try:
        with open("data/player_log.json", "r", encoding="utf-8") as f:
            pl_data = json.load(f)
        if not isinstance(pl_data, list):
            pl_data = []
    except FileNotFoundError:
        pl_data = []

    for rec in pl_data:
        try:
            if rec.get("season") != season:
                continue
            if rec.get("event") != "26 PAD":
                continue
        except Exception:
            continue

        if (rec.get("owner") or "").strip() != owner_name:
            continue

        update_type = rec.get("update_type")
        name = rec.get("player_name") or ""

        if update_type in ("Purchase", "Blue Chip"):
            contract = (rec.get("contract") or "").strip()
            target = None
            if contract == "Development Contract":
                target = dc_players
            elif contract == "Purchased Contract":
                target = pc_players
            elif contract == "Blue Chip Contract":
                target = bc_players
            if target is not None:
                target.append({"name": name})
        elif update_type == "Drop":
            dropped.append({"name": name})

    # Build PadResult and send via Discord helper.
    result = PadResult(
        season=season,
        team=team_abbr,
        timestamp=timestamp,
        wb_spent=wb_spent,
        wb_remaining=wb_remaining,
        dc_players=dc_players,
        pc_players=pc_players,
        bc_players=bc_players,
        dc_slots=dc_slots,
        bc_slots=bc_slots,
        dropped_prospects=dropped,
    )

    # Force PAD_TEST_MODE=false during the announcement so the live channel
    # path is exercised regardless of env.
    old_flag = os.getenv("PAD_TEST_MODE")
    os.environ["PAD_TEST_MODE"] = "false"

    try:
        bot.loop.create_task(announce_pad_submission_to_discord(result, bot))
        await asyncio.sleep(2)
    finally:
        if old_flag is None:
            os.environ.pop("PAD_TEST_MODE", None)
        else:
            os.environ["PAD_TEST_MODE"] = old_flag

    return {
        "ok": True,
        "team": team_abbr,
        "season": season,
        "timestamp": timestamp,
        "dc_slots": dc_slots,
        "bc_slots": bc_slots,
        "wb_spent": wb_spent,
        "wb_remaining": wb_remaining,
        "counts": {
            "dc_players": len(dc_players),
            "pc_players": len(pc_players),
            "bc_players": len(bc_players),
            "dropped_prospects": len(dropped),
        },
    }


# ---- Live Standings Refresh ----

_standings_last_refresh: str | None = None

# Failure backoff: added 2026-08-08 after an 11-day Yahoo API outage where
# this tick had NO backoff and retried every 5 min, 13h/day (noon-1AM ET) --
# ~150 failed calls/day, 1700+ over the outage -- against a Yahoo API that
# explicitly throttles apps (by app ID, not per-token/per-IP) for excessive
# short-burst usage. That retry-forever behavior is exactly the pattern
# Yahoo's own policy flags, and it may have been actively prolonging the
# block rather than harmlessly failing. Persisted to disk (not just an
# in-memory counter) because Railway redeploys on every git push, which
# would otherwise reset the failure count constantly.
_STANDINGS_BACKOFF_STATE_FILE = "data/standings_refresh_backoff_state.json"
_standings_backoff_state: dict | None = None


def _load_standings_backoff_state() -> dict:
    global _standings_backoff_state
    if _standings_backoff_state is None:
        try:
            with open(_STANDINGS_BACKOFF_STATE_FILE, "r", encoding="utf-8") as f:
                _standings_backoff_state = json.load(f)
        except Exception:
            _standings_backoff_state = {"consecutive_failures": 0, "last_attempt_at": None}
    return _standings_backoff_state


def _save_standings_backoff_state(state: dict) -> None:
    global _standings_backoff_state
    _standings_backoff_state = state
    try:
        os.makedirs("data", exist_ok=True)
        with open(_STANDINGS_BACKOFF_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        # Deliberately not committed to git -- this churns every few minutes
        # while failing and nobody needs that in history.
    except Exception as exc:
        print(f"⚠️ Failed to persist standings refresh backoff state: {exc}")


def _standings_backoff_interval_seconds(consecutive_failures: int) -> int:
    """Minimum seconds between Yahoo fetch attempts once failures stack up.
    A handful of transient blips still retry at the normal 5-min cadence;
    sustained failure backs off hard instead of hammering the API."""
    if consecutive_failures < 3:
        return 0
    if consecutive_failures < 6:
        return 30 * 60       # 30 min
    if consecutive_failures < 12:
        return 60 * 60       # 1 hour
    return 4 * 60 * 60       # 4 hours, capped


@tasks.loop(minutes=5)
async def standings_refresh_tick():
    """Refresh standings.json from Yahoo every 15 minutes during game hours.

    Active window: noon – 1:00 AM ET (covers all MLB game times).
    Uses a disk-persisted timestamp to enforce the 15-min interval even
    across bot restarts (Railway redeploys after every git push).

    Backs off on sustained failure (see _standings_backoff_interval_seconds)
    instead of retrying every 5 min forever -- see the block comment above
    _STANDINGS_BACKOFF_STATE_FILE for why that matters.
    """
    global _standings_last_refresh
    now = datetime.now(tz=ET)
    if not in_fantasy_season(now.date()):
        return
    hour = now.hour

    # Active window: noon (12) through 1 AM (hour 0)
    if not (hour >= 12 or hour < 1):
        return

    # Hydrate from disk on first tick
    if _standings_last_refresh is None:
        try:
            with open("data/standings.json", "r") as f:
                stored = json.load(f)
            _standings_last_refresh = stored.get("refreshed_at", "")
        except Exception:
            _standings_last_refresh = ""

    # Enforce 15-minute minimum gap (based on last *successful* refresh)
    if _standings_last_refresh:
        try:
            last = datetime.fromisoformat(_standings_last_refresh.replace("Z", "+00:00"))
            elapsed = (now.astimezone(timezone.utc) - last.astimezone(timezone.utc)).total_seconds()
            if elapsed < 900:  # 15 minutes
                return
        except Exception:
            pass

    # Failure backoff gate (based on last *attempt*, success or failure)
    backoff_state = _load_standings_backoff_state()
    consecutive_failures = backoff_state.get("consecutive_failures", 0)
    last_attempt_at = backoff_state.get("last_attempt_at")
    required_gap = _standings_backoff_interval_seconds(consecutive_failures)
    if required_gap and last_attempt_at:
        try:
            last_attempt = datetime.fromisoformat(last_attempt_at)
            since_last_attempt = (datetime.now(tz=timezone.utc) - last_attempt).total_seconds()
            if since_last_attempt < required_gap:
                return
        except Exception:
            pass

    backoff_state["last_attempt_at"] = datetime.now(tz=timezone.utc).isoformat()

    refresh_ok = True
    try:
        from data_pipeline.save_standings import fetch_and_save_standings
        fetch_and_save_standings()

        # Stamp the file with refresh time so restarts respect the interval
        with open("data/standings.json", "r") as f:
            data = json.load(f)
        data["refreshed_at"] = datetime.now(tz=timezone.utc).isoformat()
        with open("data/standings.json", "w") as f:
            json.dump(data, f, indent=2)

        _standings_last_refresh = data["refreshed_at"]
        backoff_state["consecutive_failures"] = 0
        _save_standings_backoff_state(backoff_state)

        print(f"✅ Standings refreshed at {now.strftime('%I:%M %p ET')}")
    except Exception as exc:
        refresh_ok = False
        backoff_state["consecutive_failures"] = consecutive_failures + 1
        _save_standings_backoff_state(backoff_state)
        next_gap = _standings_backoff_interval_seconds(backoff_state["consecutive_failures"])
        print(
            f"⚠️ Standings refresh failed ({backoff_state['consecutive_failures']} consecutive): {exc} "
            f"-- next attempt in {next_gap // 60 if next_gap else 5} min"
        )

    # Commit whatever actually moved. git reports "nothing to commit" and the
    # worker no-ops it, so the content itself is the throttle: no hour guard, and
    # no sidecar state file for a redeploy to wipe. Replaced standings_commit_tick
    # on 2026-08-27 -- that guard existed because every commit forced a rebuild,
    # which Railway watch patterns (`**`, `!/data/**`) no longer do.
    stamp = now.strftime("%Y-%m-%d %I:%M %p ET")
    _commit_and_push(
        ["data/standings.json", _STANDINGS_BACKOFF_STATE_FILE],
        f"Live standings {stamp}" if refresh_ok
        else f"Standings refresh failing ({backoff_state['consecutive_failures']} consecutive) {stamp}",
    )


# ---- Standings staleness: shared threshold + admin-channel alert ----
#
# If data/standings.json hasn't been refreshed more recently than this, its
# numbers can't be trusted (e.g. a dead Yahoo token freezes the file and every
# team's IP reads as stale/zero). Added 2026-08-07/08 after an 11-day Yahoo
# API outage (standings.json frozen since 2026-07-27, IP: 0.0 for every team)
# went unnoticed until it caused a false "you're short on IP" DM to every
# manager in the league. Shared by the IP min reminder guard below and the
# standalone staleness watch (which pings the admin channel any time of day).
STANDINGS_MAX_AGE_HOURS = 24
STANDINGS_STALE_ALERT_CHANNEL_ID = 875594022033436683
STANDINGS_STALE_ALERT_MIN_INTERVAL_HOURS = 6  # don't re-alert more often than this
_STANDINGS_STALE_ALERT_STATE_FILE = "data/standings_stale_alert_state.json"

_standings_stale_alert_state: dict | None = None


def _load_standings_stale_alert_state() -> dict:
    global _standings_stale_alert_state
    if _standings_stale_alert_state is None:
        try:
            with open(_STANDINGS_STALE_ALERT_STATE_FILE, "r", encoding="utf-8") as f:
                _standings_stale_alert_state = json.load(f)
        except Exception:
            _standings_stale_alert_state = {}
    return _standings_stale_alert_state


def _save_standings_stale_alert_state(state: dict) -> None:
    global _standings_stale_alert_state
    _standings_stale_alert_state = state
    try:
        os.makedirs("data", exist_ok=True)
        with open(_STANDINGS_STALE_ALERT_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        _commit_and_push([_STANDINGS_STALE_ALERT_STATE_FILE], "Standings stale-alert state update")
    except Exception as exc:
        print(f"⚠️ Failed to persist standings stale-alert state: {exc}")


async def _alert_standings_stale(age_desc: str) -> None:
    """Post a stale-standings warning to the admin channel.

    Rate-limited to once per STANDINGS_STALE_ALERT_MIN_INTERVAL_HOURS so a
    prolonged outage (like the Yahoo 403s) doesn't spam the channel every
    time a caller notices the data is still stale.
    """
    state = _load_standings_stale_alert_state()
    last_alert = state.get("last_alert_at")
    if last_alert:
        try:
            last = datetime.fromisoformat(last_alert)
            elapsed_hours = (datetime.now(tz=timezone.utc) - last).total_seconds() / 3600.0
            if elapsed_hours < STANDINGS_STALE_ALERT_MIN_INTERVAL_HOURS:
                return
        except Exception:
            pass

    try:
        channel = bot.get_channel(STANDINGS_STALE_ALERT_CHANNEL_ID)
        if channel is None:
            channel = await bot.fetch_channel(STANDINGS_STALE_ALERT_CHANNEL_ID)
        await channel.send(
            f"⚠️ **Standings data is stale ({age_desc})** — `data/standings.json` hasn't "
            f"updated. This is almost always a Yahoo API problem (app-level block/rate "
            f"limit, or an access/auth issue), **not** something a manual refresh fixes on "
            f"its own -- retrying repeatedly can make an app-level throttle worse. Check "
            f"Railway logs for `Standings refresh failed` to see the actual error before "
            f"re-running anything, and see developer.yahoo.com/apps for app status."
        )
        state["last_alert_at"] = datetime.now(tz=timezone.utc).isoformat()
        _save_standings_stale_alert_state(state)
        print(f"✅ Posted standings-stale alert to channel {STANDINGS_STALE_ALERT_CHANNEL_ID}")
    except Exception as exc:
        print(f"⚠️ Failed to post standings-stale alert to channel: {exc}")


@tasks.loop(minutes=30)
async def standings_stale_watch_tick():
    """Check data/standings.json freshness every 30 min, all day (independent
    of standings_refresh_tick's noon-1 AM fetch window), and ping the admin
    channel via _alert_standings_stale() if it's gone stale. Added 2026-08-08."""
    age_hours = _standings_staleness_hours()
    if age_hours is not None and age_hours <= STANDINGS_MAX_AGE_HOURS:
        return
    age_desc = "unknown age (no refreshed_at)" if age_hours is None else f"{age_hours:.1f}h old"
    await _alert_standings_stale(age_desc)


# ---- IP Min Reminder (Friday / Saturday DM heads-up) ----

IP_MIN_WEEKLY_THRESHOLD = 35
IP_MIN_SATURDAY_REMAINING_THRESHOLD = 6
_IP_MIN_REMINDER_STATE_FILE = "data/ip_min_reminder_state.json"

_ip_min_reminder_state: dict | None = None


def _load_ip_min_reminder_state() -> dict:
    global _ip_min_reminder_state
    if _ip_min_reminder_state is None:
        try:
            with open(_IP_MIN_REMINDER_STATE_FILE, "r", encoding="utf-8") as f:
                _ip_min_reminder_state = json.load(f)
        except Exception:
            _ip_min_reminder_state = {}
    return _ip_min_reminder_state


def _save_ip_min_reminder_state(state: dict) -> None:
    global _ip_min_reminder_state
    _ip_min_reminder_state = state
    try:
        os.makedirs("data", exist_ok=True)
        with open(_IP_MIN_REMINDER_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        _commit_and_push([_IP_MIN_REMINDER_STATE_FILE], "IP min reminder state update")
    except Exception as exc:
        print(f"⚠️ Failed to persist IP min reminder state: {exc}")


def _load_managers_for_ip_reminder() -> dict:
    try:
        with open("config/managers.json", "r", encoding="utf-8") as f:
            return json.load(f).get("teams", {})
    except Exception as exc:
        print(f"⚠️ Failed to load managers.json for IP min reminder: {exc}")
        return {}


def _standings_staleness_hours() -> float | None:
    """Hours since data/standings.json's `refreshed_at` timestamp, or None if
    the file/timestamp is missing or unparseable (treated as stale by callers)."""
    try:
        with open("data/standings.json", "r", encoding="utf-8") as f:
            data = json.load(f)
        refreshed_at = data.get("refreshed_at")
        if not refreshed_at:
            return None
        last = datetime.fromisoformat(refreshed_at.replace("Z", "+00:00"))
        now = datetime.now(tz=timezone.utc)
        return (now - last.astimezone(timezone.utc)).total_seconds() / 3600.0
    except Exception as exc:
        print(f"⚠️ Failed to determine standings.json staleness for IP min reminder: {exc}")
        return None


def _current_week_ip(team_abbr: str) -> float | None:
    """This week's live innings-pitched-so-far for a team, from data/standings.json."""
    try:
        with open("data/standings.json", "r", encoding="utf-8") as f:
            standings_data = json.load(f)
        for row in standings_data.get("standings", []):
            if row.get("team") == team_abbr:
                ip_raw = (row.get("categories") or {}).get("IP")
                if ip_raw is None:
                    return None
                return float(ip_raw)
    except Exception as exc:
        print(f"⚠️ Failed to read standings.json for IP min reminder: {exc}")
    return None


@tasks.loop(minutes=1)
async def ip_min_reminder_tick():
    """DM managers at risk of missing the weekly IP minimum, Fri + Sat at 9 AM ET.

    Friday 9 AM ET: standings_refresh_tick only runs noon-1 AM ET, so this
    snapshot is frozen from the prior night -- i.e. IP through Thursday's
    games. Projects that pace (IP so far / days elapsed, extrapolated to a
    full 7-day week) and DMs the manager if it's short of
    IP_MIN_WEEKLY_THRESHOLD.

    Saturday 9 AM ET: same idea using IP through Friday's games. DMs the
    manager if they still need IP_MIN_SATURDAY_REMAINING_THRESHOLD+ innings
    to reach the weekly minimum, since Sunday is the last day to close it.

    Assumes a Monday-Sunday fantasy week (matches config/season_dates.json's
    weekly WEEK_START cadence). This is a simple pace heuristic, not
    schedule-aware (doesn't know off-days or probable starters) -- per
    Zach's spec this is intentionally the "simple" version.

    NOTE on the Saturday rule: reading "threshold of 6+ IP on Saturday" as
    *innings still needed* (35 - IP-so-far), not innings thrown ON Saturday
    specifically. Flag it if that's not what was meant -- one-line change.

    Staleness guard (added 2026-08-07, switched to channel alert 2026-08-08):
    if data/standings.json's refreshed_at is missing or older than
    STANDINGS_MAX_AGE_HOURS, this skips DMing managers entirely and instead
    posts to the admin channel via _alert_standings_stale(). Added after a
    dead Yahoo token froze standings.json for 11+ days (refreshed_at stuck on
    2026-07-27, every team's IP category reading 0.0), which caused a false
    "you're short on IP" DM to every manager in the league.
    """
    now = datetime.now(tz=ET)
    if not (now.hour == 9 and now.minute == 0):
        return
    if now.weekday() not in (4, 5):  # Friday=4, Saturday=5
        return
    if not in_fantasy_season(now.date()):
        return

    date_key = now.date().isoformat()
    state = _load_ip_min_reminder_state()
    state_key = "last_friday_sent" if now.weekday() == 4 else "last_saturday_sent"
    if state.get(state_key) == date_key:
        return  # already sent today (survives restarts via the state file)

    managers = _load_managers_for_ip_reminder()
    if not managers:
        return

    staleness_hours = _standings_staleness_hours()
    if staleness_hours is None or staleness_hours > STANDINGS_MAX_AGE_HOURS:
        age_desc = "unknown age (no refreshed_at)" if staleness_hours is None else f"{staleness_hours:.1f}h old"
        print(
            f"⚠️ IP min reminder skipped: data/standings.json is stale ({age_desc}, "
            f"max allowed {STANDINGS_MAX_AGE_HOURS}h) — not DMing managers."
        )
        await _alert_standings_stale(age_desc)
        state[state_key] = date_key
        _save_ip_min_reminder_state(state)
        return

    is_friday = now.weekday() == 4
    days_elapsed = 4 if is_friday else 5  # completed Mon-Thu / Mon-Fri

    for abbr, info in managers.items():
        discord_id = info.get("discord_id")
        if not discord_id:
            continue
        ip = _current_week_ip(abbr)
        if ip is None:
            continue

        detail = None
        if is_friday:
            projected = (ip / days_elapsed) * 7 if days_elapsed else 0.0
            if projected < IP_MIN_WEEKLY_THRESHOLD:
                detail = (
                    f"You're at **{ip:.1f} IP** through Thursday. At that pace you're "
                    f"projected to finish around **{projected:.1f} IP** — short of the "
                    f"{IP_MIN_WEEKLY_THRESHOLD} IP weekly minimum. Might be worth "
                    f"streaming a starter this weekend."
                )
        else:
            remaining = IP_MIN_WEEKLY_THRESHOLD - ip
            if remaining >= IP_MIN_SATURDAY_REMAINING_THRESHOLD:
                detail = (
                    f"You're at **{ip:.1f} IP** through Friday — you still need "
                    f"**{remaining:.1f} IP** to hit the {IP_MIN_WEEKLY_THRESHOLD} IP "
                    f"weekly minimum, and Sunday's your last day to get there."
                )

        if not detail:
            continue

        try:
            user = await bot.fetch_user(int(discord_id))
            await user.send(f"⚠️ **IP Min heads-up ({abbr})**\n{detail}")
            print(f"✅ IP min reminder sent to {abbr}")
        except Exception as exc:
            print(f"⚠️ Failed to DM {abbr} for IP min reminder: {exc}")

    state[state_key] = date_key
    _save_ip_min_reminder_state(state)


# ---- Trade Expiry Sweep ----

@tasks.loop(minutes=60)
async def trade_expiry_sweep_tick():
    """Hourly sweep to flip stale trades (past expires_at) to 'expired'.

    See trade_store.expire_stale_trades() for why this exists — expires_at
    previously only hid trades from views without ever changing their
    status, so they accumulated silently forever.
    """
    try:
        from trade import trade_store
        result = trade_store.expire_stale_trades()
        expired = result.get("expired") or []
        if expired:
            print(f"✅ Trade expiry sweep: expired {len(expired)} trade(s): {expired}")
    except Exception as exc:
        print(f"⚠️ Trade expiry sweep failed: {exc}")


# ---- Roster Sync Message Posting ----

ROSTER_SYNC_MESSAGES_FILE = "data/roster_sync_messages.json"

# Guard: only post batched messages once per calendar day
_roster_sync_last_batch_date: str | None = None

def _commit_roster_sync_queue_state(reason: str) -> None:
    """Persist roster sync queue state updates so redeploys don't replay batches."""
    try:
        _commit_and_push(
            [ROSTER_SYNC_MESSAGES_FILE],
            f"Roster sync queue: {reason}",
        )
    except Exception as exc:
        print(f"⚠️ Failed to queue roster sync queue-state commit: {exc}")


@tasks.loop(minutes=1)
async def roster_sync_batch_tick():
    """Post batched roster sync messages once daily at exactly 9:00 AM ET.

    This catch-up behavior ensures a brief restart around 9:00 won't cause
    the day to be missed while avoiding reposts from later-day rebuilds.

    The last-posted date is persisted inside roster_sync_messages.json so
    that bot restarts (e.g. from auto-deploy after a git push) do not
    cause duplicate Roster Moves posts.
    """
    global _roster_sync_last_batch_date
    now = datetime.now(tz=ET)
    date_key = now.date().isoformat()

    # Hydrate in-memory guard from disk on first tick after restart
    if _roster_sync_last_batch_date is None:
        try:
            if os.path.exists(ROSTER_SYNC_MESSAGES_FILE):
                with open(ROSTER_SYNC_MESSAGES_FILE, "r", encoding="utf-8") as f:
                    _roster_sync_last_batch_date = json.load(f).get("last_posted_date")
        except Exception:
            pass

    in_batch_window = now.hour == 9 and now.minute == 0
    if in_batch_window and _roster_sync_last_batch_date != date_key:
        ok = await _post_roster_sync_batched_messages()
        if ok:
            _roster_sync_last_batch_date = date_key


async def _post_roster_sync_immediate_messages():
    """Post immediate roster sync messages (adds, drops, prospect alerts).

    Called after a roster sync run. Reads queued messages from
    roster_sync_messages.json and posts them to the transaction channel.
    Only clears posted messages from the queue after confirmed send.
    """
    try:
        if not os.path.exists(ROSTER_SYNC_MESSAGES_FILE):
            return
        with open(ROSTER_SYNC_MESSAGES_FILE, "r", encoding="utf-8") as f:
            messages = json.load(f)

        immediate = messages.get("immediate", [])
        if not immediate:
            return

        channel = bot.get_channel(PROSPECT_MOVES_CHANNEL_ID)
        if not channel:
            print("⚠️ Prospect moves channel not found — skipping immediate roster sync post")
            return

        posted = 0
        for msg in immediate:
            await channel.send(msg)
            posted += 1

        # Only clear after all sends succeeded
        messages["immediate"] = []
        with open(ROSTER_SYNC_MESSAGES_FILE, "w", encoding="utf-8") as f:
            json.dump(messages, f, indent=2)
        _commit_roster_sync_queue_state("clear immediate queue after Discord post")

        print(f"✅ Posted {posted} immediate roster sync messages to Discord")
    except Exception as exc:
        print(f"⚠️ Failed to post roster sync messages (will retry): {exc}")


async def _post_roster_sync_batched_messages() -> bool:
    """Post batched call-up/send-down messages at 9 AM ET.

    Reads the batched messages from roster_sync_messages.json, posts them
    as a single combined message, then clears the batched queue.
    Only clears the queue after a confirmed successful send.
    """
    global _roster_sync_last_batch_date
    try:
        if not os.path.exists(ROSTER_SYNC_MESSAGES_FILE):
            return True
        with open(ROSTER_SYNC_MESSAGES_FILE, "r", encoding="utf-8") as f:
            messages = json.load(f)

        date_key = datetime.now(tz=ET).date().isoformat()
        persisted_last_posted = messages.get("last_posted_date")
        generated_at_raw = messages.get("generated_at")

        # Safety guard: never post stale batched payloads from a prior date.
        if generated_at_raw:
            try:
                generated_date = datetime.fromisoformat(generated_at_raw).date().isoformat()
            except Exception:
                generated_date = None
            if generated_date and generated_date != date_key:
                had_queued = bool(
                    messages.get("batched")
                    or messages.get("batched_prospect")
                    or messages.get("batched_nri")
                    or messages.get("batched_free_agency")
                )
                if had_queued:
                    messages["batched"] = []
                    messages["batched_prospect"] = []
                    messages["batched_nri"] = []
                    messages["batched_free_agency"] = []
                    with open(ROSTER_SYNC_MESSAGES_FILE, "w", encoding="utf-8") as f:
                        json.dump(messages, f, indent=2)
                    _commit_roster_sync_queue_state(
                        f"clear stale batched queue ({generated_date} != {date_key})"
                    )
                print(
                    f"ℹ️ Skipping batched roster sync post: stale queue date {generated_date} (today {date_key})"
                )
                return True

        # Idempotency guard: if we've already posted today's batch, skip any
        # re-entry (manual trigger, restart catch-up overlap, etc.).
        if _roster_sync_last_batch_date == date_key or persisted_last_posted == date_key:
            had_queued = bool(
                messages.get("batched")
                or messages.get("batched_prospect")
                or messages.get("batched_nri")
                or messages.get("batched_free_agency")
            )
            if had_queued:
                messages["batched"] = []
                messages["batched_prospect"] = []
                messages["batched_nri"] = []
                messages["batched_free_agency"] = []
                messages["last_posted_date"] = date_key
                with open(ROSTER_SYNC_MESSAGES_FILE, "w", encoding="utf-8") as f:
                    json.dump(messages, f, indent=2)
                _commit_roster_sync_queue_state(
                    f"clear duplicate batched queue for already-posted date {date_key}"
                )
            _roster_sync_last_batch_date = date_key
            print("ℹ️ Skipping batched roster sync post: already sent today")
            return True

        # Split batched messages into prospect moves vs free agency.
        # New keys are preferred; fall back to legacy "batched" key.
        prospect_msgs = messages.get("batched_prospect", [])
        nri_msgs = messages.get("batched_nri", [])
        fa_msgs = messages.get("batched_free_agency", [])
        legacy = messages.get("batched", [])

        # Migrate legacy: call-ups/send-downs (⬆️/⬇️) → prospect, adds/drops (✅/🗑) → free agency
        for msg in legacy:
            if msg.startswith("⬆️") or msg.startswith("⬇️"):
                prospect_msgs.append(msg)
            else:
                fa_msgs.append(msg)

        if not prospect_msgs and not nri_msgs and not fa_msgs:
            return True

        date_str = datetime.now(tz=ET).strftime('%B %d, %Y')
        posted = 0

        if prospect_msgs or nri_msgs:
            ch = bot.get_channel(PROSPECT_MOVES_CHANNEL_ID)
            if ch:
                header = f"📋 **Prospect Moves — {date_str}**\n"
                sections = []
                if prospect_msgs:
                    sections.append("\n".join(prospect_msgs))
                if nri_msgs:
                    sections.append("**Non-Roster Invite**\n" + "\n".join(nri_msgs))
                await ch.send(header + "\n\n".join(sections))
                posted += len(prospect_msgs) + len(nri_msgs)
            else:
                print("⚠️ Prospect moves channel not found")

        if fa_msgs:
            ch = bot.get_channel(FREE_AGENCY_CHANNEL_ID)
            if ch:
                header = f"📋 **Free Agency — {date_str}**\n"
                await ch.send(header + "\n".join(fa_msgs))
                posted += len(fa_msgs)
            else:
                print("⚠️ Free agency channel not found")

        # Clear all batched queues and persist posted date.
        messages["batched"] = []
        messages["batched_prospect"] = []
        messages["batched_nri"] = []
        messages["batched_free_agency"] = []
        messages["last_posted_date"] = date_key
        with open(ROSTER_SYNC_MESSAGES_FILE, "w", encoding="utf-8") as f:
            json.dump(messages, f, indent=2)
        _commit_roster_sync_queue_state(f"mark batched posted for {date_key}")
        _roster_sync_last_batch_date = date_key

        print(f"✅ Posted {posted} batched roster sync messages (prospect + free agency)")
        return True
    except Exception as exc:
        print(f"⚠️ Failed to post batched roster sync messages (will retry next tick): {exc}")
        return False


class RosterSyncPostRequest(BaseModel):
    generated_at: str | None = None
    immediate: list[str] = []
    batched: list[str] = []
    batched_prospect: list[str] = []
    batched_nri: list[str] = []
    batched_free_agency: list[str] = []
    post_batched_now: bool = True


@app.post("/api/admin/roster-sync-post")
async def api_roster_sync_post(
    payload: RosterSyncPostRequest | None = None,
    authorized: bool = Depends(verify_api_key),
):
    """Manually trigger posting of queued roster sync Discord messages.

    Posts immediate messages now and batched messages now (regardless of
    the 9 AM schedule). Useful for testing or manual runs.

    Discord HTTP operations must run on the bot's event loop (main thread),
    not on FastAPI's event loop (background thread).
    """
    async def _do_post():
        if payload is not None:
            existing_payload = {}
            try:
                if os.path.exists(ROSTER_SYNC_MESSAGES_FILE):
                    with open(ROSTER_SYNC_MESSAGES_FILE, "r", encoding="utf-8") as f:
                        existing_payload = json.load(f) or {}
            except Exception:
                existing_payload = {}
            queue_payload = {
                "generated_at": payload.generated_at or datetime.now(tz=ET).isoformat(),
                "immediate": list(payload.immediate or []),
                "batched": list(payload.batched or []),
                "batched_prospect": list(payload.batched_prospect or []),
                "batched_nri": list(payload.batched_nri or []),
                "batched_free_agency": list(payload.batched_free_agency or []),
            }
            last_posted_date = (existing_payload or {}).get("last_posted_date")
            if last_posted_date:
                queue_payload["last_posted_date"] = last_posted_date
            with open(ROSTER_SYNC_MESSAGES_FILE, "w", encoding="utf-8") as f:
                json.dump(queue_payload, f, indent=2)
        await _post_roster_sync_immediate_messages()
        if payload is None or payload.post_batched_now:
            await _post_roster_sync_batched_messages()

    fut = asyncio.run_coroutine_threadsafe(_do_post(), bot.loop)
    try:
        # Wait for completion (run_in_executor avoids blocking FastAPI's loop)
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, fut.result, 30)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to post messages: {exc}")
    return {"ok": True}


# ---- KAP Submission API ----

from kap.kap_processor import (
    process_kap_submission,
    announce_kap_submission_to_discord,
    notify_il_tags_to_admin,
    KAPSubmission,
    KAPResult,
)

@app.post("/api/kap/submit")
async def api_kap_submit(
    submission: KAPSubmission,
    authorized: bool = Depends(verify_api_key),
):
    """
    Submit KAP (Keeper Assignment Period) selections.
    
    This endpoint:
    1. Updates player contracts in combined_players.json
    2. Creates player_log entries for each keeper
    3. Updates draft_order_2026.json with taxed picks
    4. Deducts WizBucks from wallet
    5. Logs transaction to wizbucks_transactions.json
    6. Posts to Discord transactions channel
    """
    print(f"📝 Processing KAP submission for {submission.team}...")
    print(f"   Keepers: {len(submission.keepers)}")
    print(f"   Taxable spend: ${submission.taxable_spend}")
    print(f"   Submitted by: {submission.submitted_by}")

    try:
        result = process_kap_submission(submission, test_mode=False)
    except Exception as exc:
        import traceback
        print(f"❌ KAP submission failed: {exc}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(exc))

    # Discord notifications FIRST — send before commit so a redeploy
    # triggered by the push cannot kill the notification in-flight.
    try:
        if bot:
            bot.loop.create_task(announce_kap_submission_to_discord(result, bot))
            bot.loop.create_task(notify_il_tags_to_admin(submission, bot))
            await asyncio.sleep(2)
    except Exception as exc:
        print(f"⚠️ KAP Discord announcement failed: {exc}")

    # Commit via the batched queue (same as all other endpoints).
    try:
        core_files = [
            "data/combined_players.json",
            "data/player_log.json",
            "data/draft_order_2026.json",
            "data/wizbucks.json",
            "data/wizbucks_transactions.json",
            "data/kap_submissions.json",
        ]
        _commit_and_push(
            core_files,
            f"KAP {result.season}: {result.team} submitted {result.keepers_selected} keepers",
        )
    except Exception as exc:
        print(f"⚠️ KAP git commit/push failed: {exc}")

    return {
        "ok": True,
        "team": result.team,
        "season": result.season,
        "timestamp": result.timestamp,
        "keepers_selected": result.keepers_selected,
        "keeper_salary_cost": result.keeper_salary_cost,
        "rat_cost": result.rat_cost,
        "buyin_cost": result.buyin_cost,
        "total_taxable_spend": result.total_taxable_spend,
        "wb_spent": result.wb_spent,
        "wb_remaining": result.wb_remaining,
        "draft_picks_taxed": result.draft_picks_taxed,
    }


@app.post("/api/admin/pad-test-discord")
async def api_admin_pad_test_discord(
    team: str = "WAR",
    authorized: bool = Depends(verify_api_key),
):
    """Send a synthetic PAD Discord announcement for debugging.

    This endpoint does NOT touch any JSON data files or git. It simply
    constructs a fake PadResult and calls announce_pad_submission_to_discord
    with PAD_TEST_MODE forced to false, so that live-channel routing and
    permissions can be validated safely.
    """

    # Minimal synthetic payload; this is only for visual/permission testing.
    now_iso = datetime.now(tz=ET).isoformat()
    result = PadResult(
        season=PAD_SEASON,
        team=team,
        timestamp=now_iso,
        wb_spent=0,
        wb_remaining=0,
        dc_players=[{"name": "Test DC Prospect"}],
        pc_players=[{"name": "Test PC Prospect"}],
        bc_players=[{"name": "Test BC Prospect"}],
        dc_slots=1,
        bc_slots=1,
        dropped_prospects=[{"name": "Test Dropped Prospect"}],
    )

    # Force PAD_TEST_MODE=false for the duration of this call so that the
    # live PAD channel code path is exercised regardless of current env.
    old_flag = os.getenv("PAD_TEST_MODE")
    os.environ["PAD_TEST_MODE"] = "false"

    try:
        # Schedule the Discord send on the bot's event loop just like the
        # main PAD submit endpoint, so we don't await across threads.
        bot.loop.create_task(announce_pad_submission_to_discord(result, bot))
        # Give the task a brief window to run before returning.
        await asyncio.sleep(2)
    finally:
        if old_flag is None:
            # Restore to unset state
            os.environ.pop("PAD_TEST_MODE", None)
        else:
            os.environ["PAD_TEST_MODE"] = old_flag

    return {
        "ok": True,
        "team": team,
        "season": PAD_SEASON,
        "timestamp": now_iso,
    }


@app.post("/api/kap/resend")
async def api_kap_resend(
    team: str = Query(..., description="Team abbreviation (e.g., WAR)"),
    authorized: bool = Depends(verify_api_key),
):
    """
    Resend KAP Discord announcement for a team that has already submitted.
    
    This endpoint:
    1. Loads the team's submission from kap_submissions.json
    2. Reconstructs the KAPResult from stored data
    3. Sends a new Discord announcement with updated formatting
    
    Does NOT modify any data files or trigger git commits.
    Use this to correct Discord messages after formatting fixes.
    """
    print(f"📤 Resending KAP Discord announcement for {team}...")
    
    try:
        import json
        
        # Load submission data
        with open('data/kap_submissions.json', 'r') as f:
            submissions = json.load(f)
        
        if team not in submissions:
            raise HTTPException(status_code=404, detail=f"No KAP submission found for {team}")
        
        sub = submissions[team]
        
        # Load wizbucks.json to get current balance
        with open('data/wizbucks.json', 'r') as f:
            wizbucks = json.load(f)
        
        # Load managers config to get team name and KAP budget
        with open('config/managers.json', 'r') as f:
            managers = json.load(f)
        
        team_config = managers.get('teams', {}).get(team, {})
        team_name = team_config.get('name', team)
        kap_budget = team_config.get('wizbucks', {}).get('2026', {}).get('allotments', {}).get('KAP', {}).get('total', 0)
        
        # Calculate costs from keepers
        from kap.kap_processor import calculate_keeper_cost, KeeperPlayer
        
        keeper_salary_cost = 0
        for k in sub.get('keepers', []):
            keeper = KeeperPlayer(**k)
            keeper_salary_cost += calculate_keeper_cost(keeper)
        
        # Buy-ins: check draft_order_2026.json for purchased buy-ins
        buyin_cost = 0
        try:
            with open('data/draft_order_2026.json', 'r') as f:
                draft_order = json.load(f)
            
            for pick in draft_order:
                if (pick.get('current_owner') == team and
                    pick.get('buyin_required') and
                    pick.get('buyin_purchased')):
                    buyin_cost += pick.get('buyin_cost', 0)
        except Exception as e:
            print(f"⚠️ Failed to compute buy-in cost for {team}: {e}")
        
        total_spend = keeper_salary_cost + buyin_cost
        current_balance = wizbucks.get(team_name, 0)
        
        # Reconstruct KAPResult
        result = KAPResult(
            season=sub['season'],
            team=sub['team'],
            timestamp=sub['timestamp'],
            keepers_selected=sub['keeper_count'],
            keeper_salary_cost=keeper_salary_cost,
            rat_cost=0,
            buyin_cost=buyin_cost,
            total_taxable_spend=total_spend,
            wb_spent=total_spend,
            wb_remaining=current_balance,
            draft_picks_taxed=sub['tax_bracket'].get('rounds', []),
        )
        
        # Send Discord announcement
        if bot:
            bot.loop.create_task(announce_kap_submission_to_discord(result, bot))
            await asyncio.sleep(2)
        else:
            raise HTTPException(status_code=503, detail="Discord bot not available")
        
        return {
            "ok": True,
            "team": result.team,
            "season": result.season,
            "message": "KAP Discord announcement resent",
        }
        
    except FileNotFoundError as exc:
        print(f"❌ KAP resend failed - file not found: {exc}")
        raise HTTPException(status_code=500, detail=f"Data file not found: {exc}")
    except Exception as exc:
        import traceback
        print(f"❌ KAP resend failed: {exc}")
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(exc))


# ---- Unified Draft API ----

@app.get("/api/draft/active")
async def get_active_draft(
    draft_type: str = "keeper",  # 'keeper' or 'prospect'
    authorized: bool = Depends(verify_api_key),
):
    """Unified draft endpoint for website (keeper or prospect).

    Example:
      /api/draft/active?draft_type=keeper
      /api/draft/active?draft_type=prospect
    """
    if draft_type not in ("keeper", "prospect"):
        raise HTTPException(status_code=400, detail="draft_type must be 'keeper' or 'prospect'")

    try:
        payload = build_draft_payload(draft_type)
        return _json_no_store(payload)
    except HTTPException:
        raise
    except Exception as exc:
        import traceback

        print("❌ /api/draft/active failed", {"draft_type": draft_type, "error": str(exc)})
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Failed to build draft payload")


@app.get("/api/draft/config")
async def get_draft_config(
    authorized: bool = Depends(verify_api_key),
):
    """Return scheduled dates and season metadata for keeper/prospect drafts.

    This is a small helper for the website to display labels like
    "Keeper Draft: March 8, 2026" and "Prospect Draft: March 10, 2026".
    """
    data = load_season_dates()
    season = data.get("season_year")

    keeper_date = get_draft_date("keeper")
    prospect_date = get_draft_date("prospect")

    return _json_no_store(
        {
            "season": season,
            "keeper": {
                "scheduled_date": keeper_date.isoformat() if keeper_date else None,
            },
            "prospect": {
                "scheduled_date": prospect_date.isoformat() if prospect_date else None,
            },
        }
    )


# ---- Draft Board APIs ----

@app.get("/api/draft/boards/{team}")
async def get_draft_board(
    team: str,
    authorized: bool = Depends(verify_api_key),
):
    """Return the current personal draft board for a team.

    Board entries are Caesar-shifted UPIDs.  The response includes ``k``
    (the shift value) so the frontend can decode them.
    """
    manager = BoardManager(season=PROSPECT_DRAFT_SEASON)
    board = manager.get_board(team)  # encoded values
    return _json_no_store(
        {
            "team": team,
            "board": board,
            "max_size": manager.MAX_BOARD_SIZE,
            "k": manager.shift,
        }
    )


@app.post("/api/draft/boards/{team}")
async def update_draft_board(
    team: str,
    payload: BoardUpdateRequest,
    authorized: bool = Depends(verify_api_key),
):
    """Replace a team's personal draft board with the provided encoded list."""
    if payload.team != team:
        raise HTTPException(status_code=400, detail="Team in path and body must match")

    manager = BoardManager(season=PROSPECT_DRAFT_SEASON)

    if len(payload.board) > manager.MAX_BOARD_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"Board too large (max {manager.MAX_BOARD_SIZE})",
        )

    # payload.board contains encoded UPID strings from the frontend
    existing = manager.get_board(team)
    if existing:
        if set(existing) != set(payload.board):
            manager.boards[team] = payload.board[: manager.MAX_BOARD_SIZE]
            manager.save_boards()
        else:
            ok, msg = manager.reorder_board(team, payload.board)
            if not ok:
                raise HTTPException(status_code=400, detail=msg)
    else:
        manager.boards[team] = payload.board[: manager.MAX_BOARD_SIZE]
        manager.save_boards()

    return {
        "team": team,
        "board": manager.get_board(team),
        "max_size": manager.MAX_BOARD_SIZE,
        "k": manager.shift,
    }


# ---- Orchestrate Both ----

# Set DISCORD_DISABLED=1 to run API-only (no Discord connection attempts).
# Useful when Cloudflare has rate-limited the IP.
DISCORD_DISABLED = os.getenv("DISCORD_DISABLED", "").strip().lower() in ("1", "true", "yes")

# Discord reconnect delay (seconds). Default is 61 minutes.
# Can be overridden on Render via DISCORD_RETRY_SECONDS.
DISCORD_RETRY_SECONDS = int(os.getenv("DISCORD_RETRY_SECONDS", "3660"))
# Retry delay for non-rate-limit startup failures (network blips, transient DNS, etc).
DISCORD_STARTUP_RETRY_SECONDS = int(os.getenv("DISCORD_STARTUP_RETRY_SECONDS", "120"))

async def start_bot():
    """Start Discord bot with resilient retries.

    Retries on both rate-limit and transient startup failures so the API
    process stays up instead of exiting.
    """
    if DISCORD_DISABLED:
        print("⚠️ DISCORD_DISABLED=1 — skipping Discord connection. API-only mode.")
        # Keep the coroutine alive so the process doesn't exit
        while True:
            await asyncio.sleep(3600)
        return

    attempt = 0

    while True:
        attempt += 1
        try:
            if attempt > 1:
                print(f"🤖 Starting Discord bot (attempt {attempt})...")
            else:
                print("🤖 Starting Discord bot...")

            await bot.start(TOKEN)
            return  # clean shutdown

        except KeyboardInterrupt:
            print("⏸️ Received interrupt signal")
            await bot.close()
            return

        except Exception as e:
            # Print as much as possible so Render logs show the real cause (429 vs other)
            status = getattr(e, "status", None)
            code = getattr(e, "code", None)
            text = getattr(e, "text", None)
            response = getattr(e, "response", None)
            headers = getattr(response, "headers", None)

            print(f"❌ Discord start error (attempt {attempt}): {type(e).__name__}: {e}")
            if status is not None or code is not None:
                print(f"   details: status={status} code={code}")

            # If this is a true Discord API rate limit response, these headers are the
            # canonical way to determine what kind of limit you're hitting.
            if headers is not None:
                header_keys = (
                    "X-RateLimit-Limit",
                    "X-RateLimit-Remaining",
                    "X-RateLimit-Reset",
                    "X-RateLimit-Reset-After",
                    "X-RateLimit-Scope",
                    "Retry-After",
                    "CF-RAY",
                )
                header_dump = {k: headers.get(k) for k in header_keys if headers.get(k) is not None}
                if header_dump:
                    print(f"   headers: {header_dump}")

            ray_id = None
            if text:
                # discord.py HTTPException often stores the response body here
                m = re.search(r"Ray ID:\s*([0-9a-fA-F]+)", text)
                if m:
                    ray_id = m.group(1)

                # Avoid double-printing giant HTML blobs unless needed
                if "Error 1015" in text or "cloudflare" in text.lower():
                    print("   note: Cloudflare 1015-style response detected (likely IP-based throttling)")
                    if ray_id:
                        print(f"   cloudflare_ray_id: {ray_id}")
                else:
                    print(f"   response: {text}")

            print(traceback.format_exc())

            is_rate_limit = (
                status == 429
                or ("429" in str(e))
                or ("rate" in str(e).lower())
            )

            if is_rate_limit:

                delay = max(60, DISCORD_RETRY_SECONDS)
                mins = delay // 60
                print(f"⚠️ Rate limited by Discord (attempt {attempt}). Retrying in {mins}min...")
            else:
                delay = max(15, DISCORD_STARTUP_RETRY_SECONDS)
                print(
                    f"⚠️ Discord startup failed (attempt {attempt}). "
                    f"API remains online; retrying in {delay}s..."
                )

            # Best-effort: close the underlying aiohttp session to avoid
            # "Unclosed client session" warnings when retrying.
            try:
                await bot.http.close()
            except Exception as close_exc:
                print(f"⚠️ Failed to close Discord HTTP session: {close_exc}")

            await asyncio.sleep(delay)
            continue

def run_server():
    """Run FastAPI server (blocking)"""
    print(f"🌐 Starting FastAPI server on port {PORT}...")
    _configure_access_log_filter()
    
    config = uvicorn.Config(
        app, 
        host="0.0.0.0", 
        port=PORT,
        log_level="info",
        access_log=True
    )
    
    server = uvicorn.Server(config)
    server.run()

if __name__ == "__main__":
    print("=" * 60)
    print("🚀 FBP Trade Bot - Production Mode (Full API)")
    print("=" * 60)
    print(f"   Port: {PORT}")
    print(f"   Discord Token: {'✅ Set' if TOKEN else '❌ Missing'}")
    print(f"   API Key: {'✅ Set' if API_KEY else '⚠️ Not set (auth disabled)'}")
    print(f"   Google Creds: {'✅ Set' if google_creds else '⚠️ Not set'}")
    print(f"   Yahoo Token: {'✅ Set' if yahoo_token else '⚠️ Not set'}")
    print("=" * 60)
    print()
    
    # Start commit queue worker
    _start_commit_worker()
    
    # Start FastAPI server in background thread (daemon)
    # The draft clock runs beside the API, not inside the Discord bot, so a Discord outage can't stop it.
    from draft import runner as draft_runner
    draft_runner.start()

    server_thread = threading.Thread(target=run_server, daemon=True, name="FastAPI-Server")
    server_thread.start()
    print("✅ FastAPI server thread started")
    
    # Run Discord bot in main thread (blocks until shutdown)
    try:
        print("🤖 Starting Discord bot (main thread)...")
        asyncio.run(start_bot())
    except KeyboardInterrupt:
        print("\n👋 Shutting down gracefully...")
    except Exception as e:
        print(f"\n❌ Fatal error: {e}")
        sys.exit(1)
    finally:
        print("✅ Cleanup complete")
