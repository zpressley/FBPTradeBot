"""Check the clean-inning estimate against real innings.

sim5.py estimates a pitcher's clean innings (full innings with no run) from his outs and runs,
because the bulk pulls have outing totals only. This reads the inning-by-inning feed for a sample
of 2026 games at every level, counts each pitcher's real clean innings, and compares.
Read-only against the public MLB Stats API; prints the comparison and saves nothing.
"""
import collections
import statistics as st
import sys
import time

import requests

API = "https://statsapi.mlb.com/api"
LEVELS = {11: "AAA", 12: "AA", 13: "A+", 14: "A"}
DATES = ["2026-04-16", "2026-05-08", "2026-05-30", "2026-06-20", "2026-07-11", "2026-08-01", "2026-08-22", "2026-09-05"]


def get(url, params=None):
    for wait in (0, 15, 60):
        time.sleep(wait or 0.3)
        try:
            r = requests.get(url, params=params, timeout=90)
        except requests.RequestException:
            continue
        if r.status_code == 200:
            return r.json()
    return None


def estimate(outs, runs):                       # the same rule as milb_lab/analysis/sim5.py
    full, partial = int(outs // 3), outs % 3 > 0
    if runs <= 0:
        return full
    scoring = min(max(1, round(runs / 1.85)), full + partial)
    return max(0, full - (scoring - (1 if partial else 0)))


def outs_of(stat):
    if stat.get("outs") is not None:
        return int(stat["outs"])
    whole, _, part = str(stat.get("inningsPitched") or "0").partition(".")
    return int(whole or 0) * 3 + int(part or 0)


rows, games, skipped = [], 0, 0
for sport_id, level in LEVELS.items():
    for day in DATES:
        sched = get(f"{API}/v1/schedule", {"sportId": sport_id, "date": day, "gameType": "R"}) or {}
        for game in [g for d in sched.get("dates", []) for g in d.get("games", [])]:
            if game.get("status", {}).get("abstractGameState") != "Final":
                continue
            feed = get(f"{API}/v1.1/game/{game['gamePk']}/feed/live")
            try:
                plays = feed["liveData"]["plays"]["allPlays"]
                box = feed["liveData"]["boxscore"]["teams"]
            except (TypeError, KeyError):
                skipped += 1
                continue
            outs_in = collections.defaultdict(lambda: collections.Counter())    # (inning, half) -> pitcher -> outs
            runs_in = collections.Counter()
            score = {"top": 0, "bottom": 0}
            last_half, prev_outs = None, 0
            for p in plays:
                about, half = p.get("about", {}), p.get("about", {}).get("halfInning")
                key = (about.get("inning"), half)
                if key != last_half:
                    last_half, prev_outs = key, 0
                now = int(p.get("count", {}).get("outs") or 0)
                pitcher = p.get("matchup", {}).get("pitcher", {}).get("id")
                if pitcher and now > prev_outs:
                    outs_in[key][pitcher] += now - prev_outs
                prev_outs = max(prev_outs, now)
                batting = int(p.get("result", {}).get("awayScore" if half == "top" else "homeScore") or 0)
                if batting > score[half]:
                    runs_in[key] += batting - score[half]
                    score[half] = batting
            clean = collections.Counter()
            for key, by_pitcher in outs_in.items():
                for pitcher, o in by_pitcher.items():
                    if o >= 3 and runs_in[key] == 0:
                        clean[pitcher] += 1
            games += 1
            for side in ("away", "home"):
                for pid, info in box[side].get("players", {}).items():
                    stat = info.get("stats", {}).get("pitching") or {}
                    if not stat or (outs_of(stat) == 0 and not stat.get("battersFaced")):
                        continue
                    player = info.get("person", {}).get("id")
                    outs, runs = outs_of(stat), int(stat.get("runs") or 0)
                    rows.append({"level": level, "start": int(stat.get("gamesStarted") or 0) >= 1, "outs": outs, "runs": runs,
                                 "real": clean[player], "est": estimate(outs, runs)})

if not rows:
    sys.exit("no pitching lines read: the feed's shape is not what this script expects")
print(f"{games} games read ({skipped} skipped), {len(rows)} pitching lines")


def report(label, sample):
    if not sample:
        return
    diff = [r["est"] - r["real"] for r in sample]
    print(f"{label:30} {len(sample):5} lines | real {st.mean(r['real'] for r in sample):.2f} per outing, estimated {st.mean(r['est'] for r in sample):.2f} | "
          f"exact {100 * sum(d == 0 for d in diff) / len(diff):.0f}%, within one {100 * sum(abs(d) <= 1 for d in diff) / len(diff):.0f}%, "
          f"too high {100 * sum(d > 0 for d in diff) / len(diff):.0f}%, too low {100 * sum(d < 0 for d in diff) / len(diff):.0f}%")


report("all pitchers", rows)
report("starters", [r for r in rows if r["start"]])
report("relievers", [r for r in rows if not r["start"]])
for level in LEVELS.values():
    report(f"starters, {level}", [r for r in rows if r["start"] and r["level"] == level])
print("starters, by runs allowed:")
for runs in range(0, 8):
    report(f"   {runs}{'+' if runs == 7 else ''} runs", [r for r in rows if r["start"] and (r["runs"] == runs if runs < 7 else r["runs"] >= 7)])
starts = [r for r in rows if r["start"]]
print("for starters, real scoring innings per run allowed: "
      f"{sum(r['outs'] // 3 + (r['outs'] % 3 > 0) - r['real'] for r in starts if r['runs'] > 0) / max(1, sum(r['runs'] for r in starts)):.2f} "
      "(the estimate assumes 1 scoring inning per 1.85 runs, which is 0.54)")
