"""The league settings and roster routes (api_league.py), end to end against the local Postgres.

Unlike the other tests in this folder these use a real connection: the routes are one line each, so
what is worth testing is that the website's requests reach the right action as the right team. Every
test rolls back (the `conn` fixture from tests/league).
"""

from __future__ import annotations

import contextlib

import pytest

from league import actions as A
from tests.api.conftest import AUTH
from tests.league.conftest import conn, db_url  # noqa: F401  (fixtures)
from tests.league.test_actions import S, fund, utc
from tests.league.test_roster_legality import first, make_starter, roster


def as_team(team):
    return {**AUTH, "X-FBP-Team": team}


@pytest.fixture
def api(client, conn, monkeypatch):  # noqa: F811
    import fbp_db

    @contextlib.contextmanager
    def _connection():
        yield conn

    monkeypatch.setattr(fbp_db, "connection", _connection)
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")
    return client


# ------------------------------------------------------------- flag and identity

def test_flag_off_answers_503_and_opens_no_connection(client, no_db, monkeypatch):
    monkeypatch.delenv("FBP_LEAGUE_DB", raising=False)
    for path in ("/api/league/calendar", "/api/league/rules", "/api/league/rules/changes/recent",
                 "/api/league/roster/state", "/api/league/rollover"):
        assert client.get(path, headers=as_team("WAR")).status_code == 503


def test_no_api_key_is_refused_and_a_team_header_alone_is_not_trusted(api):
    assert api.get("/api/league/calendar").status_code == 401
    assert api.get("/api/league/roster/state", headers={"X-FBP-Team": "WAR"}).status_code == 401
    assert api.get("/api/league/roster/state", headers=AUTH).status_code == 401      # the Worker sent no team


# ------------------------------------------------------------------- calendar

def test_an_admin_sets_a_calendar_entry_in_league_time(api):
    r = api.put("/api/league/calendar/apa", headers=as_team("WAR"),
                json={"season": S, "opens_at": "2027-03-20T00:00", "closes_at": "2027-03-27T00:00"})
    assert r.status_code == 200, r.text
    entries = {e["window"]: e for e in api.get(f"/api/league/calendar?season={S}", headers=AUTH).json()["entries"]}
    assert list(entries)[:3] == ["PAD", "BC_FINALIZATION", "KAP"]
    apa = entries["APA"]
    assert apa["opens_at_et"] == "2027-03-20T00:00" and apa["opens_at"].startswith("2027-03-20T04:00")   # midnight ET
    assert apa["set_by"] == "WAR" and apa["label"] == "Auction Portal Allotment"
    assert entries["PTDA"]["opens_at"] is None                                       # listed, not set yet

    assert api.delete(f"/api/league/calendar/APA?season={S}", headers=as_team("WIZ")).status_code == 200
    again = {e["window"]: e for e in api.get(f"/api/league/calendar?season={S}", headers=AUTH).json()["entries"]}
    assert again["APA"]["opens_at"] is None                                          # it had not opened: removed


def test_only_an_admin_edits_the_calendar(api):
    body = {"season": S, "opens_at": "2027-03-20T00:00", "closes_at": "2027-03-27T00:00"}
    r = api.put("/api/league/calendar/APA", headers=as_team("HAM"), json=body)
    assert r.status_code == 403 and "not an admin" in r.json()["detail"]
    r = api.put("/api/league/calendar/NOPE", headers=as_team("WAR"), json=body)
    assert r.status_code == 400 and "not a calendar entry" in r.json()["detail"]
    r = api.put("/api/league/calendar/APA", headers=as_team("WAR"), json={**body, "closes_at": "2027-03-19T00:00"})
    assert r.status_code == 400 and "close after it opens" in r.json()["detail"]


# ---------------------------------------------------------------------- rules

