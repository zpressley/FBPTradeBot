"""Pull Yahoo's player ranking for the league: the top players by actual season rank.

Writes data/yahoo_player_ranks.json, best first, each row matched to its UPID by Yahoo id
(unmatched rows keep upid null and are counted in the output). Read-only against Yahoo.
One request per 25 players with a pause between them; any refusal stops the run (no retry loop).

    python3 data_pipeline/fetch_yahoo_player_ranks.py [--top 500] [--sort AR]

--sort AR is the rank for the season as played; OR is Yahoo's preseason rank.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

import requests

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from token_manager import get_access_token
from update_yahoo_players import GAME_KEY, LEAGUE_ID

NS = {"y": "http://fantasysports.yahooapis.com/fantasy/v2/base.rng"}
PAGE = 25
PAUSE_SECONDS = 2
OUT = "data/yahoo_player_ranks.json"


def _text(node, path):
    found = node.find(path, NS)
    return found.text if found is not None else None


def fetch(top, sort):
    headers = {"Authorization": f"Bearer {get_access_token()}"}
    base = f"https://fantasysports.yahooapis.com/fantasy/v2/league/{GAME_KEY}.l.{LEAGUE_ID}/players"
    out = []
    for start in range(0, top, PAGE):
        response = requests.get(f"{base};sort={sort};sort_type=season;start={start};count={PAGE}", headers=headers, timeout=30)
        if response.status_code != 200:
            raise SystemExit(f"Yahoo refused at start={start}: {response.status_code} - {response.text[:300]}")
        page = ET.fromstring(response.text).findall(".//y:player", NS)
        for player in page:
            out.append({
                "rank": len(out) + 1,
                "yahoo_id": _text(player, "y:player_id"),
                "name": _text(player, "y:name/y:full"),
                "team": _text(player, "y:editorial_team_abbr"),
                "position": _text(player, "y:display_position"),
            })
        if len(page) < PAGE:
            break
        time.sleep(PAUSE_SECONDS)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=500)
    ap.add_argument("--sort", default="AR", choices=["AR", "OR"])
    args = ap.parse_args()

    rows = fetch(args.top, args.sort)
    with open("data/combined_players.json", encoding="utf-8") as f:
        by_yahoo = {}
        for p in json.load(f):
            if p.get("yahoo_id"):
                by_yahoo.setdefault(str(p["yahoo_id"]), []).append(p)
    unmatched = 0
    for r in rows:
        found = by_yahoo.get(r["yahoo_id"]) or []
        r["upid"] = str(found[0]["upid"]) if len(found) == 1 else None    # two UPIDs on one Yahoo id: leave it for an admin
        r["mlb_id"] = found[0].get("mlb_id") if len(found) == 1 else None
        unmatched += r["upid"] is None
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"pulled_at": datetime.now(timezone.utc).isoformat(), "game_key": GAME_KEY, "sort": args.sort,
                   "count": len(rows), "unmatched": unmatched, "players": rows}, f, indent=2, ensure_ascii=False)
    print(f"{len(rows)} players, {unmatched} without a UPID. First five: {[r['name'] for r in rows[:5]]}")


if __name__ == "__main__":
    main()
