"""One line per pitcher per game with his innings counted the two ways a "clean inning" can be meant.

  perfect:   he pitched the whole half inning, faced three batters and retired all three
             (no hit, walk, hit batter, error or other way on). Zach's meaning, 2026-12-14.
  scoreless: he pitched the whole half inning and no run scored. The earlier meaning.

Extra innings are left out (they start with a runner on second). Read-only against the public MLB
Stats API play-by-play; writes milb_lab/out/innings.jsonl.gz.
"""
import collections
import gzip
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import requests

API = "https://statsapi.mlb.com/api/v1"
LEVELS = {11: "AAA", 12: "AA", 13: "A+", 14: "A"}
OUT = Path(__file__).resolve().parent / "out"


def get(url, params=None):
    for wait in (0, 5, 30, 120):
        time.sleep(wait)
        try:
            r = requests.get(url, params=params, timeout=90)
        except requests.RequestException:
            continue
        if r.status_code == 200:
            return r.json()
    return None


def count(plays):
    """{pitcher: [perfect, scoreless, full innings]} for one game."""
    halves = collections.defaultdict(list)
    for p in plays:
        about = p.get("about", {})
        if p.get("result", {}).get("type") == "atBat" and about.get("inning", 99) <= 9:
            halves[(about["inning"], about["halfInning"])].append(p)
    out = collections.defaultdict(lambda: [0, 0, 0])
    for half in halves.values():
        pitchers = {p.get("matchup", {}).get("pitcher", {}).get("id") for p in half}
        if len(pitchers) != 1 or int(half[-1].get("count", {}).get("outs") or 0) != 3:
            continue
        me = pitchers.pop()
        out[me][2] += 1
        scored = any(r.get("movement", {}).get("end") == "score" for p in half for r in p.get("runners", []))
        out[me][1] += not scored
        def retired(p):
            batter = p.get("matchup", {}).get("batter", {}).get("id")
            mine = [r for r in p.get("runners", []) if r.get("details", {}).get("runner", {}).get("id") == batter]
            return bool(mine) and all(r.get("movement", {}).get("isOut") for r in mine)
        out[me][0] += len(half) == 3 and all(retired(p) for p in half)
    return out


def game(job):
    level, day, pk = job
    data = get(f"{API}/game/{pk}/playByPlay")
    if not data or not data.get("allPlays"):
        return None
    return [{"season": int(day[:4]), "level": level, "day": day, "game": pk, "player_id": p, "perfect": v[0], "scoreless": v[1], "full": v[2]}
            for p, v in count(data["allPlays"]).items()]


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    season = int(sys.argv[1])
    jobs = []
    for sport_id, level in LEVELS.items():
        sched = get(f"{API}/schedule", {"sportId": sport_id, "startDate": f"{season}-03-25", "endDate": f"{season}-09-30", "gameType": "R"}) or {}
        for d in sched.get("dates", []):
            jobs += [(level, d["date"], g["gamePk"]) for g in d.get("games", []) if g.get("status", {}).get("abstractGameState") == "Final"]
    jobs = sorted(set(jobs))
    print(f"{len(jobs)} finished games in {season}")
    n = missed = 0
    tot = [0, 0, 0]
    with gzip.open(OUT / "innings.jsonl.gz", "wt") as f, ThreadPoolExecutor(6) as pool:
        for i, rows in enumerate(pool.map(game, jobs)):
            if rows is None:
                missed += 1
                continue
            for r in rows:
                f.write(json.dumps(r) + "\n")
                tot = [tot[0] + r["perfect"], tot[1] + r["scoreless"], tot[2] + r["full"]]
                n += 1
            if i % 1000 == 0:
                print(f"  {i} games, {n} pitcher lines", flush=True)
    print(f"✅ {n} pitcher lines; {missed} games had no play-by-play")
    print(f"of {tot[2]} full innings by one pitcher: {tot[1]} scoreless, {tot[0]} three up three down")
