"""The "would you rather" player rater (migration 0018).

Every manager answers a short run of head-to-head choices between two players in a draft's pool. Each
manager gets different pairs. The answers are combined into one order for the whole pool, and that order
becomes the draft's ranking. They are used for nothing else.

How the order is made. Every player starts with a rating set by his place in the ranking the pool was built
with (the seed), a few points apart. Each choice moves the two players' ratings, the winner up and the loser
down, by more when the result is a surprise. Because every player is on the same scale, a result carries:
if X beats Y and Y beats B, X ends up above B without anyone having compared them. The order is worked out
from the stored choices every time it is read, in the order they were made, so there is nothing to keep in step.

Twelve managers with twenty choices each is 240 answers. That is not enough to sort a few hundred players
from nothing, which is why the pool starts from a seed order and why the pairs are chosen where an answer
tells the most: two players who are close in the current order, favouring players who have been compared
least, and never a pair anyone has already been asked.
"""

from __future__ import annotations

import json
import zlib
from datetime import datetime, timezone
from pathlib import Path

from psycopg.rows import dict_row

from league.actions import RuleError, require_admin

SEED_GAP = 4          # rating points between neighbours in the seed order
K = 24                # the most one choice can move a rating
WINDOW = 8            # a pair is drawn from players within this many places of each other
MAX_EXTRA = 3         # a manager may answer up to this many times the target if he wants to keep going
RANKINGS_FILE = Path(__file__).resolve().parents[1] / "data" / "player_rankings.json"   # the seed order


def _all(conn, sql, params=()):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _one(conn, sql, params=()):
    rows = _all(conn, sql, params)
    return rows[0] if rows else None


def _pool(conn, pool_id):
    pool = _one(conn, "select * from rater_pools where pool_id = %s", (pool_id,))
    if not pool:
        raise RuleError(f"There is no player rater called {pool_id}.")
    return pool


def create_pool(conn, pool_id, season, label, upids, by, target=20):
    """Open a rater for `upids`, best first (that order is the seed). Admins only."""
    require_admin(conn, by)
    upids = [str(u) for u in upids]
    if len(set(upids)) != len(upids):
        raise RuleError("The pool lists a player twice.")
    if len(upids) < 2:
        raise RuleError("A rater needs at least two players.")
    with conn.transaction():
        if _one(conn, "select 1 as x from rater_pools where pool_id = %s", (pool_id,)):
            raise RuleError(f"A rater called {pool_id} already exists.")
        known = {r["upid"] for r in _all(conn, "select upid from players where upid = any(%s) and merged_into is null", (upids,))}
        missing = [u for u in upids if u not in known]
        if missing:
            raise RuleError(f"{len(missing)} player(s) in the pool are not in the player list: {', '.join(missing[:10])}.")
        conn.execute("insert into rater_pools (pool_id, season, label, target, created_by) values (%s, %s, %s, %s, %s)",
                     (pool_id, season, label, target, by))
        with conn.cursor() as cur:
            cur.executemany("insert into rater_players (pool_id, upid, seed_rank) values (%s, %s, %s)",
                            [(pool_id, u, n) for n, u in enumerate(upids, start=1)])
    return {"pool_id": pool_id, "players": len(upids)}


def _ranked():
    """data/player_rankings.json, best first: [{upid, name, ...}]."""
    return json.loads(RANKINGS_FILE.read_text(encoding="utf-8"))["players"]


def build_pool(conn, top=200, draft_id=None, include_owned=False, ranked=None):
    """The players a rater should ask about, best first: the best `top` players in the ranking file who are on
    no team (no open contract), the players likely to be drafted. With draft_id, only players that draft
    allows (its own rule: player type, overrides, ownership). Reads only. Returns [{upid, name}]."""
    ranked = _ranked() if ranked is None else ranked
    known = {r["upid"] for r in _all(conn, "select upid from players where merged_into is null")}
    owned = set() if include_owned else {r["upid"] for r in _all(conn, "select upid from contracts where valid_to is null")}
    if draft_id:
        if not _one(conn, "select 1 as x from drafts where draft_id = %s", (draft_id,)):
            raise RuleError(f"There is no draft called {draft_id}.")
        known &= {r["upid"] for r in _all(conn, "select upid from draft_pool(%s) where eligible", (draft_id,))}
    return [{"upid": r["upid"], "name": r["name"]} for r in ranked
            if r["upid"] in known and r["upid"] not in owned][:max(0, int(top))]


