"""The team page routes (api_lineups.py) against the local Postgres, inside the rolled-back transaction the
lineup service tests use. The clock is pinned to April 2027 (the routes read it through api_lineups._now);
no schedule is fetched: games are rows put straight into mlb_games.
"""

from __future__ import annotations

import contextlib

import pytest

from tests.api.conftest import AUTH
from tests.lineups.test_service import MON, TUE, at, game, lineup, mk
from tests.lineups.conftest import conn, db_url  # noqa: F401  (fixtures)

BASE = "/api/league/team"
TEAM, OTHER, ADMIN = "WAR", "CFL", "WIZ"       # WAR and WIZ are admins; CFL is not


def as_team(team):
    return {**AUTH, "X-FBP-Team": team}


@pytest.fixture
def api(client, conn, monkeypatch):  # noqa: F811
    import api_lineups
    import fbp_db

    @contextlib.contextmanager
    def _connection():
        yield conn

    monkeypatch.setattr(fbp_db, "connection", _connection)
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")
    clock = {"now": at(MON, 9)}
    monkeypatch.setattr(api_lineups, "_now", lambda: clock["now"])
    client.clock = clock
    return client


def put(api, team, as_who, day, version, cells):
    return api.put(f"{BASE}/{team}/lineup", headers=as_team(as_who),
                   json={"date": day.isoformat(), "version": version, "slots": lineup(*cells)})


def by_upid(page):
    return {p["upid"]: p for p in page["players"]}


def test_flag_off_is_503_and_no_login_is_401(client, monkeypatch):
    monkeypatch.delenv("FBP_LEAGUE_DB", raising=False)
    assert client.get(f"{BASE}/WAR", headers=as_team("WAR")).status_code == 503
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")
    assert client.get(f"{BASE}/WAR", headers=AUTH).status_code == 401
    assert client.get(f"{BASE}/WAR", headers={"X-FBP-Team": "WAR"}).status_code == 401


def test_any_manager_reads_any_team_and_only_the_owner_or_an_admin_can_edit(api, conn):  # noqa: F811
    c = mk(conn, "C", team=OTHER)
    own = api.get(f"{BASE}/{OTHER}", headers=as_team(OTHER)).json()
    assert own["me"] == OTHER and own["can_edit"] is True and own["date"] == MON.isoformat()
    assert own["today"] == MON.isoformat() and own["last_day"] == "2027-04-12"
    assert c in by_upid(own) and by_upid(own)[c]["eligible"] == ["C"]
    assert [s["code"] for s in own["slot_types"]][:3] == ["C", "1B", "2B"] and len(own["lineup"]["slots"]) == 26

    other = api.get(f"{BASE}/{OTHER.lower()}", headers=as_team("HAM")).json()       # another manager, any case
    assert other["can_edit"] is False and c in by_upid(other)
    assert api.get(f"{BASE}/{OTHER}", headers=as_team(ADMIN)).json()["can_edit"] is True
    assert api.get(f"{BASE}/NOPE", headers=as_team(TEAM)).status_code == 400

    cells = [("C", 1, c)]
    assert put(api, OTHER, "HAM", MON, 0, cells).status_code == 403             # not his team, not an admin
    assert api.post(f"{BASE}/{OTHER}/lineup/optimize", json={"date": MON.isoformat()}, headers=as_team("HAM")).status_code == 403
    assert api.post(f"{BASE}/{OTHER}/move", json={"upid": c, "to": "il"}, headers=as_team("HAM")).status_code == 403
    assert api.get(f"{BASE}/{OTHER}", headers=as_team(OTHER)).json()["lineup"]["version"] == 0   # nothing was written

    r = put(api, OTHER, ADMIN, MON, 0, cells)                                    # an admin can, recorded as 'admin'
    assert r.status_code == 200
    assert [s["set_by"] for s in r.json()["lineup"]["slots"] if s["upid"] == c] == ["admin"]