def test_a_rule_change_goes_propose_approve_banner(api, conn):  # noqa: F811
    rules = api.get(f"/api/league/rules?season={S}", headers=AUTH).json()["rules"]
    sp = next(r for r in rules if r["column"] == "sp_max")
    body = {"table": sp["table"], "column": sp["column"], "key": sp["key"], "new_value": 7, "reason": "More relievers"}

    assert api.post("/api/league/rules/changes", headers=as_team("HAM"), json=body).status_code == 403
    r = api.post("/api/league/rules/changes", headers=as_team("WAR"), json=body)
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    listed = api.get(f"/api/league/rules?season={S}", headers=AUTH).json()["proposed"]
    assert [(p["id"], p["proposed_by"], p["new_value"]) for p in listed] == [(cid, "WAR", 7)]
    assert api.get("/api/league/rules/changes/recent", headers=AUTH).json()["changes"] == []

    r = api.post(f"/api/league/rules/changes/{cid}/decision", headers=as_team("WAR"), json={"approve": True})
    assert r.status_code == 400 and "second admin" in r.json()["detail"]
    r = api.post(f"/api/league/rules/changes/{cid}/decision", headers=as_team("WIZ"), json={"approve": True})
    assert r.status_code == 200, r.text

    banner = api.get("/api/league/rules/changes/recent", headers=AUTH).json()
    assert banner["days"] == 7
    assert [(c["label"], c["old_value"], c["new_value"], c["reason"]) for c in banner["changes"]] == \
        [(f"SP maximum, {S}", 8, 7, "More relievers")]
    assert conn.execute("select count(*) from notifications where kind = 'rule_change'").fetchone()[0] == 12


# --------------------------------------------------------------------- roster

def test_a_manager_sees_his_illegal_roster_and_fixes_it_by_dropping(api, conn):  # noqa: F811
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    A.open_window(conn, S, "SEASON", now - timedelta(days=30), now + timedelta(days=30), "WAR")
    roster(conn, "WAR")
    assert api.get("/api/league/roster/state", headers=as_team("WAR")).json() == \
        {"team": "WAR", "legal": True, "locked": False, "violations": []}

    make_starter(conn, first(conn, "WAR", "RP"))
    A.sync_roster_violations(conn, season=S)
    state = api.get("/api/league/roster/state", headers=as_team("WAR")).json()
    assert not state["legal"] and state["violations"][0]["rule"] == "sp_max"
    cands = state["violations"][0]["candidates"]
    assert len(cands) == 9 and set(cands[0]) == {"upid", "name", "positions"}

    # a drop that does not help is refused with the reason
    r = api.post("/api/league/roster/drop", headers=as_team("WAR"), json={"upid": first(conn, "WAR", "OF")})
    assert r.status_code == 400 and "only roster moves allowed are ones that fix it" in r.json()["detail"]
    # another team can't drop his player
    r = api.post("/api/league/roster/drop", headers=as_team("HAM"), json={"upid": cands[0]["upid"]})
    assert r.status_code == 400

    r = api.post("/api/league/roster/drop", headers=as_team("WAR"), json={"upid": cands[0]["upid"]})
    assert r.status_code == 200, r.text
    assert r.json()["roster"]["legal"] is True and r.json()["released"] == [cands[0]["upid"]]


# ------------------------------------------------------------------- rollover

def test_a_manager_declares_his_season_rollover(api, conn):  # noqa: F811
    fund(conn, "WAR", 40)
    state = api.get(f"/api/league/rollover?season={S}", headers=as_team("WAR")).json()
    assert state["balance"] == 40 and state["applied"] is False
    assert state["phases"] == [{"phase": p, "cap": 25, "declared": None} for p in ("PAD", "KAP", "APA")]

    r = api.post("/api/league/rollover", headers=as_team("WAR"), json={"season": S, "amounts": {"PAD": 25, "KAP": 10}})
    assert r.status_code == 200, r.text
    assert r.json()["forfeit"] == 5
    assert [p["declared"] for p in r.json()["state"]["phases"]] == [25, 10, 0]

    r = api.post("/api/league/rollover", headers=as_team("WAR"), json={"season": S, "amounts": {"PAD": 26}})
    assert r.status_code == 400 and "at most $25" in r.json()["detail"]