def apply_to_draft(conn, pool_id, draft_id, by, dry_run=False, ranked=None):
    """Make the rater's order the draft's ranking: the rated players first, in the rater's order, then the
    rest of the ranking file in its own order, leaving out anyone the draft does not allow. Replaces any
    ranking the draft already has. Admins only. Returns upload_rankings' answer plus {rated, rows}."""
    from draft import service as ds

    require_admin(conn, by)
    ranked = _ranked() if ranked is None else ranked
    rated_order = [r["upid"] for r in ranking(conn, pool_id)]
    if not _one(conn, "select 1 as x from drafts where draft_id = %s", (draft_id,)):
        raise RuleError(f"There is no draft called {draft_id}.")
    can = {r["upid"] for r in _all(conn, "select upid from draft_pool(%s) where eligible or drafted_overall is not null", (draft_id,))}
    order = [u for u in rated_order if u in can]
    rated = set(order)
    order += [r["upid"] for r in ranked if r["upid"] not in rated and r["upid"] in can]
    rows = [{"upid": u, "rank": n} for n, u in enumerate(order, start=1)]
    out = ds.upload_rankings(conn, draft_id, rows, source=f"rater:{pool_id}", dry_run=dry_run, actor=by)
    return {**out, "rated": len(rated), "rows": len(rows)}


def pools(conn, by):
    """For admins: every rater, the newest first."""
    require_admin(conn, by)
    return _all(conn, """select p.pool_id, p.label, p.season, p.target, p.created_at, p.closed_at,
                                (select count(*) from rater_players rp where rp.pool_id = p.pool_id) as players
                           from rater_pools p order by p.created_at desc, p.pool_id""")


def close_pool(conn, pool_id, by, now=None):
    require_admin(conn, by)
    _pool(conn, pool_id)
    conn.execute("update rater_pools set closed_at = coalesce(closed_at, %s) where pool_id = %s",
                 (now or datetime.now(timezone.utc), pool_id))


def open_pool(conn):
    """The rater managers are being asked to do now: the newest one that is not closed, or None."""
    return _one(conn, "select * from rater_pools where closed_at is null order by created_at desc, pool_id limit 1")


def _state(conn, pool_id):
    """(players by upid with rating and comparison count, every choice row) with the choices replayed."""
    players = {r["upid"]: {**r, "rating": 1500.0 - SEED_GAP * (r["seed_rank"] - 1), "compared": 0}
               for r in _all(conn, """select rp.upid, rp.seed_rank, p.name, p.positions, p.mlb_team, p.mlb_id, p.birth_date
                                        from rater_players rp join players p on p.upid = rp.upid
                                       where rp.pool_id = %s""", (pool_id,))}
    choices = _all(conn, "select team_abbr, winner, loser, first_upid, second_upid from rater_choices where pool_id = %s order by id",
                   (pool_id,))
    for c in choices:
        if c["winner"] is None:
            continue
        w, l = players[c["winner"]], players[c["loser"]]
        expected = 1 / (1 + 10 ** ((l["rating"] - w["rating"]) / 400))
        w["rating"] += K * (1 - expected)
        l["rating"] -= K * (1 - expected)
        w["compared"] += 1
        l["compared"] += 1
    return players, choices


def ranking(conn, pool_id):
    """The pool's order now, best first: [{rank, upid, name, rating, seed_rank, compared}]."""
    _pool(conn, pool_id)
    players, _ = _state(conn, pool_id)
    ordered = sorted(players.values(), key=lambda p: (-p["rating"], p["seed_rank"]))
    return [{"rank": n, "upid": p["upid"], "name": p["name"], "rating": round(p["rating"], 1),
             "seed_rank": p["seed_rank"], "compared": p["compared"]} for n, p in enumerate(ordered, start=1)]


def progress(conn, pool_id, team):
    pool = _pool(conn, pool_id)
    r = _one(conn, """select count(*) filter (where winner is not null) as answered, count(*) filter (where winner is null) as skipped
                        from rater_choices where pool_id = %s and team_abbr = %s""", (pool_id, team))
    return {"answered": r["answered"], "skipped": r["skipped"], "target": pool["target"],
            "limit": pool["target"] * MAX_EXTRA, "closed": pool["closed_at"] is not None}


