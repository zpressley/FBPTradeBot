"""The UPID registry (Spec 09, draft; migration 0016; WARP.md "Data Identity").

A player is one UPID and a UPID is one player. This module is the only code that decides
which UPID a name belongs to, creates a UPID, or merges two. Feeds call `resolve`; it matches
or queues the player for an admin and never creates anything. Creating and merging are admin
actions, each one transaction, each written to `upid_audit`.
"""

import psycopg
from psycopg.types.json import Jsonb

from league.actions import RuleError, _all, _atomic, _exec, _one, require_admin

ID_SOURCES = ("mlb", "yahoo", "fangraphs", "bbref")
# SIRP (also written S|RP) is "starter and reliever" on some sites (Zach, 2026-12-14).
PITCHER = {"P", "SP", "RP", "RHP", "LHP", "SIRP", "S|RP"}
OUTFIELD = {"OF", "LF", "CF", "RF"}
# Columns that carry a UPID but are deliberately left alone by merge(), and why.
MERGE_LEAVES = {
    ("players", "upid"): "the retired row is kept and points at the survivor through merged_into",
    ("wb_ledger", "upid"): "the ledger is append-only; old rows keep the retired UPID, which still resolves",
    ("trade_items", "upid"): "finished trades are frozen; old rows keep the retired UPID, which still resolves",
    ("upid_audit", "upid"): "the audit log is append-only",
}


def _audit(conn, by, action, upid, **detail):
    _exec(conn, "insert into upid_audit (by, action, upid, detail) values (%s, %s, %s, %s)",
          (by, action, upid, Jsonb(detail)))


def _key(conn, name):
    return _one(conn, "select upid_norm(%s) as k", (name,))["k"]


def _survivor(conn, upid):
    """Follow merged_into to the UPID that is still live."""
    row = _one(conn, """with recursive chain as (
                            select upid, merged_into from players where upid = %s
                            union all
                            select p.upid, p.merged_into from players p join chain c on p.upid = c.merged_into)
                        select upid from chain where merged_into is null""", (upid,))
    return row["upid"] if row else None


def _position_groups(positions):
    out = set()
    for token in (positions or "").replace("/", ",").upper().split(","):
        token = token.strip()
        if token:
            out.add("P" if token in PITCHER else "OF" if token in OUTFIELD else token)
    return out


def _find(conn, *, name=None, team=None, position=None, ids=None):
    """('id', upid) | ('name', upid) | ('ambiguous', [players]) | ('unknown', [])."""
    for source, value in (ids or {}).items():
        hit = _one(conn, "select upid from player_external_ids where source = %s and external_id = %s",
                   (source, str(value)))
        if hit:
            return "id", _survivor(conn, hit["upid"])
    key = _key(conn, name) if name else ""
    if not key:
        return "unknown", []
    found = _all(conn, """select distinct p.upid, p.name, mlb_abbr(p.mlb_team) as team, p.positions, p.approved_duplicate
                            from player_aliases a join players p on p.upid = a.upid
                           where alias_key(a.alias_normalized) = %s and p.merged_into is null
                           order by p.upid""", (key,))
    if len(found) <= 1:
        return ("name", found[0]["upid"]) if found else ("unknown", [])
    narrowed = found
    if team:
        canon = _one(conn, "select mlb_abbr(%s) as t", (team.strip().upper(),))["t"]
        same_team = [p for p in narrowed if p["team"] == canon]
        if len(same_team) == 1:
            return "name", same_team[0]["upid"]
        narrowed = same_team or narrowed
    if position:
        want = _position_groups(position)
        same_pos = [p for p in narrowed if want & _position_groups(p["positions"])]
        if len(same_pos) == 1:
            return "name", same_pos[0]["upid"]
    return "ambiguous", found


def _clean_ids(mlb_id, yahoo_id, fangraphs_id, bbref_id):
    given = {"mlb": mlb_id, "yahoo": yahoo_id, "fangraphs": fangraphs_id, "bbref": bbref_id}
    return {source: str(value).strip() for source, value in given.items() if value not in (None, "") and str(value).strip()}


