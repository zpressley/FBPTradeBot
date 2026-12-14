"""Pull minor league player stats from the MLB Stats API for the scoring analysis.

    python3 milb_lab/pull_stats.py seasons 2021 2026      # every player's season line, by level
    python3 milb_lab/pull_stats.py weeks 2025 2026        # every player's line for each Mon-Sun week
    python3 milb_lab/pull_stats.py days 2025 2026         # every pitcher's line for each day

One file per kind in milb_lab/out/: gzipped JSON lines, one player-line each, with the level,
season (and week), the player's id, name, team and the full stat block as the API gives it.
Read-only. A pause between requests and a growing wait when the API refuses.
"""
import gzip
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import requests

API = "https://statsapi.mlb.com/api/v1/stats"
LEVELS = {11: "AAA", 12: "AA", 13: "A+", 14: "A"}
OUT = Path(__file__).resolve().parent / "out"
PAGE = 1000


def get(params):
    for wait in (0, 15, 60, 180):
        time.sleep(wait or 0.35)
        try:
            r = requests.get(API, params=params, timeout=90)
        except requests.RequestException as exc:
            print(f"⚠️  {exc}; trying again")
            continue
        if r.status_code == 200:
            return r.json()
        if r.status_code not in (429, 500, 502, 503, 504):
            break
        print(f"⚠️  the API answered {r.status_code}; waiting before another try")
    raise SystemExit(f"MLB Stats API failed for {params}: {r.status_code} {r.text[:200]}")


def lines(params):
    """Every split for a query, following the pages."""
    offset = 0
    while True:
        block = (get({**params, "limit": PAGE, "offset": offset}).get("stats") or [{}])[0]
        splits = block.get("splits") or []
        yield from splits
        offset += PAGE
        if not splits or offset >= int(block.get("totalSplits") or 0):
            return


def row(split, **extra):
    return {**extra, "player_id": split.get("player", {}).get("id"), "name": split.get("player", {}).get("fullName"),
            "team": split.get("team", {}).get("name"), "pos": split.get("position", {}).get("abbreviation"),
            "stat": split.get("stat", {})}


def seasons(first, last):
    for group in ("hitting", "pitching"):
        n = 0
        with gzip.open(OUT / f"season_{group}.jsonl.gz", "wt") as f:
            for season in range(first, last + 1):
                for sport_id, level in LEVELS.items():
                    for s in lines({"stats": "season", "group": group, "sportId": sport_id, "season": season,
                                    "gameType": "R", "playerPool": "ALL"}):
                        f.write(json.dumps(row(s, season=season, level=level)) + "\n")
                        n += 1
                print(f"✅ {group} {season}: running total {n} lines")


def majors(first, last):
    """Major league season lines, only to tell which minor leaguers were called up."""
    for group in ("hitting", "pitching"):
        with gzip.open(OUT / f"mlb_{group}.jsonl.gz", "wt") as f:
            for season in range(first, last + 1):
                for s in lines({"stats": "season", "group": group, "sportId": 1, "season": season, "gameType": "R", "playerPool": "ALL"}):
                    f.write(json.dumps(row(s, season=season, level="MLB")) + "\n")
        print(f"✅ majors {group} {first}-{last}")


def fielding(first, last):
    """Games played at each position, for position eligibility (centre field above all)."""
    n = 0
    with gzip.open(OUT / "season_fielding.jsonl.gz", "wt") as f:
        for season in range(first, last + 1):
            for sport_id, level in LEVELS.items():
                for s in lines({"stats": "season", "group": "fielding", "sportId": sport_id, "season": season,
                                "gameType": "R", "playerPool": "ALL"}):
                    f.write(json.dumps(row(s, season=season, level=level)) + "\n")
                    n += 1
            print(f"✅ fielding {season}: running total {n} lines")


def weeks(first, last):
    for group in ("hitting", "pitching"):
        n = 0
        with gzip.open(OUT / f"weekly_{group}.jsonl.gz", "wt") as f:
            for season in range(first, last + 1):
                monday = date(season, 3, 25)
                monday -= timedelta(days=monday.weekday())
                while monday < date(season, 9, 30):
                    sunday = monday + timedelta(days=6)
                    for sport_id, level in LEVELS.items():
                        for s in lines({"stats": "byDateRange", "group": group, "sportId": sport_id, "season": season,
                                        "gameType": "R", "playerPool": "ALL", "startDate": monday.isoformat(),
                                        "endDate": sunday.isoformat()}):
                            f.write(json.dumps(row(s, season=season, level=level, week=monday.isoformat())) + "\n")
                            n += 1
                    monday += timedelta(days=7)
                print(f"✅ {group} weeks {season}: running total {n} lines")


def days(first, last):
    """One line per pitcher per day: with a start-by-start scoring model a week total is not enough."""
    n = 0
    with gzip.open(OUT / "daily_pitching.jsonl.gz", "wt") as f:
        for season in range(first, last + 1):
            day = date(season, 3, 25)
            while day < date(season, 9, 30):
                for sport_id, level in LEVELS.items():
                    for s in lines({"stats": "byDateRange", "group": "pitching", "sportId": sport_id, "season": season,
                                    "gameType": "R", "playerPool": "ALL", "startDate": day.isoformat(),
                                    "endDate": day.isoformat()}):
                        f.write(json.dumps(row(s, season=season, level=level, day=day.isoformat())) + "\n")
                        n += 1
                day += timedelta(days=1)
            print(f"✅ pitching days {season}: running total {n} lines")


def hitdays(first, last):
    """One line per hitter per day, for formats where the lineup changes daily."""
    n = 0
    with gzip.open(OUT / "daily_hitting.jsonl.gz", "wt") as f:
        for season in range(first, last + 1):
            day = date(season, 3, 25)
            while day < date(season, 9, 30):
                for sport_id, level in LEVELS.items():
                    for s in lines({"stats": "byDateRange", "group": "hitting", "sportId": sport_id, "season": season,
                                    "gameType": "R", "playerPool": "ALL", "startDate": day.isoformat(),
                                    "endDate": day.isoformat()}):
                        f.write(json.dumps(row(s, season=season, level=level, day=day.isoformat())) + "\n")
                        n += 1
                day += timedelta(days=1)
            print(f"✅ hitting days {season}: running total {n} lines")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    kind, first, last = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    {"seasons": seasons, "weeks": weeks, "days": days, "hitdays": hitdays, "majors": majors, "fielding": fielding}[kind](first, last)
