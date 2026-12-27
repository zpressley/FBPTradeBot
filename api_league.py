"""League settings and roster-legality routes for the 2027 website (FBP_LEAGUE_DB).

  GET    /api/league/calendar                    every calendar entry (public page and admin page)
  PUT    /api/league/calendar/{window}           admin: set or re-time an entry
  DELETE /api/league/calendar/{window}           admin: close it now, or remove it if it never opened
  GET    /api/league/rules                       every rule with its value, plus open proposals
  POST   /api/league/rules/changes               admin: propose a change
  POST   /api/league/rules/changes/{id}/decision a second admin approves; any admin rejects
  GET    /api/league/rules/changes/recent        approved in the last week (the home-page banner)
  GET    /api/league/roster/state                the manager's open roster violations and who he can drop
  POST   /api/league/roster/drop                 the manager drops a player
  GET    /api/league/rollover                    the manager's season-rollover step
  POST   /api/league/rollover                    the manager declares it

Thin: every rule lives in league/actions.py. Team identity is the X-FBP-Team header the Cloudflare
Worker sets from the verified Discord login, trusted only behind a valid X-API-Key (Spec 02, "API").
Admin is teams.role = 'admin', checked in the database, never in the browser. With the flag off every
route answers 503 and nothing opens a database connection.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

import fbp_db

router = APIRouter(prefix="/api/league", tags=["league"])

API_KEY = os.getenv("BOT_API_KEY", "")
ET = ZoneInfo("America/New_York")
BANNER_DAYS = 7


# ------------------------------------------------------------------ who is asking

def _key_ok(x_api_key: str | None) -> bool:
    return bool(API_KEY) and bool(x_api_key) and x_api_key == API_KEY


def from_worker(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    if not _key_ok(x_api_key):
        raise HTTPException(status_code=401, detail="Invalid API key")
    if not fbp_db.league_enabled():
        raise HTTPException(status_code=503, detail="The 2027 league database is not switched on yet")


def manager_team(
    _: None = Depends(from_worker),
    x_fbp_team: str | None = Header(default=None, alias="X-FBP-Team"),
) -> str:
    team = (x_fbp_team or "").strip().upper()
    if not team:
        raise HTTPException(status_code=401, detail="Log in to do that")
    return team


def _http(exc: Exception) -> HTTPException:
    from league.actions import NotAdmin, RuleError

    if isinstance(exc, NotAdmin):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, RuleError):          # LineupError is one
        return HTTPException(status_code=400, detail=str(exc))
    raise exc


def _run(fn):
    """Run fn(conn, actions) in one transaction; a rule error becomes a 400 (or 403) with its message."""
    from league import actions

    with fbp_db.connection() as conn:
        try:
            with conn.transaction():
                return fn(conn, actions)
        except Exception as exc:
            raise _http(exc)


# ------------------------------------------------------------------------ calendar

def _league_time(value: datetime) -> datetime:
    """Calendar times are typed as league time (ET). A value that carries its own offset is kept."""
    return value if value.tzinfo else value.replace(tzinfo=ET)


def _calendar_row(r: dict) -> dict:
    def et(ts):
        return ts.astimezone(ET).strftime("%Y-%m-%dT%H:%M") if ts else None

    return {"window": r["window_name"], "label": r["label"], "effect": r["effect"],
            "opens_at": r["opens_at"], "closes_at": r["closes_at"],
            "opens_at_et": et(r["opens_at"]), "closes_at_et": et(r["closes_at"]), "set_by": r["opened_by"]}


# ------------------------------------------------------------------------ public reads

PUBLIC_CACHE_SECONDS = 15 * 60


def _public(key, read):
    """A read every page view makes. Reused until something is written, so a visitor does not wake the
    database when nothing has changed (league/activity.py). Calendar windows open and close on the clock,
    not on a write, so the answer is never older than PUBLIC_CACHE_SECONDS."""
    from league import activity

    return activity.cached(key, PUBLIC_CACHE_SECONDS, read)


# ------------------------------------------------------------------------ public rosters

@router.get("/public/rosters")
def get_public_rosters(_: None = Depends(from_worker)):
    """Who is on which team, on what contract, and each team's WizBucks balance, as the database has them.

    Public (rosters and balances have always been public on the website): the Worker forwards it without a
    login. The website lays this over its player file, whose ownership stopped being updated at the cutover.
    Only players under contract are listed; anyone not listed is on no team.
    """
    def go(conn, actions):
        from psycopg.rows import dict_row

        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""
                select c.upid, p.name, c.team_abbr as team, t.name as team_name, c.kind, c.tier, ct.sort_order as tier_order,
                       c.prospect_type, rs.slot, p.mlb_id, p.mlb_team, p.positions, p.player_type
                  from contracts c
                  join players p on p.upid = c.upid
                  join teams t on t.abbr = c.team_abbr
                  left join contract_tiers ct on ct.tier = c.tier
                  left join roster_slots rs on rs.upid = c.upid
                 where c.valid_to is null
                 order by c.team_abbr, p.name""")
            players = cur.fetchall()
            cur.execute("select abbr, name from teams where active order by abbr")
            teams = cur.fetchall()
        return {"as_of": datetime.now(tz=ET).isoformat(), "players": players,
                "balances": [{"team": t["abbr"], "team_name": t["name"], "wb": actions.balance(conn, t["abbr"])} for t in teams]}
    return _public("rosters", lambda: _run(go))


