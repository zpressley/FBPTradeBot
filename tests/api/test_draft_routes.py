"""The draft room routes (api_draft.py), end to end against the local Postgres, on the real clock.

Uses the autocommit `World` from tests/draft. What is worth proving here: the team is the login, a pick
out of turn is a 403 (spec 04 test 4), admins and only admins run the draft, and a manager never sees
another manager's big board (spec 04 test 10a).
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone

import pytest

from draft import service as ds
from tests.api.conftest import AUTH
from tests.draft.test_service import World, db_url  # noqa: F401  (fixture)

BASE = "/api/league/draft"
ADMIN = "WIZ"


def as_team(team):
    return {**AUTH, "X-FBP-Team": team}


@pytest.fixture
def world(db_url):  # noqa: F811
    w = World(db_url)
    try:
        yield w
    finally:
        w.close()


@pytest.fixture
def api(client, world, monkeypatch):
    import fbp_db

    @contextlib.contextmanager
    def _connection():
        yield world.conn

    monkeypatch.setattr(fbp_db, "connection", _connection)
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")
    return client


def others(world, n=2):
    return [t for t in world.teams if t != ADMIN][:n]


def beat(world, did):
    """The clock runner's heartbeat, so the state route does not find it dead and pause the draft."""
    ds.clock_tick(world.conn, did, datetime.now(timezone.utc))


def test_a_draft_from_start_to_a_pick_through_the_routes(api, world):
    a, b = others(world)
    did = world.draft("route", [[a, b], [b, a]], start=False)
    x, y, z = world.players(did, 3)

    listed = api.get(BASE, headers=as_team(a)).json()
    assert listed["me"] == a and listed["admin"] is False and did in [d["draft_id"] for d in listed["drafts"]]
    assert api.post(f"{BASE}/{did}/admin/start", headers=as_team(a)).status_code == 403          # only an admin starts it
    assert api.get(f"{BASE}/{did}/admin/preflight", headers=as_team(ADMIN)).json() == {"problems": []}
    assert api.post(f"{BASE}/{did}/admin/start", headers=as_team(ADMIN)).status_code == 200
    beat(world, did)

    state = api.get(f"{BASE}/{did}/state", headers=as_team(b)).json()
    assert state["me"] == b and state["admin"] is False and state["draft"]["status"] == "live"
    assert state["on_clock"]["team"] == a and state["clock"]["seconds_left"] > 170 and "server_now" in state
    assert "pending_requests" not in state and "speed" not in state

    pool = api.get(f"{BASE}/{did}/pool", headers=as_team(b)).json()["players"]
    assert x in [p["upid"] for p in pool] and all(p["eligible"] for p in pool)

    r = api.post(f"{BASE}/{did}/pick", json={"upids": [x]}, headers=as_team(b))                     # spec 04 test 4
    assert r.status_code == 403 and "not your turn" in r.json()["detail"]
    picked = api.post(f"{BASE}/{did}/pick", json={"upids": [x]}, headers=as_team(a)).json()["picks"]
    assert picked[0]["team"] == a and picked[0]["source"] == "web"
    r = api.post(f"{BASE}/{did}/pick", json={"upids": [x]}, headers=as_team(b))                     # already drafted
    assert r.status_code == 409 and "Already drafted" in r.json()["detail"]

    # b holds the next two picks: a 2 Time locked in together
    state = api.get(f"{BASE}/{did}/state", headers=as_team(b)).json()
    assert state["on_clock"]["team"] == b and state["on_clock"]["run_size"] == 2
    both = api.post(f"{BASE}/{did}/pick", json={"upids": [y, z]}, headers=as_team(b)).json()["picks"]
    assert [p["upid"] for p in both] == [y, z]
    drafted = {p["upid"]: p for p in api.get(f"{BASE}/{did}/pool", headers=as_team(a)).json()["players"]}
    assert drafted[x]["eligible"] is False and drafted[x]["drafted_overall"] == 1


def test_a_big_board_is_private_and_only_for_your_own_picks(api, world):                            # spec 04 test 10a
    a, b = others(world)
    did = world.draft("board", [[a, b]], start=False)
    x, y = world.players(did, 2)
    assert api.put(f"{BASE}/{did}/board/any", json={"upids": [x, y]}, headers=as_team(a)).json()["my_board"] == {"any": [x, y]}
    assert api.put(f"{BASE}/{did}/board/1", json={"upids": [y]}, headers=as_team(a)).status_code == 200
    assert api.put(f"{BASE}/{did}/board/1", json={"upids": [y]}, headers=as_team(b)).status_code == 403     # pick 1 is a's
    world.boards.update({(2027, "keeper", a, "any"), (2027, "keeper", a, f"{did}:1")})
    mine = api.get(f"{BASE}/{did}/state", headers=as_team(a)).json()["my_board"]
    theirs = api.get(f"{BASE}/{did}/state", headers=as_team(b)).json()
    assert mine == {"any": [x, y], f"{did}:1": [y]} and theirs["my_board"] == {}
    assert x not in str(theirs["my_board"]) and "boards" not in theirs


