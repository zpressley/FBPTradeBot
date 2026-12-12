"""Spec 03 "Automatic jobs": what the jobs write (league/jobs.py, league/actions.py).

Needs the local Postgres with 0001-0008 applied; skips without DATABASE_URL, like the
rest of tests/league. Each test runs in the conftest's rolled-back transaction.

The dispatcher's own logic (due-ness, ordering, backoff) is in
tests/api/test_league_jobs.py and needs no database.
"""

from __future__ import annotations

from datetime import date

from league import actions as A
from league import jobs
from tests.league.test_actions import (
    S,
    contract,
    mk_keeper,
    mk_prospect,
    utc,
)


def set_mlb_id(conn, upid, mlb_id):
    conn.execute("update players set mlb_id = %s where upid = %s", (mlb_id, upid))


def status_row(conn, upid):
    with conn.cursor() as cur:
        cur.execute("""select mlb_debut, pa, ip, appearances, age, ab,
                              over_mlb_limits, over_fbp_limits
                         from prospect_status where upid = %s""", (upid,))
        r = cur.fetchone()
    keys = "mlb_debut pa ip appearances age ab over_mlb over_fbp".split()
    return dict(zip(keys, r)) if r else None


def over_27_active(conn, team="WIZ"):
    """The same shape as spec test 11: 27 active with 9 SP and no swing pitcher."""
    n = 0
    for pos, count in (("SP", 9), ("RP", 5), ("C", 1), ("OF", 12)):
        for _ in range(count):
            mk_keeper(conn, f"test-job-ros-{n}", team, "TC-1")
            conn.execute("update players set positions = %s where upid = %s", (pos, f"test-job-ros-{n}"))
            n += 1
    assert n == 27


# ------------------------------------------------------ prospect_status refresh

def test_refresh_inserts_and_flags_both_limit_sets(conn):
    mk_prospect(conn, "test-job-p1", "WIZ", "DC")
    set_mlb_id(conn, "test-job-p1", 700001)

    res = A.refresh_prospect_status(conn, [{
        "mlb_id": 700001, "mlb_debut": date(2027, 4, 5), "age": 22,
        "ab": 200, "pa": 400, "ip": None, "appearances": None,
    }], season=S, now=utc(2027, 5, 10))

    assert res["updated"] == 1
    assert res["new_debuts"] == ["test-job-p1"]
    row = status_row(conn, "test-job-p1")
    assert row["mlb_debut"] == date(2027, 4, 5)
    assert row["pa"] == 400 and row["ab"] == 200
    assert row["over_fbp"] is True      # 400 PA > prospect_limits.pa 350
    assert row["over_mlb"] is True      # 200 AB > mlb_rookie_limits.ab 130


def test_refresh_under_the_limits_flags_neither(conn):
    mk_prospect(conn, "test-job-p2", "WIZ", "PC")
    set_mlb_id(conn, "test-job-p2", 700002)

    A.refresh_prospect_status(conn, [{
        "mlb_id": 700002, "mlb_debut": None, "age": 20,
        "ab": 10, "pa": 12, "ip": 3.0, "appearances": 2,
    }], season=S, now=utc(2027, 5, 10))

    row = status_row(conn, "test-job-p2")
    assert row["over_fbp"] is False and row["over_mlb"] is False
    assert row["mlb_debut"] is None


def test_refresh_never_clears_a_stored_debut(conn):
    """The API omitting mlb_debut is not the same as the player not having debuted."""
    mk_prospect(conn, "test-job-p3", "WIZ", "DC")
    set_mlb_id(conn, "test-job-p3", 700003)
    A.refresh_prospect_status(conn, [{"mlb_id": 700003, "mlb_debut": date(2027, 4, 5), "age": 23,
                                      "ab": 1, "pa": 1, "ip": None, "appearances": None}],
                              season=S, now=utc(2027, 5, 10))

    res = A.refresh_prospect_status(conn, [{"mlb_id": 700003, "mlb_debut": None, "age": 23,
                                            "ab": 5, "pa": 6, "ip": None, "appearances": None}],
                                    season=S, now=utc(2027, 5, 11))

    assert res["new_debuts"] == []            # not reported a second time
    row = status_row(conn, "test-job-p3")
    assert row["mlb_debut"] == date(2027, 4, 5)
    assert row["pa"] == 6                      # the rest did update