def test_the_team_is_the_login_not_the_body(api, conn):  # noqa: F811
    c = mk(conn, "C", team=TEAM)
    r = api.put(f"{BASE}/{TEAM}/lineup", headers=as_team(TEAM),
                json={"date": MON.isoformat(), "version": 0, "slots": lineup(("C", 1, c)), "team": OTHER, "set_by": "x"})
    assert r.status_code == 200
    slot = next(s for s in r.json()["lineup"]["slots"] if s["upid"] == c)
    assert (slot["slot_code"], slot["set_by"]) == ("C", TEAM)


def test_save_then_a_stale_save_is_a_409_and_a_bad_slot_is_a_400_with_the_reasons(api, conn):  # noqa: F811
    c, of = mk(conn, "C"), mk(conn, "OF")
    first = put(api, TEAM, TEAM, MON, 0, [("C", 1, c), ("BN", 1, of)])
    assert first.status_code == 200 and first.json()["lineup"]["version"] == 1

    stale = put(api, TEAM, TEAM, MON, 0, [("C", 1, c), ("OF", 1, of)])           # spec test 7 over HTTP
    assert stale.status_code == 409 and "Lineup changed" in stale.json()["detail"]["message"]
    kept = {s["upid"]: s["slot_code"] for s in api.get(f"{BASE}/{TEAM}", headers=as_team(TEAM)).json()["lineup"]["slots"] if s["upid"]}
    assert kept == {c: "C", of: "BN"}

    bad = put(api, TEAM, TEAM, MON, 1, [("CF", 1, of), ("SP", 1, c)])
    assert bad.status_code == 400
    assert len(bad.json()["detail"]["issues"]) == 2 and "can't play CF" in bad.json()["detail"]["message"]


def test_the_page_shows_games_locks_and_mlb_status(api, conn):  # noqa: F811
    early = mk(conn, "1B", mlb_team="NYM")
    late = mk(conn, "2B", mlb_team="OAK")           # an alias: the schedule says ATH
    off = mk(conn, "3B", mlb_team="SEA")
    sp = mk(conn, "SP", mlb_team="BOS", mlb_id=9_900_050)
    hurt = mk(conn, "SS", slot="il")
    conn.execute("insert into mlb_roster_status (upid, status, updated_at) values (%s, 'il', now())", (hurt,))
    game(conn, 9001, MON, at(MON, 13, 5), "NYM", "ATL")
    game(conn, 9002, MON, at(MON, 19, 5), "LAD", "ATH")
    conn.execute("""insert into mlb_games (game_pk, game_date, start_time, home_team, away_team, status, probable_home_sp)
                    values (9003, %s, %s, 'BOS', 'NYY', 'scheduled', 9900050)""", (MON, at(MON, 19, 10)))
    assert put(api, TEAM, TEAM, MON, 0, [("1B", 1, early), ("2B", 1, late), ("3B", 1, off), ("SP", 1, sp)]).status_code == 200

    api.clock["now"] = at(MON, 13, 10)
    page = api.get(f"{BASE}/{TEAM}", headers=as_team(TEAM)).json()
    p = by_upid(page)
    assert p[early]["game"]["started"] is True and (p[early]["game"]["opponent"], p[early]["game"]["at_home"]) == ("ATL", True)
    assert p[late]["game"]["started"] is False and (p[late]["game"]["opponent"], p[late]["game"]["at_home"]) == ("LAD", False)
    assert p[off]["game"] is None and p[sp]["game"]["probable"] is True and p[late]["game"]["probable"] is False
    assert (p[hurt]["slot"], p[hurt]["mlb_status"]) == ("il", "il") and page["limits"] == {"il_max": 5, "na_max": 2}

    v = page["lineup"]["version"]
    moved = put(api, TEAM, TEAM, MON, v, [("BN", 1, early), ("2B", 1, late), ("3B", 1, off), ("SP", 1, sp)])   # spec test 5
    assert moved.status_code in (400, 409)
    v = api.get(f"{BASE}/{TEAM}", headers=as_team(TEAM)).json()["lineup"]["version"]
    moved = put(api, TEAM, TEAM, MON, v, [("BN", 1, early), ("2B", 1, late), ("3B", 1, off), ("SP", 1, sp)])
    assert moved.status_code == 400 and "locked" in moved.json()["detail"]["message"]
    ok = put(api, TEAM, TEAM, MON, v, [("1B", 1, early), ("BN", 1, late), ("3B", 1, off), ("SP", 1, sp)])
    assert ok.status_code == 200
    locked = {s["upid"]: s["locked_at"] for s in ok.json()["lineup"]["slots"] if s["upid"]}
    assert locked[early] is not None and locked[late] is None


