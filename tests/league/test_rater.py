"""The "would you rather" player rater (league/rater.py, migration 0018). Needs the local Postgres; every test rolls back."""

import random

import pytest

from league import rater
from league.actions import NotAdmin, RuleError

ADMIN, A, B = "WIZ", "CFL", "DRO"
POOL = "rater-test"


def pool(conn, n=40, target=20):
    upids = [r[0] for r in conn.execute("select upid from players where merged_into is null order by upid::bigint limit %s", (n,))]
    rater.create_pool(conn, POOL, 2027, "Test rater", upids, ADMIN, target=target)
    return upids


def test_only_an_admin_opens_a_rater_and_the_seed_is_the_starting_order(conn):
    with pytest.raises(NotAdmin):
        rater.create_pool(conn, POOL, 2027, "x", ["1", "2"], A)
    upids = pool(conn)
    assert [r["upid"] for r in rater.ranking(conn, POOL)] == upids
    assert rater.open_pool(conn)["pool_id"] == POOL
    with pytest.raises(RuleError, match="already exists"):
        rater.create_pool(conn, POOL, 2027, "x", upids, ADMIN)


def test_a_result_carries_to_players_who_were_never_compared(conn):
    """X over Y and Y over B puts X above B, though nobody compared X with B."""
    upids = pool(conn)
    b, y, x = upids[10], upids[11], upids[12]               # seeded B, Y, X: the answers say the opposite
    for team in (A, B, "HAM", "JEP"):
        rater.choose(conn, POOL, team, x, y)
        rater.choose(conn, POOL, team, y, b)
    order = [r["upid"] for r in rater.ranking(conn, POOL)]
    assert order.index(x) < order.index(y) < order.index(b)
    untouched = [u for u in upids if u not in (x, y, b)]
    assert [u for u in order if u not in (x, y, b)] == untouched      # players nobody was asked about keep their order


def test_every_manager_gets_different_pairs_close_in_the_order(conn):
    upids = pool(conn)
    place = {u: n for n, u in enumerate(upids)}
    seen = set()
    for team in (A, B, "HAM"):
        for _ in range(5):
            first, second = rater.next_pair(conn, POOL, team)
            pair = tuple(sorted((first["upid"], second["upid"])))
            assert pair not in seen and abs(place[pair[0]] - place[pair[1]]) <= rater.WINDOW
            seen.add(pair)
            rater.choose(conn, POOL, team, first["upid"], second["upid"])   # agreeing with the seed keeps the order still
    assert {first["upid"] for first, _ in [rater.next_pair(conn, POOL, t) for t in (A, B)]} != set() and len(seen) == 15


def test_the_limit_a_repeat_a_skip_and_a_closed_rater(conn):
    upids = pool(conn, n=12, target=2)
    rater.choose(conn, POOL, A, upids[0], upids[1])
    with pytest.raises(RuleError, match="already answered"):
        rater.choose(conn, POOL, A, upids[1], upids[0])
    with pytest.raises(RuleError, match="not a pair"):
        rater.choose(conn, POOL, A, upids[0], "no-such-player")
    assert rater.choose(conn, POOL, A, None, (upids[2], upids[3])) == {"answered": 1, "skipped": 1, "target": 2, "limit": 6, "closed": False}
    for n in range(4, 9):
        rater.choose(conn, POOL, A, upids[n], upids[n + 1])
    assert rater.next_pair(conn, POOL, A) is None            # six answers is his limit (three times the target)
    with pytest.raises(RuleError, match="every question"):
        rater.choose(conn, POOL, A, upids[0], upids[5])
    rater.close_pool(conn, POOL, ADMIN)
    assert rater.next_pair(conn, POOL, B) is None and rater.open_pool(conn) is None
    with pytest.raises(RuleError, match="closed"):
        rater.choose(conn, POOL, B, upids[0], upids[1])


def test_twelve_managers_with_twenty_answers_pull_the_order_toward_what_they_think(conn):
    """The league agrees on an order that differs from the seed. After 240 answers the rater's order is closer
    to the league's than the seed was."""
    upids = pool(conn, n=120)
    rng = random.Random(7)
    truth = sorted(upids, key=lambda u: upids.index(u) + rng.gauss(0, 12))      # the seed, shuffled by about a round
    want = {u: n for n, u in enumerate(truth)}
    teams = [r[0] for r in conn.execute("select abbr from teams where active order by abbr")]

    def distance(order):
        return sum(abs(want[u] - n) for n, u in enumerate(order)) / len(order)

    before = distance(upids)
    for _ in range(20):
        for team in teams:
            first, second = (p["upid"] for p in rater.next_pair(conn, POOL, team))
            winner, loser = (first, second) if want[first] < want[second] else (second, first)
            rater.choose(conn, POOL, team, winner, loser)
    after = distance([r["upid"] for r in rater.ranking(conn, POOL)])
    assert after < before * 0.85, (before, after)


def test_invites_are_one_per_team_and_the_summary_is_for_admins(conn):
    pool(conn)
    assert rater.invite(conn, POOL, ADMIN)["queued"] == 12
    assert rater.invite(conn, POOL, ADMIN)["queued"] == 0
    with pytest.raises(NotAdmin):
        rater.summary(conn, POOL, A)
    out = rater.summary(conn, POOL, ADMIN)
    assert len(out["teams"]) == 12 and len(out["ranking"]) == 40