def test_refresh_reports_mlb_ids_that_match_no_player(conn):
    res = A.refresh_prospect_status(conn, [{"mlb_id": 999999999, "mlb_debut": None, "age": 20,
                                            "ab": None, "pa": None, "ip": None, "appearances": None}],
                                    season=S, now=utc(2027, 5, 10))

    assert res["updated"] == 0 and res["unmatched_mlb_ids"] == [999999999]


def test_refresh_twice_with_the_same_rows_changes_nothing(conn):
    mk_prospect(conn, "test-job-p4", "WIZ", "DC")
    set_mlb_id(conn, "test-job-p4", 700004)
    rows = [{"mlb_id": 700004, "mlb_debut": date(2027, 4, 5), "age": 22,
             "ab": 20, "pa": 25, "ip": None, "appearances": None}]

    A.refresh_prospect_status(conn, rows, season=S, now=utc(2027, 5, 10))
    first = status_row(conn, "test-job-p4")
    res = A.refresh_prospect_status(conn, rows, season=S, now=utc(2027, 5, 10))

    assert res["new_debuts"] == []
    assert status_row(conn, "test-job-p4") == first


# --------------------------------------------------- installment ordering guard

def test_the_kap_installment_waits_for_the_pad_rollover(conn):
    """The conftest opens PAD and KAP at the same time, which is exactly the overlap
    that would otherwise deadlock close_phase_rollover for good: once KAP's installment
    is credited it refuses the PAD rollover permanently."""
    assert jobs._rollover_pending(conn, S, "KAP") == "PAD"
    # PRIOR_SEASON is a rollover cap row but not a window we schedule, so PAD is free
    assert jobs._rollover_pending(conn, S, "PAD") is None


def test_once_the_pad_rollover_has_run_the_kap_installment_is_released(conn):
    A.close_phase_rollover(conn, S, "PAD", "KAP")

    assert jobs._rollover_pending(conn, S, "KAP") is None


def test_installments_report_apa_and_ptda_as_unscheduled(conn):
    """Until an admin puts them on the calendar the job must say so, not invent a date."""
    out = jobs.run_installments(conn, {"season": S, "now": utc(2027, 5, 10, 16)})

    assert "APA (not on the calendar)" in out and "PTDA (not on the calendar)" in out


# ------------------------------------------------------- through the dispatcher

def test_the_roster_check_job_records_its_run(conn):
    over_27_active(conn)
    A.open_window(conn, S, "SEASON", utc(2027, 3, 25), utc(2027, 9, 14), "WAR")   # rosters are only tracked in season
    now = utc(2027, 5, 10, 16)   # noon ET, past NIGHTLY_AFTER_HOUR_ET

    report = jobs.run_due_jobs(conn, now=now, season=S, only=[jobs.JOB_ROSTER_CHECK])

    assert report[jobs.JOB_ROSTER_CHECK]["ran"] is True
    assert "newly broken" in report[jobs.JOB_ROSTER_CHECK]["message"]
    row = jobs.job_row(conn, jobs.JOB_ROSTER_CHECK)
    assert row["consecutive_failures"] == 0 and row["last_success_at"] == now
    open_rules = conn.execute("""select rule from roster_violations where team_abbr = 'WIZ' and cleared_at is null
                                  order by rule""").fetchall()
    assert open_rules == [("active_max",), ("sp_max",)]


def test_the_roster_check_job_is_not_due_twice_the_same_day(conn):
    over_27_active(conn)
    jobs.run_due_jobs(conn, now=utc(2027, 5, 10, 16), season=S, only=[jobs.JOB_ROSTER_CHECK])

    report = jobs.run_due_jobs(conn, now=utc(2027, 5, 10, 20), season=S, only=[jobs.JOB_ROSTER_CHECK])

    assert report[jobs.JOB_ROSTER_CHECK] == {"ran": False, "reason": "not due"}


