"""Pull every add, drop and trade Yahoo recorded for the league this season.

Writes data/yahoo_transactions.json, newest first. Read-only against Yahoo.
"""
import json
import os
import sys
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

import requests

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from token_manager import get_access_token
from update_yahoo_players import GAME_KEY, LEAGUE_ID, YAHOO_TEAM_MAP

NS = {"y": "http://fantasysports.yahooapis.com/fantasy/v2/base.rng"}
PAGE = 25


def _text(node, path):
    found = node.find(path, NS)
    return found.text if found is not None else None


def _team(key):
    """'469.l.8560.t.12' -> 'WAR'."""
    return YAHOO_TEAM_MAP.get(key.rsplit(".", 1)[-1], key) if key else None


def fetch_transactions():
    headers = {"Authorization": f"Bearer {get_access_token()}"}
    base = f"https://fantasysports.yahooapis.com/fantasy/v2/league/{GAME_KEY}.l.{LEAGUE_ID}/transactions"
    out, start = [], 0
    while True:
        response = requests.get(f"{base};types=add,drop,trade;start={start};count={PAGE}", headers=headers)
        if response.status_code != 200:
            raise Exception(f"Yahoo transactions failed: {response.status_code} - {response.text[:300]}")
        page = ET.fromstring(response.text).findall(".//y:transaction", NS)
        for tx in page:
            stamp = int(_text(tx, "y:timestamp"))
            moves = []
            for player in tx.findall(".//y:player", NS):
                data = player.find("y:transaction_data", NS)
                moves.append({
                    "name": _text(player, "y:name/y:full"),
                    "yahoo_id": _text(player, "y:player_id"),
                    "move": _text(data, "y:type"),
                    "from": _team(_text(data, "y:source_team_key")) or _text(data, "y:source_type"),
                    "to": _team(_text(data, "y:destination_team_key")) or _text(data, "y:destination_type"),
                })
            out.append({
                "id": _text(tx, "y:transaction_id"),
                "type": _text(tx, "y:type"),
                "status": _text(tx, "y:status"),
                "at": datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M"),
                "players": moves,
            })
        if len(page) < PAGE:
            return out
        start += PAGE


if __name__ == "__main__":
    transactions = fetch_transactions()
    with open("data/yahoo_transactions.json", "w") as f:
        json.dump(transactions, f, indent=1)
    print(f"✅ {len(transactions)} Yahoo transactions saved to data/yahoo_transactions.json")
