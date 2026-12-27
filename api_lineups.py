"""Team page routes (specs/07_team_page_lineups.md), on Postgres through lineups/service.py.

  GET   /api/league/team/{abbr}?date=          the team's lineup, bench, IL and NA for one ET day (default today)
  PUT   /api/league/team/{abbr}/lineup         save the whole day (carries the version it was loaded at)
  POST  /api/league/team/{abbr}/lineup/optimize  a proposed lineup for the day; nothing is saved
  POST  /api/league/team/{abbr}/move           move a player to the IL, to NA or back to active

Any logged-in manager can read any team. Only the team itself, or an admin, can change it. The caller is
always the Worker's verified login (X-FBP-Team behind the API key), never the request body.

Each call hands the service a bare autocommit connection. Do NOT wrap these in an outer transaction:
save_lineup commits the game locks it finds and then raises LineupConflict (409), and an outer transaction
would roll those locks back.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import fbp_db
from api_league import manager_team

router = APIRouter(prefix="/api/league/team", tags=["team"])


class Slot(BaseModel):
    slot_code: str
    slot_index: int
    upid: str | None = None


class Lineup(BaseModel):
    date: date
    version: int
    slots: list[Slot]


class Day(BaseModel):
    date: date


class Move(BaseModel):
    upid: str
    to: str          # 'il', 'na' or 'active'


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _call(fn):
    """Run fn(conn, service, now). A rule error becomes a 400 (403 for a non-admin) with the message and the
    list of problems; a lineup that changed underneath the caller is a 409."""
    from league.actions import NotAdmin, RuleError
    from lineups import service

    with fbp_db.connection() as conn:
        try:
            return fn(conn, service, _now())
        except service.LineupConflict as exc:
            raise HTTPException(status_code=409, detail={"message": str(exc), "issues": []})
        except NotAdmin as exc:
            raise HTTPException(status_code=403, detail={"message": str(exc), "issues": []})
        except RuleError as exc:
            problems = getattr(exc, "problems", [])
            raise HTTPException(status_code=400, detail={"message": str(exc),
                                                         "issues": [{"message": p} for p in problems]})


def _can_edit(conn, me: str, abbr: str) -> bool:
    from league import actions

    if me == abbr:
        return True
    try:
        actions.require_admin(conn, me)
    except actions.NotAdmin:
        return False
    return True


def _editor(conn, me: str, abbr: str) -> str:
    """Who the write is recorded as: the team itself, or 'admin'. Anyone else is refused."""
    from league import actions

    if me == abbr:
        return me
    actions.require_admin(conn, me)
    return "admin"


@router.get("/{abbr}")
def get_team(abbr: str, date: date | None = None, me: str = Depends(manager_team)):
    abbr = abbr.strip().upper()

    def go(conn, service, now):
        day = date or service._today(now)
        return {"me": me, "can_edit": _can_edit(conn, me, abbr), **service.team_page(conn, abbr, day, now)}
    return _call(go)


@router.put("/{abbr}/lineup")
def put_lineup(abbr: str, body: Lineup, me: str = Depends(manager_team)):
    abbr = abbr.strip().upper()

    def go(conn, service, now):
        by = _editor(conn, me, abbr)
        service.save_lineup(conn, abbr, body.date, [s.model_dump() for s in body.slots], body.version, by, now)
        return {"me": me, "can_edit": True, **service.team_page(conn, abbr, body.date, now)}
    return _call(go)


@router.post("/{abbr}/lineup/optimize")
def post_optimize(abbr: str, body: Day, me: str = Depends(manager_team)):
    abbr = abbr.strip().upper()

    def go(conn, service, now):
        _editor(conn, me, abbr)
        return {"slots": service.optimize(conn, abbr, body.date)}
    return _call(go)


@router.post("/{abbr}/move")
def post_move(abbr: str, body: Move, me: str = Depends(manager_team)):
    abbr = abbr.strip().upper()

    def go(conn, service, now):
        by = _editor(conn, me, abbr)
        moves = {"il": service.move_to_il, "na": service.move_to_na, "active": service.activate}
        if body.to not in moves:
            raise service.LineupError("A player can be moved to the IL, to NA or back to active.")
        return {"message": moves[body.to](conn, abbr, body.upid, by, now)["message"]}
    return _call(go)