# ------------------------------------------------- old forms after the cutover

@pytest.mark.parametrize("path", ["/api/pad/submit", "/api/kap/submit", "/api/manager/contract-purchase",
                                  "/api/buyin/purchase", "/api/trade/submit", "/api/trade/accept"])
def test_old_forms_are_closed_once_the_league_database_is_on(client, no_db, monkeypatch, path):
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")
    r = client.post(path, headers=as_team("WAR"), json={})
    assert r.status_code == 409 and r.json()["closed"] is True and "Nothing was saved" in r.json()["detail"]


def test_old_forms_are_untouched_while_the_flag_is_off(client, monkeypatch):
    monkeypatch.delenv("FBP_LEAGUE_DB", raising=False)
    assert client.post("/api/pad/submit", headers=as_team("WAR"), json={}).status_code != 409


# ------------------------------------------------------------------ UPID registry

def _registry_player(conn, upid, name):
    conn.execute("insert into players (upid, name, player_type) values (%s, %s, 'MLB')", (upid, name))
    conn.execute("insert into player_aliases (alias_normalized, upid) values (draft_norm(%s), %s)", (name, upid))


def test_the_upid_routes_are_for_admins_and_reach_the_registry(api, conn):  # noqa: F811
    _registry_player(conn, "990201", "Zed Qwerty")
    _registry_player(conn, "990202", "Zedd Qwerty")
    assert api.get("/api/league/upid/search?q=qwerty", headers=as_team("HAM")).status_code == 403
    assert api.post("/api/league/upid/merge", headers=as_team("HAM"),
                    json={"upid_a": "990201", "upid_b": "990202"}).status_code == 403
    found = api.get("/api/league/upid/search?q=qwerty", headers=as_team("WAR")).json()["players"]
    assert [p["upid"] for p in found] == ["990201", "990202"]

    body = {"name": "Zed Qwerty", "team": "NYY", "position": "SS", "request_id": "r-1"}
    refused = api.post("/api/league/upid", headers=as_team("WAR"), json=body)
    assert refused.status_code == 400 and "already on record" in refused.json()["detail"]
    made = api.post("/api/league/upid", headers=as_team("WAR"), json={**body, "name": "Brand Newguy"}).json()
    again = api.post("/api/league/upid", headers=as_team("WAR"), json={**body, "name": "Brand Newguy"}).json()
    assert made["created"] and again["upid"] == made["upid"] and not again["created"]

    merged = api.post("/api/league/upid/merge", headers=as_team("WAR"), json={"upid_a": "990202", "upid_b": "990201"})
    assert merged.json()["survivor"] == "990201"
    card = api.get("/api/league/upid/990201", headers=as_team("WAR")).json()
    assert "Zedd Qwerty" in card["aliases"] or "zedd qwerty" in card["aliases"]
    assert card["audit"][0]["action"] == "merge"
    assert api.post("/api/league/upid/990201/alias", headers=as_team("WAR"), json={"alias": "Z. Qwerty"}).status_code == 200
    assert api.get("/api/league/upid/queue", headers=as_team("WAR")).status_code == 200
    assert api.get("/api/league/upid/duplicates", headers=as_team("WAR")).status_code == 200


# ------------------------------------------------------------- the player rater