def _learn(conn, upid, *, name, ids, source, by):
    """Record a new spelling and any new outside IDs on a UPID. An ID held by another UPID is left alone."""
    if name and name.strip():
        _exec(conn, """insert into player_aliases (alias_normalized, upid, alias_raw, source)
                       values (draft_norm(%s), %s, %s, %s) on conflict do nothing""", (name, upid, name.strip(), source))
    for id_source, value in ids.items():
        _exec(conn, """insert into player_external_ids (source, external_id, upid) values (%s, %s, %s)
                       on conflict do nothing""", (id_source, value, upid))
        held = _one(conn, "select upid from player_external_ids where source = %s and external_id = %s", (id_source, value))
        if _survivor(conn, held["upid"]) != upid:
            _audit(conn, by, "id_conflict", upid, source=id_source, external_id=value, held_by=held["upid"])


@_atomic
def resolve(conn, *, source, name=None, team=None, position=None,
            mlb_id=None, yahoo_id=None, fangraphs_id=None, bbref_id=None):
    """Which UPID is this? {'upid', 'by'} when matched, else {'upid': None, 'queue_id'}. Never creates a player."""
    ids = _clean_ids(mlb_id, yahoo_id, fangraphs_id, bbref_id)
    how, hit = _find(conn, name=name, team=team, position=position, ids=ids)
    if how in ("id", "name"):
        _learn(conn, hit, name=name, ids=ids, source=source, by=f"feed:{source}")
        return {"upid": hit, "by": how}
    if not (name and name.strip()):
        raise RuleError("an unmatched player needs at least a name to be queued for review")
    row = _one(conn, """insert into player_review_queue (name_raw, name_key, mlb_team, position, external_ids, source)
                        values (%s, upid_norm(%s), %s, %s, %s, %s)
                        on conflict (name_key, mlb_team, position) where decision is null
                        do update set seen_count = player_review_queue.seen_count + 1, last_seen = now(),
                                      external_ids = player_review_queue.external_ids || excluded.external_ids
                        returning id""",
               (name.strip(), name, (team or "").strip().upper(), (position or "").strip().upper(), Jsonb(ids), source))
    return {"upid": None, "queue_id": row["id"], "candidates": [p["upid"] for p in hit]}


