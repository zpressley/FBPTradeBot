"""The "would you rather" player rater routes (league/rater.py, migration 0018).

  GET  /api/league/rater                       the open rater, my progress and my next pair
  POST /api/league/rater/choice                {pool_id, winner, loser}
  POST /api/league/rater/skip                  {pool_id, a, b}
  POST /api/league/rater/admin/pool            {pool_id, label, upids (best first), target, season}
  GET  /api/league/rater/admin/{pool_id}       who has answered, and the order so far
  POST /api/league/rater/admin/{pool_id}/invite | close

The team is the Worker's verified login. The service checks the admin role.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from api_league import _run, manager_team

router = APIRouter(prefix="/api/league/rater", tags=["rater"])


class Choice(BaseModel):
    pool_id: str
    winner: str
    loser: str


class Skip(BaseModel):
    pool_id: str
    a: str
    b: str


class NewPool(BaseModel):
    pool_id: str
    label: str
    upids: list[str]
    target: int = 20
    season: int | None = None


def _mine(conn, pool_id, team):
    from league import rater

    return {"progress": rater.progress(conn, pool_id, team), "pair": rater.next_pair(conn, pool_id, team)}


@router.get("")
def get_rater(team: str = Depends(manager_team)):
    def go(conn, actions):
        from league import rater

        pool = rater.open_pool(conn)
        if not pool:
            return {"me": team, "pool": None}
        count = conn.execute("select count(*) from rater_players where pool_id = %s", (pool["pool_id"],)).fetchone()[0]
        return {"me": team, "pool": {"pool_id": pool["pool_id"], "label": pool["label"], "players": count},
                **_mine(conn, pool["pool_id"], team)}
    return _run(go)


@router.post("/choice")
def post_choice(body: Choice, team: str = Depends(manager_team)):
    def go(conn, actions):
        from league import rater

        rater.choose(conn, body.pool_id, team, body.winner, body.loser)
        return _mine(conn, body.pool_id, team)
    return _run(go)


@router.post("/skip")
def post_skip(body: Skip, team: str = Depends(manager_team)):
    def go(conn, actions):
        from league import rater

        rater.choose(conn, body.pool_id, team, None, (body.a, body.b))
        return _mine(conn, body.pool_id, team)
    return _run(go)


@router.post("/admin/pool")
def post_pool(body: NewPool, team: str = Depends(manager_team)):
    def go(conn, actions):
        from league import rater

        return rater.create_pool(conn, body.pool_id, actions._season(conn, body.season), body.label, body.upids, team, body.target)
    return _run(go)


@router.get("/admin/{pool_id}")
def get_summary(pool_id: str, team: str = Depends(manager_team)):
    def go(conn, actions):
        from league import rater

        return rater.summary(conn, pool_id, team)
    return _run(go)


@router.post("/admin/{pool_id}/invite")
def post_invite(pool_id: str, team: str = Depends(manager_team)):
    def go(conn, actions):
        from league import rater

        return rater.invite(conn, pool_id, team)
    return _run(go)


@router.post("/admin/{pool_id}/close")
def post_close(pool_id: str, team: str = Depends(manager_team)):
    def go(conn, actions):
        from league import rater

        rater.close_pool(conn, pool_id, team)
        return {"pool_id": pool_id, "closed": True}
    return _run(go)
