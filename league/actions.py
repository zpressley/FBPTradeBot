"""League actions for Spec 03 (rosters, contracts, WizBucks).

One function per row of the spec's Actions table. Each takes a psycopg
connection and plain arguments, runs in one transaction (the caller opens it
with `with conn.transaction():`; every action also wraps itself in a nested
transaction so a RuleError undoes the action's partial writes), writes
`player_events` and, when money moves, `wb_ledger`, and returns a small dict
with a plain-language `message`.

Rules are data: tier math comes from `contract_tiers`, prices from
`wb_prices`, limits from `roster_limits` / `prospect_limits`. Nothing in this
file hardcodes a price, a tier name or a limit. Every function that touches
a team's money or roster takes `pg_advisory_xact_lock(hashtext('team:' || abbr))`
first (the SQL wb_spend/wb_credit functions take their own `wb:` lock after).

Errors are raised as RuleError(message).
"""

from __future__ import annotations

import functools
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ET = ZoneInfo("America/New_York")
EVENT_SOURCE = "league_actions"
PROSPECT_TYPES = ("DC", "PC", "BC")
SLOTS = ("active", "il", "na", "farm")
DEBUT_FEE_WINDOW_DAYS = 7   # Constitution Art. III s02: "within 7 days" (a rule constant, see report)
FEE_EXEMPT_MONTH = 9        # September call-ups are exempt from the debut fee
IL_INELIGIBLE_DAYS = 35     # an IL-tagged player can't play for 5 weeks after the KAP ends

# Ledger kinds the low-level wrappers will write. penalty() and admin_adjust() are the only
# paths for 'penalty', 'admin_adjustment' and 'reversal'.
SPEND_KINDS = ("prospect_contract", "prospect_upgrade", "debut_fee", "draft_slot", "buyin", "rat",
               "keeper_salary", "auction_win", "trade_out", "rollover_forfeit")
CREDIT_KINDS = ("installment", "finish_reward", "rollover_in", "buyin_refund", "trade_in",
                "penalty_credit", "draft_award", "opening_balance")


class RuleError(Exception):
    """A league rule stopped the action. The message is safe to show a manager."""


class NotAdmin(RuleError):
    """The action is for admins and the team asking is not one."""


# ------------------------------------------------------------------ roster-change hooks

_ROSTER_HOOKS = []


def on_roster_change(callback):
    """Register callback(conn, team, upids, now), run inside the action's transaction whenever players
    leave a team's active slot (trade, release, move out of active, graduation). lineups.service registers
    its scrub_lineups here at import; league.actions never imports lineups at module level (that would be a cycle)."""
    if callback not in _ROSTER_HOOKS:
        _ROSTER_HOOKS.append(callback)
    return callback


def _roster_changed(conn, team, upids, ts):
    try:
        import lineups.service  # noqa: F401  late import: makes sure the lineup hook is registered
    except ImportError:
        pass
    for cb in list(_ROSTER_HOOKS):
        cb(conn, team, list(upids), ts)


# ------------------------------------------------------------------ plumbing

def _atomic(fn):
    @functools.wraps(fn)
    def wrapper(conn, *args, **kwargs):
        with conn.transaction():
            return fn(conn, *args, **kwargs)

    return wrapper