def test_the_rater_routes_hand_out_a_pair_and_take_an_answer(api, conn):
    upids = [r[0] for r in conn.execute("select upid from players where merged_into is null order by upid::bigint limit 30")]
    assert api.get("/api/league/rater", headers=as_team("CFL")).json()["pool"] is None
    body = {"pool_id": "route-rater", "label": "Keeper Draft", "upids": upids}
    assert api.post("/api/league/rater/admin/pool", json=body, headers=as_team("CFL")).status_code == 403
    assert api.post("/api/league/rater/admin/pool", json=body, headers=as_team("WAR")).json()["players"] == 30

    mine = api.get("/api/league/rater", headers=as_team("CFL")).json()
    assert mine["pool"]["label"] == "Keeper Draft" and mine["progress"]["answered"] == 0 and len(mine["pair"]) == 2
    first, second = (p["upid"] for p in mine["pair"])
    out = api.post("/api/league/rater/choice", json={"pool_id": "route-rater", "winner": second, "loser": first},
                   headers=as_team("CFL")).json()
    assert out["progress"]["answered"] == 1 and {p["upid"] for p in out["pair"]} != {first, second}
    a, b = (p["upid"] for p in out["pair"])
    assert api.post("/api/league/rater/skip", json={"pool_id": "route-rater", "a": a, "b": b},
                    headers=as_team("CFL")).json()["progress"]["skipped"] == 1

    assert api.get("/api/league/rater/admin/route-rater", headers=as_team("CFL")).status_code == 403
    board = api.get("/api/league/rater/admin/route-rater", headers=as_team("WAR")).json()
    assert {t["team"]: t["answered"] for t in board["teams"]}["CFL"] == 1
    assert api.post("/api/league/rater/admin/route-rater/invite", headers=as_team("WAR")).json()["queued"] == 12
    assert api.post("/api/league/rater/admin/route-rater/close", headers=as_team("WAR")).json()["closed"] is True
    assert api.get("/api/league/rater", headers=as_team("CFL")).json()["pool"] is None


# ------------------------------------------------------------- public rosters

def test_public_rosters_need_no_team_and_show_contracts_and_balances(api, conn):
    upid = conn.execute("select upid from players where merged_into is null and raw ->> '2wayplayer' is null order by upid::bigint limit 1").fetchone()[0]
    conn.execute("insert into contracts (upid, team_abbr, kind, tier, acquired_via) values (%s, 'WAR', 'keeper', 'VC-1', 'import')", (upid,))
    conn.execute("insert into roster_slots (upid, slot) values (%s, 'il') on conflict (upid) do update set slot = 'il'", (upid,))
    fund(conn, "WAR", 40)
    assert api.get("/api/league/public/rosters", headers={"X-API-Key": "wrong"}).status_code == 401
    out = api.get("/api/league/public/rosters", headers=AUTH).json()              # no team header: it is public
    mine = [p for p in out["players"] if p["upid"] == upid]
    assert len(mine) == 1 and mine[0]["team"] == "WAR" and mine[0]["tier"] == "VC-1" and mine[0]["tier_order"] == 3
    assert mine[0]["slot"] == "il" and mine[0]["team_name"]
    assert {b["team"]: b["wb"] for b in out["balances"]}["WAR"] == 40 and len(out["balances"]) == 12


# ------------------------------------------------------------- the rater admin routes

