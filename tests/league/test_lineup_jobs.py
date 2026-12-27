"""Spec 07's scheduler jobs (league/jobs.py): carryover, the MLB schedule, game locks, MLB roster status
and position eligibility, run through the dispatcher in the conftest's rolled-back transaction.

The MLB Stats API is never called: every job takes its fetcher from run_due_jobs, and these pass stubs.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from league import jobs
from lineups import service as L
from tests.lineups.test_service import MON, TEAM, TUE, WED, at, game, lineup, mk, save, stored

S = 2027


def run(conn, name, now, **fetchers):
    return jobs.run_due_jobs(conn, now=now, season=S, only=[name], **fetchers)[name]


def sched_row(pk, day, hour, home, away="ZZZ", status="scheduled"):
    return {"game_pk": pk, "game_date": day, "start_time": at(day, hour, 5), "home_team": home, "away_team": away,
            "status": status}


class Schedule:
    """A stub for mlb_api.fetch_schedule: {day: [rows]}, recording every day it is asked for."""

    def __init__(self, by_day=None, fail=False):
        self.by_day, self.fail, self.asked = by_day or {}, fail, []

    def __call__(self, day):
        self.asked.append(day)
        if self.fail:
            raise RuntimeError("statsapi timed out")
        return self.by_day.get(day, [])


# ------------------------------------------------------------------ carryover

def test_carryover_job_copies_yesterday_once_and_drops_a_player_moved_to_il(conn):          # spec test 4
    a, b = mk(conn, "C"), mk(conn, "1B")
    save(conn, TEAM, MON, lineup(("C", 1, a), ("1B", 1, b)), at(MON, 9))
    conn.execute("insert into mlb_roster_status (upid, status, updated_at) values (%s, 'il', now())", (b,))
    L.move_to_il(conn, TEAM, b, "test", at(MON, 23))

    res = run(conn, jobs.JOB_LINEUP_CARRYOVER, at(TUE, 0, 2))          # the first pass after midnight ET, before 6am

    assert res["ran"] and "1 lineup(s) carried over" in res["message"] and res["changed"] is False
    assert stored(conn, TEAM, TUE) == {("C", 1): a}
    assert {r[0] for r in conn.execute("select set_by from lineups where team_abbr = %s and game_date = %s", (TEAM, TUE))} == {"carryover"}

    save(conn, TEAM, TUE, lineup(("BN", 1, a)), at(TUE, 0, 3))          # the manager edits; a later pass leaves it alone
    again = run(conn, jobs.JOB_LINEUP_CARRYOVER, at(TUE, 0, 7))
    assert "0 lineup(s) carried over" in again["message"] and stored(conn, TEAM, TUE) == {("BN", 1): a}


def test_carryover_job_in_a_year_with_no_slot_setup_is_not_a_failure(conn):
    res = run(conn, jobs.JOB_LINEUP_CARRYOVER, at(MON.replace(year=2026), 0, 2))
    assert "error" not in res and "No lineup slots are set up for 2026" in res["message"]


# ------------------------------------------------------------------ schedule and locks

def test_schedule_job_fetches_the_week_once_a_day_then_today_every_15_minutes(conn):
    fetch = Schedule({MON: [sched_row(9101, MON, 13, "NYM")], WED: [sched_row(9102, WED, 19, "BOS")]})

    first = run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 0, 2), fetch_schedule=fetch)
    assert fetch.asked == [MON + timedelta(days=n) for n in range(8)]
    assert "2 MLB game(s) stored" in first["message"] and first["changed"] is False
    assert conn.execute("select count(*) from mlb_games where game_pk in (9101, 9102)").fetchone()[0] == 2

    fetch.asked.clear()
    assert run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 0, 7), fetch_schedule=fetch) == {"ran": False, "reason": "not due"}
    assert fetch.asked == []
    run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 0, 17), fetch_schedule=fetch)
    assert fetch.asked == [MON]                                         # today only


def test_schedule_job_on_a_day_with_no_games_fetches_once(conn):
    fetch = Schedule()
    run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 0, 2), fetch_schedule=fetch)
    fetch.asked.clear()
    res = run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 12), fetch_schedule=fetch)
    assert fetch.asked == [] and "No MLB games" in res["message"]


def test_locks_job_locks_a_started_player_and_a_postponement_seen_by_the_schedule_job_unlocks(conn):   # spec tests 5, 6
    early, late = mk(conn, "1B", mlb_team="NYM"), mk(conn, "2B", mlb_team="BOS")
    fetch = Schedule({MON: [sched_row(9111, MON, 13, "NYM"), sched_row(9112, MON, 19, "BOS")]})
    run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 0, 2), fetch_schedule=fetch)
    save(conn, TEAM, MON, lineup(("1B", 1, early), ("2B", 1, late)), at(MON, 9))

    res = run(conn, jobs.JOB_LINEUP_LOCKS, at(MON, 13, 10))
    assert "changed on 1 lineup(s)" in res["message"] and res["changed"] is False
    locked = {s["upid"]: s["locked_at"] for s in L.get_lineup(conn, TEAM, MON)["slots"] if s["upid"]}
    assert locked[early] == at(MON, 13, 5) and locked[late] is None

    fetch.by_day[MON][0]["status"] = "postponed"
    run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 13, 20), fetch_schedule=fetch)
    assert all(s["locked_at"] is None for s in L.get_lineup(conn, TEAM, MON)["slots"])


def test_a_failing_schedule_fetch_backs_off_and_is_not_retried_in_a_loop(conn):
    p = mk(conn, "1B", mlb_team="NYM")
    game(conn, 9121, MON, at(MON, 13, 5), "NYM")
    save(conn, TEAM, MON, lineup(("1B", 1, p)), at(MON, 9))
    fetch = Schedule(fail=True)

    for k, minute in enumerate((0, 5, 10), start=1):
        res = run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 12, minute), fetch_schedule=fetch)
        assert "statsapi timed out" in res["error"] and res["consecutive_failures"] == k
    assert len(fetch.asked) == 3                                        # one call per pass: the first day fails the job
    assert res["retry_in_seconds"] == 30 * 60
    assert run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 12, 15), fetch_schedule=fetch) == {"ran": False, "reason": "not due"}
    assert len(fetch.asked) == 3

    run(conn, jobs.JOB_LINEUP_LOCKS, at(MON, 13, 10))                  # the locks still work from the stored start time
    assert [s["locked_at"] for s in L.get_lineup(conn, TEAM, MON)["slots"] if s["upid"] == p] == [at(MON, 13, 5)]

    fetch.fail = False
    back = run(conn, jobs.JOB_MLB_SCHEDULE, at(MON, 12, 41), fetch_schedule=fetch)
    assert back["changed"] is True                                      # a recovery is news even for a quiet job


@pytest.mark.parametrize("name", [jobs.JOB_MLB_SCHEDULE, jobs.JOB_MLB_ROSTER_STATUS, jobs.JOB_POSITION_ELIGIBILITY])
def test_the_mlb_jobs_refuse_without_a_fetcher(conn, name):
    mk(conn, "1B", mlb_id=9_900_060)
    assert "fetcher" in run(conn, name, at(MON, 7))["error"]


# ------------------------------------------------------------------ roster status and eligibility

def test_roster_status_job_asks_for_players_under_contract_and_stores_the_answer(conn):
    hurt = mk(conn, "1B", mlb_id=9_900_061)
    conn.execute("insert into players (upid, name, positions, mlb_id) values ('test-lu-free', 'Free Agent', 'OF', 9900062)")
    asked = []

    def fetch(ids):
        asked.extend(ids)
        return [{"mlb_id": 9_900_061, "primary_position": "1B", "status": "il", "status_code": "D10"}]

    assert run(conn, jobs.JOB_MLB_ROSTER_STATUS, at(MON, 3), fetch_player_positions=fetch) == {"ran": False, "reason": "not due"}
    res = run(conn, jobs.JOB_MLB_ROSTER_STATUS, at(MON, 7), fetch_player_positions=fetch)
    assert res["ran"] and "error" not in res
    assert 9_900_061 in asked and 9_900_062 not in asked
    assert conn.execute("select status, mlb_status_code from mlb_roster_status where upid = %s", (hurt,)).fetchone() == ("il", "D10")
    L.move_to_il(conn, TEAM, hurt, "test", at(MON, 8))                  # which is what lets the manager use the IL


def test_eligibility_job_seeds_from_last_season_then_tracks_this_season(conn):          # spec test 3
    conn.execute("delete from position_eligibility where season = %s and source = 'last_season'", (S,))
    p = mk(conn, "2B", mlb_id=9_900_063)
    rookie = mk(conn, "SS", mlb_id=9_900_064, elig=[])
    asked = []
    totals = {S - 1: [{"mlb_id": 9_900_063, "position": "SS", "games": 20, "starts": 20, "relief": 0}],
              S: [{"mlb_id": 9_900_063, "position": "3B", "games": 5, "starts": 5, "relief": 0}]}

    def fetch(season):
        asked.append(season)
        return totals[season]

    def elig(upid, day):
        return L._eligibility(conn, S, day, [upid])[upid]

    first = run(conn, jobs.JOB_POSITION_ELIGIBILITY, at(MON, 7), fetch_fielding=fetch)
    assert asked == [S - 1] and "error" not in first                   # no MLB game played yet this year
    assert elig(p, MON) == {"2B", "SS"} and elig(rookie, MON) == {"SS"}

    game(conn, 9131, MON, at(MON, 13, 5), "NYM", status="final")
    asked.clear()
    run(conn, jobs.JOB_POSITION_ELIGIBILITY, at(TUE, 7), fetch_fielding=fetch)   # totals through Monday
    assert asked == [S]
    assert "3B" not in elig(p, MON) and "3B" in elig(p, TUE)

    asked.clear()
    assert run(conn, jobs.JOB_POSITION_ELIGIBILITY, at(TUE, 9), fetch_fielding=fetch) == {"ran": False, "reason": "not due"}
    assert asked == []


def test_the_lineup_jobs_run_before_the_nightly_fetches_and_eligibility_before_the_roster_check():
    order = list(jobs.JOB_ORDER)
    assert order[:3] == [jobs.JOB_LINEUP_CARRYOVER, jobs.JOB_MLB_SCHEDULE, jobs.JOB_LINEUP_LOCKS]
    assert order.index(jobs.JOB_MLB_ROSTER_STATUS) < order.index(jobs.JOB_POSITION_ELIGIBILITY) < order.index(jobs.JOB_ROSTER_CHECK)
    assert set(jobs.RUNNERS) == set(jobs.NIGHTLY) == set(order)