def test_optimize_proposes_and_saves_nothing(api, conn):  # noqa: F811
    c, of = mk(conn, "C"), mk(conn, "OF")
    r = api.post(f"{BASE}/{TEAM}/lineup/optimize", json={"date": MON.isoformat()}, headers=as_team(TEAM))
    assert r.status_code == 200
    got = {s["upid"]: s["slot_code"] for s in r.json()["slots"] if s["upid"]}
    assert got[c] == "C" and got[of] in ("OF", "UTIL")
    assert api.get(f"{BASE}/{TEAM}", headers=as_team(TEAM)).json()["lineup"]["version"] == 0


def test_il_na_and_activate_moves(api, conn):  # noqa: F811
    a, b = mk(conn, "1B"), mk(conn, "2B")
    conn.execute("insert into mlb_roster_status (upid, status, updated_at) values (%s, 'il', now())", (a,))
    no = api.post(f"{BASE}/{TEAM}/move", json={"upid": b, "to": "il"}, headers=as_team(TEAM))
    assert no.status_code == 400 and "only when MLB lists him on the IL" in no.json()["detail"]["message"]
    assert api.post(f"{BASE}/{TEAM}/move", json={"upid": a, "to": "il"}, headers=as_team(TEAM)).status_code == 200
    assert by_upid(api.get(f"{BASE}/{TEAM}", headers=as_team(TEAM)).json())[a]["slot"] == "il"
    assert api.post(f"{BASE}/{TEAM}/move", json={"upid": a, "to": "active"}, headers=as_team(TEAM)).status_code == 200
    assert by_upid(api.get(f"{BASE}/{TEAM}", headers=as_team(TEAM)).json())[a]["slot"] == "active"
    assert api.post(f"{BASE}/{TEAM}/move", json={"upid": a, "to": "farm"}, headers=as_team(TEAM)).status_code == 400
    assert api.post(f"{BASE}/{TEAM}/move", json={"upid": a, "to": "na"}, headers=as_team(OTHER)).status_code == 403


def test_a_locked_roster_refuses_a_lineup_save_and_says_so_on_the_page(api, conn):  # noqa: F811
    c = mk(conn, "C")
    conn.execute("""insert into roster_violations (season, team_abbr, rule, over_by, detail, opened_at, due_at, last_seen_at)
                    values (2027, %s, 'active_max', 1, '27 active, max 26', %s, %s, %s)""",
                 (TEAM, at(MON, 1) - (MON - MON.replace(day=1)), at(MON, 0), at(MON, 1)))
    assert api.get(f"{BASE}/{TEAM}", headers=as_team(TEAM)).json()["roster_locked"] is True
    r = put(api, TEAM, TEAM, MON, 0, [("C", 1, c)])
    assert r.status_code == 400 and "roster is illegal" in r.json()["detail"]["message"]
    assert api.get(f"{BASE}/{OTHER}", headers=as_team(TEAM)).json()["roster_locked"] is False


def test_a_day_in_a_season_with_no_slot_setup_still_shows_the_roster(api, conn):  # noqa: F811
    c = mk(conn, "C")
    page = api.get(f"{BASE}/{TEAM}", params={"date": "2026-12-27"}, headers=as_team(TEAM)).json()
    assert page["lineup"] is None and "no lineup slots" in page["lineup_note"] and c in by_upid(page)
    assert api.get(f"{BASE}/{TEAM}", params={"date": TUE.isoformat()}, headers=as_team(TEAM)).json()["date"] == TUE.isoformat()