@_atomic
def create_player(conn, *, name, team, position, by, request_id, player_type="MLB", different_player=False,
                  mlb_id=None, yahoo_id=None, fangraphs_id=None, bbref_id=None):
    """Give a new player a UPID. Admins only, and only when he is not already on record."""
    require_admin(conn, by)
    if not (name and name.strip()) or not request_id:
        raise RuleError("a new player needs a name and a request id")
    _exec(conn, "select pg_advisory_xact_lock(hashtext('upid:' || upid_norm(%s)))", (name,))
    again = _one(conn, "select upid from upid_create_requests where request_id = %s", (request_id,))
    if again:
        return {"upid": again["upid"], "created": False, "message": "This request was already saved."}
    ids = _clean_ids(mlb_id, yahoo_id, fangraphs_id, bbref_id)
    how, hit = _find(conn, name=None, ids=ids)
    if how == "id":
        raise RuleError(f"UPID {hit} already has one of those outside IDs; that is the same player")
    same_name = _all(conn, """select distinct p.upid, p.name, mlb_abbr(p.mlb_team) as team, p.positions
                                from player_aliases a join players p on p.upid = a.upid
                               where alias_key(a.alias_normalized) = upid_norm(%s) and p.merged_into is null
                               order by p.upid""", (name,))
    if same_name:
        listed = ", ".join(f"{p['name']} (UPID {p['upid']}, {p['team'] or 'no team'}, {p['positions'] or 'no position'})"
                           for p in same_name)
        if not different_player:
            raise RuleError(f"a player with that name is already on record: {listed}. "
                            "Use that UPID, or confirm this is a different player")
        if not (team and team.strip() and position and position.strip()):
            raise RuleError("a second player with the same name needs a team and a position to tell them apart")
        canon = _one(conn, "select mlb_abbr(%s) as t", (team.strip().upper(),))["t"]
        for p in same_name:
            if not p["team"] or not p["positions"]:
                raise RuleError(f"UPID {p['upid']} has no team or position on record; fill those in first")
            if p["team"] == canon and _position_groups(position) & _position_groups(p["positions"]):
                raise RuleError(f"UPID {p['upid']} has the same name, team and position; nothing would tell them apart")
        _exec(conn, "update players set approved_duplicate = true where upid = any(%s)", ([p["upid"] for p in same_name],))
    upid = str(_one(conn, "select nextval('upid_seq') as n")["n"])
    while _one(conn, "select 1 as x from players where upid = %s", (upid,)):
        upid = str(_one(conn, "select nextval('upid_seq') as n")["n"])
    _exec(conn, """insert into players (upid, name, mlb_team, positions, player_type, approved_duplicate,
                                         mlb_id, yahoo_id, fangraphs_id, bbref_id)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
          (upid, name.strip(), (team or "").strip().upper() or None, (position or "").strip().upper() or None,
           player_type, bool(same_name), int(ids["mlb"]) if "mlb" in ids else None, ids.get("yahoo"),
           ids.get("fangraphs"), ids.get("bbref")))
    _learn(conn, upid, name=name, ids=ids, source="admin", by=by)
    _exec(conn, "insert into upid_create_requests (request_id, upid) values (%s, %s)", (request_id, upid))
    _audit(conn, by, "create", upid, name=name.strip(), team=team, position=position, ids=ids,
           approved_duplicate_of=[p["upid"] for p in same_name])
    return {"upid": upid, "created": True, "message": f"{name.strip()} is UPID {upid}."}


def _upid_columns(conn):
    return [(r["table_name"], r["column_name"]) for r in _all(conn, """
        select c.table_name, c.column_name
          from information_schema.columns c join information_schema.tables t using (table_schema, table_name)
         where c.table_schema = 'public' and t.table_type = 'BASE TABLE' and c.column_name like '%%upid%%'
         order by 1, 2""")]


def _repoint(conn, table, column, source, target):
    """Move one table's rows to the survivor. Where the survivor already has the same row, his is kept."""
    try:
        with conn.transaction():
            _exec(conn, f"update {table} set {column} = %s where {column} = %s", (target, source))
        return
    except (psycopg.errors.UniqueViolation, psycopg.errors.ExclusionViolation):
        pass
    for row in _all(conn, f"select ctid::text as ctid from {table} where {column} = %s", (source,)):
        try:
            with conn.transaction():
                _exec(conn, f"update {table} set {column} = %s where ctid = %s::tid", (target, row["ctid"]))
        except (psycopg.errors.UniqueViolation, psycopg.errors.ExclusionViolation):
            _exec(conn, f"delete from {table} where {column} = %s and ctid = %s::tid", (source, row["ctid"]))


def _age_order(upid):
    """Sort key: the older UPID first. UPIDs are handed out in order, so the lower number is the older one."""
    return (0, int(upid), "") if upid.isdigit() else (1, 0, upid)


@_atomic
def merge(conn, upid_a, upid_b, *, by):
    """Two UPIDs are one player. The older UPID always survives (Zach, 2026-12-12); everything of the newer moves to it."""
    require_admin(conn, by)
    if str(upid_a) == str(upid_b):
        raise RuleError("a player can't be merged into himself")
    target_upid, source_upid = sorted((str(upid_a), str(upid_b)), key=_age_order)
    rows = {r["upid"]: r for r in _all(conn, """select upid, name, merged_into, two_way_twin from players
                                                 where upid = any(%s) order by upid for update""",
                                       ([source_upid, target_upid],))}
    for upid in (source_upid, target_upid):
        if upid not in rows:
            raise RuleError(f"there is no UPID {upid}")
        if rows[upid]["merged_into"]:
            raise RuleError(f"UPID {upid} was already merged into {rows[upid]['merged_into']}")
        if rows[upid]["two_way_twin"]:
            raise RuleError(f"UPID {upid} is half of a two-way player; that pair is not a duplicate")
    holding = [r["upid"] for r in _all(conn, "select upid from contracts where valid_to is null and upid = any(%s)",
                                       ([source_upid, target_upid],))]
    if len(holding) == 2:
        raise RuleError("both records hold an open contract; release one first so the merge does not choose for you")
    moved = []
    for table, column in _upid_columns(conn):
        if (table, column) in MERGE_LEAVES:
            continue
        if _one(conn, f"select 1 as x from {table} where {column} = %s limit 1", (source_upid,)):
            _repoint(conn, table, column, source_upid, target_upid)
            moved.append(f"{table}.{column}")
    _exec(conn, "update players set merged_into = %s where merged_into = %s", (target_upid, source_upid))
    _exec(conn, "update players set merged_into = %s, merged_at = now(), merged_by = %s where upid = %s",
          (target_upid, by, source_upid))
    _learn(conn, target_upid, name=rows[source_upid]["name"], ids={}, source="merge", by=by)
    _audit(conn, by, "merge", target_upid, retired=source_upid, retired_name=rows[source_upid]["name"], moved=moved)
    _audit(conn, by, "merged_into", source_upid, survivor=target_upid)
    return {"survivor": target_upid, "retired": source_upid, "moved": moved,
            "message": f"UPID {source_upid} ({rows[source_upid]['name']}) is now UPID {target_upid} ({rows[target_upid]['name']})."}


@_atomic
def set_approved_duplicate(conn, upid, approved, *, by):
    """Mark (or unmark) a player as sharing his name with a different player."""
    require_admin(conn, by)
    if not _one(conn, "select 1 as x from players where upid = %s and merged_into is null", (str(upid),)):
        raise RuleError(f"there is no live UPID {upid}")
    _exec(conn, "update players set approved_duplicate = %s where upid = %s", (bool(approved), str(upid)))
    _audit(conn, by, "approved_duplicate", str(upid), approved=bool(approved))


@_atomic
def add_alias(conn, upid, alias, *, by):
    """Record another spelling of a player's name."""
    require_admin(conn, by)
    upid = str(upid)
    if not _one(conn, "select 1 as x from players where upid = %s and merged_into is null", (upid,)):
        raise RuleError(f"there is no live UPID {upid}")
    others = _all(conn, """select distinct p.upid, p.approved_duplicate from player_aliases a join players p on p.upid = a.upid
                            where alias_key(a.alias_normalized) = upid_norm(%s) and p.merged_into is null and p.upid <> %s""",
                  (alias, upid))
    mine = _one(conn, "select approved_duplicate from players where upid = %s", (upid,))["approved_duplicate"]
    if others and not (mine and all(o["approved_duplicate"] for o in others)):
        raise RuleError(f"that spelling already belongs to UPID {', '.join(o['upid'] for o in others)}; "
                        "merge them, or mark them as different players first")
    _learn(conn, upid, name=alias, ids={}, source="admin", by=by)
    _audit(conn, by, "alias", upid, alias=alias.strip())


@_atomic
def decide_review(conn, queue_id, decision, *, by, upid=None):
    """Close a review-queue item: 'linked' to an existing UPID (his spelling and IDs are saved), or 'ignored'.

    A new player is made with create_player, then linked here.
    """
    require_admin(conn, by)
    item = _one(conn, "select * from player_review_queue where id = %s and decision is null for update", (queue_id,))
    if not item:
        raise RuleError("that review item is already closed")
    if decision not in ("linked", "created", "ignored"):
        raise RuleError("decision must be linked, created or ignored")
    if decision != "ignored":
        upid = _survivor(conn, str(upid)) if upid else None
        if not upid:
            raise RuleError("say which UPID this player is")
        _learn(conn, upid, name=item["name_raw"], ids=item["external_ids"], source=item["source"], by=by)
        _audit(conn, by, "review_" + decision, upid, queue_id=queue_id, name=item["name_raw"])
    _exec(conn, """update player_review_queue set decision = %s, decided_upid = %s, decided_by = %s, decided_at = now()
                    where id = %s""", (decision, upid if decision != "ignored" else None, by, queue_id))


def integrity(conn):
    """Everything about the registry that needs an admin's eye. Empty lists mean it is sound."""
    return {
        "shared_outside_ids": _all(conn, """
            select 'mlb' as source, mlb_id::text as external_id, array_agg(upid order by upid) as upids
              from players where mlb_id is not null and merged_into is null and two_way_twin is null
             group by mlb_id having count(*) > 1
            union all
            select 'yahoo', yahoo_id, array_agg(upid order by upid)
              from players where coalesce(yahoo_id, '') <> '' and merged_into is null and two_way_twin is null
             group by yahoo_id having count(*) > 1
             order by 1, 2"""),
        "shared_names": _all(conn, """
            select alias_key(a.alias_normalized) as name_key, array_agg(distinct p.upid order by p.upid) as upids
              from player_aliases a join players p on p.upid = a.upid
             where p.merged_into is null and p.two_way_twin is null
             group by 1 having count(distinct p.upid) > 1 and not bool_and(p.approved_duplicate)
             order by 1"""),
        "indistinct_duplicates": _all(conn, """
            select alias_key(a.alias_normalized) as name_key, mlb_abbr(p.mlb_team) as team, p.positions,
                   array_agg(distinct p.upid order by p.upid) as upids
              from player_aliases a join players p on p.upid = a.upid
             where p.merged_into is null and p.approved_duplicate
             group by 1, 2, 3 having count(distinct p.upid) > 1 order by 1"""),
        "no_alias": _all(conn, """select upid, name from players p where merged_into is null
                                   and not exists (select 1 from player_aliases a where a.upid = p.upid) order by upid"""),
        "review_waiting": _all(conn, """select id, name_raw, mlb_team, position, source, seen_count, first_seen
                                         from player_review_queue
                                        where decision is null and first_seen < now() - interval '3 days' order by id"""),
    }


# ------------------------------------------------------------------ what the admin page reads

_CARD = """select p.upid, p.name, p.mlb_team, p.positions, p.player_type, p.approved_duplicate, p.merged_into,
                  p.mlb_id, p.yahoo_id, c.team_abbr, coalesce(c.tier, c.prospect_type) as contract,
                  (select coalesce(array_agg(distinct coalesce(a.alias_raw, a.alias_normalized)), '{}')
                     from player_aliases a where a.upid = p.upid) as aliases
             from players p left join contracts c on c.upid = p.upid and c.valid_to is null"""


def _cards(conn, upids):
    by_upid = {r["upid"]: r for r in _all(conn, _CARD + " where p.upid = any(%s)", (list(upids),))}
    return [by_upid[u] for u in upids if u in by_upid]


def search(conn, q, limit=25):
    """Players by UPID, by any outside ID, or by any spelling of the name (accents and case ignored)."""
    q = (q or "").strip()
    if not q:
        return []
    rows = _all(conn, """
        select upid from (
            select p.upid, 0 as rank from players p where p.upid = %(q)s
            union all
            select e.upid, 1 from player_external_ids e where e.external_id = %(q)s
            union all
            select a.upid, 2 from player_aliases a
             where length(upid_norm(%(q)s)) >= 2 and alias_key(a.alias_normalized) like '%%' || upid_norm(%(q)s) || '%%'
        ) hits group by upid order by min(rank), case when upid ~ '^[0-9]+$' then upid::bigint end, upid limit %(n)s""",
                {"q": q, "n": limit})
    return _cards(conn, [r["upid"] for r in rows])


def record(conn, upid):
    """One player: his card, outside IDs and the audit trail."""
    cards = _cards(conn, [str(upid)])
    if not cards:
        raise RuleError(f"there is no UPID {upid}")
    return {**cards[0],
            "external_ids": _all(conn, "select source, external_id from player_external_ids where upid = %s order by 1, 2",
                                 (str(upid),)),
            "audit": _all(conn, "select at, by, action, detail from upid_audit where upid = %s order by id desc limit 50",
                          (str(upid),))}


def review_queue(conn):
    """Open review items, most seen first, each with the closest names on record."""
    items = _all(conn, """select id, name_raw, mlb_team, position, external_ids, source, seen_count, first_seen, last_seen
                            from player_review_queue where decision is null order by seen_count desc, id""")
    for item in items:
        close = _all(conn, """select a.upid from player_aliases a join players p on p.upid = a.upid
                               where p.merged_into is null and a.alias_normalized %% draft_norm(%s)
                               group by a.upid order by max(similarity(a.alias_normalized, draft_norm(%s))) desc limit 5""",
                     (item["name_raw"], item["name_raw"]))
        item["candidates"] = _cards(conn, [r["upid"] for r in close])
    return items


def suspected_duplicates(conn):
    """Groups of live UPIDs that share an outside ID or a name without being approved duplicates.

    Records linked through any chain of shared things land in one group, oldest UPID first.
    """
    found = integrity(conn)
    pairs = [(row["upids"], f"{row['source']} id {row['external_id']}") for row in found["shared_outside_ids"]]
    pairs += [(row["upids"], f"name \u201c{row['name_key']}\u201d") for row in found["shared_names"]]
    leader = {}

    def find(upid):
        while leader.setdefault(upid, upid) != upid:
            upid = leader[upid]
        return upid

    for upids, _ in pairs:
        for other in upids[1:]:
            leader[find(other)] = find(upids[0])
    groups = {}
    for upids, what in pairs:
        group = groups.setdefault(find(upids[0]), {"upids": set(), "shares": []})
        group["upids"].update(upids)
        group["shares"].append(what)
    out = [{"shares": g["shares"], "players": _cards(conn, sorted(g["upids"], key=_age_order))} for g in groups.values()]
    return sorted(out, key=lambda g: _age_order(g["players"][0]["upid"]))
