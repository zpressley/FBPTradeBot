"""The outbox sender's decisions (league/notify.py): what is due, what it says, and the retry rule.
No Discord. Needs the local Postgres via DATABASE_URL; every test rolls back.
"""

from datetime import timedelta

from psycopg.types.json import Jsonb

from league import notify
from tests.league.test_actions import utc

NOW = utc(2027, 5, 11)
RULE = {"rule_change_id": 1, "label": "SP maximum, 2027", "old_value": 8, "new_value": 7, "reason": "More relievers"}
ILLEGAL = {"season": 2027, "rule": "sp_max", "detail": "9 SP, max 8", "due_at": "2027-05-17T00:00:00-04:00"}


def queue(conn, kind, team, payload):
    return conn.execute("insert into notifications (kind, team_abbr, payload) values (%s, %s, %s) returning id",
                        (kind, team, Jsonb(payload))).fetchone()[0]


def test_due_rows_carry_the_discord_id_and_the_text(conn):
    conn.execute("update teams set discord_id = '111' where abbr = 'WAR'")
    a = queue(conn, "rule_change", "WAR", RULE)
    b = queue(conn, "roster_illegal", "WAR", ILLEGAL)
    queue(conn, "pick_made", None, {"draft_id": "d", "picks": []})  # the draft channel's: no template, never sent
    rows = notify.due(conn, NOW)
    assert [(r["id"], r["team"], r["discord_id"]) for r in rows] == [(a, "WAR", "111"), (b, "WAR", "111")]
    assert "SP maximum, 2027 is now **7** (was 8)" in rows[0]["text"] and "More relievers" in rows[0]["text"]
    assert "9 SP, max 8" in rows[1]["text"]
    assert "until Monday, May 17 at 12:00 AM ET" in rows[1]["text"]
    assert rows[1]["text"].endswith("/dashboard.html")


def test_a_sent_row_is_not_sent_again(conn):
    a = queue(conn, "rule_change", "WAR", RULE)
    notify.mark_sent(conn, a, NOW)
    assert notify.due(conn, NOW) == []


def test_a_failure_backs_off_and_gives_up_after_five(conn):
    a = queue(conn, "rule_change", "WAR", RULE)
    assert notify.mark_failed(conn, a, "Cannot send messages to this user", NOW) is False
    assert notify.due(conn, NOW + timedelta(minutes=1)) == []        # first retry is two minutes out
    assert [r["id"] for r in notify.due(conn, NOW + timedelta(minutes=2))] == [a]
    for _ in range(3):
        assert notify.mark_failed(conn, a, "x", NOW) is False
    assert notify.mark_failed(conn, a, "x", NOW) is True             # the fifth: tell the admins
    assert notify.due(conn, NOW + timedelta(days=30)) == []
    attempts, err = conn.execute("select attempts, last_error from notifications where id = %s", (a,)).fetchone()
    assert (attempts, err) == (5, "x")


def test_the_debut_fee_notice_says_what_is_owed_and_by_when(conn):
    fee = {"upid": "1", "season": 2027, "player": "Bo Davidson", "debut": "2027-06-01", "deadline": "2027-06-08",
           "fee": 5, "september_exempt": False}
    queue(conn, "debut_fee_due", "WAR", fee)
    queue(conn, "debut_fee_due", "WAR", {**fee, "debut": "2027-09-03", "deadline": "2027-09-10", "september_exempt": True})
    owed, exempt = [r["text"] for r in notify.due(conn, NOW)]
    assert "Bo Davidson made his MLB debut** on Tuesday, June 1." in owed
    assert "a $5 debut fee is due by Tuesday, June 8" in owed and "voided" in owed
    assert "there is no debut fee" in exempt and "$5" not in exempt


def test_the_graduation_notice_lists_the_limits_he_is_over(conn):
    payload = {"upid": "1", "season": 2027, "player": "Colson Montgomery",
               "over": ["152 PA (limit 130)", "age 26 (limit 26)"]}
    queue(conn, "graduation_eligible", "WAR", payload)
    assert notify.due(conn, NOW) == []                      # written, not switched on yet
    text = notify._graduation_eligible(payload)
    assert "Colson Montgomery is over the prospect limits**: 152 PA (limit 130), age 26 (limit 26)." in text


def test_trade_rows_have_text_a_link_and_the_right_destination(conn):
    conn.execute("update teams set discord_id = '111' where abbr = 'WAR'")
    queue(conn, "trade_offer", "WAR", {"trade_id": "T27-0001", "from_team": "CFL"})
    queue(conn, "trade_withdrawn", "WAR", {"trade_id": "T27-0001", "reason": "Player X is on DRO now.", "auto": True})
    queue(conn, "trade_admin_card", None, {"trade_id": "T27-0001", "audience": "admins"})
    queue(conn, "trade_post", None, {"trade_id": "T27-0001", "channel": "trades", "text": "CFL receives: ..."})
    offer, gone, card, post = notify.due(conn, NOW)
    assert offer["channel"] is None and offer["discord_id"] == "111"
    assert "New trade offer from CFL" in offer["text"] and offer["text"].endswith("/trade.html?offer=T27-0001")
    assert "withdrawn automatically" in gone["text"] and "Player X is on DRO now." in gone["text"]
    assert card["channel"] == "trade_admins" and card["team"] is None and "waits on an admin" in card["text"]
    assert post["channel"] == "trades" and post["text"] == "CFL receives: ..."


def test_every_trade_notification_the_service_queues_has_a_template():
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "trades" / "service.py").read_text(encoding="utf-8")
    kinds = set(re.findall(r'_(?:dm|notify)\(conn, (?:\w+, )?"(trade_[a-z_]+)"', source))
    assert kinds and kinds <= set(notify.TEMPLATES), kinds - set(notify.TEMPLATES)


def test_draft_dms_point_at_the_room_and_stale_ones_are_dropped(conn):
    conn.execute("update teams set discord_id = '111' where abbr = 'WAR'")
    clock = {"draft_id": "keeper-2027", "overall": 27, "label": "3.03", "round": 3, "pick_in_round": 3, "via": "TBB",
             "run_size": 2, "tag": "2 Time", "clock_seconds": 180}
    conn.execute("insert into notifications (kind, team_abbr, payload, created_at) values ('on_clock', 'WAR', %s, %s)", (Jsonb(clock), NOW))
    conn.execute("insert into notifications (kind, team_abbr, payload, created_at) values ('warning', 'WAR', %s, %s)",
                 (Jsonb({"draft_id": "keeper-2027", "overall": 27, "label": "3.03", "seconds_left": 60}), NOW))
    conn.execute("insert into notifications (kind, team_abbr, payload, created_at) values ('admin_alert', null, %s, %s)",
                 (Jsonb({"draft_id": "keeper-2027", "audience": "admins", "message": "No autopick for WAR at 3.03"}), NOW))
    on, warn, alert = notify.due(conn, NOW + timedelta(seconds=5))
    assert "You're on the clock**, pick 3.03 (via TBB). 3:00 to pick. You have 2 picks in a row (2 Time)." in on["text"]
    assert on["text"].endswith("/draft-room.html?draft=keeper-2027") and on["channel"] is None
    assert "60 seconds left" in warn["text"]
    assert alert["channel"] == "admin_log" and "needs an admin" in alert["text"]
    late = notify.due(conn, NOW + timedelta(minutes=11))               # the clock DMs are no longer true; the alert still is
    assert [r["channel"] for r in late] == ["admin_log"]
