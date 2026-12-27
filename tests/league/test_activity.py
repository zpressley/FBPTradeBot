"""Letting the database sleep (league/activity.py): the outbox flag, the cached public reads, and the
draft clock leaving the database alone when no draft is live. Needs the local Postgres; every test rolls back."""

from datetime import timedelta

from psycopg.types.json import Jsonb

from league import activity, notify
from tests.league.test_actions import utc

NOW = utc(2027, 5, 11)
RULE = {"rule_change_id": 1, "label": "SP maximum, 2027", "old_value": 8, "new_value": 7, "reason": "More relievers"}


def queue(conn, kind, team, payload, at=NOW):
    return conn.execute("insert into notifications (kind, team_abbr, payload, created_at) values (%s, %s, %s, %s) returning id",
                        (kind, team, Jsonb(payload), at)).fetchone()[0]


def test_the_outbox_flag_is_set_by_a_write_and_cleared_by_the_sender():
    activity.wrote()
    assert activity.outbox_pending()
    activity.outbox_claim()
    assert not activity.outbox_pending()
    activity.wrote()
    assert activity.outbox_pending()


def test_outstanding_counts_only_what_can_still_be_sent(conn):
    conn.execute("delete from notifications")
    assert notify.outstanding(conn, NOW) is False
    queue(conn, "pick_made", None, {"draft_id": "d"})                       # no template: never sent
    stale = queue(conn, "on_clock", "WAR", {"draft_id": "d"}, NOW - timedelta(minutes=30))
    assert notify.outstanding(conn, NOW) is False                           # a stale clock DM is not worth staying awake for
    a = queue(conn, "rule_change", "WAR", RULE)
    assert notify.outstanding(conn, NOW) is True
    notify.mark_failed(conn, a, "down", NOW)
    assert notify.due(conn, NOW) == [] and notify.outstanding(conn, NOW) is True     # waiting on its backoff still counts
    notify.mark_sent(conn, a, NOW)
    assert notify.outstanding(conn, NOW) is False and stale


def test_a_cached_read_is_reused_until_something_is_written():
    calls = []

    def read():
        calls.append(1)
        return len(calls)

    activity.wrote()
    assert activity.cached("k", 60, read) == 1 and activity.cached("k", 60, read) == 1
    activity.wrote()
    assert activity.cached("k", 60, read) == 2
    assert activity.cached("k", 0, read) == 3                               # past its time: read again


def test_the_draft_clock_does_not_tick_when_no_draft_is_live(conn):
    from draft import runner

    assert runner.any_live(conn) is False
    conn.execute("insert into drafts (draft_id, season, draft_type, status, is_test) values ('activity-live', 2097, 'keeper', 'live', true)")
    assert runner.any_live(conn) is True
