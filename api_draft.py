"""Draft room routes (specs/04_draft_room.md), on Postgres through draft/service.py.

  GET  /api/league/draft                         every draft, the one in progress first
  GET  /api/league/draft/{id}/state              the poll: clock, slots, ticker, my own big board, server_now
  GET  /api/league/draft/{id}/pool               who can be drafted, and who has been
  GET  /api/league/draft/{id}/excluded?q=        who is left out and why (pool check)
  GET  /api/league/draft/{id}/search?q=          type-ahead over every player, ineligible ones included
  POST /api/league/draft/{id}/pick               {upids: [...]}: one pick, or a 2 Time locked in together
  PUT  /api/league/draft/{id}/board/{slot}       {upids: [...]}: my list for one of my picks, or 'any'
  POST /api/league/draft/{id}/forklift           {enabled}: my own team
  GET  /api/league/draft/{id}/lookup?name=       MLB's record of a player, for "Add a player"
  POST /api/league/draft/{id}/requests           {mlb_id, player_name, note}: ask for a player to be added
  admin (teams.role = 'admin'):
  POST /api/league/draft/{id}/admin/pool-check | start | pause | resume | undo | swap | void | forklift |
                                    override | pick | add | rankings
  POST /api/league/draft/{id}/admin/requests/{request_id}     approve or reject an add request
  GET  /api/league/draft/{id}/admin/preflight | events

The team is the Worker's verified login, never the request body. Every pick goes through
draft.service.make_picks and every eligibility answer comes from draft_pool().

Each call hands the service a bare autocommit connection; the service opens its own transactions.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import fbp_db
from api_league import manager_team

router = APIRouter(prefix="/api/league/draft", tags=["draft"])


class Picks(BaseModel):
    upids: list[str]


class Toggle(BaseModel):
    enabled: bool
    team: str | None = None           # admin only: whose forklift


class AddRequest(BaseModel):
    mlb_id: int
    player_name: str
    note: str | None = None


class Decision(BaseModel):
    approve: bool
    note: str | None = None
    player_type: str | None = None
    fypd: bool | None = None
    rank: int | None = None
    mlb_team: str | None = None
    positions: str | None = None
    birth_date: str | None = None
    different_player: bool = False


class Correction(BaseModel):
    reason: str
    overall: int | None = None
    upid: str | None = None


class Override(BaseModel):
    upid: str
    action: str                       # 'include' or 'exclude'
    reason: str


class AdminPick(BaseModel):
    upids: list[str]


class AddPlayer(Decision):
    mlb_id: int
    player_name: str
    approve: bool = True


class Rankings(BaseModel):
    rows: list[dict]
    source: str | None = None
    dry_run: bool = True


class Pause(BaseModel):
    reason: str | None = None


def _call(fn, admin_team=None):
    """Run fn(conn, service). A rule error becomes its own HTTP status. With admin_team, check the role first."""
    from draft import service
    from league import actions
    from league.actions import NotAdmin, RuleError

    with fbp_db.connection() as conn:
        try:
            if admin_team is not None:
                actions.require_admin(conn, admin_team)
            return fn(conn, service)
        except service.DraftError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc))
        except NotAdmin as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except RuleError as exc:
            raise HTTPException(status_code=400, detail=str(exc))


def _is_admin(conn, team) -> bool:
    row = conn.execute("select role from teams where abbr = %s and active", (team,)).fetchone()
    return bool(row and row[0] == "admin")


# ------------------------------------------------------------------ everyone

@router.get("")
def get_drafts(team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"me": team, "admin": _is_admin(conn, team), "drafts": service.drafts(conn)})


@router.get("/{draft_id}/state")
def get_state(draft_id: str, team: str = Depends(manager_team)):
    def go(conn, service):
        service.pause_if_runner_stale(conn, draft_id)        # a dead clock runner pauses the draft instead of running people out
        out = service.state(conn, draft_id, team=team)
        out["me"], out["admin"] = team, _is_admin(conn, team)
        if out["draft"]["status"] == "live":
            from draft import runner

            runner.wake()                                     # the clock loop sleeps when no draft is live
        if not out["admin"]:
            out.pop("pending_requests", None)                 # admins decide these; managers see their own answer by DM
        out.pop("speed", None)                                # the awards are off; pick times stay in the database for an audit
        return out
    return _call(go)


@router.get("/{draft_id}/pool")
def get_pool(draft_id: str, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"players": service.pool(conn, draft_id)})


@router.get("/{draft_id}/excluded")
def get_excluded(draft_id: str, q: str | None = None, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"players": service.excluded(conn, draft_id, (q or "").strip() or None)})


@router.get("/{draft_id}/search")
def get_search(draft_id: str, q: str = "", team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"players": service._jsonable(service.search(conn, draft_id, q))})


@router.post("/{draft_id}/pick")
def post_pick(draft_id: str, body: Picks, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"picks": service.make_picks(conn, draft_id, team, body.upids, "web", team)})


@router.put("/{draft_id}/board/{slot}")
def put_board(draft_id: str, slot: str, body: Picks, team: str = Depends(manager_team)):
    def go(conn, service):
        service.set_board(conn, draft_id, team, slot, body.upids)
        return {"my_board": service.get_board(conn, draft_id, team)}
    return _call(go)


@router.post("/{draft_id}/forklift")
def post_forklift(draft_id: str, body: Toggle, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.set_forklift(conn, draft_id, team, body.enabled, team) or {"forklift": body.enabled})


@router.get("/{draft_id}/lookup")
def get_lookup(draft_id: str, name: str, team: str = Depends(manager_team)):
    def go(conn, service):
        import mlb_lookup

        found = mlb_lookup.search_people(name)
        ids = [int(p["mlb_id"]) for p in found if str(p.get("mlb_id") or "").isdigit()]
        have = {r[0]: (r[1], r[2]) for r in conn.execute("select mlb_id, upid, name from players where mlb_id = any(%s) and merged_into is null", (ids,))}
        for p in found:
            mine = have.get(int(p["mlb_id"])) if str(p.get("mlb_id") or "").isdigit() else None
            p["in_fbp"] = bool(mine)
            if mine:
                row = conn.execute("select eligible, reason from draft_pool(%s) where upid = %s", (draft_id, mine[0])).fetchone()
                p["upid"], p["in_pool"], p["reason"] = mine[0], bool(row and row[0]), row[1] if row else None
        return {"people": found}
    return _call(go)


@router.post("/{draft_id}/requests")
def post_request(draft_id: str, body: AddRequest, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service._jsonable(service.request_add_player(conn, draft_id, team, body.mlb_id, body.player_name, body.note)))


# ------------------------------------------------------------------ admins

@router.post("/{draft_id}/admin/pool-check")
def admin_pool_check(draft_id: str, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.open_pool_check(conn, draft_id, team) or {"status": "pool_check"}, team)


@router.get("/{draft_id}/admin/preflight")
def admin_preflight(draft_id: str, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"problems": service.preflight(conn, draft_id)}, team)


@router.post("/{draft_id}/admin/start")
def admin_start(draft_id: str, team: str = Depends(manager_team)):
    def go(conn, service):
        from draft import runner

        service.start(conn, draft_id, team)
        runner.kick(conn)
        return {"status": "live"}
    return _call(go, team)


@router.post("/{draft_id}/admin/pause")
def admin_pause(draft_id: str, body: Pause | None = None, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.pause(conn, draft_id, team, reason=(body.reason if body else None)) or {"status": "paused"}, team)


@router.post("/{draft_id}/admin/resume")
def admin_resume(draft_id: str, team: str = Depends(manager_team)):
    def go(conn, service):
        from draft import runner

        service.resume(conn, draft_id, team)
        runner.kick(conn)
        return {"status": "live"}
    return _call(go, team)


@router.post("/{draft_id}/admin/undo")
def admin_undo(draft_id: str, body: Correction, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service._jsonable(service.undo_last_pick(conn, draft_id, team, body.reason)) or {"ok": True}, team)


@router.post("/{draft_id}/admin/swap")
def admin_swap(draft_id: str, body: Correction, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service._jsonable(service.swap_player(conn, draft_id, body.overall, body.upid, team, body.reason)) or {"ok": True}, team)


@router.post("/{draft_id}/admin/void")
def admin_void(draft_id: str, body: Correction, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service._jsonable(service.void_pick(conn, draft_id, body.overall, team, body.reason)) or {"ok": True}, team)


@router.post("/{draft_id}/admin/forklift")
def admin_forklift(draft_id: str, body: Toggle, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.set_forklift(conn, draft_id, (body.team or "").upper(), body.enabled, team) or {"ok": True}, team)


@router.post("/{draft_id}/admin/override")
def admin_override(draft_id: str, body: Override, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.set_override(conn, draft_id, body.upid, body.action, body.reason, team) or {"ok": True}, team)


@router.post("/{draft_id}/admin/pick")
def admin_pick(draft_id: str, body: AdminPick, team: str = Depends(manager_team)):
    """A pick made by an admin for the team on the clock (a manager on the phone, a dead battery)."""
    return _call(lambda conn, service: {"picks": service.make_picks(conn, draft_id, team, body.upids, "admin", team)}, team)


def _details(body: Decision) -> dict:
    return {"mlb_team": body.mlb_team, "positions": body.positions, "birth_date": body.birth_date,
            "different_player": body.different_player}


@router.post("/{draft_id}/admin/requests/{request_id}")
def admin_decide(draft_id: str, request_id: int, body: Decision, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service._jsonable(service.decide_add_request(
        conn, request_id, body.approve, team, decision_note=body.note, player_type=body.player_type, fypd=body.fypd,
        rank=body.rank, details=_details(body))), team)


@router.post("/{draft_id}/admin/add")
def admin_add(draft_id: str, body: AddPlayer, team: str = Depends(manager_team)):
    """Add a player without waiting on a request: the same two steps, made by the admin."""
    def go(conn, service):
        req = service.request_add_player(conn, draft_id, team, body.mlb_id, body.player_name, body.note)
        return service._jsonable(service.decide_add_request(conn, req["id"], True, team, decision_note=body.note,
                                                            player_type=body.player_type, fypd=body.fypd, rank=body.rank,
                                                            details=_details(body)))
    return _call(go, team)


@router.post("/{draft_id}/admin/rankings")
def admin_rankings(draft_id: str, body: Rankings, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service._jsonable(service.upload_rankings(
        conn, draft_id, body.rows, source=body.source, dry_run=body.dry_run, actor=team)), team)


@router.get("/{draft_id}/admin/events")
def admin_events(draft_id: str, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"events": service.events(conn, draft_id)}, team)