def test_the_rater_admin_routes_build_a_pool_and_load_it_into_a_draft(api, conn, monkeypatch):
    from draft import service as ds
    from league import rater

    did, pid = "dt-rater-route", "route-built"
    slots = [{"round": 1, "pick_in_round": n, "original_team": t, "team_abbr": t, "round_type": "vc"}
             for n, t in enumerate(("CFL", "DRO"), start=1)]
    ds.create_draft(conn, did, 2027, "keeper", slots, is_test=True)
    can = [r[0] for r in conn.execute("select upid from draft_pool(%s) where eligible order by upid::bigint limit 12", (did,))]
    owned, refused = can[3], can[7]                      # one gets a contract, one the draft is told to leave out
    conn.execute("insert into contracts (upid, team_abbr, kind, tier, acquired_via) values (%s, 'HAM', 'keeper', 'TC-1', 'import')", (owned,))
    ds.set_override(conn, did, refused, "exclude", "test", "WIZ")
    ranked = [{"upid": u, "name": f"Player {u}"} for u in can] + [{"upid": "no-such-upid", "name": "Nobody"}]
    monkeypatch.setattr(rater, "_ranked", lambda: ranked)
    free = [u for u in can if u not in (owned, refused)]

    def counts():
        return conn.execute("select (select count(*) from rater_pools), (select count(*) from rater_players), "
                            "(select count(*) from draft_rankings where draft_id = %s)", (did,)).fetchone()

    before = counts()
    preview = {"top": 6, "draft_id": did}
    for path, body in (("preview", preview), ("pool", {**preview, "pool_id": pid, "label": "x"}), (f"{pid}/apply", {"draft_id": did})):
        assert api.post(f"/api/league/rater/admin/{path}", json=body, headers=as_team("CFL")).status_code == 403, path
    assert api.get("/api/league/rater/admin/pools", headers=as_team("CFL")).status_code == 403

    seen = api.post("/api/league/rater/admin/preview", json=preview, headers=as_team("WAR")).json()
    assert [p["upid"] for p in seen["players"]] == free[:6] and seen["count"] == 6
    assert counts() == before                                                        # the preview writes nothing
    no_draft = api.post("/api/league/rater/admin/preview", json={"top": 50}, headers=as_team("WAR")).json()
    assert [p["upid"] for p in no_draft["players"]] == [u for u in can if u != owned]   # on no team; nobody unknown
    assert api.post("/api/league/rater/admin/preview", json={"draft_id": "nope"}, headers=as_team("WAR")).status_code == 400

    made = api.post("/api/league/rater/admin/pool", json={**preview, "pool_id": pid, "label": "Keeper Draft", "target": 15},
                    headers=as_team("WAR")).json()
    assert made == {"pool_id": pid, "players": 6}
    listed = api.get("/api/league/rater/admin/pools", headers=as_team("WAR")).json()["pools"]
    assert [(p["pool_id"], p["players"], p["target"]) for p in listed if p["pool_id"] == pid] == [(pid, 6, 15)]

    for team in ("CFL", "DRO", "HAM"):                                                # the league moves free[2] above free[1]
        rater.choose(conn, pid, team, free[2], free[1])
    order = [r["upid"] for r in api.get(f"/api/league/rater/admin/{pid}", headers=as_team("WAR")).json()["ranking"]]
    assert sorted(order) == sorted(free[:6]) and order.index(free[2]) < order.index(free[1])
    conn.execute("insert into contracts (upid, team_abbr, kind, tier, acquired_via) values (%s, 'HAM', 'keeper', 'TC-1', 'import')", (free[4],))
    want = [u for u in order if u != free[4]] + free[6:]                              # rated first, then the rest of the file

    dry = api.post(f"/api/league/rater/admin/{pid}/apply", json={"draft_id": did}, headers=as_team("WAR")).json()
    assert (dry["matched"], dry["unmatched"], dry["saved"], dry["rated"], dry["rows"]) == (len(want), [], False, 5, len(want))
    assert counts()[2] == 0                                                           # dry run is the default
    done = api.post(f"/api/league/rater/admin/{pid}/apply", json={"draft_id": did, "dry_run": False}, headers=as_team("WAR")).json()
    assert done["saved"] is True
    saved = [r[0] for r in conn.execute("select upid from draft_rankings where draft_id = %s order by rank", (did,))]
    assert saved == want and not {owned, refused, free[4], "no-such-upid"} & set(saved)
    assert api.post(f"/api/league/rater/admin/{pid}/apply", json={"draft_id": "nope"}, headers=as_team("WAR")).status_code == 400
    assert api.post("/api/league/rater/admin/nope/apply", json={"draft_id": did}, headers=as_team("WAR")).status_code == 400
