"""Final standings for every Yahoo MLB league this account has been in.

Writes data/historical/yahoo_league_history.json. Read-only against Yahoo.
Yahoo's rank is the final finish, playoffs included.
"""
import json
import os
import sys
from xml.etree import ElementTree as ET

import requests

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from token_manager import get_access_token

NS = {"y": "http://fantasysports.yahooapis.com/fantasy/v2/base.rng"}
API = "https://fantasysports.yahooapis.com/fantasy/v2"


def _text(node, path):
    found = node.find(path, NS)
    return found.text if found is not None else None


def _get(path, headers):
    response = requests.get(f"{API}/{path}", headers=headers)
    if response.status_code != 200:
        raise Exception(f"Yahoo {path} failed: {response.status_code} - {response.text[:300]}")
    return ET.fromstring(response.text)


def fetch_history():
    headers = {"Authorization": f"Bearer {get_access_token()}"}
    out = []
    for league in _get("users;use_login=1/games;game_codes=mlb/leagues", headers).findall(".//y:league", NS):
        key = _text(league, "y:league_key")
        teams = []
        for team in _get(f"league/{key}/standings", headers).findall(".//y:team", NS):
            teams.append({
                "rank": _text(team, "y:team_standings/y:rank"),
                "playoff_seed": _text(team, "y:team_standings/y:playoff_seed"),
                "team_name": _text(team, "y:name"),
                "manager": _text(team, "y:managers/y:manager/y:nickname"),
                "wins": _text(team, "y:team_standings/y:outcome_totals/y:wins"),
                "losses": _text(team, "y:team_standings/y:outcome_totals/y:losses"),
                "ties": _text(team, "y:team_standings/y:outcome_totals/y:ties"),
            })
        out.append({
            "season": _text(league, "y:season"),
            "league_key": key,
            "league_name": _text(league, "y:name"),
            "url": _text(league, "y:url"),
            "teams": teams,
        })
        print(f"✅ {_text(league, 'y:season')} {_text(league, 'y:name')}: {len(teams)} teams")
    return sorted(out, key=lambda entry: entry["season"])


if __name__ == "__main__":
    history = fetch_history()
    os.makedirs("data/historical", exist_ok=True)
    with open("data/historical/yahoo_league_history.json", "w") as f:
        json.dump(history, f, indent=1)
    print(f"✅ {len(history)} league seasons saved to data/historical/yahoo_league_history.json")
