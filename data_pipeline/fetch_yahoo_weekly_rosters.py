"""Who was on each team, week by week, for every past season, plus every trade Yahoo recorded.

For the record book's player records (winning weeks, title teams, longest-held players). Saves one
file per season to data/historical/yahoo_rosters/<season>.json:
  weeks:  {week: {team_key: [[yahoo_player_id, name, "B" or "P", slot that week], ...]}}
  trades: [{at, teams: [team_key, team_key], players: [[yahoo_player_id, name, from_team_key, to_team_key]]}]
A week's roster is the roster Yahoo shows for that week. Read-only against Yahoo. One request
per week per season when Yahoo allows all teams at once, else one per team. Spaced out, with a
growing wait on a refusal. A season already saved is skipped, so a stopped run can be resumed.
"""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from fetch_yahoo_records_data import LEAGUE_NAMES, NOT_A_SEASON, NS, _get, _text
from token_manager import get_access_token

OUT_DIR = "data/historical/yahoo_rosters"


def _roster(team):
    return [[_text(p, "y:player_id"), _text(p, "y:name/y:full"), _text(p, "y:position_type"),
             _text(p, "y:selected_position/y:position")] for p in team.findall(".//y:roster/y:players/y:player", NS)]


def _week(key, team_keys, week, headers, state):
    if state.get("all_at_once", True):
        try:
            found = {_text(t, "y:team_key"): _roster(t)
                     for t in _get(f"league/{key}/teams/roster;week={week}", headers).findall(".//y:team", NS)}
            if found and any(found.values()):
                return found
        except Exception as exc:
            print(f"ℹ️  all-teams roster request not available ({str(exc)[:80]}); asking team by team")
        state["all_at_once"] = False
    return {tk: _roster(_get(f"team/{tk}/roster;week={week}", headers)) for tk in team_keys}


def _trades(key, headers):
    out, start = [], 0
    while True:
        page = _get(f"league/{key}/transactions;types=trade;start={start};count=25", headers).findall(".//y:transaction", NS)
        for tx in page:
            if _text(tx, "y:status") != "successful":
                continue
            moves = [[_text(p, "y:player_id"), _text(p, "y:name/y:full"),
                      _text(p, "y:transaction_data/y:source_team_key"), _text(p, "y:transaction_data/y:destination_team_key")]
                     for p in tx.findall(".//y:player", NS)]
            out.append({"at": datetime.fromtimestamp(int(_text(tx, "y:timestamp")), timezone.utc).strftime("%Y-%m-%d"),
                        "teams": [_text(tx, "y:trader_team_key"), _text(tx, "y:tradee_team_key")], "players": moves})
        if len(page) < 25:
            return out
        start += 25


if __name__ == "__main__":
    only = set(sys.argv[1:])
    headers = {"Authorization": f"Bearer {get_access_token()}"}
    os.makedirs(OUT_DIR, exist_ok=True)
    leagues = [lg for lg in _get("users;use_login=1/games;game_codes=mlb/leagues", headers).findall(".//y:league", NS)
               if _text(lg, "y:name") in LEAGUE_NAMES and _text(lg, "y:season") not in NOT_A_SEASON]
    for league in sorted(leagues, key=lambda lg: _text(lg, "y:season"), reverse=True):
        season, key = _text(league, "y:season"), _text(league, "y:league_key")
        path = f"{OUT_DIR}/{season}.json"
        if (only and season not in only) or os.path.exists(path):
            continue
        team_keys = [_text(t, "y:team_key") for t in _get(f"league/{key}/teams", headers).findall(".//y:team", NS)]
        state, weeks = {}, {}
        for week in range(int(_text(league, "y:start_week") or 1), int(_text(league, "y:end_week") or 0) + 1):
            weeks[str(week)] = _week(key, team_keys, week, headers, state)
        trades = _trades(key, headers)
        with open(path, "w") as f:
            json.dump({"season": int(season), "league_key": key, "weeks": weeks, "trades": trades}, f, separators=(",", ":"))
        slots = sum(len(r) for w in weeks.values() for r in w.values())
        print(f"✅ {season}: {len(weeks)} weeks, {slots} roster spots, {len(trades)} trades")
