"""Does it pay one manager to load his 12 pitcher spots with starters, or to leave reliever spots empty?

Values are held fixed (they are the league's); only one roster's make-up changes. Pitchers are drawn at
random from the drafted-quality pools, 4,000 roster-weeks per make-up, on the real 2026 season.
B, OUT_W and CLEAN_W come from the environment so each candidate set of values can be tested.
"""
import collections
import gzip
import json
import os
import random
import statistics as st
from datetime import date, timedelta

S = os.environ.get('MILB_DATA', 'milb_data') + '/'
B, OUT_W, CLEAN_W = float(os.environ.get('B', .58)), float(os.environ.get('OUT_W', .017)), float(os.environ.get('CLEAN_W', .406))
F = 1 / 3
LA = {lv: v ** F for lv, v in {'A': 1.44, 'A+': 1.30, 'AA': 1.18, 'AAA': 1.0}.items()}
LK = {lv: v ** F for lv, v in {'A': .61, 'A+': .71, 'AA': .83, 'AAA': 1.0}.items()}
BAD = {'earnedRuns': -.166, 'homeRuns': -.199, 'totalBases': -.036, 'hits': -.044}
random.seed(3)


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


perfect = collections.Counter()
for line in gzip.open(S + 'innings.jsonl.gz', 'rt'):
    r = json.loads(line)
    perfect[(r['player_id'], r['day'])] += r['perfect']
apps = collections.defaultdict(lambda: collections.defaultdict(list))
n25 = collections.defaultdict(collections.Counter)
for line in gzip.open(S + 'daily_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if n(s, 'outs') == 0 and n(s, 'battersFaced') == 0:
        continue
    start = n(s, 'gamesStarted') >= 1
    if r['season'] == 2025:
        n25[r['player_id']][start] += 1
        continue
    lv, d = r['level'], date.fromisoformat(r['day'])
    val = B * ((OUT_W * n(s, 'outs') + CLEAN_W * perfect[(r['player_id'], r['day'])]) / LA[lv] + .126 * n(s, 'strikeOuts') * LK[lv]
               + LA[lv] * (sum(w * n(s, k) for k, w in BAD.items()) - .134 * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen'))))
    apps[r['player_id']][(d - timedelta(days=d.weekday())).isoformat()].append((start, n(s, 'outs'), val))
weeks = sorted({w for d in apps.values() for w in d})[2:-2]
sp = [p for p, d in apps.items() if n25[p][True] >= 10 and sum(a[0] for l in d.values() for a in l) >= 15]
rp = [p for p, d in apps.items() if n25[p][False] >= 20 and sum(not a[0] for l in d.values() for a in l) >= 25]
qual = lambda p: st.mean(a[2] for l in apps[p].values() for a in l)
sp = sorted(sp, key=qual, reverse=True)[:144]
rp = sorted(rp, key=qual, reverse=True)[:72]
print(f"values: out {B * OUT_W:+.3f}, clean inning {B * CLEAN_W:+.3f}; {len(sp)} starters and {len(rp)} relievers in the pools")
one_rp = [sum(a[2] for a in apps[p][w]) for p in rp for w in weeks]
print(f"one reliever spot for a week is worth {st.mean(one_rp):+.2f} runs on average; it costs runs in {100 * sum(x < 0 for x in one_rp) / len(one_rp):.0f}% of weeks and is exactly zero (did not pitch) in {100 * sum(x == 0 for x in one_rp) / len(one_rp):.0f}%")


def roster(ns, slots):
    out = []
    for _ in range(4000):
        w = random.choice(weeks)
        mine_s, mine_r = random.sample(sp, ns), random.sample(rp, 12 - ns)
        cand = [a[2] for p in mine_s for a in apps[p][w] if a[0]]
        relief = 0.0
        for p in [q for q in mine_r if apps[q][w]][:slots]:
            for a in apps[p][w]:
                if a[0] or a[1] >= 9:
                    cand.append(a[2])
                else:
                    relief += a[2]
        out.append(sum(sorted(cand, reverse=True)[:5]) + relief)
    return out


base = st.mean(roster(8, 3))
for ns, slots, label in ((8, 3, '8 starters, 4 relievers, three reliever spots filled'), (8, 0, '8 starters, reliever spots left empty'), (10, 2, '10 starters, 2 relievers'),
                         (12, 0, '12 starters, no relievers'), (6, 3, '6 starters, 6 relievers')):
    v = roster(ns, slots)
    print(f"   {label:52s} takes off {st.mean(v):5.2f} runs a week ({st.mean(v) - base:+.2f} against the standard roster), spread {st.pstdev(v):.2f}")
