"""Letting the database sleep.

Neon bills for the time its compute is awake and puts it to sleep after a few idle minutes. A loop that
asks the database "anything to do?" on a timer keeps it awake around the clock, which is how the project
ran out of compute in December 2026. So nothing in this process polls the database on a timer while the
league is quiet. Instead, the code that makes work says so here:

* `wrote()` after anything changed (an API write, a scheduled job, a clock tick that did something). It
  wakes the outbox sender and drops the cached public reads.
* `cached(key, ttl, fn)` for the public reads every page view makes (rosters, calendar, rule banner, done
  trades), so a visitor does not wake the database when nothing has changed.

All of it is in memory and per process: a restart starts awake, which only costs one look.
"""

from __future__ import annotations

import threading
import time

_outbox = threading.Event()
_outbox.set()                    # a fresh process looks once, for anything queued while it was down
_lock = threading.Lock()
_generation = 0
_cache: dict = {}


def wrote() -> None:
    """Something changed in the database."""
    global _generation
    with _lock:
        _generation += 1
        _cache.clear()
    _outbox.set()


def outbox_pending() -> bool:
    return _outbox.is_set()


def outbox_claim() -> None:
    """The sender is about to look. A write that lands while it works sets the flag again."""
    _outbox.clear()


def cached(key, ttl_seconds: float, fn):
    """fn()'s answer, reused until `ttl_seconds` pass or anything is written."""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        generation = _generation
        if hit and now - hit[0] < ttl_seconds:
            return hit[1]
    value = fn()
    with _lock:
        if generation == _generation:           # nothing was written while this was being read
            _cache[key] = (now, value)
    return value
