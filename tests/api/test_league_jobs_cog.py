"""The jobs cog's tick (commands/league_jobs.py): which jobs it asks for, and that it runs them off the
event loop. No database, no Discord and no MLB Stats API: run_due_jobs is replaced.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading

import pytest

from league import jobs


class FakeSelf:
    def __init__(self):
        self.reported = None

    def _all_star_break_start(self):
        return None

    async def _report(self, report):
        self.reported = report


@pytest.fixture
def tick(monkeypatch, health_mod):
    import fbp_db
    from commands.league_jobs import LeagueJobs

    seen = {}

    def fake_run(conn, **kwargs):
        seen.update(kwargs, thread=threading.current_thread())
        return {"x": {"ran": False}}

    monkeypatch.setattr(jobs, "run_due_jobs", fake_run)
    monkeypatch.setattr(fbp_db, "connection", lambda: contextlib.nullcontext(object()))
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")

    def go():
        me = FakeSelf()
        asyncio.run(LeagueJobs.league_jobs_tick.coro(me))
        assert me.reported == {"x": {"ran": False}}
        return seen

    return go


def test_the_lineup_jobs_stay_out_until_their_flag_is_on(tick, monkeypatch):
    monkeypatch.delenv("FBP_LINEUP_JOBS", raising=False)
    seen = tick()
    assert seen["only"] and not set(seen["only"]) & set(jobs.LINEUP_JOBS)
    assert set(seen["only"]) | set(jobs.LINEUP_JOBS) == set(jobs.JOB_ORDER)


def test_with_the_flag_on_every_job_runs_with_its_fetcher_off_the_event_loop(tick, monkeypatch):
    monkeypatch.setenv("FBP_LINEUP_JOBS", "1")
    seen = tick()
    assert seen["only"] is None
    assert all(callable(seen[k]) for k in ("fetch_prospect_stats", "fetch_schedule", "fetch_player_positions", "fetch_fielding"))
    assert seen["thread"] is not threading.main_thread()
