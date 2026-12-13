"""Can the public MLB Stats API carry this league's live scoring? A read-only audit.

Checks, on real 2026 dates: how many games a day there are at each level, how big and how quick the
live game feed is, whether one day's totals from the bulk stats call agree with the box scores added
up, whether starts by position can be read for one day, and whether the feed says when it last
changed. Prints findings; saves nothing. It cannot measure how fast the feed updates during a live
game, because there are no games in December.
"""
import collections
import statistics as st
import time

import requests

API = "https://statsapi.mlb.com/api"
LEVELS = {11: "AAA", 12: "AA", 13: "A+", 14: "A"}


def get(url, params=None):
    t0 = time.time()
    r = requests.get(url, params=params, timeout=90)
    return (r.json() if r.status_code == 200 else None), r.status_code, len(r.content), time.time() - t0


print("== games a day (a Tuesday, a Saturday and a Monday in 2026)")
day_games = collections.defaultdict(dict)
for day in ("2026-06-16", "2026-06-20", "2026-06-22"):
    for sport_id, level in LEVELS.items():
        data, code, _, _ = get(f"{API}/v1/schedule", {"sportId": sport_id, "date": day, "gameType": "R"})
        games = [g for d in (data or {}).get("dates", []) for g in d.get("games", [])]
        day_games[day][level] = games
    print(f"   {day}: " + ", ".join(f"{lv} {len(g)}" for lv, g in day_games[day].items()) + f"  total {sum(len(g) for g in day_games[day].values())}")
print("   schedule fields on a game:", sorted(day_games["2026-06-20"]["AAA"][0].keys())[:14])

print("== the live game feed (one request per game)")
sizes, secs, sample = [], [], None
for level, games in day_games["2026-06-20"].items():
    for g in games[:4]:
        feed, code, size, took = get(f"{API}/v1.1/game/{g['gamePk']}/feed/live")
        sizes.append(size)
        secs.append(took)
        sample = sample or feed
        time.sleep(0.3)
print(f"   {len(sizes)} games read: {st.mean(sizes) / 1e6:.2f} MB each on average (largest {max(sizes) / 1e6:.2f}), {st.mean(secs):.2f} s each (slowest {max(secs):.2f})")
meta = sample.get("metaData", {})
print("   feed metadata:", {k: meta.get(k) for k in ("wait", "timeStamp", "gameEvents", "logicalEvents")})
pk = sample["gamePk"]
ts, code, size, _ = get(f"{API}/v1.1/game/{pk}/feed/live/timestamps")
print(f"   timestamps list for a game: HTTP {code}, {len(ts or [])} entries (each is a moment the feed changed)")
diff, code, size, took = get(f"{API}/v1.1/game/{pk}/feed/live/diffPatch", {"startTimecode": (ts or ['x'])[-2] if ts and len(ts) > 1 else ""})
print(f"   changes-since request: HTTP {code}, {size} bytes")
line, code, size, took = get(f"{API}/v1/game/{pk}/linescore")
print(f"   line score only: HTTP {code}, {size} bytes; boxscore only: {get(f'{API}/v1/game/{pk}/boxscore')[2]} bytes")
box = sample["liveData"]["boxscore"]["teams"]["home"]
one = next(iter(box["players"].values()))
print("   a box score player has:", sorted(one.keys()))
print("   positions played this game:", [p.get("abbreviation") for p in one.get("allPositions", [])], "| batting order:", one.get("battingOrder"), "| game status:", one.get("gameStatus"))

print("== do the bulk day totals agree with the box scores? (AAA, 2026-06-20)")
bulk = collections.Counter()
offset = 0
while True:
    data, code, _, _ = get(f"{API}/v1/stats", {"stats": "byDateRange", "group": "hitting", "sportId": 11, "season": 2026, "gameType": "R",
                                                "playerPool": "ALL", "startDate": "2026-06-20", "endDate": "2026-06-20", "limit": 1000, "offset": offset})
    block = ((data or {}).get("stats") or [{}])[0]
    for s in block.get("splits", []):
        for k in ("hits", "homeRuns", "runs", "rbi", "baseOnBalls", "strikeOuts", "stolenBases", "totalBases", "atBats"):
            bulk[k] += int(s["stat"].get(k) or 0)
    offset += 1000
    if offset >= int(block.get("totalSplits") or 0):
        break
boxes = collections.Counter()
for g in day_games["2026-06-20"]["AAA"]:
    feed, code, _, _ = get(f"{API}/v1.1/game/{g['gamePk']}/feed/live")
    for side in ("home", "away"):
        for p in feed["liveData"]["boxscore"]["teams"][side]["players"].values():
            b = p.get("stats", {}).get("batting") or {}
            for k in bulk:
                boxes[k] += int(b.get(k) or 0)
    time.sleep(0.3)
print("   " + ", ".join(f"{k} {bulk[k]}/{boxes[k]}" for k in bulk) + "   (bulk / box scores)")

print("== starts by position for one day (for eligibility during the season)")
data, code, size, _ = get(f"{API}/v1/stats", {"stats": "byDateRange", "group": "fielding", "sportId": 11, "season": 2026, "gameType": "R",
                                             "playerPool": "ALL", "startDate": "2026-06-20", "endDate": "2026-06-20", "limit": 1000})
splits = ((data or {}).get("stats") or [{}])[0].get("splits", [])
print(f"   HTTP {code}; {len(splits)} lines; starts that day by position:",
      dict(collections.Counter(s.get("position", {}).get("abbreviation") for s in splits if int(s["stat"].get("gamesStarted") or 0) >= 1).most_common(10)))

print("== corrections: does a finished game's feed carry its last-changed time?")
print("   gameData.datetime:", {k: sample["gameData"].get("datetime", {}).get(k) for k in ("dateTime", "officialDate")}, "| status:", sample["gameData"].get("status", {}).get("detailedState"))
print("   copyright line on the feed:", str(sample.get("copyright"))[:160])
