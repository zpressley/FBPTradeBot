"""Spec 04 test 8: Discord is down for two minutes; the draft's notifications queue and arrive after.

No Discord here. `sender_pass` does what the cog's loop does (commands/notifications.py): ask
league.notify what is due, try each row, and report back with mark_sent or mark_failed. The draft rows
are queued by the draft service itself.
"""

from datetime import timedelta

import pytest

from draft import service as ds
from league import notify
from tests.draft.test_service import World, at, db_url  # noqa: F401  (fixture)

TICK = 5                                     # the cog's loop, in seconds
DURABLE = ("forklift_off", "add_request_decided", "admin_alert")


@pytest.fixture
def world(db_url):  # noqa: F811
    w = World(db_url)
    try:
        yield w
    finally:
        w.close()


def sender_pass(world, now, up, first_id, delivered):
    for row in notify.due(world.conn, now):
        if row["id"] <= first_id:
            continue                         # not this test's
        if up:
            delivered.append((row["id"], now, row["text"]))
            notify.mark_sent(world.conn, row["id"], now)
        else:
            notify.mark_failed(world.conn, row["id"], "Discord is down", now)


def run_sender(world, start_s, end_s, down, first_id, delivered):
    """A pass every TICK seconds from start_s to end_s; `down` = (from, to) seconds when every send fails."""
    for s in range(start_s, end_s, TICK):
        sender_pass(world, at(s), not (down[0] <= s < down[1]), first_id, delivered)


def rows(world, first_id):
    return {r[0]: {"kind": r[1], "attempts": r[2], "sent_at": r[3]} for r in world.conn.execute(
        "select id, kind, attempts, sent_at from notifications where id > %s and payload->>'draft_id' like 'dt-%%' and kind = any(%s)",
        (first_id, list(notify.TEMPLATES)))}         # the draft channel's kinds have no sender (there is no draft channel)


def test_discord_down_for_two_minutes_everything_queues_and_arrives_once(world):
    a, b = world.teams[:2]
    first = world.last_note()
    did = world.draft("outage", [[a, b], [a, b]])                       # started at 0: a on the clock, b on deck
    x, = world.players(did, 1)
    delivered = []
    down = (115, 235)                                                   # two minutes

    run_sender(world, 2, 115, down, first, delivered)                   # Discord is up: the first two DMs go out
    assert sorted(rows(world, first)[i]["kind"] for i, _, _ in delivered) == ["on_clock", "on_deck"]
    before = len(delivered)

    world.tick(did, 121)                                                # a's 60-second warning is queued...
    run_sender(world, 122, 130, down, first, delivered)                 # ...and its send fails
    ds.make_pick(world.conn, did, a, x, "web", a, at(130))              # b on the clock, a on deck
    ds._notify(world.conn, "forklift_off", did, {"message": "Forklift is off: your board ran out."}, at(130), team=a)
    ds._notify(world.conn, "add_request_decided", did, {"request_id": 1, "approved": True, "message": "He is in the pool."}, at(130), team=b)
    ds._alert(world.conn, did, "The draft needs a look.", at(130))
    run_sender(world, 132, 235, down, first, delivered)
    assert len(delivered) == before                                     # nothing got out while it was down
    queued = rows(world, first)
    waiting = {i: r for i, r in queued.items() if r["sent_at"] is None}
    assert sorted(r["kind"] for r in waiting.values()) == sorted(DURABLE + ("on_clock", "on_deck", "warning"))
    assert all(r["attempts"] == 1 for r in waiting.values())            # tried once, then waiting out the two-minute backoff

    run_sender(world, 237, 400, down, first, delivered)                 # Discord is back
    after = rows(world, first)
    late = [(after[i]["kind"], when) for i, when, _ in delivered[before:]]
    assert sorted(k for k, _ in late) == sorted(DURABLE + ("on_clock", "on_deck"))     # each retried and delivered...
    assert len({i for i, _, _ in delivered}) == len(delivered)                          # ...exactly once
    assert all(at(235) <= when <= at(260) for _, when in late)
    assert all(after[i]["sent_at"] is not None and after[i]["attempts"] == 1 for i, _, _ in delivered[before:])
    assert any("You're on the clock" in text for _, _, text in delivered[before:])
    # the 60-second warning would have arrived more than two minutes late: dropped, never sent
    warning, = [r for r in after.values() if r["kind"] == "warning"]
    assert warning["sent_at"] is None and warning["attempts"] == 1
    assert [r for r in notify.due(world.conn, at(100000)) if r["id"] > first] == []


def test_a_long_outage_drops_the_clock_dms_and_still_delivers_the_rest(world):
    """On the clock and on deck are only worth the length of a clock (notify.SHORT_LIVED). After that they are dropped, not sent late."""
    a, b = world.teams[:2]
    first = world.last_note()
    did = world.draft("long-outage", [[a, b]])
    ds._alert(world.conn, did, "The draft needs a look.", at(0))
    delivered = []
    minutes = max(notify.SHORT_LIVED.values()) + 1
    run_sender(world, 2, minutes * 60 + 600, (0, minutes * 60), first, delivered)
    after = rows(world, first)
    assert [after[i]["kind"] for i, _, _ in delivered] == ["admin_alert"]
    assert delivered[0][1] >= at(minutes * 60) and delivered[0][1] - at(minutes * 60) < timedelta(minutes=8)
    clock_dms = [r for r in after.values() if r["kind"] in ("on_clock", "on_deck")]
    assert len(clock_dms) == 2 and all(r["sent_at"] is None and 0 < r["attempts"] < notify.MAX_ATTEMPTS for r in clock_dms)
