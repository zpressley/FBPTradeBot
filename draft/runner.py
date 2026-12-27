"""The draft clock runner (specs/04_draft_room.md, "The clock").

While a draft is live, a loop looks at the database once a second and holds nothing in memory: for every
draft that is live or paused it calls draft.service.clock_tick, which makes the autopick when a deadline
passes, queues the 60-second warning, and applies the restart rule after an outage.

When no draft is live the loop does not touch the database at all (a once-a-second query would keep the
database's compute awake all year; see league/activity.py). It waits to be woken: the API calls kick() when an
admin starts or resumes a draft, and wake() when anyone loads a live draft's state. As a backstop it also
looks once every IDLE_CHECK_SECONDS.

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
IDLE_CHECK_SECONDS = 6 * 60 * 60

_thread: threading.Thread | None = None
_stop = threading.Event()
_wake = threading.Event()
_wake.set()                      # a fresh process looks once


def wake() -> None:
    """A draft may be live: look now."""
    _wake.set()


def kick(conn) -> dict:
    """An admin just started or resumed a draft: tick it once right away, so its heartbeat is fresh before
    the next state poll could find the runner "dead", and wake the loop."""
    out = run_once(conn)
    wake()
    return out


def any_live(conn) -> bool:
    return conn.execute("select 1 from drafts where status = 'live' limit 1").fetchone() is not None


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
    from league import activity

    while not _stop.is_set():
        started = time.monotonic()
        live = False
        try:
            if fbp_db.league_enabled():
                with fbp_db.connection() as conn:
                    live = any_live(conn)
                    if live and any(run_once(conn).values()):
                        activity.wrote()              # a pick, a warning, a pause: there is something to send
        except Exception as exc:                      # noqa: BLE001 - no connection, bad config: try again
            print(f"Draft clock runner: {exc}")
            live = True                               # do not go to sleep on an error in the middle of a draft
        if live:
            _stop.wait(max(0.0, TICK_SECONDS - (time.monotonic() - started)))
        else:
            _wake.clear()
            _wake.wait(IDLE_CHECK_SECONDS)            # no draft is live: leave the database alone until woken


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
    _wake.set()