def test_a_failing_job_records_backoff_in_the_database(conn, monkeypatch):
    def boom(c, ctx):
        raise RuntimeError("statsapi unreachable")

    monkeypatch.setitem(jobs.RUNNERS, jobs.JOB_ROSTER_CHECK, boom)
    now = utc(2027, 5, 10, 16)

    jobs.run_due_jobs(conn, now=now, season=S, only=[jobs.JOB_ROSTER_CHECK])

    row = jobs.job_row(conn, jobs.JOB_ROSTER_CHECK)
    assert row["consecutive_failures"] == 1
    assert "statsapi unreachable" in row["last_error"]
    assert row["last_success_at"] is None


def test_the_debut_watch_job_queues_one_notice_per_prospect(conn):
    mk_prospect(conn, "test-job-d1", "WIZ", "DC")
    set_mlb_id(conn, "test-job-d1", 700010)
    A.refresh_prospect_status(conn, [{"mlb_id": 700010, "mlb_debut": date(2027, 5, 9), "age": 22,
                                      "ab": 2, "pa": 3, "ip": None, "appearances": None}],
                              season=S, now=utc(2027, 5, 10))
    now = utc(2027, 5, 10, 16)

    jobs.run_due_jobs(conn, now=now, season=S, only=[jobs.JOB_DEBUT_WATCH])
    with conn.cursor() as cur:
        cur.execute("""select count(*) from notifications
                        where kind = 'debut_fee_due' and payload->>'upid' = 'test-job-d1'""")
        first = cur.fetchone()[0]

    # a second night must not queue it again
    jobs.run_due_jobs(conn, now=utc(2027, 5, 11, 16), season=S, only=[jobs.JOB_DEBUT_WATCH])
    with conn.cursor() as cur:
        cur.execute("""select count(*) from notifications
                        where kind = 'debut_fee_due' and payload->>'upid' = 'test-job-d1'""")
        second = cur.fetchone()[0]

    assert first == 1 and second == 1
    assert contract(conn, "test-job-d1")["valid_to"] is None   # inside the 7-day window


def test_the_jobs_work_when_the_bot_passes_no_season(conn):
    """The bot's loop calls run_due_jobs with no season. Found by the first-night preview: debut_watch
    and graduation looked up prices and limits for season None and failed every night."""
    report = jobs.run_due_jobs(conn, now=utc(2027, 5, 10, 16),
                               only=[jobs.JOB_DEBUT_WATCH, jobs.JOB_GRADUATION, jobs.JOB_ROSTER_CHECK])
    assert all("error" not in r for r in report.values()), report


def test_an_unchanged_result_is_not_news(conn):
    """The admin channel posts only `changed` results. The same message as last time is not one, and
    the comparison is against job_runs, so it survives a bot restart."""
    first = jobs.run_due_jobs(conn, now=utc(2027, 5, 10, 16), season=S, only=[jobs.JOB_ROSTER_CHECK])
    again = jobs.run_due_jobs(conn, now=utc(2027, 5, 11, 16), season=S, only=[jobs.JOB_ROSTER_CHECK])
    assert first[jobs.JOB_ROSTER_CHECK]["changed"] is True
    assert again[jobs.JOB_ROSTER_CHECK]["ran"] and again[jobs.JOB_ROSTER_CHECK]["changed"] is False


def test_the_upid_check_job_counts_what_needs_a_look(conn):
    conn.execute("insert into players (upid, name) values ('990301', 'No Alias Guy')")
    report = jobs.run_due_jobs(conn, now=utc(2027, 5, 10, 16), season=S, only=[jobs.JOB_UPID_CHECK])
    message = report[jobs.JOB_UPID_CHECK]["message"]
    assert report[jobs.JOB_UPID_CHECK]["ran"] is True and "player(s) with no name on file" in message
