"""Trade portal routes (specs/05_trade_portal.md), on Postgres through trades/service.py.

  GET    /api/league/trades/builder            rosters, picks, balances and window state for the builder
  POST   /api/league/trades/preview            impact panel and rule check for a draft offer
  POST   /api/league/trades                    send an offer
  GET    /api/league/trades?box=               inbox | sent | history for the caller's team
  GET    /api/league/trades/public             approved and voided trades, for anyone (no team needed)
  GET    /api/league/trades/{id}               one trade: items, thread, what each team receives, impact panel
  POST   /api/league/trades/{id}/accept | reject | withdraw | counter | comment
  GET    /api/league/trades/admin/queue        accepted trades waiting on an admin
  POST   /api/league/trades/admin/manual       enter an already-approved trade
  POST   /api/league/trades/admin/{id}/approve | reject | void

The team is always the Worker's verified login (X-FBP-Team behind the API key), never the request body.
The service checks party and admin rights itself; these routes only translate its errors.

Each call hands the service a bare autocommit connection. Do NOT wrap these in an outer transaction:
accept and approve commit an automatic withdrawal and then raise TradeConflict (409), and an outer
transaction would roll that withdrawal back.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import fbp_db
from api_league import from_worker, manager_team

router = APIRouter(prefix="/api/league/trades", tags=["trades"])

OPEN = ("pending", "accepted")


class Item(BaseModel):
    kind: str
    from_team: str
    to_team: str
    upid: str | None = None
    draft_id: str | None = None
    overall: int | None = None
    amount: int | None = None


class Drop(BaseModel):
    team: str
    upid: str


class Offer(BaseModel):
    teams: list[str]
    items: list[Item]
    drops: list[str] = []          # upids the SENDER drops; another team names its own when it accepts
    team_drops: list[Drop] = []    # each team's drops, for an admin entering (or previewing) a deal by hand; ignored otherwise
    note: str | None = None
    season: int | None = None


class Manual(Offer):
    client_token: str


class Accept(BaseModel):
    drops: list[str] = []          # upids the accepting team drops so the trade fits its roster


class Reason(BaseModel):
    reason: str


class Comment(BaseModel):
    body: str


def _call(fn):
    """Run fn(conn, service). A rule error becomes its own HTTP status with the message and the issue list."""
    from league.actions import RuleError
    from trades import service

    with fbp_db.connection() as conn:
        try:
            return fn(conn, service)
        except service.TradeError as exc:
            raise HTTPException(status_code=exc.status, detail={"message": str(exc), "issues": exc.issues})
        except RuleError as exc:
            raise HTTPException(status_code=400, detail={"message": str(exc), "issues": []})


def _trade(conn, body: Offer, team: str) -> dict:
    """The service's trade dict. The sender is the caller."""
    from league import actions

    return {"season": actions._season(conn, body.season), "created_by": team,
            "teams": [t.strip().upper() for t in body.teams],
            "items": [{**i.model_dump(), "from_team": i.from_team.strip().upper(), "to_team": i.to_team.strip().upper()}
                      for i in body.items],
            "drops": [{"team": team, "upid": u} for u in body.drops]}


def _by_hand(trade: dict, body: Offer) -> dict:
    """A deal an admin enters for other teams: filed under the first team, with each team's drops as given."""
    if trade["teams"]:
        trade["created_by"] = trade["teams"][0]
    trade["drops"] = [{"team": d.team.strip().upper(), "upid": d.upid} for d in body.team_drops]
    return trade


def _card(conn, service, trade, viewer):
    """A stored trade as the website shows it."""
    card = {"trade": trade, "receives": service.receives(conn, trade["trade_id"]),
            "thread": service.thread(conn, trade["trade_id"], viewer), "preview": None}
    if trade["status"] in OPEN:
        card["preview"] = service.build_preview(conn, trade, viewer)
    return card


# ------------------------------------------------------------------ building

@router.get("/builder")
def get_builder(season: int | None = None, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"me": team, **service.builder_data(conn, season)})


@router.post("/preview")
def post_preview(body: Offer, team: str = Depends(manager_team)):
    def go(conn, service):
        trade = _trade(conn, body, team)
        if team not in trade["teams"]:          # an admin building a deal between other teams; build_preview checks the role
            _by_hand(trade, body)
        return service.build_preview(conn, trade, team)
    return _call(go)


@router.post("")
def post_send(body: Offer, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"trade_id": service.send(conn, _trade(conn, body, team), note=body.note)})


# ------------------------------------------------------------------ admin (before /{trade_id})

@router.get("/admin/queue")
def get_admin_queue(team: str = Depends(manager_team)):
    def go(conn, service):
        return {"queue": [{**row, "receives": service.receives(conn, row["trade"]["trade_id"]),
                           "thread": service.thread(conn, row["trade"]["trade_id"], team)}
                          for row in service.admin_queue(conn, team)]}
    return _call(go)


@router.post("/admin/manual")
def post_admin_manual(body: Manual, team: str = Depends(manager_team)):
    def go(conn, service):
        trade = _by_hand(_trade(conn, body, team), body)
        return service.admin_manual_entry(conn, trade, team, body.note, body.client_token)
    return _call(go)


@router.post("/admin/{trade_id}/approve")
def post_admin_approve(trade_id: str, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.approve(conn, trade_id, team))


@router.post("/admin/{trade_id}/reject")
def post_admin_reject(trade_id: str, body: Reason, team: str = Depends(manager_team)):
    def go(conn, service):
        service._require_admin(conn, team)
        return service.reject(conn, trade_id, team, body.reason)
    return _call(go)


@router.post("/admin/{trade_id}/void")
def post_admin_void(trade_id: str, body: Reason, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.void(conn, trade_id, team, body.reason))


# ------------------------------------------------------------------ inbox

@router.get("")
def get_list(box: str = "inbox", team: str = Depends(manager_team)):
    def go(conn, service):
        return {"me": team, "box": box,
                "trades": [_card(conn, service, t, team) for t in service.list_for_team(conn, team, box)]}
    return _call(go)


@router.get("/public")
def get_public(_: None = Depends(from_worker)):
    """Done deals only. The transactions page reads this without a login, so it must never carry an open offer."""
    from league import activity

    return activity.cached("public_trades", 15 * 60, lambda: _call(lambda conn, service: {"trades": service.public_trades(conn)}))


@router.get("/{trade_id}")
def get_one(trade_id: str, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"me": team, **_card(conn, service, service.get_trade(conn, trade_id, team), team)})


@router.post("/{trade_id}/accept")
def post_accept(trade_id: str, body: Accept | None = None, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.accept(conn, trade_id, team, drops=(body.drops if body else None)))


@router.post("/{trade_id}/reject")
def post_reject(trade_id: str, body: Reason, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.reject(conn, trade_id, team, body.reason))


@router.post("/{trade_id}/withdraw")
def post_withdraw(trade_id: str, team: str = Depends(manager_team)):
    return _call(lambda conn, service: service.withdraw(conn, trade_id, team))


@router.post("/{trade_id}/counter")
def post_counter(trade_id: str, body: Offer, team: str = Depends(manager_team)):
    return _call(lambda conn, service: {"trade_id": service.counter(conn, trade_id, team, _trade(conn, body, team), note=body.note),
                                        "countered_from": trade_id})


@router.post("/{trade_id}/comment")
def post_comment(trade_id: str, body: Comment, team: str = Depends(manager_team)):
    def go(conn, service):
        service.comment(conn, trade_id, team, body.body)
        return {"thread": service.thread(conn, trade_id, team)}
    return _call(go)
