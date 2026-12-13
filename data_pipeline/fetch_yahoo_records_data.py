"""Everything Yahoo keeps about past seasons that league records can be built from.

For every season of the league (Money$Ball 2012-15, Fantasy Baseball Pantheon since) it saves,
to data/historical/yahoo_records_data.json:
  - the scoring categories that season
  - each team: name, manager (with Yahoo's permanent manager id), final rank, record, season totals
  - every weekly matchup: both teams' category totals, the score, playoffs or not, who won
Read-only against Yahoo. About 30 requests a season, spaced out, with a growing wait on a refusal.
"""
import json
import os
import sys
import time
from xml.etree import ElementTree as ET

import requests

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from token_manager import get_access_token

NS = {"y": "http://fantasysports.yahooapis.com/fantasy/v2/base.rng"}
API = "https://fantasysports.yahooapis.com/fantasy/v2"
LEAGUE_NAMES = ("Money$Ball", "Fantasy Baseball Pantheon")
PAUSE = 0.4
# 2020 was not a season: the league was left open on Yahoo but nothing counted (Zach, 2026-12-13).
# It is in no record, title count or seasons-played count.
NOT_A_SEASON = {"2020"}


def _text(node, path):
    found = node.find(path, NS) if node is not None else None
    return found.text if found is not None else None


def _get(path, headers):
    for wait in (0, 20, 60, 180):
        time.sleep(wait or PAUSE)
        response = requests.get(f"{API}/{path}", headers=headers, timeout=60)
        if response.status_code == 200:
            return ET.fromstring(response.text)
        if response.status_code not in (429, 999, 500, 502, 503):
            break
        print(f"⚠️  Yahoo answered {response.status_code} for {path}; waiting before another try")
    raise Exception(f"Yahoo {path} failed: {response.status_code} - {response.text[:300]}")


def _stats(node):
    return {_text(s, "y:stat_id"): _text(s, "y:value") for s in node.findall("y:team_stats/y:stats/y:stat", NS)}


def _season(league, headers):
    key = _text(league, "y:league_key")
    settings = _get(f"league/{key}/settings", headers)
    categories = [{"stat_id": _text(s, "y:stat_id"), "name": _text(s, "y:display_name"),
                   "group": _text(s, "y:position_type") or _text(s, "y:group"),
                   "display_only": _text(s, "y:is_only_display_stat") == "1"}
                  for s in settings.findall(".//y:stat_categories/y:stats/y:stat", NS)]
    names = {}
    teams = []
    standings = _get(f"league/{key}/standings", headers)
    totals = {_text(t, "y:team_key"): _stats(t) for t in _get(f"league/{key}/teams/stats", headers).findall(".//y:team", NS)}
    for team in standings.findall(".//y:team", NS):
        team_key = _text(team, "y:team_key")
        names[team_key] = _text(team, "y:name")
        teams.append({
            "team_key": team_key, "team_name": names[team_key],
            "manager": _text(team, "y:managers/y:manager/y:nickname"),
            "manager_guid": _text(team, "y:managers/y:manager/y:guid"),
            "rank": _text(team, "y:team_standings/y:rank"),
            "playoff_seed": _text(team, "y:team_standings/y:playoff_seed"),
            "wins": _text(team, "y:team_standings/y:outcome_totals/y:wins"),
            "losses": _text(team, "y:team_standings/y:outcome_totals/y:losses"),
            "ties": _text(team, "y:team_standings/y:outcome_totals/y:ties"),
            "season_totals": totals.get(team_key, {}),
        })
    matchups = []
    first, last = int(_text(league, "y:start_week") or 1), int(_text(league, "y:end_week") or 0)
    for week in range(first, last + 1):
        board = _get(f"league/{key}/scoreboard;week={week}", headers)
        for m in board.findall(".//y:matchup", NS):
            sides = [{"team_key": _text(t, "y:team_key"), "team_name": names.get(_text(t, "y:team_key")),
                      "score": _text(t, "y:team_points/y:total"), "stats": _stats(t)}
                     for t in m.findall("y:teams/y:team", NS)]
            matchups.append({"week": week, "playoffs": _text(m, "y:is_playoffs") == "1",
                             "consolation": _text(m, "y:is_consolation") == "1",
                             "week_start": _text(m, "y:week_start"), "week_end": _text(m, "y:week_end"),
                             "tied": _text(m, "y:is_tied") == "1", "winner_team_key": _text(m, "y:winner_team_key"),
                             "teams": sides})
    print(f"✅ {_text(league, 'y:season')} {_text(league, 'y:name')}: {len(teams)} teams, {len(matchups)} matchups")
    return {"season": int(_text(league, "y:season")), "league_key": key, "league_name": _text(league, "y:name"),
            "scoring_type": _text(league, "y:scoring_type"), "categories": categories, "teams": teams, "matchups": matchups}


if __name__ == "__main__":
    headers = {"Authorization": f"Bearer {get_access_token()}"}
    leagues = [lg for lg in _get("users;use_login=1/games;game_codes=mlb/leagues", headers).findall(".//y:league", NS)
               if _text(lg, "y:name") in LEAGUE_NAMES and _text(lg, "y:season") not in NOT_A_SEASON]
    seasons = sorted((_season(lg, headers) for lg in leagues), key=lambda s: s["season"])
    with open("data/historical/yahoo_records_data.json", "w") as f:
        json.dump(seasons, f)
    print(f"✅ {len(seasons)} seasons saved to data/historical/yahoo_records_data.json")
