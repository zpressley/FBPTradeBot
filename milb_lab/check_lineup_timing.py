"""How long before first pitch does a minor league starting lineup show up in the feed?

The live feed keeps every moment a game's data changed and can be read as of any of them. For a
sample of 2026 games at each level this finds the earliest moment at which both batting orders were
in the feed and compares it with first pitch. Read-only against the public MLB Stats API.
"""
import collections
import statistics as st
import time
from datetime import datetime, timezone

import requests

API = "https://statsapi.mlb.com/api"
LEVELS = {11: "AAA", 12: "AA", 13: "A+", 14: "A"}
DATES = ["2026-05-08", "2026-06-20", "2026-07-11", "2026-08-22"]


def get(url, params=None):
    for wait in (0, 10, 45):
        time.sleep(wait or 0.15)
        try:
            r = requests.get(url, params=params, timeout=90)
        except requests.RequestException:
            continue
        if r.status_code == 200:
            return r.json()
    return None


def when(stamp):
    return datetime.strptime(stamp, "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)


def has_lineup(pk, stamp):
    feed = get(f"{API}/v1.1/game/{pk}/feed/live", {"timecode": stamp, "fields": "liveData,boxscore,teams,home,away,battingOrder"})
    try:
        teams = feed["liveData"]["boxscore"]["teams"]
        return all(len(teams[side].get("battingOrder") or []) >= 9 for side in ("home", "away"))
    except (TypeError, KeyError):
        return False


lead, notes = collections.defaultdict(list), collections.Counter()
for sport_id, level in LEVELS.items():
    for day in DATES:
        sched = get(f"{API}/v1/schedule", {"sportId": sport_id, "date": day, "gameType": "R"}) or {}
        for g in [g for d in sched.get("dates", []) for g in d.get("games", [])]:
            if g.get("status", {}).get("abstractGameState") != "Final":
                continue
            pk = g["gamePk"]
            stamps = get(f"{API}/v1.1/game/{pk}/feed/live/timestamps")
            info = get(f"{API}/v1.1/game/{pk}/feed/live", {"fields": "gameData,gameInfo,firstPitch,datetime,dateTime"})
            try:
                first = datetime.fromisoformat(info["gameData"]["gameInfo"]["firstPitch"].replace("Z", "+00:00"))
            except (TypeError, KeyError, ValueError):
                notes["no first-pitch time"] += 1
                continue
            if not stamps:
                notes["no history kept"] += 1
                continue
            before = [s for s in stamps if when(s) < first]
            if not before:
                notes["nothing in the feed before first pitch"] += 1
                lead[level].append(0.0)
                continue
            if not has_lineup(pk, before[-1]):
                notes["lineup not in the feed until the game began"] += 1
                lead[level].append(0.0)
                continue
            lo, hi = 0, len(before) - 1                 # earliest snapshot that already has both lineups
            while lo < hi:
                mid = (lo + hi) // 2
                lo, hi = (lo, mid) if has_lineup(pk, before[mid]) else (mid + 1, hi)
            lead[level].append((first - when(before[lo])).total_seconds() / 60)
            notes[f"first snapshot of any kind, hours before: {min(24, int((first - when(before[0])).total_seconds() // 3600))}"] += 1

print("Minutes before first pitch that both starting lineups were in the feed")
for level in LEVELS.values():
    v = sorted(lead[level])
    if not v:
        continue
    share = lambda m: 100 * sum(x >= m for x in v) / len(v)
    print(f"  {level:3s} {len(v):3d} games: median {st.median(v):5.0f} min; quarter of games had under {v[len(v) // 4]:.0f}; "
          f"in the feed 2 hours ahead {share(120):.0f}%, 1 hour {share(60):.0f}%, 30 min {share(30):.0f}%, 10 min {share(10):.0f}%, not before the game {100 - share(0.01):.0f}%")
for k, n in sorted(notes.items()):
    print(f"  {n:4d}  {k}")