class CalendarEntry(BaseModel):
    season: int | None = None
    opens_at: datetime
    closes_at: datetime


@router.get("/calendar")
def get_calendar(season: int | None = None, _: None = Depends(from_worker)):
    def go(conn, actions):
        s = actions._season(conn, season)
        return {"season": s, "entries": [_calendar_row(r) for r in actions.league_calendar(conn, s)]}
    return _public(("calendar", season), lambda: _run(go))


@router.put("/calendar/{window}")
def set_calendar_entry(window: str, body: CalendarEntry, team: str = Depends(manager_team)):
    def go(conn, actions):
        actions.require_admin(conn, team)
        s = actions._season(conn, body.season)
        return actions.open_window(conn, s, window.upper(), _league_time(body.opens_at), _league_time(body.closes_at), team)
    return _run(go)


@router.delete("/calendar/{window}")
def close_calendar_entry(window: str, season: int | None = None, team: str = Depends(manager_team)):
    def go(conn, actions):
        actions.require_admin(conn, team)
        return actions.close_window(conn, actions._season(conn, season), window.upper(), team)
    return _run(go)


# --------------------------------------------------------------------------- rules

class RuleProposal(BaseModel):
    table: str
    column: str
    key: dict
    new_value: float
    reason: str


class RuleDecision(BaseModel):
    approve: bool


def _number(value: float):
    return int(value) if value == int(value) else value


@router.get("/rules")
def get_rules(season: int | None = None, _: None = Depends(from_worker)):
    def go(conn, actions):
        s = actions._season(conn, season)
        return {"season": s, "rules": actions.list_rules(conn, s),
                "proposed": actions.rule_changes(conn, status="proposed")}
    return _run(go)


@router.get("/rules/changes/recent")
def recent_rule_changes(_: None = Depends(from_worker)):
    since = datetime.now(timezone.utc) - timedelta(days=BANNER_DAYS)
    return _public("rule_banner", lambda: _run(lambda conn, actions: {
        "days": BANNER_DAYS, "changes": actions.rule_changes(conn, status="approved", since=since)}))


@router.post("/rules/changes")
def propose_rule_change(body: RuleProposal, team: str = Depends(manager_team)):
    return _run(lambda conn, actions: actions.propose_rule_change(
        conn, body.table, body.column, body.key, _number(body.new_value), body.reason, proposed_by=team))


