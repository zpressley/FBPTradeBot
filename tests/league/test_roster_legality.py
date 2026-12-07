"""Rosters have to stay legal (migration 0013; Zach, 2026-11-28 and 2026-12-07).

A roster that goes illegal with no move by the manager gets a roster_violations row and a notice,
only fixing moves until it is fixed, and the next Monday as its deadline; after that the team is
locked. No fines. Needs the local Postgres via DATABASE_URL; every test rolls back.
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from league import actions as A
from league import jobs
from league.actions import RuleError
from tests.league.test_actions import BY, S, bal, ledger_count, mk_keeper, mk_player, mk_prospect, utc

ET = ZoneInfo("America/New_York")
TEAM = "WAR"
# 2027-05-11 is a Tuesday; the Monday after it is 2027-05-17
TUE = utc(2027, 5, 11)
DUE = datetime(2027, 5, 17, 0, 0, tzinfo=ET)


@pytest.fixture
def season(conn):
    A.open_window(conn, S, "SEASON", utc(2027, 3, 25), utc(2027, 9, 14), "WAR")
    return conn


def roster(conn, team, sp=8, rp=5, c=1, of=12):
    """A legal 26: 8 SP, 5 RP, 1 C, 12 OF unless told otherwise."""
    n = 0
    for pos, count in (("SP", sp), ("RP", rp), ("C", c), ("OF", of)):
        for _ in range(count):
            mk_keeper(conn, f"test-leg-{team}-{pos}-{n}", team, "TC-1")
            conn.execute("update players set positions = %s where upid = %s", (pos, f"test-leg-{team}-{pos}-{n}"))
            n += 1


def first(conn, team, pos):
    return conn.execute("""select p.upid from players p join contracts c on c.upid = p.upid and c.valid_to is null
                            where c.team_abbr = %s and p.positions = %s order by p.upid limit 1""", (team, pos)).fetchone()[0]


def open_rows(conn, team):
    cur = conn.execute("""select rule, over_by, due_at from roster_violations
                           where team_abbr = %s and cleared_at is null order by rule""", (team,))
    return [(r[0], r[1], r[2]) for r in cur.fetchall()]


def notices(conn, team):
    cur = conn.execute("""select payload->>'rule', payload->>'due_at' from notifications
                           where kind = 'roster_illegal' and team_abbr = %s order by id""", (team,))
    return cur.fetchall()


def make_starter(conn, upid):
    """What the nightly eligibility refresh does when a reliever makes his fifth start."""
    conn.execute("update players set positions = 'SP' where upid = %s", (upid,))


# ------------------------------------------------------------- the deadline

def test_the_deadline_is_the_next_monday(conn):
    assert A._next_monday(utc(2027, 5, 11)) == DUE                          # Tuesday
    assert A._next_monday(utc(2027, 5, 16, 20)) == DUE                      # Sunday afternoon: the next day
    assert A._next_monday(utc(2027, 5, 17, 12)) == datetime(2027, 5, 24, 0, 0, tzinfo=ET)   # a Monday gets a full week


# ------------------------------------------------ going illegal with no move

def test_new_sp_eligibility_opens_a_violation_and_tells_the_team(season):
    roster(season, TEAM)
    A.sync_roster_violations(season, season=S, now=TUE)
    assert open_rows(season, TEAM) == []
    make_starter(season, first(season, TEAM, "RP"))                          # 9 SP, no swing pitcher

    A.sync_roster_violations(season, season=S, now=TUE)
    assert open_rows(season, TEAM) == [("sp_max", 1, DUE)]
    assert notices(season, TEAM) == [("sp_max", DUE.isoformat())]
    # the nightly job running again is the same row and no second notice
    A.sync_roster_violations(season, season=S, now=utc(2027, 5, 12))
    assert open_rows(season, TEAM) == [("sp_max", 1, DUE)] and len(notices(season, TEAM)) == 1
    assert ledger_count(season) == 0 and bal(season, TEAM) == 0              # never a fine


def test_nothing_is_tracked_outside_the_regular_season(conn):
    roster(conn, TEAM, of=14)                                                # 28 active in the preseason
    assert A.sync_roster_violations(conn, season=S, now=utc(2027, 3, 1))["opened"] == 0
    assert open_rows(conn, TEAM) == []
    A.release(conn, first(conn, TEAM, "RP"), created_by=BY, season=S, now=utc(2027, 3, 1))   # any move is fine


# -------------------------------------------------- only moves that fix it

def test_an_illegal_roster_can_only_make_moves_that_fix_it(season):
    roster(season, TEAM)
    make_starter(season, first(season, TEAM, "RP"))
    A.sync_roster_violations(season, season=S, now=TUE)

    # dropping a batter fixes nothing: refused, and nothing changed
    with pytest.raises(RuleError, match="only roster moves allowed are ones that fix it"):
        A.release(season, first(season, TEAM, "OF"), created_by=BY, season=S, now=TUE)
    # an unrelated add is refused too, even with room for him
    fa = mk_player(season, "test-leg-fa", positions="OF")
    with pytest.raises(RuleError, match="only roster moves allowed"):
        A.acquire_free_agent(season, fa, TEAM, created_by=BY, season=S, slot="na", now=TUE)
    assert len(A._active_players(season, TEAM, S)) == 26

    # dropping a starter fixes it, and the row clears at once
    A.release(season, first(season, TEAM, "SP"), created_by=BY, season=S, now=TUE)
    assert open_rows(season, TEAM) == []
    A.acquire_free_agent(season, fa, TEAM, created_by=BY, season=S, now=TUE)   # back to normal


def test_a_move_that_only_reduces_the_violation_is_allowed(season):
    roster(season, TEAM, sp=10, of=10)                                       # 2 over the SP maximum
    A.sync_roster_violations(season, season=S, now=TUE)
    A.release(season, first(season, TEAM, "SP"), created_by=BY, season=S, now=TUE)
    assert open_rows(season, TEAM) == [("sp_max", 1, DUE)]                   # still open, same deadline


def test_the_drop_list_is_every_player_who_counts_against_the_rule(season):
    roster(season, TEAM)
    make_starter(season, first(season, TEAM, "RP"))
    A.sync_roster_violations(season, season=S, now=TUE)
    state = A.roster_state(season, TEAM, season=S, now=TUE)
    assert not state["legal"] and not state["locked"]
    v = state["violations"][0]
    assert v["rule"] == "sp_max" and len(v["candidates"]) == 9 and not v["past_due"]
    roster(season, "HAM")
    A.sync_roster_violations(season, season=S, now=TUE)
    assert A.roster_state(season, "HAM", season=S, now=TUE) == {"team": "HAM", "legal": True, "locked": False, "violations": []}


# ----------------------------------------------------------- past the Monday

def test_past_the_deadline_the_team_is_locked_until_it_is_fixed(season):
    roster(season, TEAM)
    make_starter(season, first(season, TEAM, "RP"))
    A.sync_roster_violations(season, season=S, now=TUE)
    assert not A.roster_locked(season, TEAM, utc(2027, 5, 16), season=S)     # Sunday: still time
    monday = utc(2027, 5, 17, 12)
    assert A.roster_locked(season, TEAM, monday, season=S)
    assert A.roster_state(season, TEAM, season=S, now=monday)["locked"]

    A.release(season, first(season, TEAM, "SP"), created_by=BY, season=S, now=monday)
    assert not A.roster_locked(season, TEAM, monday, season=S)


def test_a_locked_team_cannot_change_its_lineup(season):
    from lineups import service as L

    roster(season, TEAM)
    make_starter(season, first(season, TEAM, "RP"))
    A.sync_roster_violations(season, season=S, now=TUE)
    monday = datetime(2027, 5, 17, 12, tzinfo=timezone.utc)
    with pytest.raises(L.LineupError, match="Monday deadline has passed"):
        L.save_lineup(season, TEAM, monday.astimezone(ET).date(), [], 0, TEAM, monday)


# ---------------------------------------------------------- forced graduation

def test_a_forced_graduation_onto_a_full_roster_gives_the_team_until_monday(season):
    roster(season, TEAM)
    p = mk_prospect(season, "test-leg-grad", TEAM, "PC")
    season.execute("update players set positions = 'OF' where upid = %s", (p,))
    season.execute("insert into prospect_status (upid, pa, age, updated_at) values (%s, 400, 23, now())", (p,))
    A.open_window(season, S, "ALL_STAR_BREAK", utc(2027, 5, 10), utc(2027, 5, 14), "WAR")

    jobs.run_graduation(season, {"season": S, "now": TUE, "all_star_break_start": None})
    assert open_rows(season, TEAM) == [("active_max", 1, DUE)]
    assert ("active_max", DUE.isoformat()) in notices(season, TEAM)
    cands = {c["upid"] for v in A.roster_state(season, TEAM, season=S, now=TUE)["violations"]
             if v["rule"] == "active_max" for c in v["candidates"]}
    assert p in cands and len(cands) == 27                                   # he can drop anyone, the graduate included

    A.release(season, p, created_by=BY, season=S, now=TUE)                   # "just drop the player who's graduating"
    assert open_rows(season, TEAM) == []


def test_a_manager_cannot_graduate_onto_a_full_roster_himself(season):
    roster(season, TEAM)
    p = mk_prospect(season, "test-leg-grad2", TEAM, "PC")
    with pytest.raises(RuleError, match="can't go active"):
        A.graduate(season, p, created_by=BY, season=S, now=TUE)


# -------------------------------------------------------------------- trades

def test_in_season_a_trade_cannot_be_accepted_into_an_illegal_roster(season):
    from trades import service as T

    roster(season, TEAM)
    roster(season, "HAM", of=11)                                             # 25 active
    A.open_window(season, S, "TRADE", utc(2027, 4, 1), utc(2027, 7, 31), "WAR")
    two_for_one = {"season": S, "created_by": "HAM", "teams": ["HAM", TEAM], "items": [
        {"kind": "player", "upid": first(season, "HAM", "OF"), "from_team": "HAM", "to_team": TEAM},
        {"kind": "player", "upid": first(season, "HAM", "C"), "from_team": "HAM", "to_team": TEAM},
        {"kind": "player", "upid": first(season, TEAM, "OF"), "from_team": TEAM, "to_team": "HAM"},
    ]}
    built = T.validate(season, two_for_one, "build", TUE)
    assert built.ok and any(w["code"] == "roster" for w in built["warnings"])          # an offer can still be made
    accepted = T.validate(season, two_for_one, "accept", TUE)
    assert not accepted.ok and any(b["code"] == "roster" and "Make room first" in b["message"] for b in accepted["blocks"])

    one_for_one = {**two_for_one, "items": [two_for_one["items"][0], two_for_one["items"][2]]}
    assert T.validate(season, one_for_one, "accept", TUE).ok


# ------------------------------------------------------------ short a catcher

def test_a_team_short_a_catcher_can_drop_but_only_add_a_catcher(season):
    roster(season, TEAM, c=0)                                                # 25 active, no catcher
    bench = mk_keeper(season, "test-leg-na-of", TEAM, "TC-1", slot="na")
    A.sync_roster_violations(season, season=S, now=TUE)
    assert open_rows(season, TEAM) == [("catcher_min", 1, DUE)]

    of = mk_player(season, "test-leg-fa-of", positions="OF")
    for slot in ("active", "na"):
        with pytest.raises(RuleError, match="only player it can add or activate is a catcher"):
            A.acquire_free_agent(season, of, TEAM, created_by=BY, season=S, slot=slot, now=TUE)
    with pytest.raises(RuleError, match="only player it can add or activate is a catcher"):
        A.move_slot(season, bench, "active", created_by=BY, season=S, now=TUE)

    A.release(season, first(season, TEAM, "OF"), created_by=BY, season=S, now=TUE)     # a drop is fine
    assert open_rows(season, TEAM) == [("catcher_min", 1, DUE)]

    catcher = mk_player(season, "test-leg-fa-c", positions="C")
    A.acquire_free_agent(season, catcher, TEAM, created_by=BY, season=S, now=TUE)
    assert open_rows(season, TEAM) == []
    A.acquire_free_agent(season, of, TEAM, created_by=BY, season=S, now=TUE)           # back to normal


def test_a_team_short_a_catcher_cannot_trade_for_anyone_else(season):
    from trades import service as T

    roster(season, TEAM, c=0)
    roster(season, "HAM", c=2, of=11)
    A.open_window(season, S, "TRADE", utc(2027, 4, 1), utc(2027, 7, 31), "WAR")

    def swap(pos):
        return {"season": S, "created_by": "HAM", "teams": ["HAM", TEAM], "items": [
            {"kind": "player", "upid": first(season, "HAM", pos), "from_team": "HAM", "to_team": TEAM},
            {"kind": "player", "upid": first(season, TEAM, "OF"), "from_team": TEAM, "to_team": "HAM"}]}

    refused = T.validate(season, swap("OF"), "accept", TUE)
    assert not refused.ok and any("only player it can add is a catcher" in b["message"] for b in refused["blocks"])
    assert T.validate(season, swap("OF"), "build", TUE).ok                   # it can still be offered
    assert T.validate(season, swap("C"), "accept", TUE).ok
