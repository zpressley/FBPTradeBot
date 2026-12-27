"""The trade portal routes (api_trades.py), end to end against the local Postgres.

These use the autocommit `World` from tests/trades (real commits, cleaned up afterwards), because the thing
worth proving here is what survives a request: the team comes from the login, a non-admin gets a 403
(spec 05 test 9) and an automatic withdrawal stays committed behind its 409.
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone

import pytest

from tests.api.conftest import AUTH
from tests.trades.test_service import A, ADMIN, B, C, World, db_url  # noqa: F401  (fixture)

BASE = "/api/league/trades"


def as_team(team):
    return {**AUTH, "X-FBP-Team": team}


def _date_for_cleanup(url):
    """World.cleanup finds its trades by a February 2027 created_at; these were made on the real clock."""
    import psycopg

    with psycopg.connect(url, autocommit=True) as c:
        c.execute("""update trades_live set created_at = '2027-02-02'
                      where trade_id in (select trade_id from trade_items where upid like 'trade-test-%')""")


@pytest.fixture
def w(db_url):  # noqa: F811
    _date_for_cleanup(db_url)
    world = World(db_url)
    now = datetime.now(timezone.utc)
    for name in ("TRADE", "KAP"):          # the routes use the real clock
        world.window(name, now - timedelta(days=1), now + timedelta(days=1))
    make = world.player

    def player(*args, **kwargs):           # World dates contracts in February 2027; the real clock is earlier
        upid = make(*args, **kwargs)
        world.conn.execute("update contracts set valid_from = %s where upid = %s", (now - timedelta(days=2), upid))
        return upid

    world.player = player
    try:
        yield world
    finally:
        _date_for_cleanup(db_url)
        world.close()


@pytest.fixture
def api(client, w, monkeypatch):
    import fbp_db

    @contextlib.contextmanager
    def _connection():
        yield w.conn

    monkeypatch.setattr(fbp_db, "connection", _connection)
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")
    return client


def offer(w, *items, note=None):
    return {"teams": sorted({i["from_team"] for i in items} | {i["to_team"] for i in items}),
            "items": list(items), "note": note}


def send(api, w, team, *items, note=None):
    r = api.post(BASE, json=offer(w, *items, note=note), headers=as_team(team))
    assert r.status_code == 200, r.text
    return r.json()["trade_id"]


def test_flag_off_is_503_and_no_login_is_401(client, monkeypatch):
    monkeypatch.delenv("FBP_LEAGUE_DB", raising=False)
    assert client.get(BASE, headers=as_team(A)).status_code == 503
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")
    assert client.get(BASE, headers=AUTH).status_code == 401
    assert client.get(BASE, headers={"X-FBP-Team": A}).status_code == 401


def test_one_for_one_from_builder_to_approved(api, w):
    a, b = w.player(A), w.player(B)
    data = api.get(f"{BASE}/builder", headers=as_team(A)).json()
    assert data["me"] == A and data["windows"] == {"trade": True, "picks": True}
    mine = next(t for t in data["teams"] if t["team"] == A)
    assert a in [p["upid"] for p in mine["players"]] and mine["picks"]

    body = offer(w, w.P(a, A, B), w.P(b, B, A), note="Fair deal")
    pre = api.post(f"{BASE}/preview", json=body, headers=as_team(A)).json()
    assert pre["blocks"] == [] and {t["team"] for t in pre["teams"]} == {A, B}

    tid = send(api, w, A, w.P(a, A, B), w.P(b, B, A), note="Fair deal")
    inbox = api.get(BASE, params={"box": "inbox"}, headers=as_team(B)).json()["trades"]
    assert [c["trade"]["trade_id"] for c in inbox] == [tid]
    assert inbox[0]["thread"][0]["body"] == "Fair deal" and inbox[0]["preview"]["blocks"] == []
    assert [c["trade"]["trade_id"] for c in api.get(BASE, params={"box": "sent"}, headers=as_team(A)).json()["trades"]] == [tid]

    assert api.post(f"{BASE}/{tid}/accept", headers=as_team(B)).json()["status"] == "accepted"
    queue = api.get(f"{BASE}/admin/queue", headers=as_team(ADMIN)).json()["queue"]
    assert tid in [q["trade"]["trade_id"] for q in queue]
    assert api.post(f"{BASE}/admin/{tid}/approve", headers=as_team(ADMIN)).json()["status"] == "approved"
    assert w.owner(a) == B and w.owner(b) == A
    history = api.get(BASE, params={"box": "history"}, headers=as_team(A)).json()["trades"]
    assert history[0]["trade"]["status"] == "approved" and history[0]["preview"] is None


def test_the_sender_is_the_login_not_the_body(api, w):
    a, b = w.player(A), w.player(B)
    body = {**offer(w, w.P(a, A, B), w.P(b, B, A)), "created_by": B, "team": B}
    tid = api.post(BASE, json=body, headers=as_team(A)).json()["trade_id"]
    assert api.get(f"{BASE}/{tid}", headers=as_team(A)).json()["trade"]["created_by"] == A
    r = api.post(BASE, json=offer(w, w.P(a, A, B), w.P(b, B, A)), headers=as_team(C))    # C is not in it
    assert r.status_code == 400 and r.json()["detail"]["issues"]


def test_a_non_admin_cannot_approve_or_see_the_queue(api, w):          # spec 05 test 9
    a, b = w.player(A), w.player(B)
    tid = send(api, w, A, w.P(a, A, B), w.P(b, B, A))
    api.post(f"{BASE}/{tid}/accept", headers=as_team(B))
    for team in (A, B, C):
        assert api.post(f"{BASE}/admin/{tid}/approve", headers=as_team(team)).status_code == 403
        assert api.get(f"{BASE}/admin/queue", headers=as_team(team)).status_code == 403
        assert api.post(f"{BASE}/admin/{tid}/reject", json={"reason": "no"}, headers=as_team(team)).status_code == 403
        assert api.post(f"{BASE}/admin/{tid}/void", json={"reason": "no"}, headers=as_team(team)).status_code == 403
    assert w.status(tid) == "accepted" and w.owner(a) == A


def test_only_parties_and_admins_can_read_a_trade(api, w):
    a, b = w.player(A), w.player(B)
    tid = send(api, w, A, w.P(a, A, B), w.P(b, B, A))
    assert api.get(f"{BASE}/{tid}", headers=as_team(C)).status_code == 403
    assert api.post(f"{BASE}/{tid}/comment", json={"body": "hi"}, headers=as_team(C)).status_code == 403
    assert api.get(f"{BASE}/{tid}", headers=as_team(ADMIN)).status_code == 200
    assert api.get(f"{BASE}/T27-9999", headers=as_team(A)).status_code == 404


def test_a_conflict_answers_409_and_the_withdrawal_stays(api, w):       # spec 05 test 2, through HTTP
    a, b, b2 = w.player(A), w.player(B), w.player(B)
    first = send(api, w, A, w.P(a, A, B), w.P(b, B, A))
    other = w.player(C)
    rival = send(api, w, A, w.P(a, A, C), w.P(other, C, A))
    api.post(f"{BASE}/{rival}/accept", headers=as_team(C))
    assert api.post(f"{BASE}/admin/{rival}/approve", headers=as_team(ADMIN)).status_code == 200
    r = api.post(f"{BASE}/{first}/accept", headers=as_team(B))
    assert r.status_code == 409 and "withdrawn" in r.json()["detail"]["message"]
    assert w.status(first) == "withdrawn"
    card = api.get(f"{BASE}/{first}", headers=as_team(B)).json()
    assert card["thread"][-1]["kind"] == "system" and card["thread"][-1]["team_abbr"] is None


def test_reject_withdraw_counter_and_comment(api, w):
    a, b, b2 = w.player(A), w.player(B), w.player(B)
    tid = send(api, w, A, w.P(a, A, B), w.P(b, B, A))
    assert api.post(f"{BASE}/{tid}/reject", json={"reason": " "}, headers=as_team(B)).status_code == 400
    assert api.post(f"{BASE}/{tid}/withdraw", headers=as_team(B)).status_code == 403
    thread = api.post(f"{BASE}/{tid}/comment", json={"body": "Add a pick?"}, headers=as_team(B)).json()["thread"]
    assert thread[-1]["body"] == "Add a pick?"

    r = api.post(f"{BASE}/{tid}/counter", json=offer(w, w.P(a, A, B), w.P(b2, B, A), note="This one instead"), headers=as_team(B))
    assert r.status_code == 200, r.text
    new = r.json()["trade_id"]
    assert w.status(tid) == "countered"
    card = api.get(f"{BASE}/{new}", headers=as_team(A)).json()
    assert card["trade"]["countered_from"] == tid and "Add a pick?" in [c["body"] for c in card["thread"]]
    assert api.post(f"{BASE}/{new}/reject", json={"reason": "Too much"}, headers=as_team(A)).json()["status"] == "rejected"

    again = send(api, w, A, w.P(a, A, B), w.P(b, B, A))
    assert api.post(f"{BASE}/{again}/withdraw", headers=as_team(A)).json()["status"] == "withdrawn"


def test_admin_reject_manual_entry_and_void(api, w):                    # spec 05 test 13, through HTTP
    a, b = w.player(A), w.player(B)
    tid = send(api, w, A, w.P(a, A, B), w.P(b, B, A))
    api.post(f"{BASE}/{tid}/accept", headers=as_team(B))
    assert api.post(f"{BASE}/admin/{tid}/reject", json={"reason": "Lopsided"}, headers=as_team(ADMIN)).json()["status"] == "rejected"

    draft = offer(w, w.P(a, A, B), w.P(b, B, A))
    assert api.post(f"{BASE}/preview", json=draft, headers=as_team(ADMIN)).json()["blocks"] == []    # an admin, for other teams
    assert api.post(f"{BASE}/preview", json=draft, headers=as_team(C)).status_code == 403             # anyone else: no
    spare = w.player(A)
    body = {**draft, "team_drops": [{"team": A, "upid": spare}]}
    assert api.post(f"{BASE}", json=body, headers=as_team(B)).status_code == 200                      # ignored on a normal offer
    assert w.owner(spare) == A and w.conn.execute("select count(*) from trade_drops where upid = %s", (spare,)).fetchone()[0] == 0
    body = {**offer(w, w.P(a, A, B), w.P(b, B, A), note="Agreed in Discord"), "client_token": "route-test-1"}
    r = api.post(f"{BASE}/admin/manual", json=body, headers=as_team(ADMIN))
    assert r.status_code == 200, r.text
    manual = r.json()["trade_id"]
    assert w.owner(a) == B and r.json()["already_entered"] is False
    assert api.post(f"{BASE}/admin/manual", json=body, headers=as_team(ADMIN)).json()["already_entered"] is True
    assert api.post(f"{BASE}/admin/manual", json=body, headers=as_team(A)).status_code == 403
    assert api.post(f"{BASE}/admin/{manual}/void", json={"reason": "Injury"}, headers=as_team(ADMIN)).json()["status"] == "voided"
    assert w.owner(a) == A and w.owner(b) == B


def test_the_public_list_is_done_deals_only(api, w):
    """Approved and voided trades for anyone; never an open, refused or countered offer, a comment or a note."""
    a, b, a2, b2, a3, b3, a4, b4, a5, b5 = (w.player(t) for t in (A, B) * 5)
    spare = w.player(B)

    def deal(x, y, note, drops=None):
        tid = send(api, w, A, w.P(x, A, B), w.P(y, B, A), note=note)
        assert api.post(f"{BASE}/{tid}/accept", json={"drops": drops or []}, headers=as_team(B)).status_code == 200
        return tid

    approved = deal(a, b, "SECRET approved note", drops=[spare])
    api.post(f"{BASE}/{approved}/comment", json={"body": "SECRET comment"}, headers=as_team(A))
    assert api.post(f"{BASE}/admin/{approved}/approve", headers=as_team(ADMIN)).status_code == 200
    voided = deal(a2, b2, "SECRET voided note")
    api.post(f"{BASE}/admin/{voided}/approve", headers=as_team(ADMIN))
    assert api.post(f"{BASE}/admin/{voided}/void", json={"reason": "SECRET reason"}, headers=as_team(ADMIN)).status_code == 200
    accepted = deal(a3, b3, "SECRET accepted note")
    pending = send(api, w, A, w.P(a4, A, B), w.P(b4, B, A), note="SECRET pending note")
    rejected = send(api, w, A, w.P(a5, A, B), w.P(b5, B, A))
    api.post(f"{BASE}/{rejected}/reject", json={"reason": "SECRET no"}, headers=as_team(B))
    withdrawn = send(api, w, A, w.P(a5, A, B), w.P(b5, B, A))
    api.post(f"{BASE}/{withdrawn}/withdraw", headers=as_team(A))
    countered = send(api, w, A, w.P(a5, A, B), w.P(b5, B, A))
    counter = api.post(f"{BASE}/{countered}/counter", json=offer(w, w.P(a5, A, B), w.P(b4, B, A)), headers=as_team(B)).json()["trade_id"]

    r = api.get(f"{BASE}/public", headers=AUTH)                # the API key alone: no team
    assert r.status_code == 200, r.text
    trades = r.json()["trades"]
    by_id = {t["trade_id"]: t for t in trades}
    assert not {accepted, pending, rejected, withdrawn, countered, counter} & set(by_id)
    assert all(t["status"] in ("approved", "voided") for t in trades)
    assert [t["approved_at"] for t in trades] == sorted((t["approved_at"] for t in trades), reverse=True)    # newest first
    assert by_id[voided]["status"] == "voided"
    card = by_id[approved]
    assert set(card) == {"trade_id", "season", "status", "teams", "created_at", "approved_at", "source",
                         "legacy_trade_id", "receives", "drops"}
    assert card["status"] == "approved" and card["teams"] == sorted([A, B]) and card["legacy_trade_id"] is None
    assert len(card["receives"][A]) == 1 and len(card["receives"][B]) == 1 and len(card["drops"][B]) == 1
    assert "SECRET" not in r.text and "preview" not in r.text and "thread" not in r.text


def test_the_public_list_needs_the_api_key_but_no_team(client, monkeypatch):
    monkeypatch.setenv("FBP_LEAGUE_DB", "1")
    assert client.get(f"{BASE}/public", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get(f"{BASE}/public").status_code == 401
    assert client.get(f"{BASE}/public", headers={"X-FBP-Team": A}).status_code == 401      # a team without the key
    assert client.get(f"{BASE}/public", headers=AUTH).status_code == 200
    monkeypatch.delenv("FBP_LEAGUE_DB", raising=False)
    assert client.get(f"{BASE}/public", headers=AUTH).status_code == 503


def test_an_imported_trade_shows_the_lines_posted_in_2026(api, w):
    from tests.trades.test_service import import_trade

    import_trade(w, "T27-9901", "WEB-TRADE-TEST")
    w.conn.execute("""update trades_live set raw = raw || '{"receives": {"%s": ["SP Old Line [TST] [TC 1]"], "%s": ["$5 WB via %s"]}}'::jsonb
                       where trade_id = 'T27-9901'""" % (A, B, A))
    card = next(t for t in api.get(f"{BASE}/public", headers=AUTH).json()["trades"] if t["trade_id"] == "T27-9901")
    assert card["source"] == "import" and card["legacy_trade_id"] == "WEB-TRADE-TEST"
    assert card["receives"] == {A: ["SP Old Line [TST] [TC 1]"], B: [f"$5 WB via {A}"]}