def _one(conn, sql, params=()):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def _all(conn, sql, params=()):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _exec(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount


def _now(now):
    return now if now is not None else datetime.now(timezone.utc)


def _lock(conn, *teams):
    for t in sorted({t for t in teams if t}):
        _exec(conn, "select pg_advisory_xact_lock(hashtext('team:' || %s))", (t,))


def _season(conn, season):
    if season is not None:
        return season
    row = _one(conn, "select max(season) as s from roster_limits")
    if not row or row["s"] is None:
        raise RuleError("no season configured in roster_limits")
    return row["s"]


def _team(conn, abbr):
    t = _one(conn, "select abbr, name, active from teams where abbr = %s", (abbr,))
    if not t:
        raise RuleError(f"unknown team {abbr!r}")
    return t


def _player(conn, upid):
    p = _one(conn, "select upid, name, positions, mlb_primary_position, carried_tier from players where upid = %s", (upid,))
    if not p:
        raise RuleError(f"unknown player {upid!r}")
    return p


def _price(conn, season, item):
    r = _one(conn, "select amount from wb_prices where season = %s and item = %s", (season, item))
    if not r:
        raise RuleError(f"no price for {item!r} in season {season}")
    return r["amount"]


def _tier(conn, tier):
    t = _one(conn, "select * from contract_tiers where tier = %s", (tier,))
    if not t:
        raise RuleError(f"unknown contract tier {tier!r}")
    return t


def _entry_tier(conn, entry):
    r = _one(conn, "select tier from contract_entry_tiers where entry = %s", (entry,))
    if not r:
        raise RuleError(f"no entry tier configured for {entry!r}")
    return r["tier"]


def balance(conn, team) -> int:
    return _one(conn, "select coalesce(sum(amount), 0)::int as b from wb_ledger where team_abbr = %s", (team,))["b"]


def _event(conn, upid, update_type, text, *, team, season, by, ts, contract=None):
    player = _one(conn, "select name from players where upid = %s", (upid,)) if upid else None
    _exec(
        conn,
        """insert into player_events (id, season, ts, update_type, event, source, admin, upid, player_name,
                                      owner_abbr, contract, source_file, id_generated)
           values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false)""",
        (str(uuid.uuid4()), season, ts, update_type, text, EVENT_SOURCE, by, upid,
         player["name"] if player else None, team, contract, EVENT_SOURCE),
    )


def _spend(conn, team, amount, kind, phase, season, *, upid=None, ref_type=None, ref_id=None, note=None, by):
    """Call the SQL wb_spend inside a savepoint so an 'insufficient WizBucks' error is a RuleError."""
    try:
        with conn.transaction():
            row = _one(conn, "select wb_spend(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) as id",
                       (team, amount, kind, phase, season, upid, ref_type, ref_id, note, by))
    except psycopg.errors.RaiseException as e:
        raise RuleError(e.diag.message_primary) from e
    return row["id"]


def _credit(conn, team, amount, kind, phase, season, *, upid=None, ref_type=None, ref_id=None, note=None, by):
    try:
        with conn.transaction():
            row = _one(conn, "select wb_credit(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) as id",
                       (team, amount, kind, phase, season, upid, ref_type, ref_id, note, by))
    except psycopg.errors.RaiseException as e:
        raise RuleError(e.diag.message_primary) from e
    return row["id"]


def _locked_contract(conn, upid, *, team=None, kind=None):
    """The player's open contract, with his team locked and the row locked FOR UPDATE."""
    c = _one(conn, "select team_abbr from contracts where upid = %s and valid_to is null", (upid,))
    if not c:
        raise RuleError(f"{_player(conn, upid)['name']} has no open contract")
    _lock(conn, c["team_abbr"])
    c = _one(conn, "select * from contracts where upid = %s and valid_to is null for update", (upid,))
    if not c:
        raise RuleError("the contract changed while waiting for the team lock; try again")
    if team is not None and c["team_abbr"] != team:
        raise RuleError(f"{_player(conn, upid)['name']} is not on {team}")
    if kind is not None and c["kind"] != kind:
        raise RuleError(f"{_player(conn, upid)['name']} is on a {c['kind']} contract, not a {kind} contract")
    return c


# A two-way player is two players rows under one contract (Art. V s03 Clause 1, Spec 07). Each half has
# its own contracts row so that ownership stays a lookup by upid; these are the terms the two rows share,
# and migration 0009 refuses to commit them out of step.
_PAIR_TERMS = "tier, il_tag, il_tag_season, il_tag_family, il_tag_team, il_ineligible_until, rat_count"


def _twin(conn, upid):
    """The other half of a two-way player, or None."""
    r = _one(conn, "select two_way_twin from players where upid = %s", (upid,))
    return r["two_way_twin"] if r else None


def _halves(conn, upid):
    twin = _twin(conn, upid)
    return [upid, twin] if twin else [upid]


def _sync_twin(conn, upid):
    """Copy the shared contract terms from `upid`'s open contract to his other half's."""
    twin = _twin(conn, upid)
    if twin:
        _exec(conn, f"""update contracts t set ({_PAIR_TERMS}) =
                               (select {_PAIR_TERMS} from contracts s where s.upid = %s and s.valid_to is null)
                         where t.upid = %s and t.valid_to is null""", (upid, twin))


def _set_slot(conn, upid, slot, ts, season=None):
    """Put a player in a roster slot. The only writer of roster_slots after the cutover, so the IL and NA
    maximums (roster_limits.il_max / na_max, outside the 26) are enforced here for every path."""
    if slot in ("il", "na"):
        c = _one(conn, "select team_abbr from contracts where upid = %s and valid_to is null", (upid,))
        lim = _limits(conn, _season(conn, season))
        cap = lim[f"{slot}_max"]
        if c:
            n = _one(conn, """select count(*) as n from contracts c join roster_slots rs on rs.upid = c.upid and rs.slot = %s
                               where c.team_abbr = %s and c.valid_to is null and c.upid <> %s""",
                     (slot, c["team_abbr"], upid))["n"]
            if n >= cap:
                raise RuleError(f"{c['team_abbr']} already has {n} on {slot.upper()} (max {cap}).")
    _exec(
        conn,
        """insert into roster_slots (upid, slot, updated_at) values (%s, %s, %s)
           on conflict (upid) do update set slot = excluded.slot, updated_at = excluded.updated_at""",
        (upid, slot, ts),
    )


# ------------------------------------------------------------------ phase windows

def window_is_open(conn, season, window, ts) -> bool:
    return _one(conn, """select 1 as x from league_windows
                          where season = %s and window_name = %s and opens_at <= %s and %s < closes_at""",
                (season, window, ts, ts)) is not None


def _require_window(conn, season, window, ts, what):
    """Phase gating comes from the league_windows table, never from an argument the caller passes.

    There is deliberately no bypass for created_by='system': the one automatic job the spec runs at
    KAP close (release of non-kept players) is not a gated action.
    """
    if not window_is_open(conn, season, window, ts):
        raise RuleError(f"{what} is only allowed while the {window} window is open, and it is not open now")


def _current_phase(conn, season, ts):
    """Ledger phase for an action that is allowed at several times, taken from the open windows."""
    for w in ("PAD", "KAP"):
        if window_is_open(conn, season, w, ts):
            return w
    return "PAD" if window_is_open(conn, season, "BC_FINALIZATION", ts) else "IN_SEASON"


@_atomic
def open_window(conn, season, window, opens_at, closes_at, by):
    """Admin: set (or re-time) a calendar entry. The names are the rows of league_window_types."""
    if not _one(conn, "select 1 as x from league_window_types where window_name = %s", (window,)):
        raise RuleError(f"{window!r} is not a calendar entry")
    if not by or by == "system":
        raise RuleError("a window is opened by a named admin")
    if closes_at <= opens_at:
        raise RuleError("a window must close after it opens")
    _exec(conn, """insert into league_windows (season, window_name, opens_at, closes_at, opened_by)
                   values (%s, %s, %s, %s, %s)
                   on conflict (season, window_name) do update
                     set opens_at = excluded.opens_at, closes_at = excluded.closes_at, opened_by = excluded.opened_by""",
          (season, window, opens_at, closes_at, by))
    msg = f"{window} window for {season} open from {opens_at} to {closes_at} (by {by})."
    _event(conn, None, "window_open", msg, team=None, season=season, by=by, ts=_now(None))
    return {"message": msg}


def league_calendar(conn, season):
    """Every calendar entry for the admin page and the public dates page, set or not, in display order."""
    return _all(conn, """select t.window_name, t.label, t.effect, w.opens_at, w.closes_at, w.opened_by
                           from league_window_types t
                           left join league_windows w on w.window_name = t.window_name and w.season = %s
                          order by t.sort_order""", (season,))


@_atomic
def close_window(conn, season, window, by, now=None):
    """Admin: close a window now. A window that never opened is removed."""
    ts = _now(now)
    row = _one(conn, "select opens_at, closes_at from league_windows where season = %s and window_name = %s for update",
               (season, window))
    if not row:
        raise RuleError(f"no {window} window for {season}")
    if ts <= row["opens_at"]:
        _exec(conn, "delete from league_windows where season = %s and window_name = %s", (season, window))
    elif ts < row["closes_at"]:
        _exec(conn, "update league_windows set closes_at = %s where season = %s and window_name = %s", (ts, season, window))
    msg = f"{window} window for {season} closed (by {by})."
    _event(conn, None, "window_close", msg, team=None, season=season, by=by, ts=ts)
    return {"message": msg}


def _open_contract(conn, **c):
    cols = ["upid", "team_abbr", "kind", "tier", "prospect_type", "acquired_via", "acquired_round", "il_tag",
            "il_tag_season", "il_tag_family", "il_tag_team", "il_ineligible_until", "bc_decision",
            "bc_decision_season", "rat_count", "international_rookie", "valid_from"]
    vals = [c.get(k) for k in cols]
    for i, k in enumerate(cols):
        if vals[i] is None and k in ("il_tag", "rat_count", "international_rookie"):
            vals[i] = {"il_tag": False, "rat_count": 0, "international_rookie": False}[k]
    row = _one(conn, f"insert into contracts ({', '.join(cols)}) values ({', '.join(['%s'] * len(cols))}) returning id", vals)
    _exec(conn, "update players set carried_tier = null where upid = %s", (c["upid"],))
    return row["id"]


def _close_contract(conn, contract_id, reason, ts):
    _exec(conn, "update contracts set valid_to = %s, end_reason = %s where id = %s", (ts, reason, contract_id))


# --------------------------------------------------------------- roster limits

_PITCHER_TOKENS = {"SP", "RP", "P", "RHP", "LHP"}


def _tokens(positions):
    return {t.strip().upper() for t in (positions or "").replace("/", ",").split(",") if t.strip()}


def classify(positions, primary=None, eligibility=None) -> dict:
    """pitcher / sp / swing (both SP and RP eligible) / catcher flags.

    `eligibility` is the player's set of position_eligibility positions for the season (Spec 07: the roster
    limits read the same table the lineup does). When it is empty or None the player has no eligibility rows
    and the players.positions text is used instead: pre-cutover behaviour, before the nightly eligibility
    job has filled the table."""
    if eligibility:
        toks = {t.upper() for t in eligibility}
    else:
        toks = _tokens(positions)
        if not toks and primary:
            toks = {primary.strip().upper()}
    pitcher = bool(toks & _PITCHER_TOKENS)
    return {
        "pitcher": pitcher,
        "sp": "SP" in toks,
        "swing": "SP" in toks and "RP" in toks,
        "catcher": "C" in toks,
    }


def _limits(conn, season):
    lim = _one(conn, "select * from roster_limits where season = %s", (season,))
    if not lim:
        raise RuleError(f"no roster limits for season {season}")
    return lim


def _eligibility_sets(conn, upids, season):
    """{upid: set of position_eligibility positions for the season}; a player with no rows is left out."""
    out = {}
    for r in _all(conn, "select upid, position from position_eligibility where season = %s and upid = any(%s)",
                  (season, list(upids))):
        out.setdefault(r["upid"], set()).add(r["position"])
    return out


def _with_eligibility(conn, players, season):
    """Add an 'eligibility' set to each player dict (None when he has no rows: classify falls back to text)."""
    elig = _eligibility_sets(conn, [p["upid"] for p in players], season)
    return [{**p, "eligibility": elig.get(p["upid"])} for p in players]


def _active_players(conn, team, season=None):
    players = _all(
        conn,
        """select p.upid, p.name, p.positions, p.mlb_primary_position
             from contracts c
             join roster_slots rs on rs.upid = c.upid and rs.slot = 'active'
             join players p on p.upid = c.upid
            where c.team_abbr = %s and c.valid_to is null""",
        (team,),
    )
    return _with_eligibility(conn, players, _season(conn, season))


def roster_violations(players, lim) -> list[dict]:
    """Compare a list of active players with a roster_limits row. Pure function."""
    cl = [classify(p["positions"], p["mlb_primary_position"], p.get("eligibility")) for p in players]
    n = len(players)
    sp = sum(c["sp"] for c in cl)
    pitchers = sum(c["pitcher"] for c in cl)
    batters = n - pitchers
    catchers = sum(c["catcher"] for c in cl)
    swing = any(c["swing"] for c in cl)
    sp_cap = lim["sp_max_with_swing"] if swing else lim["sp_max"]
    out = []
    if n > lim["active_max"]:
        out.append({"rule": "active_max", "over": n - lim["active_max"], "detail": f"{n} active, max {lim['active_max']}"})
    if sp > sp_cap:
        out.append({"rule": "sp_max", "over": sp - sp_cap, "detail": f"{sp} SP, max {sp_cap}" + ("" if swing else " (no SP/RP swing pitcher)")})
    if pitchers > lim["pitcher_max"]:
        out.append({"rule": "pitcher_max", "over": pitchers - lim["pitcher_max"], "detail": f"{pitchers} pitchers, max {lim['pitcher_max']}"})
    if batters > lim["batter_max"]:
        out.append({"rule": "batter_max", "over": batters - lim["batter_max"], "detail": f"{batters} batters, max {lim['batter_max']}"})
    if catchers < lim["catcher_min"]:
        out.append({"rule": "catcher_min", "over": lim["catcher_min"] - catchers, "detail": f"{catchers} catchers, min {lim['catcher_min']}"})
    return out


def _check_can_activate(conn, team, upid, season):
    """Raise RuleError if putting `upid` in the active slot would break a roster maximum."""
    lim = _limits(conn, season)
    current = [p for p in _active_players(conn, team, season) if p["upid"] != upid]
    before = {v["rule"]: v["over"] for v in roster_violations(current, lim)}
    new = _with_eligibility(conn, [_player(conn, upid)], season)[0]
    after = roster_violations(current + [new], lim)
    # catcher_min is a detection-only rule (you may need to add a catcher to fix it)
    bad = [v for v in after if v["rule"] != "catcher_min" and v["over"] > before.get(v["rule"], 0)]
    if bad:
        raise RuleError(f"{new['name']} can't go active on {team}: " + "; ".join(v["detail"] for v in bad))


# ------------------------------------------------------------- roster legality
# Rosters have to stay legal (Zach, 2026-11-28 and 2026-12-07; migration 0013). A move that would break a
# maximum does not complete (_check_can_activate). When a roster goes illegal with no move by the manager
# (a forced graduation, a reliever earning SP eligibility) and the regular season is on, a roster_violations
# row opens, the team is told, and until it is fixed the team can only make roster moves that fix it. It has
# until the next Monday; from then it is locked, lineups included. There are no fines.
# A team short a catcher can drop players, and the only player it can add or activate is a catcher.

MAX_RULES = ("active_max", "sp_max", "pitcher_max", "batter_max")


def team_violations(conn, team, season=None) -> list[dict]:
    """The roster rules `team` is breaking right now."""
    season = _season(conn, season)
    return roster_violations(_active_players(conn, team, season), _limits(conn, season))


def _roster_before(conn, team, season):
    """What _after_roster_move needs from before a move: how far `team` is over the roster maximums (added
    up), how many catchers it is short, and who is on the team and who is active."""
    found = team_violations(conn, team, season)
    owned = _all(conn, """select c.upid, rs.slot from contracts c left join roster_slots rs on rs.upid = c.upid
                           where c.team_abbr = %s and c.valid_to is null""", (team,))
    return {"over": sum(v["over"] for v in found if v["rule"] in MAX_RULES),
            "short": sum(v["over"] for v in found if v["rule"] == "catcher_min"),
            "owned": {r["upid"] for r in owned}, "active": {r["upid"] for r in owned if r["slot"] == "active"}}


def _next_monday(ts):
    """12:00 AM ET on the Monday after `ts` (a Monday gets the following one)."""
    local = ts.astimezone(ET)
    return datetime.combine((local + timedelta(days=7 - local.weekday())).date(), time.min, tzinfo=ET)


def _notify(conn, kind, team, payload):
    """One row in the notifications outbox (0004). Nothing is sent from here."""
    _exec(conn, "insert into notifications (kind, team_abbr, payload) values (%s, %s, %s)", (kind, team, Jsonb(payload)))


def _sync_team_violations(conn, team, season, ts):
    """Bring roster_violations in line with `team`'s roster as it is now: open a row (and tell the team) for a
    rule newly broken, update one still broken, clear one that is fixed. Only while SEASON is open; outside
    it every open row is cleared."""
    found = team_violations(conn, team, season) if window_is_open(conn, season, "SEASON", ts) else []
    still_open = {r["rule"]: r["id"] for r in _all(
        conn, "select id, rule from roster_violations where season = %s and team_abbr = %s and cleared_at is null for update",
        (season, team))}
    opened = []
    for v in found:
        row_id = still_open.pop(v["rule"], None)
        if row_id:
            _exec(conn, "update roster_violations set over_by = %s, detail = %s, last_seen_at = %s where id = %s",
                  (v["over"], v["detail"], ts, row_id))
            continue
        due = _next_monday(ts)
        _exec(conn, """insert into roster_violations (season, team_abbr, rule, over_by, detail, opened_at, due_at, last_seen_at)
                       values (%s, %s, %s, %s, %s, %s, %s, %s)""", (season, team, v["rule"], v["over"], v["detail"], ts, due, ts))
        _notify(conn, "roster_illegal", team, {"season": season, "rule": v["rule"], "detail": v["detail"], "due_at": due.isoformat()})
        opened.append(v["rule"])
    for row_id in still_open.values():
        _exec(conn, "update roster_violations set cleared_at = %s where id = %s", (ts, row_id))
    return {"opened": opened, "standing": len(found) - len(opened), "cleared": len(still_open)}


def _after_roster_move(conn, team, season, ts, before):
    """Call at the end of a roster move, with _roster_before() from before it. In season:

    * a team that was over a maximum must come out of the move less over than it went in;
    * a team that was short a catcher can drop players, but the only player it can add or activate is one
      who makes it less short (Zach, 2026-12-07: "restrict adds of any player except a catcher").

    Otherwise the move is refused."""
    if (before["over"] or before["short"]) and window_is_open(conn, season, "SEASON", ts):
        found = team_violations(conn, team, season)
        still = [v for v in found if v["rule"] in MAX_RULES]
        if before["over"] and sum(v["over"] for v in still) >= before["over"]:
            raise RuleError(f"{team}'s roster is illegal ({'; '.join(v['detail'] for v in still)}). "
                            "Until that is fixed, the only roster moves allowed are ones that fix it.")
        short = [v for v in found if v["rule"] == "catcher_min"]
        now = _roster_before(conn, team, season)
        added = (now["owned"] - before["owned"]) | (now["active"] - before["active"])
        if before["short"] and added and short and short[0]["over"] >= before["short"]:
            raise RuleError(f"{team} is short a catcher ({short[0]['detail']}). Until that is fixed, "
                            "the only player it can add or activate is a catcher.")
    _sync_team_violations(conn, team, season, ts)


@_atomic
def sync_roster_violations(conn, *, season=None, now=None):
    """Nightly: re-check every team (this is what catches a new SP eligibility). Safe to run twice."""
    ts, season = _ts_season(conn, now, season)
    total = {"opened": 0, "standing": 0, "cleared": 0}
    for t in _all(conn, "select abbr from teams where active order by abbr"):
        _lock(conn, t["abbr"])
        r = _sync_team_violations(conn, t["abbr"], season, ts)
        total["opened"] += len(r["opened"])
        total["standing"] += r["standing"]
        total["cleared"] += r["cleared"]
    return {**total, "message": f"{total['opened']} roster rule(s) newly broken, {total['standing']} still broken, "
                                f"{total['cleared']} fixed."}


def roster_locked(conn, team, now, season=None) -> bool:
    """True once an open violation is past its Monday deadline: no lineup changes until the roster is fixed."""
    return _one(conn, """select 1 as x from roster_violations where team_abbr = %s and season = %s
                          and cleared_at is null and due_at <= %s limit 1""", (team, _season(conn, season), _now(now))) is not None


def roster_state(conn, team, *, season=None, now=None):
    """For the website: the team's open violations, whether its deadline has passed, and for each broken
    maximum the active players whose release would reduce it (the list the manager picks a drop from)."""
    ts, season = _ts_season(conn, now, season)
    rows = _all(conn, """select rule, over_by, detail, opened_at, due_at from roster_violations
                          where team_abbr = %s and season = %s and cleared_at is null order by opened_at, rule""", (team, season))
    if not rows:
        return {"team": team, "legal": True, "locked": False, "violations": []}
    players = [{**p, **classify(p["positions"], p["mlb_primary_position"], p.get("eligibility"))}
               for p in _active_players(conn, team, season)]
    counts = {"active_max": lambda p: True, "sp_max": lambda p: p["sp"], "pitcher_max": lambda p: p["pitcher"],
              "batter_max": lambda p: not p["pitcher"]}
    out = []
    for r in rows:
        counted = counts.get(r["rule"])
        out.append({**r, "past_due": r["due_at"] <= ts,
                    "candidates": sorted(({"upid": p["upid"], "name": p["name"], "positions": p["positions"]}
                                          for p in players if counted and counted(p)), key=lambda c: c["name"])})
    return {"team": team, "legal": False, "locked": any(v["past_due"] for v in out), "violations": out}


# ---------------------------------------------------------------- prospects

def _slot_type_for_round(conn, season, draft_round):
    r = _one(conn, "select bc_slot_max_round from prospect_limits where season = %s", (season,))
    if not r:
        raise RuleError(f"no prospect limits for season {season}")
    return "BC" if draft_round <= r["bc_slot_max_round"] else "DC"


@_atomic
def assign_prospect_contract(conn, upid, team, prospect_type=None, *, acquired_via, created_by, season=None,
                             draft_round=None, international_rookie=False, now=None):
    """Open a DC/PC/BC contract.

    acquired_via 'pad': needs an open PAD window and charges the price. 'prospect_draft': fills the team's next open slot of the
    right type (BC for the early rounds, DC after) with no charge. 'auction': PC, already paid.
    """
    ts, season = _now(now), _season(conn, season)
    _team(conn, team)
    p = _player(conn, upid)
    _lock(conn, team)
    if acquired_via not in ("pad", "prospect_draft", "auction"):
        raise RuleError(f"a prospect contract can't be assigned via {acquired_via!r}")
    if _one(conn, "select 1 as x from contracts where upid = %s and valid_to is null", (upid,)):
        raise RuleError(f"{p['name']} already has an open contract")
    charged = 0
    if acquired_via == "prospect_draft":
        if draft_round is None:
            raise RuleError("draft_round is required for a prospect draft pick")
        slot_type = _slot_type_for_round(conn, season, draft_round)
        if prospect_type not in (None, slot_type):
            raise RuleError(f"round {draft_round} picks fill {slot_type} slots, not {prospect_type}")
        prospect_type = slot_type
        slot = _one(conn, """select id from prospect_draft_slots
                              where season = %s and team_abbr = %s and slot_type = %s and filled_upid is null
                              order by id limit 1 for update skip locked""", (season, team, slot_type))
        if not slot:
            raise RuleError(f"{team} has no open {slot_type} draft slot for round {draft_round}")
        _exec(conn, "update prospect_draft_slots set filled_upid = %s, filled_at = %s where id = %s", (upid, ts, slot["id"]))
    elif acquired_via == "auction":
        if prospect_type not in (None, "PC"):
            raise RuleError("auction wins are Purchased Contracts (PC)")
        prospect_type = "PC"
    else:
        if prospect_type not in PROSPECT_TYPES:
            raise RuleError(f"prospect_type must be one of {PROSPECT_TYPES}")
        _require_window(conn, season, "PAD", ts, "buying a prospect contract")
        charged = _price(conn, season, prospect_type.lower())
        _spend(conn, team, charged, "prospect_contract", "PAD", season, upid=upid, ref_type="pad",
               ref_id=str(season), note=f"{prospect_type} contract for {p['name']}", by=created_by)
    cid = _open_contract(conn, upid=upid, team_abbr=team, kind="prospect", prospect_type=prospect_type,
                         acquired_via=acquired_via, acquired_round=draft_round,
                         international_rookie=international_rookie, valid_from=ts)
    _set_slot(conn, upid, "farm", ts)
    msg = f"{team} signed {p['name']} to a {prospect_type} contract" + (f" for ${charged}." if charged else " (already paid).")
    _event(conn, upid, "prospect_contract", msg, team=team, season=season, by=created_by, ts=ts, contract=prospect_type)
    return {"contract_id": cid, "prospect_type": prospect_type, "charged": charged, "message": msg}


@_atomic
def buy_draft_slot(conn, team, slot_type, *, created_by, season=None, count=1, now=None):
    """Pay the BC or DC contract price now and get an empty prospect contract to fill at the Prospect Draft."""
    ts, season = _ts_season(conn, now, season)
    _team(conn, team)
    _require_window(conn, season, "PAD", ts, "buying a draft slot")
    if slot_type not in ("BC", "DC"):
        raise RuleError("slot_type must be 'BC' or 'DC'")
    if count < 1:
        raise RuleError("count must be at least 1")
    _lock(conn, team)
    if slot_type == "DC":
        cap = _limits(conn, season)["dc_slot_max"]
        have = _one(conn, "select count(*) as n from prospect_draft_slots where season = %s and team_abbr = %s and slot_type = 'DC'",
                    (season, team))["n"]
        if have + count > cap:
            raise RuleError(f"{team} can hold at most {cap} DC slots; has {have}, asked for {count} more")
    price = _price(conn, season, slot_type.lower())
    ids = []
    for _ in range(count):
        lid = _spend(conn, team, price, "draft_slot", "PAD", season, ref_type="draft", ref_id=str(season),
                     note=f"{slot_type} draft slot", by=created_by)
        ids.append(_one(conn, """insert into prospect_draft_slots (season, team_abbr, slot_type, ledger_id)
                                 values (%s, %s, %s, %s) returning id""", (season, team, slot_type, lid))["id"])
    msg = f"{team} bought {count} {slot_type} draft slot(s) for ${price * count}."
    _event(conn, None, "draft_slot_purchase", msg, team=team, season=season, by=created_by, ts=ts)
    return {"slot_ids": ids, "charged": price * count, "message": msg}


def _ts_season(conn, now, season):
    return _now(now), _season(conn, season)


@_atomic
def upgrade_prospect(conn, upid, to_type, *, created_by, season=None, team=None, now=None):
    """DC->PC any time. DC->BC and PC->BC only while the admin-run BC_FINALIZATION window is open."""
    ts, season = _ts_season(conn, now, season)
    c = _locked_contract(conn, upid, team=team, kind="prospect")
    frm = c["prospect_type"]
    item = {("DC", "PC"): "dc_to_pc", ("DC", "BC"): "dc_to_bc", ("PC", "BC"): "pc_to_bc"}.get((frm, to_type))
    if item is None:
        raise RuleError(f"can't upgrade a {frm} contract to {to_type}")
    if to_type == "BC" and not window_is_open(conn, season, "BC_FINALIZATION", ts):
        raise RuleError("Blue Chip upgrades are only allowed during post-draft finalization, which an admin opens")
    price = _price(conn, season, item)
    name = _player(conn, upid)["name"]
    _spend(conn, c["team_abbr"], price, "prospect_upgrade", _current_phase(conn, season, ts), season, upid=upid, ref_type="upgrade",
           ref_id=f"{frm}>{to_type}", note=f"{frm} to {to_type} for {name}", by=created_by)
    _exec(conn, "update contracts set prospect_type = %s where id = %s", (to_type, c["id"]))
    msg = f"{name} upgraded from {frm} to {to_type} for ${price}."
    _event(conn, upid, "prospect_upgrade", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract=to_type)
    return {"charged": price, "prospect_type": to_type, "message": msg}


def _debut_state(conn, upid, ts):
    st = _one(conn, "select mlb_debut from prospect_status where upid = %s", (upid,))
    if not st or st["mlb_debut"] is None:
        raise RuleError("no MLB debut recorded for this player")
    debut: date = st["mlb_debut"]
    deadline = debut + timedelta(days=DEBUT_FEE_WINDOW_DAYS)
    today = ts.astimezone(ET).date()
    return debut, deadline, today


@_atomic
def pay_debut_fee(conn, upid, *, created_by, season=None, team=None, now=None):
    """The debut purchase (wb_prices debut_fee), due within 7 days of a DC prospect's MLB debut; the DC becomes a PC."""
    ts, season = _ts_season(conn, now, season)
    c = _locked_contract(conn, upid, team=team, kind="prospect")
    if c["prospect_type"] != "DC":
        raise RuleError("only Development Contract prospects owe the debut fee")
    debut, deadline, today = _debut_state(conn, upid, ts)
    name = _player(conn, upid)["name"]
    if debut.month == FEE_EXEMPT_MONTH:
        raise RuleError(f"{name} debuted in September, so there is no fee and no void; "
                        "he can't be rostered unless purchased (upgrade to PC)")
    if today > deadline:
        raise RuleError(f"the debut fee window closed on {deadline}; the contract is voided")
    fee = _price(conn, season, "debut_fee")
    _spend(conn, c["team_abbr"], fee, "debut_fee", "IN_SEASON", season, upid=upid, ref_type="debut",
           ref_id=str(debut), note=f"debut fee for {name}", by=created_by)
    _exec(conn, "update contracts set prospect_type = 'PC' where id = %s", (c["id"],))
    msg = f"{name} debuted {debut}; ${fee} debut fee paid and his DC is now a PC."
    _event(conn, upid, "debut_fee", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract="PC")
    return {"charged": fee, "message": msg}


@_atomic
def void_dc(conn, upid, *, created_by="system", season=None, now=None):
    """Void a DC whose owner didn't pay within 7 days of the debut. The player goes to the next auction pool."""
    ts, season = _ts_season(conn, now, season)
    c = _locked_contract(conn, upid, kind="prospect")
    if c["prospect_type"] != "DC":
        raise RuleError("only Development Contracts are voided for a missed debut fee")
    debut, deadline, today = _debut_state(conn, upid, ts)
    name = _player(conn, upid)["name"]
    if debut.month == FEE_EXEMPT_MONTH:
        raise RuleError(f"{name} debuted in September: no fee, no void")
    if today <= deadline:
        raise RuleError(f"{name}'s fee window is open until {deadline}")
    _close_contract(conn, c["id"], "voided", ts)
    _exec(conn, "delete from roster_slots where upid = %s", (upid,))
    msg = f"{c['team_abbr']} didn't pay the debut fee for {name}; his DC is void and he goes to the next Auction Portal."
    _event(conn, upid, "dc_voided", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract="DC")
    return {"voided": True, "to_auction_pool": True, "message": msg}


@_atomic
def void_overdue_dcs(conn, *, created_by="system", season=None, now=None):
    """Job wrapper: void every DC past its fee window. Safe to run twice."""
    ts = _now(now)
    today = ts.astimezone(ET).date()
    rows = _all(conn, """select c.upid from contracts c join prospect_status s using (upid)
                          where c.valid_to is null and c.kind = 'prospect' and c.prospect_type = 'DC'
                            and s.mlb_debut is not null and extract(month from s.mlb_debut) <> %s
                            and s.mlb_debut + %s < %s order by c.upid""",
                (FEE_EXEMPT_MONTH, DEBUT_FEE_WINDOW_DAYS, today))
    done = [void_dc(conn, r["upid"], created_by=created_by, season=season, now=ts)["message"] for r in rows]
    return {"voided": len(done), "message": f"{len(done)} development contract(s) voided."}


def over_fbp_limits(status, limits) -> list[str]:
    """Which FBP prospect limits a prospect_status row is over (Art. III s05)."""
    over = []
    if status.get("pa") is not None and status["pa"] > limits["pa"]:
        over.append(f"{status['pa']} PA (limit {limits['pa']})")
    if status.get("ip") is not None and status["ip"] > limits["ip"]:
        over.append(f"{status['ip']} IP (limit {limits['ip']})")
    if status.get("appearances") is not None and status["appearances"] > limits["appearances"]:
        over.append(f"{status['appearances']} appearances (limit {limits['appearances']})")
    if status.get("age") is not None and status["age"] >= limits["age"]:
        over.append(f"age {status['age']} (limit {limits['age']})")
    return over


@_atomic
def graduate(conn, upid, *, created_by, season=None, team=None, forced=False, slot="active", now=None):
    """End the prospect contract and open a keeper contract: TC-BC-1 (BC), TC-1 (international rookie), else TC-R."""
    ts, season = _ts_season(conn, now, season)
    if slot not in ("active", "na"):
        raise RuleError("a graduate goes to an active or NA slot")
    c = _locked_contract(conn, upid, team=team, kind="prospect")
    before = _roster_before(conn, c["team_abbr"], season)
    name = _player(conn, upid)["name"]
    if forced:
        lim = _one(conn, "select * from prospect_limits where season = %s", (season,))
        st = _one(conn, "select * from prospect_status where upid = %s", (upid,))
        over = over_fbp_limits(st, lim) if st and lim else []
        if not over:
            raise RuleError(f"{name} is not over any FBP prospect limit")
    if c["prospect_type"] == "BC":
        entry = "graduate_bc"
    elif c["international_rookie"]:
        entry = "graduate_international"
    else:
        entry = "graduate"
    tier = _entry_tier(conn, entry)
    if slot == "active" and not forced:
        _check_can_activate(conn, c["team_abbr"], upid, season)
    _close_contract(conn, c["id"], "graduated", ts)
    cid = _open_contract(conn, upid=upid, team_abbr=c["team_abbr"], kind="keeper", tier=tier,
                         acquired_via="graduation", international_rookie=c["international_rookie"], valid_from=ts)
    _set_slot(conn, upid, slot, ts, season)
    _roster_changed(conn, c["team_abbr"], [upid], ts)
    if forced:    # the one move that may leave a roster over: the team is told and has until Monday
        _sync_team_violations(conn, c["team_abbr"], season, ts)
    else:
        _after_roster_move(conn, c["team_abbr"], season, ts, before)
    msg = f"{name} graduated from {c['prospect_type']} to a {tier} keeper contract ({slot} slot)."
    _event(conn, upid, "graduation", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract=tier)
    return {"contract_id": cid, "tier": tier, "message": msg}


@_atomic
def retain_bc(conn, upid, *, created_by="system", season=None, choice=None, snapshot_date=None, now=None):
    """At PAD: a BC in the official Nov 1 Top 100 keeps BC free.

    A BC outside the list is not changed unless `choice` is given:
    'repurchase' (pay the BC price again) or 'DC' / 'PC' (drop to that contract at its PAD price).
    """
    ts, season = _ts_season(conn, now, season)
    c = _locked_contract(conn, upid, kind="prospect")
    name = _player(conn, upid)["name"]
    if c["bc_decision_season"] == season:   # idempotent: a second call never charges again
        d = c["bc_decision"]
        return {"retained": d == "retained", "charged": 0, "already_decided": True, "prospect_type": c["prospect_type"],
                "message": f"{name}: the {season} Blue Chip decision is already recorded ({d}); nothing charged."}
    if c["prospect_type"] != "BC":
        raise RuleError(f"{name} is not on a Blue Chip contract")
    if snapshot_date is None:
        snap = _one(conn, """select max(snapshot_date) as d from top100_snapshots
                              where official and snapshot_date >= make_date(%s, 1, 1)
                                and snapshot_date < make_date(%s, 1, 1)""", (season - 1, season))
        snapshot_date = snap["d"] if snap else None
    if snapshot_date is None:
        raise RuleError(f"no official Top 100 snapshot for {season - 1}")
    on_list = _one(conn, "select rank from top100_snapshots where official and snapshot_date = %s and upid = %s",
                   (snapshot_date, upid))
    st = _one(conn, "select over_mlb_limits, over_fbp_limits from prospect_status where upid = %s", (upid,))
    # Art. III s04: over MLB rookie limits but not FBP limits and not graduated still retains
    exempt = bool(st and st["over_mlb_limits"] and not st["over_fbp_limits"])
    if on_list or exempt:
        _exec(conn, "update contracts set bc_decision = 'retained', bc_decision_season = %s where id = %s", (season, c["id"]))
        msg = f"{name} keeps his Blue Chip contract free" + (f" (Top 100 #{on_list['rank']})." if on_list else " (over MLB limits only).")
        _event(conn, upid, "bc_retained", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract="BC")
        return {"retained": True, "charged": 0, "message": msg}
    if choice is None:
        return {"retained": False, "needs_decision": True,
                "message": f"{name} is not on the {snapshot_date} Top 100: repurchase BC or choose DC/PC."}
    if choice == "repurchase":
        price, new_type = _price(conn, season, "bc"), "BC"
    elif choice in ("DC", "PC"):
        price, new_type = _price(conn, season, choice.lower()), choice
    else:
        raise RuleError("choice must be 'repurchase', 'DC' or 'PC'")
    _spend(conn, c["team_abbr"], price, "prospect_contract", "PAD", season, upid=upid, ref_type="bc_retain",
           ref_id=f"{season}:{upid}", note=f"BC not retained; {choice}", by=created_by)
    _exec(conn, "update contracts set prospect_type = %s, bc_decision = %s, bc_decision_season = %s where id = %s",
          (new_type, choice, season, c["id"]))
    msg = f"{name} was not in the Top 100; {c['team_abbr']} paid ${price} and he is now {new_type}."
    _event(conn, upid, "bc_not_retained", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract=new_type)
    return {"retained": False, "charged": price, "prospect_type": new_type, "message": msg}


# ----------------------------------------------------------------- keepers

def _already_kept(conn, upid, season):
    """A two-way player is kept once: the marker row on either half counts for both."""
    return _one(conn, """select 1 as x from wb_ledger where upid = any(%s) and kind = 'keeper_salary'
                          and ref_type = 'kap' and ref_id = %s""", (_halves(conn, upid), str(season))) is not None


def _kap_keep(conn, c, *, season, by, ts, tier_paid, il=False, rat=False):
    """Charge `tier_paid`'s keeper cost (less IL discount), advance the contract from `tier_paid`."""
    t = _tier(conn, tier_paid)
    if t["keeper_cost"] is None:
        raise RuleError(f"tier {tier_paid} has no keeper cost")
    cost = t["keeper_cost"]
    if il:
        if t["il_discount"] is None:
            raise RuleError(f"{tier_paid} contracts are not eligible for an IL tag")
        cost = max(cost - t["il_discount"], 0)
    name = _player(conn, c["upid"])["name"]
    note = f"{name} kept at {tier_paid}" + (" with IL tag" if il else "") + (" after Reduce a Tier" if rat else "")
    if cost:
        _spend(conn, c["team_abbr"], cost, "keeper_salary", "KAP", season, upid=c["upid"], ref_type="kap",
               ref_id=str(season), note=note, by=by)
    else:  # zero-cost keep still leaves the marker row that makes a second keep impossible
        _credit(conn, c["team_abbr"], 0, "keeper_salary", "KAP", season, upid=c["upid"], ref_type="kap",
                ref_id=str(season), note=note, by=by)
    nxt = t["next_tier"]
    _exec(conn, "update contracts set tier = %s where id = %s", (nxt, c["id"]))
    return cost, nxt, note


@_atomic
def keep_player(conn, upid, *, created_by, season=None, team=None, now=None):
    """KAP: charge the stored tier's keeper cost, then advance to next_tier for the following season."""
    ts, season = _ts_season(conn, now, season)
    _require_window(conn, season, "KAP", ts, "keeping a player")
    c = _locked_contract(conn, upid, team=team, kind="keeper")
    if _already_kept(conn, upid, season):
        raise RuleError(f"{_player(conn, upid)['name']} was already kept in the {season} KAP")
    cost, nxt, note = _kap_keep(conn, c, season=season, by=created_by, ts=ts, tier_paid=c["tier"])
    _sync_twin(conn, upid)
    msg = f"{note}: ${cost} charged; now {nxt}."
    _event(conn, upid, "keeper_kept", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract=nxt)
    return {"charged": cost, "tier": nxt, "message": msg}


def _il_ineligible_until(conn, season, ts):
    """KAP end date + 5 weeks, from seasons.dates['kap_end_date']; if the season has no such date, today + 35 days."""
    row = _one(conn, "select dates->>'kap_end_date' as d from seasons where year = %s", (season,))
    if row and row["d"]:
        return date.fromisoformat(row["d"]) + timedelta(days=IL_INELIGIBLE_DAYS)
    return ts.astimezone(ET).date() + timedelta(days=IL_INELIGIBLE_DAYS)


@_atomic
def il_tag(conn, upid, *, created_by, approved_by, season=None, team=None, now=None):
    """KAP: keep with the IL discount (TC -10, VC -15, FC -35). One per contract family per team. Admin approves."""
    ts, season = _ts_season(conn, now, season)
    if not approved_by:
        raise RuleError("an admin must approve an IL tag")
    _require_window(conn, season, "KAP", ts, "an IL tag")
    c = _locked_contract(conn, upid, team=team, kind="keeper")
    name = _player(conn, upid)["name"]
    t = _tier(conn, c["tier"])
    if t["il_discount"] is None:
        raise RuleError(f"{name} is on {c['tier']}, which can't take an IL tag")
    if _already_kept(conn, upid, season):
        raise RuleError(f"{name} was already kept in the {season} KAP")
    # open AND closed contracts count: a tagged player who was released or traded still used the allowance
    used = _one(conn, """select 1 as x from contracts where il_tag_team = %s and il_tag
                          and il_tag_season = %s and il_tag_family = %s""", (c["team_abbr"], season, t["family"]))
    if used:
        raise RuleError(f"{c['team_abbr']} already used its {t['family']} IL tag for {season}")
    cost, nxt, note = _kap_keep(conn, c, season=season, by=created_by, ts=ts, tier_paid=c["tier"], il=True)
    _exec(conn, """update contracts set il_tag = true, il_tag_season = %s, il_tag_family = %s, il_tag_team = %s,
                          il_ineligible_until = %s where id = %s""",
          (season, t["family"], c["team_abbr"], _il_ineligible_until(conn, season, ts), c["id"]))
    _sync_twin(conn, upid)
    msg = f"{note}: ${cost} charged (approved by {approved_by}); now {nxt}."
    _event(conn, upid, "il_tag", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract=nxt)
    return {"charged": cost, "tier": nxt, "message": msg}


@_atomic
def reduce_a_tier(conn, upid, *, created_by, season=None, team=None, now=None):
    """KAP: pay the RaT price, drop the stored tier one step, pay that tier's cost, advance from it."""
    ts, season = _ts_season(conn, now, season)
    _require_window(conn, season, "KAP", ts, "Reduce a Tier")
    c = _locked_contract(conn, upid, team=team, kind="keeper")
    name = _player(conn, upid)["name"]
    t = _tier(conn, c["tier"])
    if t["family"] == "TC" or t["lower_tier"] is None:
        raise RuleError(f"{name} is on {c['tier']}, which can't be reduced (not on TC, and not into TC)")
    if _already_kept(conn, upid, season):
        raise RuleError(f"{name} was already kept in the {season} KAP")
    rat_price = _price(conn, season, "rat")
    _spend(conn, c["team_abbr"], rat_price, "rat", "KAP", season, upid=upid, ref_type="kap", ref_id=str(season),
           note=f"Reduce a Tier for {name}: {c['tier']} to {t['lower_tier']}", by=created_by)
    cost, nxt, note = _kap_keep(conn, c, season=season, by=created_by, ts=ts, tier_paid=t["lower_tier"], rat=True)
    _exec(conn, "update contracts set rat_count = rat_count + 1 where id = %s", (c["id"],))
    _sync_twin(conn, upid)
    msg = f"{name} reduced {c['tier']} to {t['lower_tier']}: ${rat_price} RaT + ${cost} salary; now {nxt}."
    _event(conn, upid, "reduce_a_tier", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract=nxt)
    return {"charged": rat_price + cost, "rat_price": rat_price, "salary": cost, "tier": nxt, "message": msg}


@_atomic
def assign_keeper_draft_pick(conn, upid, team, draft_round, *, created_by, season=None, now=None):
    """Keeper Draft pick: tier comes from the round (rounds 1-3 VC-1, others TC-1), not from carried_tier."""
    ts, season = _ts_season(conn, now, season)
    _team(conn, team)
    p = _player(conn, upid)
    _lock(conn, team)
    halves = _halves(conn, upid)     # a two-way player is one pick and one contract, on both of his rows
    if _one(conn, "select 1 as x from contracts where upid = any(%s) and valid_to is null", (halves,)):
        raise RuleError(f"{p['name']} already has an open contract")
    entry = f"keeper_draft_r{draft_round}"
    if not _one(conn, "select 1 as x from contract_entry_tiers where entry = %s", (entry,)):
        entry = "keeper_draft_other"
    tier = _entry_tier(conn, entry)
    cids = [_open_contract(conn, upid=u, team_abbr=team, kind="keeper", tier=tier, acquired_via="keeper_draft",
                           acquired_round=draft_round, valid_from=ts) for u in halves]
    for u in halves:
        _set_slot(conn, u, "active", ts)
    cid = cids[0]
    msg = f"{team} drafted {p['name']} in round {draft_round}: {tier} contract."
    _event(conn, upid, "keeper_draft", msg, team=team, season=season, by=created_by, ts=ts, contract=tier)
    return {"contract_id": cid, "tier": tier, "message": msg}


# ------------------------------------------------------- release / FA / slots

@_atomic
def release(conn, upid, *, created_by, season=None, team=None, reason="released", now=None):
    """End the team's contract. The player keeps his tier as carried_tier for the next owner.
    A two-way player is released as a package: both rows (Art. V s03 Clause 1)."""
    ts, season = _ts_season(conn, now, season)
    if reason not in ("released", "not_kept"):
        raise RuleError("reason must be 'released' or 'not_kept'")
    c = _locked_contract(conn, upid, team=team)
    before = _roster_before(conn, c["team_abbr"], season)
    name = _player(conn, upid)["name"]
    halves = _halves(conn, upid)
    for row in _all(conn, "select id from contracts where upid = any(%s) and valid_to is null", (halves,)):
        _close_contract(conn, row["id"], reason, ts)
    if c["kind"] == "keeper":
        _exec(conn, "update players set carried_tier = %s where upid = any(%s)", (c["tier"], halves))
    _exec(conn, "delete from roster_slots where upid = any(%s)", (halves,))
    _roster_changed(conn, c["team_abbr"], halves, ts)
    _after_roster_move(conn, c["team_abbr"], season, ts, before)
    carried = f" He keeps his {c['tier']} tier." if c["kind"] == "keeper" else ""
    msg = f"{c['team_abbr']} {reason.replace('_', ' ')} {name}.{carried}"
    _event(conn, upid, reason, msg, team=c["team_abbr"], season=season, by=created_by, ts=ts, contract=c["tier"] or c["prospect_type"])
    return {"carried_tier": c["tier"] if c["kind"] == "keeper" else None, "released": halves, "message": msg}


@_atomic
def acquire_free_agent(conn, upid, team, *, created_by, season=None, slot="active", with_twin=False, now=None):
    """Open a keeper contract at the player's carried_tier (TC-1 if he has none).

    A two-way player is one contract on both of his rows. The half named here goes to `slot`. His other
    half is optioned, which uses one of that half's options ("must announce and use an option on the
    version not added", Art. V s03 Clause 1), unless with_twin puts both halves in `slot`."""
    ts, season = _ts_season(conn, now, season)
    _team(conn, team)
    p = _player(conn, upid)
    _lock(conn, team)
    if slot not in SLOTS:
        raise RuleError(f"slot must be one of {SLOTS}")
    before = _roster_before(conn, team, season)
    halves = _halves(conn, upid)
    if _one(conn, "select 1 as x from contracts where upid = any(%s) and valid_to is null", (halves,)):
        raise RuleError(f"{p['name']} is owned and can't be added as a free agent")
    tier = p["carried_tier"] or _entry_tier(conn, "free_agent_default")
    cid = None
    for u in halves:
        to = slot if (u == upid or with_twin) else "optioned"
        if to == "active":
            _check_can_activate(conn, team, u, season)
        new = _open_contract(conn, upid=u, team_abbr=team, kind="keeper", tier=tier, acquired_via="free_agent", valid_from=ts)
        cid = cid or new
        _set_slot(conn, u, to, ts, season)
        if to == "optioned":
            _use_option(conn, new, u, season, ts, created_by)
    _after_roster_move(conn, team, season, ts, before)
    msg = f"{team} added {p['name']} as a free agent at {tier}."
    _event(conn, upid, "free_agent_add", msg, team=team, season=season, by=created_by, ts=ts, contract=tier)
    return {"contract_id": cid, "tier": tier, "message": msg}


def _use_option(conn, contract_id, upid, season, ts, by):
    """Record one option against this half's contract. RuleError when none are left this season."""
    cap = _limits(conn, season)["two_way_options_max"]
    used = _one(conn, "select count(*) as n from two_way_options where contract_id = %s and season = %s",
                (contract_id, season))["n"]
    if used >= cap:
        raise RuleError(f"{_player(conn, upid)['name']} has no options left for {season} ({used} of {cap} used); "
                        "the only move left is releasing both halves")
    _exec(conn, "insert into two_way_options (contract_id, upid, season, optioned_at, created_by) values (%s, %s, %s, %s, %s)",
          (contract_id, upid, season, ts, by))
    return used + 1, cap


@_atomic
def option_two_way(conn, upid, *, created_by, season=None, team=None, now=None):
    """Option one half of a two-way player: he leaves the 26 but stays owned (Art. V s03 Clause 1).

    Each half can be optioned roster_limits.two_way_options_max times a season. A trade opens new
    contracts, so the receiving team's options start again. One half has to stay on the roster, so a
    half can't be optioned while the other one is. Recalling him is move_slot(upid, 'active'), which
    checks the roster maximums like any other activation."""
    ts, season = _ts_season(conn, now, season)
    c = _locked_contract(conn, upid, team=team, kind="keeper")
    name = _player(conn, upid)["name"]
    twin = _twin(conn, upid)
    if not twin:
        raise RuleError(f"{name} is not a two-way player; only one half of a two-way player can be optioned")
    slots = {r["upid"]: r["slot"] for r in _all(conn, "select upid, slot from roster_slots where upid = any(%s)", ([upid, twin],))}
    if slots.get(upid) == "optioned":
        raise RuleError(f"{name} is already optioned")
    if slots.get(twin) == "optioned":
        raise RuleError(f"{_player(conn, twin)['name']} is already optioned, and one half of a two-way player "
                        "has to stay on the roster")
    before = _roster_before(conn, c["team_abbr"], season)
    used, cap = _use_option(conn, c["id"], upid, season, ts, created_by)
    _set_slot(conn, upid, "optioned", ts, season)
    if slots.get(upid) == "active":
        _roster_changed(conn, c["team_abbr"], [upid], ts)
    _after_roster_move(conn, c["team_abbr"], season, ts, before)
    msg = f"{c['team_abbr']} optioned {name} ({used} of {cap} options used in {season})."
    _event(conn, upid, "two_way_option", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts)
    return {"slot": "optioned", "options_used": used, "options_max": cap, "message": msg}


@_atomic
def move_slot(conn, upid, slot, *, created_by, season=None, team=None, now=None):
    """Move a player between active, il, na and farm, checking the roster maximums for active."""
    ts, season = _ts_season(conn, now, season)
    if slot not in SLOTS:
        raise RuleError(f"slot must be one of {SLOTS}")
    c = _locked_contract(conn, upid, team=team)
    cur = _one(conn, "select slot from roster_slots where upid = %s", (upid,))
    if cur and cur["slot"] == slot:
        return {"slot": slot, "message": "already there"}
    before = _roster_before(conn, c["team_abbr"], season)
    if slot == "active":
        _check_can_activate(conn, c["team_abbr"], upid, season)
    _set_slot(conn, upid, slot, ts, season)
    if cur and cur["slot"] == "active":
        _roster_changed(conn, c["team_abbr"], [upid], ts)
    _after_roster_move(conn, c["team_abbr"], season, ts, before)
    name = _player(conn, upid)["name"]
    msg = f"{name} moved to the {slot} slot."
    _event(conn, upid, "slot_move", msg, team=c["team_abbr"], season=season, by=created_by, ts=ts)
    return {"slot": slot, "message": msg}


@_atomic
def transfer(conn, upid, from_team, to_team, *, created_by, season=None, ref_id=None, now=None):
    """Trade: close the contract ('traded') and open an identical one for the new team."""
    ts, season = _ts_season(conn, now, season)
    _team(conn, from_team)
    _team(conn, to_team)
    if from_team == to_team:
        raise RuleError("a trade needs two different teams")
    _lock(conn, from_team, to_team)
    c = _one(conn, "select * from contracts where upid = %s and valid_to is null for update", (upid,))
    name = _player(conn, upid)["name"]
    if not c or c["team_abbr"] != from_team:
        raise RuleError(f"{name} is not on {from_team}")
    _close_contract(conn, c["id"], "traded", ts)
    cid = _open_contract(
        conn, upid=upid, team_abbr=to_team, kind=c["kind"], tier=c["tier"], prospect_type=c["prospect_type"],
        acquired_via="trade", acquired_round=c["acquired_round"], il_tag=c["il_tag"], il_tag_season=c["il_tag_season"],
        il_tag_family=c["il_tag_family"], il_tag_team=c["il_tag_team"], il_ineligible_until=c["il_ineligible_until"],
        bc_decision=c["bc_decision"], bc_decision_season=c["bc_decision_season"], rat_count=c["rat_count"], international_rookie=c["international_rookie"],
        valid_from=ts)
    _roster_changed(conn, from_team, [upid], ts)
    msg = f"{name} traded from {from_team} to {to_team}" + (f" ({ref_id})." if ref_id else ".")
    _event(conn, upid, "trade", msg, team=to_team, season=season, by=created_by, ts=ts, contract=c["tier"] or c["prospect_type"])
    return {"contract_id": cid, "message": msg}


# ------------------------------------------------------------------- money

@_atomic
def wb_spend(conn, team, amount, kind, phase, season, *, created_by, upid=None, ref_type=None, ref_id=None, note=None):
    """Low-level spend (amount > 0). Fails with 'insufficient WizBucks' and no ledger row if short.

    Only SPEND_KINDS. A penalty goes through penalty(); admin_adjustment and reversal through admin_adjust().
    """
    if kind not in SPEND_KINDS:
        raise RuleError(f"wb_spend can't write a {kind!r} row; allowed: {', '.join(SPEND_KINDS)}")
    _team(conn, team)
    _lock(conn, team)
    lid = _spend(conn, team, amount, kind, phase, season, upid=upid, ref_type=ref_type, ref_id=ref_id, note=note, by=created_by)
    bal = balance(conn, team)
    return {"ledger_id": lid, "balance": bal, "message": f"{team} spent ${amount} ({kind}); balance ${bal}."}


@_atomic
def wb_credit(conn, team, amount, kind, phase, season, *, created_by, upid=None, ref_type=None, ref_id=None, note=None):
    """Low-level credit (amount > 0; an opening_balance may be 0). Only CREDIT_KINDS."""
    if kind not in CREDIT_KINDS:
        raise RuleError(f"wb_credit can't write a {kind!r} row; allowed: {', '.join(CREDIT_KINDS)}")
    if amount is None or amount < 0 or (amount == 0 and kind != "opening_balance"):
        raise RuleError("a credit must be a positive amount")
    _team(conn, team)
    _lock(conn, team)
    lid = _credit(conn, team, amount, kind, phase, season, upid=upid, ref_type=ref_type, ref_id=ref_id, note=note, by=created_by)
    bal = balance(conn, team)
    return {"ledger_id": lid, "balance": bal, "message": f"{team} received ${amount} ({kind}); balance ${bal}."}


@_atomic
def penalty(conn, team, amount, *, rule, created_by, season=None, phase="IN_SEASON", dates=None, upid=None, now=None):
    """Admin confirms a detected violation. The only spend allowed to take a balance below zero."""
    ts, season = _ts_season(conn, now, season)
    if not rule:
        raise RuleError("a penalty needs the rule that was broken")
    if created_by == "system":
        raise RuleError("a penalty is confirmed by an admin, not the system")
    _team(conn, team)
    _lock(conn, team)
    note = f"{rule}" + (f" ({dates})" if dates else "")
    lid = _spend(conn, team, amount, "penalty", phase, season, upid=upid, ref_type="penalty", ref_id=rule, note=note, by=created_by)
    msg = f"{team} fined ${amount}: {note}."
    _event(conn, upid, "penalty", msg, team=team, season=season, by=created_by, ts=ts)
    return {"ledger_id": lid, "balance": balance(conn, team), "message": msg}


@_atomic
def admin_adjust(conn, *, reason, created_by, season=None, phase="IN_SEASON", team=None, amount=None, upid=None,
                 kind="admin_adjustment", reverses_ledger_id=None, set_tier=None, set_prospect_type=None, now=None):
    """Ledger and/or contract fix with a required reason. A negative amount may not overdraw the balance.

    The only path for 'admin_adjustment' and 'reversal' rows. A reversal must name the ledger row it
    reverses (`reverses_ledger_id`); it is recorded with ref_type='reversal', ref_id=<that id>, and a row
    can be reversed once.
    """
    ts, season = _ts_season(conn, now, season)
    if not (reason and reason.strip()):
        raise RuleError("an admin adjustment needs a reason")
    if kind not in ("admin_adjustment", "reversal"):
        raise RuleError("kind must be 'admin_adjustment' or 'reversal'")
    out = {}
    notes = []
    ref_type, ref_id = "admin", None
    if kind == "reversal":
        if reverses_ledger_id is None:
            raise RuleError("a reversal must name the ledger row it reverses")
        ref_type, ref_id = "reversal", str(reverses_ledger_id)
        orig = _one(conn, "select team_abbr from wb_ledger where id = %s", (reverses_ledger_id,))
        if not orig:
            raise RuleError(f"ledger row {reverses_ledger_id} does not exist")
        if team is not None and team != orig["team_abbr"]:
            raise RuleError(f"ledger row {reverses_ledger_id} belongs to {orig['team_abbr']}, not {team}")
        team = orig["team_abbr"]
        if _one(conn, "select 1 as x from wb_ledger where ref_type = 'reversal' and ref_id = %s", (ref_id,)):
            raise RuleError(f"ledger row {reverses_ledger_id} was already reversed")
    elif reverses_ledger_id is not None:
        raise RuleError("reverses_ledger_id is only for kind='reversal'")
    if amount:
        if not team:
            raise RuleError("a ledger adjustment needs a team")
        _team(conn, team)
        _lock(conn, team)
        if amount > 0:
            out["ledger_id"] = _credit(conn, team, amount, kind, phase, season, upid=upid, ref_type=ref_type, ref_id=ref_id, note=reason, by=created_by)
        else:
            out["ledger_id"] = _spend(conn, team, -amount, kind, phase, season, upid=upid, ref_type=ref_type, ref_id=ref_id, note=reason, by=created_by)
        notes.append(f"{team} {amount:+d} WB")
    if set_tier or set_prospect_type:
        if not upid:
            raise RuleError("a contract fix needs a upid")
        c = _locked_contract(conn, upid)
        if set_tier:
            _tier(conn, set_tier)
            if c["kind"] != "keeper" or set_tier == "P":
                raise RuleError("a keeper tier can only be set on a keeper contract, and not to 'P'")
            _exec(conn, "update contracts set tier = %s where id = %s", (set_tier, c["id"]))
            notes.append(f"tier {c['tier']} to {set_tier}")
        if set_prospect_type:
            if c["kind"] != "prospect" or set_prospect_type not in PROSPECT_TYPES:
                raise RuleError("a prospect type can only be set on a prospect contract")
            _exec(conn, "update contracts set prospect_type = %s where id = %s", (set_prospect_type, c["id"]))
            notes.append(f"prospect type {c['prospect_type']} to {set_prospect_type}")
        team = team or c["team_abbr"]
    if kind == "reversal" and "ledger_id" not in out:
        raise RuleError("a reversal needs a non-zero amount")
    if not notes:
        raise RuleError("nothing to adjust")
    msg = f"Admin fix by {created_by}: " + "; ".join(notes) + f". Reason: {reason}"
    _event(conn, upid, "admin_adjust", msg, team=team, season=season, by=created_by, ts=ts)
    out["message"] = msg
    return out


# ------------------------------------------------------------ automatic jobs

_LEDGER_PHASE = {"PRIOR_SEASON": "OFFSEASON"}


@_atomic
def close_phase_rollover(conn, season, from_phase, to_phase, created_by="system"):
    """Carry up to the cap into the next phase and forfeit the rest, both as ledger rows. Safe to run twice.

    Writes, per team: a `rollover_forfeit` row for the excess (if any) and a `rollover_in` row
    recording what was carried. The carried money is not moved (the balance is the ledger), so the
    rollover_in row has amount 0 and the carried amount is in its note; it also marks the team done.
    Refuses (RuleError, nothing written) if a team that hasn't been rolled over yet already has the next
    phase's installment: the installment would be counted as carried money.
    """
    cap_row = _one(conn, "select cap from wb_rollover_caps where season = %s and from_phase = %s and to_phase = %s",
                   (season, from_phase, to_phase))
    if not cap_row:
        raise RuleError(f"no rollover cap for {from_phase} to {to_phase} in {season}")
    cap = cap_row["cap"]
    ref_id = f"{season}:{from_phase}>{to_phase}"
    out_phase = _LEDGER_PHASE.get(from_phase, from_phase)
    results = []
    for t in _all(conn, "select abbr from teams where active order by abbr"):
        abbr = t["abbr"]
        _lock(conn, abbr)
        if _one(conn, "select 1 as x from wb_ledger where team_abbr = %s and kind = 'rollover_in' and ref_type = 'rollover' and ref_id = %s",
                (abbr, ref_id)):
            continue
        nxt = f"{season}:{to_phase}"
        if _one(conn, "select 1 as x from wb_ledger where team_abbr = %s and kind = 'installment' and ref_type = 'installment' and ref_id = %s",
                (abbr, nxt)):
            raise RuleError(f"{abbr} already has its {to_phase} installment for {season}: the rollover must run before it "
                            "or the installment would be counted as carried money")
        bal = balance(conn, abbr)
        carried = max(min(bal, cap), 0)
        forfeit = max(bal - carried, 0)
        if forfeit:
            _spend(conn, abbr, forfeit, "rollover_forfeit", out_phase, season, ref_type="rollover", ref_id=ref_id,
                   note=f"{from_phase} to {to_phase}: ${bal} on hand, cap ${cap}, forfeited ${forfeit}", by=created_by)
        _credit(conn, abbr, 0, "rollover_in", to_phase if to_phase in ("PAD", "KAP", "APA") else "OFFSEASON", season,
                ref_type="rollover", ref_id=ref_id, note=f"{from_phase} to {to_phase}: carried ${carried} of ${bal} (cap ${cap})",
                by=created_by)
        results.append({"team": abbr, "carried": carried, "forfeited": forfeit})
    return {"teams": results, "message": f"{from_phase} to {to_phase} rollover: {len(results)} team(s) processed."}


# The season boundary (Art. I s02.2, Art. IV s02.3.1): leftover WizBucks carry into the new season, up to the
# PRIOR_SEASON cap into each of PAD, KAP and APA, split the way the manager asks.
SEASON_ROLLOVER_PHASES = ("PAD", "KAP", "APA")


def _season_rollover_ref(season, phase=None):
    return f"{season}:PRIOR_SEASON>{phase}" if phase else f"{season}:PRIOR_SEASON"


def _season_rollover_caps(conn, season):
    caps = {r["to_phase"]: r["cap"] for r in _all(
        conn, "select to_phase, cap from wb_rollover_caps where season = %s and from_phase = 'PRIOR_SEASON'", (season,))}
    if not caps:
        raise RuleError(f"no season rollover caps for {season}")
    return caps


def _season_rollover_applied(conn, team, season):
    return _one(conn, """select 1 as x from wb_ledger where team_abbr = %s and kind = 'rollover_in'
                          and ref_type = 'rollover' and ref_id = %s""", (team, _season_rollover_ref(season, "PAD"))) is not None


def season_rollover_state(conn, team, season=None):
    """For the website's rollover step: what the team has left, the cap into each installment, what it has
    declared so far, and whether the rollover has already been applied (after which nothing can change)."""
    season = _season(conn, season)
    _team(conn, team)
    caps = _season_rollover_caps(conn, season)
    declared = {r["to_phase"]: r["amount"] for r in _all(
        conn, "select to_phase, amount from wb_rollover_declarations where season = %s and team_abbr = %s", (season, team))}
    return {"team": team, "season": season, "balance": balance(conn, team),
            "applied": _season_rollover_applied(conn, team, season),
            "phases": [{"phase": ph, "cap": caps[ph], "declared": declared.get(ph)}
                       for ph in SEASON_ROLLOVER_PHASES if ph in caps]}


@_atomic
def declare_season_rollover(conn, team, amounts, *, created_by, season=None):
    """Preseason: how much of last season's leftover WizBucks `team` carries into each installment.

    `amounts` is {'PAD': n, 'KAP': n, 'APA': n}; a phase left out is 0. Each is limited by its PRIOR_SEASON cap
    and the total by what the team has now. A team can declare again until apply_season_rollover runs (when
    PAD opens); whatever is not declared is forfeited then."""
    season = _season(conn, season)
    _team(conn, team)
    _lock(conn, team)
    if _season_rollover_applied(conn, team, season):
        raise RuleError(f"the {season} season rollover has already been applied for {team}")
    caps = _season_rollover_caps(conn, season)
    unknown = sorted(set(amounts) - set(caps))
    if unknown:
        raise RuleError(f"rollover goes into {', '.join(SEASON_ROLLOVER_PHASES)}, not {', '.join(unknown)}")
    declared = {}
    for phase in SEASON_ROLLOVER_PHASES:
        if phase not in caps:
            continue
        amt = amounts.get(phase, 0)
        if isinstance(amt, bool) or not isinstance(amt, int) or amt < 0:
            raise RuleError(f"the {phase} amount must be a whole number of WizBucks, 0 or more")
        if amt > caps[phase]:
            raise RuleError(f"at most ${caps[phase]} can roll over into {phase} (asked for ${amt})")
        declared[phase] = amt
    total, bal = sum(declared.values()), balance(conn, team)
    if total > max(bal, 0):
        raise RuleError(f"{team} has ${bal} left over and can't carry ${total}")
    for phase, amt in declared.items():
        _exec(conn, """insert into wb_rollover_declarations (season, team_abbr, to_phase, amount, declared_by)
                       values (%s, %s, %s, %s, %s)
                       on conflict (season, team_abbr, to_phase)
                       do update set amount = excluded.amount, declared_by = excluded.declared_by, declared_at = now()""",
              (season, team, phase, amt, created_by))
    forfeit = max(bal, 0) - total
    split = ", ".join(f"${amt} into {phase}" for phase, amt in declared.items())
    msg = f"{team} will carry {split}" + (f"; ${forfeit} will be forfeited." if forfeit else ".")
    return {"declared": declared, "total": total, "forfeit": forfeit, "message": msg}


@_atomic
def apply_season_rollover(conn, season, created_by="system"):
    """Apply every team's season rollover, once, before the PAD installment. Safe to run twice.

    Per team: the PAD share stays in the balance; the KAP and APA shares are set aside (`rollover_hold`) and
    credit_installment gives them back with those installments; the rest is forfeited. A team that declared
    nothing carries as much as the caps allow, PAD first, then KAP, then APA. If the balance has dropped since
    the declaration, the shares are honoured in that same order until the money runs out. Refuses if an
    unprocessed team already has its PAD installment, which would be counted as leftover money."""
    caps = _season_rollover_caps(conn, season)
    results = []
    for t in _all(conn, "select abbr from teams where active order by abbr"):
        abbr = t["abbr"]
        _lock(conn, abbr)
        if _season_rollover_applied(conn, abbr, season):
            continue
        if _one(conn, "select 1 as x from wb_ledger where team_abbr = %s and kind = 'installment' and ref_type = 'installment' and ref_id = %s",
                (abbr, f"{season}:PAD")):
            raise RuleError(f"{abbr} already has its PAD installment for {season}: the season rollover must run before it "
                            "or the installment would be counted as leftover money")
        bal = balance(conn, abbr)
        declared = {r["to_phase"]: r["amount"] for r in _all(
            conn, "select to_phase, amount from wb_rollover_declarations where season = %s and team_abbr = %s", (season, abbr))}
        wanted = declared or caps
        left, carried = max(bal, 0), {}
        for phase in SEASON_ROLLOVER_PHASES:
            carried[phase] = min(wanted.get(phase, 0), caps.get(phase, 0), left)
            left -= carried[phase]
        if left:
            _spend(conn, abbr, left, "rollover_forfeit", "OFFSEASON", season, ref_type="rollover",
                   ref_id=_season_rollover_ref(season), note=f"season rollover: ${bal} left over, forfeited ${left}", by=created_by)
        for phase in ("KAP", "APA"):
            if carried[phase]:
                _spend(conn, abbr, carried[phase], "rollover_hold", "OFFSEASON", season, ref_type="rollover",
                       ref_id=_season_rollover_ref(season, phase), note=f"season rollover: ${carried[phase]} set aside for {phase}",
                       by=created_by)
        _credit(conn, abbr, 0, "rollover_in", "PAD", season, ref_type="rollover", ref_id=_season_rollover_ref(season, "PAD"),
                note=f"season rollover: ${bal} left over; carried ${carried['PAD']} into PAD, ${carried['KAP']} held for KAP, "
                     f"${carried['APA']} held for APA, forfeited ${left}" + ("" if declared else " (nothing declared)"),
                by=created_by)
        results.append({"team": abbr, "carried": carried, "forfeited": left, "declared": bool(declared)})
    return {"teams": results, "message": f"season rollover into {season}: {len(results)} team(s) processed."}


@_atomic
def credit_installment(conn, season, installment, created_by="system"):
    """Credit PAD / KAP / APA / PTDA by bracket, plus finish rewards. Safe to run twice."""
    if installment not in ("PAD", "KAP", "APA", "PTDA"):
        raise RuleError("installment must be PAD, KAP, APA or PTDA")
    phase = "IN_SEASON" if installment == "PTDA" else installment
    ref_id = f"{season}:{installment}"
    results, missing = [], []
    teams = _all(conn, "select abbr from teams where active order by abbr")
    for t in teams:
        abbr = t["abbr"]
        _lock(conn, abbr)
        brackets = {"PAD": season - 1, "PTDA": season}.get(installment)
        if brackets is None:
            bracket, rank = "all", None
        else:
            ts_row = _one(conn, "select bracket, final_rank from team_seasons where team_abbr = %s and season = %s", (abbr, brackets))
            if not ts_row or not ts_row["bracket"]:
                missing.append(abbr)
                continue
            bracket, rank = ts_row["bracket"], ts_row["final_rank"]
        amt = _one(conn, "select amount from wb_installments where season = %s and installment = %s and bracket = %s",
                   (season, installment, bracket))
        if not amt:
            raise RuleError(f"no {installment} installment for bracket {bracket!r} in {season}")
        if installment == "KAP":   # finish rewards use the prior season's final rank
            ts_row = _one(conn, "select final_rank from team_seasons where team_abbr = %s and season = %s", (abbr, season - 1))
            rank = ts_row["final_rank"] if ts_row else None
        row = {"team": abbr, "amount": 0, "reward": 0, "rollover": 0}
        if not _one(conn, "select 1 as x from wb_ledger where team_abbr = %s and kind = 'installment' and ref_type = 'installment' and ref_id = %s",
                    (abbr, ref_id)):
            _credit(conn, abbr, amt["amount"], "installment", phase, season, ref_type="installment", ref_id=ref_id,
                    note=f"{installment} installment ({bracket})", by=created_by)
            row["amount"] = amt["amount"]
        if rank is not None and not _one(conn, "select 1 as x from wb_ledger where team_abbr = %s and kind = 'finish_reward' and ref_type = 'installment' and ref_id = %s",
                                         (abbr, ref_id)):
            rw = _one(conn, "select amount from wb_finish_rewards where season = %s and installment = %s and final_rank = %s",
                      (season, installment, rank))
            if rw:
                _credit(conn, abbr, rw["amount"], "finish_reward", phase, season, ref_type="installment", ref_id=ref_id,
                        note=f"{installment} finish reward for finishing {rank} in {season - 1}", by=created_by)
                row["reward"] = rw["amount"]
        if installment in ("KAP", "APA"):     # give back the share the season rollover set aside for this installment
            ref = _season_rollover_ref(season, installment)
            held = _one(conn, """select -amount as amount from wb_ledger where team_abbr = %s and kind = 'rollover_hold'
                                  and ref_type = 'rollover' and ref_id = %s""", (abbr, ref))
            if held and not _one(conn, """select 1 as x from wb_ledger where team_abbr = %s and kind = 'rollover_in'
                                           and ref_type = 'rollover' and ref_id = %s""", (abbr, ref)):
                _credit(conn, abbr, held["amount"], "rollover_in", phase, season, ref_type="rollover", ref_id=ref,
                        note=f"season rollover: ${held['amount']} carried into {installment}", by=created_by)
                row["rollover"] = held["amount"]
        results.append(row)
    if missing:
        raise RuleError(f"{installment} {season} needs a bracket on team_seasons for: {', '.join(missing)}")
    return {"teams": results, "message": f"{installment} {season}: credited {len(results)} team(s)."}


# ------------------------------------------------------- reversing a draft pick (draft room corrections)

@_atomic
def reverse_draft_pick(conn, upid, team, *, created_by, expected_tier=None, expected_prospect_type=None, season=None,
                       note=None, now=None):
    """Undo a draft pick's contract (undo / swap / void in the draft room). Only a contract that is still exactly what
    the draft gave: open, on `team`, acquired via prospect_draft or keeper_draft, no IL tag, no RAT, no BC decision,
    and still the tier (keeper) or prospect type (prospect) the draft gave, passed in as expected_tier /
    expected_prospect_type. Otherwise RuleError says why (an upgraded DC, a traded player...).
    Closes the contract (end_reason 'voided'), deletes the roster slot, frees the prepaid prospect slot and writes a
    player_events row."""
    ts, season = _ts_season(conn, now, season)
    if expected_tier is None and expected_prospect_type is None:
        raise RuleError("reverse_draft_pick needs the tier or prospect type the draft gave")
    name = _player(conn, upid)["name"]
    c = _locked_contract(conn, upid, team=team)      # takes the team lock; RuleError if no open contract or another team
    if c["acquired_via"] not in ("prospect_draft", "keeper_draft"):
        raise RuleError(f"{name}'s contract came from {c['acquired_via']}, not a draft pick")
    if c["il_tag"]:
        raise RuleError(f"{name} has been IL-tagged since the draft")
    if c["rat_count"]:
        raise RuleError(f"{name} has a RAT on his contract since the draft")
    if c["bc_decision"] is not None:
        raise RuleError(f"{name} has a BC decision recorded ({c['bc_decision']})")
    if expected_prospect_type is not None and c["prospect_type"] != expected_prospect_type:
        raise RuleError(f"{name}'s contract is now {c['prospect_type'] or c['tier']}, not the {expected_prospect_type} the pick gave "
                        "(upgraded or changed since the draft)")
    if expected_tier is not None and c["tier"] != expected_tier:
        raise RuleError(f"{name}'s contract is now {c['tier'] or c['prospect_type']}, not the {expected_tier} the pick gave "
                        "(changed since the draft)")
    halves = _halves(conn, upid)     # a two-way player's pick gave both of his rows a contract
    for row in _all(conn, "select id from contracts where upid = any(%s) and valid_to is null", (halves,)):
        _close_contract(conn, row["id"], "voided", ts)
    _exec(conn, "delete from roster_slots where upid = any(%s)", (halves,))
    _exec(conn, "update prospect_draft_slots set filled_upid = null, filled_at = null where filled_upid = %s", (upid,))
    msg = f"{team}'s draft pick ({note or 'draft'}) was reversed; {name} is back in the pool."
    _event(conn, upid, "draft_pick_reversed", msg, team=team, season=season, by=created_by, ts=ts,
           contract=c["tier"] or c["prospect_type"])
    return {"contract_id": c["id"], "message": msg}


# =============================================================== Spec 03 jobs
# Support for the spec's "Automatic jobs". The jobs themselves live in
# league/jobs.py; everything that writes a table is here, so league/actions.py
# stays the only writer of contracts, WizBucks and prospect state.


def _mlb_limits(conn, season):
    lim = _one(conn, "select * from mlb_rookie_limits where season = %s", (season,))
    if not lim:
        raise RuleError(f"no MLB rookie limits for season {season}")
    return lim


def over_mlb_limits(status, limits) -> bool:
    """Whether a prospect_status row is past MLB rookie eligibility (Art. III s04).

    AB and IP only. MLB's definition also ends rookie status at 45 days on an active
    roster, which the Stats API stat groups this reads do not report -- see the note
    on mlb_rookie_limits in migration 0008. Unknown totals count as under the limit.
    """
    if status.get("ab") is not None and status["ab"] > limits["ab"]:
        return True
    if status.get("ip") is not None and status["ip"] > limits["ip"]:
        return True
    return False


@_atomic
def refresh_prospect_status(conn, rows, *, season=None, now=None):
    """Upsert prospect_status from MLB Stats API rows (lineups.mlb_api.fetch_prospect_stats).

    One row per player, keyed by mlb_id -> upid. Returns the upids whose mlb_debut
    appeared for the first time, which is what the debut-watch job acts on.

    mlb_debut only ever comes from the API and is never cleared: a row that comes back
    without one leaves the stored date alone (the API omitting it is not the same as
    the player not having debuted).
    """
    ts, season = _ts_season(conn, now, season)
    fbp = _one(conn, "select * from prospect_limits where season = %s", (season,))
    if not fbp:
        raise RuleError(f"no prospect limits for season {season}")
    mlb = _mlb_limits(conn, season)

    # players.mlb_id is an int column, so the keys have to be ints for `= any(...)`
    by_mlb_id = {}
    for r in rows:
        if r.get("mlb_id") is None:
            continue
        try:
            by_mlb_id[int(r["mlb_id"])] = r
        except (TypeError, ValueError):
            continue
    if not by_mlb_id:
        return {"updated": 0, "new_debuts": [], "unmatched_mlb_ids": [],
                "message": "no prospect rows to refresh."}

    known = _all(conn, """select upid, mlb_id from players
                           where mlb_id is not null and mlb_id = any(%s)""",
                 (list(by_mlb_id),))
    existing = {r["upid"]: r for r in _all(
        conn, "select upid, mlb_debut from prospect_status where upid = any(%s)",
        ([p["upid"] for p in known],))} if known else {}

    new_debuts, updated = [], 0
    unmatched = sorted(set(by_mlb_id) - {p["mlb_id"] for p in known})
    for p in known:
        upid, r = p["upid"], by_mlb_id[p["mlb_id"]]
        status = {"pa": r.get("pa"), "ip": r.get("ip"), "appearances": r.get("appearances"),
                  "age": r.get("age"), "ab": r.get("ab")}
        was = existing.get(upid)
        debut = r.get("mlb_debut")
        if debut is not None and (was is None or was["mlb_debut"] is None):
            new_debuts.append(upid)
        _exec(conn, """insert into prospect_status
                         (upid, mlb_debut, pa, ip, appearances, age, ab,
                          over_mlb_limits, over_fbp_limits, updated_at)
                       values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       on conflict (upid) do update set
                         mlb_debut = coalesce(excluded.mlb_debut, prospect_status.mlb_debut),
                         pa = excluded.pa, ip = excluded.ip, appearances = excluded.appearances,
                         age = excluded.age, ab = excluded.ab,
                         over_mlb_limits = excluded.over_mlb_limits,
                         over_fbp_limits = excluded.over_fbp_limits,
                         updated_at = excluded.updated_at""",
              (upid, debut, status["pa"], status["ip"], status["appearances"], status["age"],
               status["ab"], over_mlb_limits(status, mlb), bool(over_fbp_limits(status, fbp)), ts))
        updated += 1

    msg = f"refreshed {updated} prospect(s); {len(new_debuts)} new debut(s)."
    if unmatched:
        msg += f" {len(unmatched)} MLB id(s) matched no player."
    return {"updated": updated, "new_debuts": new_debuts, "unmatched_mlb_ids": unmatched, "message": msg}


# ================================================================ admins
def require_admin(conn, team):
    """Admins are the teams whose role is 'admin' (config/managers.json). NotAdmin otherwise."""
    row = _one(conn, "select role from teams where abbr = %s and active", (team,))
    if not row or row["role"] != "admin":
        raise NotAdmin(f"{team} is not an admin")


# =========================================================== rule changes
# League rules are rows in the tables below. A rule changes only when one admin proposes it and a different
# admin approves it; approval tells every team (migration 0014, which also stops any other kind of edit).

#: table -> (key columns, value columns, group shown on the admin page)
RULE_TABLES = {
    "roster_limits":     (("season",), ("active_max", "sp_max", "sp_max_with_swing", "pitcher_max", "batter_max",
                                        "catcher_min", "il_max", "na_max", "two_way_options_max", "dc_slot_max"),
                          "Roster limits"),
    "prospect_limits":   (("season",), ("pa", "ip", "appearances", "age"), "Prospect limits"),
    "wb_prices":         (("season", "item"), ("amount",), "Prices"),
    "wb_installments":   (("season", "installment", "bracket"), ("amount",), "Installments"),
    "wb_rollover_caps":  (("season", "from_phase", "to_phase"), ("cap",), "Rollover caps"),
    "wb_finish_rewards": (("season", "installment", "final_rank"), ("amount",), "Finish rewards"),
    "contract_tiers":    (("tier",), ("keeper_cost", "il_discount"), "Keeper contracts"),
}

_RULE_LABELS = {
    "active_max": "Active roster spots", "sp_max": "SP maximum", "sp_max_with_swing": "SP maximum with an SP/RP",
    "pitcher_max": "Pitcher maximum", "batter_max": "Batter maximum", "catcher_min": "Catcher minimum",
    "il_max": "IL spots", "na_max": "NA spots", "two_way_options_max": "Two-way options per half",
    "dc_slot_max": "DC draft slots a team can buy",
    "pa": "Prospect limit: plate appearances", "ip": "Prospect limit: innings pitched",
    "appearances": "Prospect limit: pitching appearances", "age": "Prospect limit: age",
}


def _rule_label(table, column, key):
    if table in ("roster_limits", "prospect_limits"):
        text = _RULE_LABELS[column]
    elif table == "wb_prices":
        text = "Price: " + key["item"].replace("_", " ")
    elif table == "wb_installments":
        text = f"{key['installment']} installment" + ("" if key["bracket"] == "all" else f" ({key['bracket']})")
    elif table == "wb_rollover_caps":
        text = f"Rollover cap, {key['from_phase'].replace('PRIOR_SEASON', 'last season')} to {key['to_phase']}"
    elif table == "wb_finish_rewards":
        text = f"{key['installment']} reward for finishing {key['final_rank']}"
    else:
        text = f"{key['tier']} " + ("keeper cost" if column == "keeper_cost" else "IL tag discount")
    return text + (f", {key['season']}" if "season" in key else "")


def _plain(value):
    """numeric columns come back as Decimal; a whole one reads as an int."""
    if value is None:
        return None
    return int(value) if value == int(value) else float(value)


def list_rules(conn, season):
    """Every rule an admin can change, with its current value, in the order the admin page shows them."""
    out = []
    for table, (keys, columns, group) in RULE_TABLES.items():
        seasonal = "season" in keys
        order = "sort_order, tier" if table == "contract_tiers" else ", ".join(["1"] + [k for k in keys if k != "season"])
        rows = _all(conn, sql.SQL("select * from {} {} order by {}").format(
            sql.Identifier(table), sql.SQL("where season = %s" if seasonal else ""), sql.SQL(order)),
            (season,) if seasonal else ())
        for row in rows:
            key = {k: row[k] for k in keys}
            for column in columns:
                if row[column] is None:
                    continue        # e.g. a tier with no keeper cost or no IL discount: not a rule to change
                out.append({"table": table, "column": column, "key": key, "group": group,
                            "label": _rule_label(table, column, key), "value": _plain(row[column])})
    return out


def _rule_row(conn, table, column, key, lock=False):
    if table not in RULE_TABLES or column not in RULE_TABLES[table][1]:
        raise RuleError(f"{table}.{column} is not a rule that can be changed here")
    keys = RULE_TABLES[table][0]
    if set(key) != set(keys):
        raise RuleError(f"a {table} rule is identified by {', '.join(keys)}")
    query = sql.SQL("select {} as value from {} where {}{}").format(
        sql.Identifier(column), sql.Identifier(table),
        sql.SQL(" and ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in keys),
        sql.SQL(" for update") if lock else sql.SQL(""))
    row = _one(conn, query, tuple(key[k] for k in keys))
    if row is None:
        raise RuleError("no such rule")
    return row["value"]


@_atomic
def propose_rule_change(conn, table, column, key, new_value, reason, *, proposed_by, now=None):
    """An admin proposes a new value for one rule. Nothing changes until a different admin approves."""
    ts = _now(now)
    require_admin(conn, proposed_by)
    if not (reason and reason.strip()):
        raise RuleError("a rule change needs a reason")
    old = _rule_row(conn, table, column, key)
    whole = (table, column) != ("prospect_limits", "ip")
    if isinstance(new_value, bool) or not isinstance(new_value, (int, float)) or new_value < 0 \
            or (whole and new_value != int(new_value)):
        raise RuleError("the new value must be a " + ("whole number, 0 or more" if whole else "number, 0 or more"))
    if old is not None and float(old) == float(new_value):
        raise RuleError("that is already the value")
    label = _rule_label(table, column, key)
    try:
        with conn.transaction():
            row = _one(conn, """insert into rule_changes (table_name, column_name, row_key, label, old_value, new_value,
                                                          reason, proposed_by, proposed_at)
                                values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                       (table, column, Jsonb(key), label, old, new_value, reason.strip(), proposed_by, ts))
    except psycopg.errors.UniqueViolation as e:
        raise RuleError(f"there is already an open proposal for {label}") from e
    return {"id": row["id"], "label": label, "old_value": _plain(old), "new_value": _plain(new_value),
            "message": f"{proposed_by} proposed {label}: {_plain(old)} to {_plain(new_value)}. It needs a second admin."}


@_atomic
def decide_rule_change(conn, change_id, approve, *, decided_by, now=None):
    """A second admin approves (the rule changes now, and every team is told) or rejects. The proposer can
    reject, which is how a proposal is withdrawn, but can't approve."""
    ts = _now(now)
    require_admin(conn, decided_by)
    c = _one(conn, "select * from rule_changes where id = %s for update", (change_id,))
    if c is None:
        raise RuleError("no such rule change")
    if c["status"] != "proposed":
        raise RuleError(f"that rule change was already {c['status']}")
    if not approve:
        _exec(conn, "update rule_changes set status = 'rejected', decided_by = %s, decided_at = %s where id = %s",
              (decided_by, ts, change_id))
        return {"id": change_id, "status": "rejected", "message": f"{c['label']}: proposal rejected by {decided_by}."}
    if decided_by == c["proposed_by"]:
        raise RuleError("a rule change needs a second admin: the admin who proposed it can't approve it")
    table, column, key = c["table_name"], c["column_name"], c["row_key"]
    current = _rule_row(conn, table, column, key, lock=True)
    if current is None or c["old_value"] is None or float(current) != float(c["old_value"]):
        raise RuleError(f"{c['label']} is {_plain(current)} now, not the {_plain(c['old_value'])} this proposal was "
                        "made against; reject it and propose again")
    keys = RULE_TABLES[table][0]
    _exec(conn, "select set_config('fbp.rule_change', 'on', true)")
    try:
        _exec(conn, sql.SQL("update {} set {} = %s where {}").format(
            sql.Identifier(table), sql.Identifier(column),
            sql.SQL(" and ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in keys)),
            (c["new_value"], *(key[k] for k in keys)))
    finally:
        _exec(conn, "select set_config('fbp.rule_change', 'off', true)")
    _exec(conn, "update rule_changes set status = 'approved', decided_by = %s, decided_at = %s where id = %s",
          (decided_by, ts, change_id))
    msg = f"Rule change: {c['label']} is now {_plain(c['new_value'])} (was {_plain(c['old_value'])}). {c['reason']}"
    for t in _all(conn, "select abbr from teams where active order by abbr"):
        _notify(conn, "rule_change", t["abbr"], {"rule_change_id": change_id, "label": c["label"],
                                                 "old_value": _plain(c["old_value"]), "new_value": _plain(c["new_value"]),
                                                 "reason": c["reason"]})
    if table == "roster_limits":
        # a lowered limit can put rosters over it: those teams are told now and get the usual Monday
        sync_roster_violations(conn, season=key["season"], now=ts)
    return {"id": change_id, "status": "approved", "message": msg}


def rule_changes(conn, *, status=None, since=None):
    """Proposals for the admin page (status='proposed') and approved changes for the banner (since=a week ago)."""
    rows = _all(conn, """select id, label, old_value, new_value, reason, proposed_by, proposed_at, status, decided_by, decided_at
                           from rule_changes
                          where (%s::text is null or status = %s) and (%s::timestamptz is null or decided_at >= %s)
                          order by coalesce(decided_at, proposed_at) desc, id desc""", (status, status, since, since))
    return [{**r, "old_value": _plain(r["old_value"]), "new_value": _plain(r["new_value"])} for r in rows]