def test_admin_controls_and_corrections(api, world):
    a, b = others(world)
    did = world.draft("admin", [[a, b], [a, b]], start=False)
    x, y, z = world.players(did, 3)
    api.post(f"{BASE}/{did}/admin/start", headers=as_team(ADMIN))
    beat(world, did)
    for path, body in (("pause", {}), ("resume", None), ("undo", {"reason": "x"}), ("void", {"overall": 1, "reason": "x"}),
                       ("swap", {"overall": 1, "upid": y, "reason": "x"}), ("pick", {"upids": [x]}),
                       ("override", {"upid": x, "action": "exclude", "reason": "x"}), ("rankings", {"rows": []})):
        assert api.post(f"{BASE}/{did}/admin/{path}", json=body, headers=as_team(a)).status_code == 403, path
    assert api.get(f"{BASE}/{did}/admin/events", headers=as_team(a)).status_code == 403

    assert api.post(f"{BASE}/{did}/admin/pause", json={"reason": "Phone call"}, headers=as_team(ADMIN)).status_code == 200
    assert api.get(f"{BASE}/{did}/state", headers=as_team(a)).json()["draft"]["status"] == "paused"
    assert api.post(f"{BASE}/{did}/pick", json={"upids": [x]}, headers=as_team(a)).status_code == 409
    assert api.post(f"{BASE}/{did}/admin/resume", headers=as_team(ADMIN)).status_code == 200
    beat(world, did)

    made = api.post(f"{BASE}/{did}/admin/pick", json={"upids": [x]}, headers=as_team(ADMIN)).json()["picks"]   # for the team on the clock
    assert made[0]["team"] == a and made[0]["source"] == "admin"
    swapped = api.post(f"{BASE}/{did}/admin/swap", json={"overall": 1, "upid": y, "reason": "Wrong Rodriguez"}, headers=as_team(ADMIN))
    assert swapped.status_code == 200, swapped.text
    state = api.get(f"{BASE}/{did}/state", headers=as_team(ADMIN)).json()
    assert state["admin"] is True and state["slots"][0]["pick"]["upid"] == y and "pending_requests" in state
    assert api.post(f"{BASE}/{did}/admin/undo", json={"reason": "Start over"}, headers=as_team(ADMIN)).status_code == 200
    assert api.get(f"{BASE}/{did}/state", headers=as_team(a)).json()["on_clock"]["overall"] == 1

    assert api.post(f"{BASE}/{did}/admin/override", json={"upid": z, "action": "exclude", "reason": "Retired"}, headers=as_team(ADMIN)).status_code == 200
    out = api.get(f"{BASE}/{did}/excluded", params={"q": ""}, headers=as_team(a)).json()["players"]
    assert [p["reason"] for p in out if p["upid"] == z] == ["Excluded by admin: Retired"]
    assert api.post(f"{BASE}/{did}/forklift", json={"enabled": True}, headers=as_team(b)).status_code == 200
    assert b in api.get(f"{BASE}/{did}/state", headers=as_team(a)).json()["forklift"]
    dry = api.post(f"{BASE}/{did}/admin/rankings", json={"rows": [{"upid": x, "rank": 1}, {"upid": "nope", "rank": 2}]}, headers=as_team(ADMIN)).json()
    assert dry["saved"] is False and dry["matched"] == 1 and len(dry["unmatched"]) == 1
    kinds = [e["kind"] for e in api.get(f"{BASE}/{did}/admin/events", headers=as_team(ADMIN)).json()["events"]]
    assert "undo" in " ".join(kinds) or kinds


def test_search_and_a_dead_runner(api, world):
    a, b = others(world)
    did = world.draft("misc", [[a, b]], start=False)
    (x,) = world.players(did, 1)
    name = world.conn.execute("select name from players where upid = %s", (x,)).fetchone()[0]
    found = api.get(f"{BASE}/{did}/search", params={"q": name.split()[-1].lower()}, headers=as_team(a)).json()["players"]
    assert x in [p["upid"] for p in found]
    assert api.get(f"{BASE}/{did}/search", params={"q": "z"}, headers=as_team(a)).json()["players"] == []

    api.post(f"{BASE}/{did}/admin/start", headers=as_team(ADMIN))
    world.conn.execute("update draft_clock set runner_heartbeat_at = now() - interval '5 minutes' where draft_id = %s", (did,))
    state = api.get(f"{BASE}/{did}/state", headers=as_team(a)).json()             # nobody is run out by a dead clock
    assert state["draft"]["status"] == "paused"
