"""Release players to free agency in the live contracts tables (an admin correction).

    python scripts/db/release_players.py --by WAR --upids 3933,4792 [--dry-run]

Every release is league.actions.release, all in ONE transaction: if any player is not under
contract the whole run stops and nothing changes. --dry-run does the same work and rolls back.
"""
import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from league import actions  # noqa: E402
from scripts.db.common import connect  # noqa: E402


class _DryRun(Exception):
    pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upids", required=True, help="comma separated")
    ap.add_argument("--by", required=True, help="the admin team making the correction")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    upids = [u.strip() for u in args.upids.split(",") if u.strip()]
    with connect() as conn:
        try:
            with conn.transaction():
                actions.require_admin(conn, args.by)
                for upid in upids:
                    print("  " + actions.release(conn, upid, created_by=args.by)["message"])
                if args.dry_run:
                    raise _DryRun()
        except _DryRun:
            print(f"--dry-run: {len(upids)} release(s) checked, nothing written.")
            return
    print(f"released {len(upids)} player(s).")


if __name__ == "__main__":
    main()