@router.post("/rules/changes/{change_id}/decision")
def decide_rule_change(change_id: int, body: RuleDecision, team: str = Depends(manager_team)):
    return _run(lambda conn, actions: actions.decide_rule_change(conn, change_id, body.approve, decided_by=team))


# -------------------------------------------------------------------------- roster

class Drop(BaseModel):
    upid: str


@router.get("/roster/state")
def roster_state(team: str = Depends(manager_team)):
    return _run(lambda conn, actions: actions.roster_state(conn, team))


@router.post("/roster/drop")
def roster_drop(body: Drop, team: str = Depends(manager_team)):
    """Drop one of the manager's own players. On an illegal roster the action itself refuses a drop that
    does not help; the reply carries the roster's state after the drop."""
    def go(conn, actions):
        from lineups import service as lineups

        out = lineups.release(conn, team, body.upid, team, datetime.now(timezone.utc))
        return {**out, "roster": actions.roster_state(conn, team)}
    return _run(go)


# ------------------------------------------------------------------------ rollover

class Rollover(BaseModel):
    amounts: dict[str, int]
    season: int | None = None


@router.get("/rollover")
def get_rollover(season: int | None = None, team: str = Depends(manager_team)):
    return _run(lambda conn, actions: actions.season_rollover_state(conn, team, season))


@router.post("/rollover")
def declare_rollover(body: Rollover, team: str = Depends(manager_team)):
    def go(conn, actions):
        out = actions.declare_season_rollover(conn, team, body.amounts, created_by=team, season=body.season)
        return {**out, "state": actions.season_rollover_state(conn, team, body.season)}
    return _run(go)


# -------------------------------------------------------------------- UPID registry
# Spec 09. Admins only, reads included: the page shows every player's IDs and history.

class NewPlayer(BaseModel):
    name: str
    team: str = ""
    position: str = ""
    player_type: str = "MLB"
    request_id: str
    different_player: bool = False
    mlb_id: str | None = None
    yahoo_id: str | None = None
    fangraphs_id: str | None = None
    bbref_id: str | None = None


class MergePlayers(BaseModel):
    upid_a: str
    upid_b: str


class Alias(BaseModel):
    alias: str


class ApprovedDuplicate(BaseModel):
    approved: bool


class ReviewDecision(BaseModel):
    decision: str
    upid: str | None = None


def _registry(team, fn):
    """Run fn(conn, identity) as an admin."""
    from league import identity

    def go(conn, actions):
        actions.require_admin(conn, team)
        return fn(conn, identity)
    return _run(go)


@router.get("/upid/search")
def upid_search(q: str = "", team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: {"players": identity.search(conn, q)})


@router.get("/upid/queue")
def upid_queue(team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: {"items": identity.review_queue(conn)})


@router.get("/upid/duplicates")
def upid_duplicates(team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: {"groups": identity.suspected_duplicates(conn)})


@router.post("/upid/queue/{queue_id}/decision")
def upid_decide(queue_id: int, body: ReviewDecision, team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: identity.decide_review(
        conn, queue_id, body.decision, upid=body.upid, by=team) or {"ok": True})


@router.post("/upid/merge")
def upid_merge(body: MergePlayers, team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: identity.merge(conn, body.upid_a, body.upid_b, by=team))


@router.post("/upid")
def upid_create(body: NewPlayer, team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: identity.create_player(conn, by=team, **body.model_dump()))


@router.get("/upid/{upid}")
def upid_record(upid: str, team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: identity.record(conn, upid))


@router.post("/upid/{upid}/alias")
def upid_alias(upid: str, body: Alias, team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: identity.add_alias(conn, upid, body.alias, by=team) or {"ok": True})


@router.post("/upid/{upid}/approved-duplicate")
def upid_approved(upid: str, body: ApprovedDuplicate, team: str = Depends(manager_team)):
    return _registry(team, lambda conn, identity: identity.set_approved_duplicate(
        conn, upid, body.approved, by=team) or {"ok": True})
