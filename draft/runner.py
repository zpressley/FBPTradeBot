"""The draft clock runner (specs/04_draft_room.md, "The clock").

A loop that looks at the database once a second and holds nothing in memory: for every draft that is live
(or paused, so its heartbeat stays fresh) it calls draft.service.clock_tick, which makes the autopick when a
deadline passes, queues the 60-second warning, and applies the restart rule after an outage.

It runs in its own thread, started with the API, not as a Discord task: the clock must keep running when
Discord is unreachable (spec test 8), and a blocking database call must not sit on the bot's event loop.
One bad tick is logged and the loop carries on.
"""

from __future__ import annotations

import threading
import time
import traceback

import fbp_db

TICK_SECONDS = 1.0

_thread: threading.Thread | None = None
_stop = threading.Event()


def run_once(conn, now=None) -> dict:
    """Tick every live or paused draft once. Returns {draft_id: what clock_tick did, or 'error: ...'}."""
    from draft import service

    out = {}
    for (draft_id,) in conn.execute("select draft_id from drafts where status in ('live', 'paused') order by draft_id").fetchall():
        try:
            out[draft_id] = service.clock_tick(conn, draft_id, now)
        except Exception as exc:                      # noqa: BLE001 - one bad tick must not stop the clock
            out[draft_id] = f"error: {exc}"
            print(f"Draft clock tick failed for {draft_id}: {exc}")
            traceback.print_exc()
    return out


def _loop() -> None:
    while not _stop.is_set():
        started = time.monotonic()
        try:
            if fbp_db.league_enabled():
                with fbp_db.connection() as conn:
                    run_once(conn)
        except Exception as exc:                      # noqa: BLE001 - no connection, bad config: try again next second
            print(f"Draft clock runner: {exc}")
        _stop.wait(max(0.0, TICK_SECONDS - (time.monotonic() - started)))


def start() -> None:
    """Start the runner thread once. Safe to call again."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="Draft-Clock")
    _thread.start()


def stop() -> None:
    _stop.set()