def next_pair(conn, pool_id, team):
    """The next two players to put to `team`, or None when the pool is closed, he has reached his limit, or
    there is no pair left to ask. The player compared least goes first; his opponent is the least-compared
    player within WINDOW places of him that nobody has been asked about with him."""
    done = progress(conn, pool_id, team)
    if done["closed"] or done["answered"] >= done["limit"]:
        return None
    players, choices = _state(conn, pool_id)
    asked = {(c["first_upid"], c["second_upid"]) for c in choices}                       # by anyone
    order = sorted(players.values(), key=lambda p: (-p["rating"], p["seed_rank"]))
    place = {p["upid"]: n for n, p in enumerate(order)}
    waiting = {}                                                                          # asked, answered or not
    for a, b in asked:
        waiting[a] = waiting.get(a, 0) + 1
        waiting[b] = waiting.get(b, 0) + 1
    # least-compared first; among equals each manager starts somewhere different, so two managers answering
    # at the same moment are not handed the same pair
    load = lambda p: (waiting.get(p["upid"], 0), zlib.crc32(f"{team}:{p['upid']}".encode()))   # noqa: E731
    for first in sorted(order, key=load):
        n = place[first["upid"]]
        near = [p for p in order[max(0, n - WINDOW): n + WINDOW + 1] if p["upid"] != first["upid"]
                and tuple(sorted((p["upid"], first["upid"]))) not in asked]
        if near:
            second = min(near, key=lambda p: (waiting.get(p["upid"], 0), abs(place[p["upid"]] - n)))
            pair = sorted((first, second), key=lambda p: place[p["upid"]])
            return [{k: p[k] for k in ("upid", "name", "positions", "mlb_team", "mlb_id", "birth_date")} for p in pair]
    return None


def choose(conn, pool_id, team, winner, loser):
    """`team` would rather have `winner` than `loser`. Pass winner None and loser as the pair (a, b) to skip it."""
    skip = winner is None
    a, b = (str(x) for x in (loser if skip else (winner, loser)))
    first, second = sorted((a, b))
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext('rater:' || %s))", (pool_id,))
        done = progress(conn, pool_id, team)
        if done["closed"]:
            raise RuleError("This player rater is closed.")
        if done["answered"] >= done["limit"]:
            raise RuleError("You have answered every question this rater has for you.")
        if first == second or len(_all(conn, "select 1 as x from rater_players where pool_id = %s and upid = any(%s)",
                                       (pool_id, [first, second]))) != 2:
            raise RuleError("Those two players are not a pair in this rater.")
        if _one(conn, "select 1 as x from rater_choices where pool_id = %s and team_abbr = %s and first_upid = %s and second_upid = %s",
                (pool_id, team, first, second)):
            raise RuleError("You have already answered that one.")
        conn.execute("""insert into rater_choices (pool_id, team_abbr, winner, loser, first_upid, second_upid)
                        values (%s, %s, %s, %s, %s, %s)""",
                     (pool_id, team, None if skip else str(winner), None if skip else str(loser), first, second))
    return progress(conn, pool_id, team)


def summary(conn, pool_id, by):
    """For admins: who has answered how many, and the order so far."""
    require_admin(conn, by)
    pool = _pool(conn, pool_id)
    teams = _all(conn, """select t.abbr as team, count(c.id) filter (where c.winner is not null) as answered
                            from teams t left join rater_choices c on c.team_abbr = t.abbr and c.pool_id = %s
                           where t.active group by t.abbr order by t.abbr""", (pool_id,))
    invites = _one(conn, """select count(*) as queued, count(sent_at) as sent from notifications
                             where kind = 'rater_invite' and payload ->> 'pool_id' = %s""", (pool_id,))
    return {"pool": pool, "teams": teams, "ranking": ranking(conn, pool_id), "invites": invites}


def invite(conn, pool_id, by, now=None):
    """Queue one Discord DM per team with the link to its rater page. Safe to run twice: a team that already
    has an invite for this pool is not sent another."""
    require_admin(conn, by)
    pool = _pool(conn, pool_id)
    from psycopg.types.json import Jsonb

    n = 0
    with conn.transaction():
        for t in _all(conn, """select abbr from teams t where active and not exists (
                                  select 1 from notifications n where n.kind = 'rater_invite' and n.team_abbr = t.abbr
                                     and n.payload ->> 'pool_id' = %s) order by abbr""", (pool_id,)):
            conn.execute("insert into notifications (kind, team_abbr, payload, created_at) values ('rater_invite', %s, %s, %s)",
                         (t["abbr"], Jsonb({"pool_id": pool_id, "label": pool["label"], "target": pool["target"]}),
                          now or datetime.now(timezone.utc)))
            n += 1
    return {"queued": n}
