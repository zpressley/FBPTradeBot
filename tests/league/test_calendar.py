"""The admin calendar (migration 0012): league_windows holds every dated thing the scheduler reads.

Needs the local Postgres via DATABASE_URL; every test rolls back.
"""

import psycopg
import pytest

from league import actions as A
from league import jobs
from league.actions import RuleError
from tests.league.test_actions import S, bal, mk_prospect, utc

ADMIN = "WAR"


def test_calendar_lists_every_entry_set_or_not(conn):
    A.open_window(conn, S, "SEASON", utc(2027, 3, 25), utc(2027, 9, 14), ADMIN)
    cal = {r["window_name"]: r for r in A.league_calendar(conn, S)}
    assert list(cal) == ["PAD", "BC_FINALIZATION", "KAP", "TRADE", "APA", "SEASON", "ALL_STAR_BREAK", "PTDA"]
    assert cal["SEASON"]["opens_at"] == utc(2027, 3, 25) and cal["SEASON"]["opened_by"] == ADMIN
    assert cal["APA"]["opens_at"] is None and cal["APA"]["label"] == "Auction Portal Allotment"
    assert cal["PAD"]["opens_at"] is not None          # the fixture opened it


def test_only_calendar_entries_can_be_set(conn):
    with pytest.raises(RuleError, match="not a calendar entry"):
        A.open_window(conn, S, "PLAYOFFS", utc(2027, 9, 1), utc(2027, 9, 14), ADMIN)
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute("""insert into league_windows (season, window_name, opens_at, closes_at, opened_by)
                        values (%s, 'PLAYOFFS', now(), now() + interval '1 day', 'x')""", (S,))
    # re-timing an entry replaces it
    A.open_window(conn, S, "APA", utc(2027, 3, 10), utc(2027, 3, 11), ADMIN)
    A.open_window(conn, S, "APA", utc(2027, 3, 12), utc(2027, 3, 13), ADMIN)
    cal = {r["window_name"]: r for r in A.league_calendar(conn, S)}
    assert cal["APA"]["opens_at"] == utc(2027, 3, 12)


def test_apa_is_credited_when_its_calendar_entry_opens(conn):
    A.apply_season_rollover(conn, S)
    A.credit_installment(conn, S, "PAD")
    A.close_phase_rollover(conn, S, "PAD", "KAP")
    A.credit_installment(conn, S, "KAP")
    A.close_phase_rollover(conn, S, "KAP", "APA")
    before = bal(conn, "WAR")
    A.open_window(conn, S, "APA", utc(2027, 3, 10), utc(2027, 3, 11), ADMIN)

    early = jobs.run_installments(conn, {"season": S, "now": utc(2027, 3, 9)})
    assert bal(conn, "WAR") == before and "APA" not in early.split("Unscheduled")[0]

    jobs.run_installments(conn, {"season": S, "now": utc(2027, 3, 10, 17)})
    assert bal(conn, "WAR") == before + 100
    jobs.run_installments(conn, {"season": S, "now": utc(2027, 3, 12)})       # safe to run again
    assert bal(conn, "WAR") == before + 100


def test_forced_graduation_follows_the_calendar_break(conn):
    """Only while the ALL_STAR_BREAK entry is open (Art. III s05.2.1)."""
    p = mk_prospect(conn, "test-cal-grad", "WAR", "PC")
    conn.execute("""insert into prospect_status (upid, pa, age, updated_at) values (%s, 400, 23, now())""", (p,))
    A.open_window(conn, S, "ALL_STAR_BREAK", utc(2027, 7, 12), utc(2027, 7, 16), ADMIN)
    ctx = {"season": S, "all_star_break_start": None}

    assert "notice" in jobs.run_graduation(conn, {**ctx, "now": utc(2027, 7, 1)})
    assert "notice" in jobs.run_graduation(conn, {**ctx, "now": utc(2027, 8, 1)})     # after the break: stays a prospect
    kind = conn.execute("select kind from contracts where upid = %s and valid_to is null", (p,)).fetchone()[0]
    assert kind == "prospect"

    out = jobs.run_graduation(conn, {**ctx, "now": utc(2027, 7, 13)})
    assert "graduated 1 prospect" in out
    kind = conn.execute("select kind from contracts where upid = %s and valid_to is null", (p,)).fetchone()[0]
    assert kind == "keeper"


def test_nothing_is_force_graduated_without_a_calendar_entry(conn):
    """2026-12-10: with no ALL_STAR_BREAK entry the job fell back to last season's break date from the
    JSON file, which is always in the past, and graduated every prospect over a limit."""
    from datetime import date

    from tests.league.test_actions import contract, mk_prospect

    p = mk_prospect(conn, "test-cal-nograd", "WAR", "PC")
    conn.execute("insert into prospect_status (upid, pa, age, updated_at) values (%s, 600, 24, now())", (p,))
    msg = jobs.run_graduation(conn, {"season": S, "now": utc(2026, 12, 10), "all_star_break_start": date(2026, 7, 13)})
    assert "graduated" not in msg and contract(conn, p)["kind"] == "prospect"
