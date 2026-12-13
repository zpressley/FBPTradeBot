"""Hitters against pitchers, with point values taken from the dynasty league's 20 categories.

Zach, 2026-12-13: each team's hitters earn runs and the other team's pitchers take them off the
board. Point values are what one of each stat is worth in the dynasty league (fitted on its 402
matchups from 2024-2026), so the balance tuned there carries over. Five starts and two relievers a
week; a relief outing of three innings or more counts as a start. Twelve teams drafted on 2025 play
the real 2026 weeks.
"""
import collections
import gzip
import json
import math
import os
import statistics as st
from datetime import date, timedelta

S = os.environ.get('MILB_DATA', 'milb_data') + '/'  # a checkout of the milb-data branch
STARTS = 5
T = 12
HIT_W = {'runs': .111, 'hits': .192, 'homeRuns': .031, 'rbi': .101, 'stolenBases': .258, 'baseOnBalls': .090,
         'strikeOuts': -.068, 'totalBases': .084, 'atBats': -.055}
PIT_GOOD = {'outs': .017, 'qs': .461, 'strikeOuts': .126, 'app': .152}
PIT_BAD = {'earnedRuns': -.166, 'homeRuns': -.199, 'totalBases': -.036, 'hits': -.044, 'baseOnBalls': -.134}
LEVEL_HIT = {'A': .81, 'A+': .89, 'AA': .98, 'AAA': 1.0}       # what a hitter's production is worth
LEVEL_ALLOWED = {'A': 1.44, 'A+': 1.30, 'AA': 1.18, 'AAA': 1.0}  # what a pitcher allows would become at AAA
LEVEL_K = {'A': .61, 'A+': .71, 'AA': .83, 'AAA': 1.0}


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


def monday(d):
    x = date.fromisoformat(d)
    return (x - timedelta(days=x.weekday())).isoformat()


def corr(x, y):
    mx, my = st.mean(x), st.mean(y)
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sum((a - mx) ** 2 for a in x) * sum((b - my) ** 2 for b in y))


hit = collections.defaultdict(lambda: collections.defaultdict(float))
seen = collections.Counter()
for line in gzip.open(S + 'weekly_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['pos'] == 'P' and n(s, 'plateAppearances') < 3:
        continue
    good = sum(w * n(s, k) for k, w in HIT_W.items() if w > 0) * LEVEL_HIT[r['level']]
    bad = sum(w * n(s, k) for k, w in HIT_W.items() if w < 0)
    hit[r['player_id']][(r['season'], r['week'])] += good + bad
    seen[(r['season'], r['week'])] += 1

apps = collections.defaultdict(list)
for line in gzip.open(S + 'daily_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    outs = n(s, 'outs')
    if outs == 0 and n(s, 'battersFaced') == 0:
        continue
    start = n(s, 'gamesStarted') >= 1
    qs = 1.0 if start and outs >= 18 and n(s, 'earnedRuns') <= 3 else 0.0
    lv = r['level']
    pts = ((PIT_GOOD['outs'] * outs + PIT_GOOD['qs'] * qs) / LEVEL_ALLOWED[lv] + PIT_GOOD['strikeOuts'] * n(s, 'strikeOuts') * LEVEL_K[lv]
           + PIT_GOOD['app'] + LEVEL_ALLOWED[lv] * (sum(w * n(s, k) for k, w in PIT_BAD.items() if k != 'baseOnBalls')
                                                   + PIT_BAD['baseOnBalls'] * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen'))))
    apps[r['player_id']].append({'day': r['day'], 'wk': monday(r['day']), 'season': r['season'], 'start': start, 'outs': outs, 'qs': qs, 'pts': pts})

weeks = sorted(w for (y, w), c in seen.items() if y == 2026 and c > 1400)
snake = lambda ranked, rounds: [[ranked[r * T + (t if r % 2 == 0 else T - 1 - t)][1] for r in range(rounds)] for t in range(T)]
hitters = snake(sorted(((sum(v for (y, w), v in d.items() if y == 2025), p) for p, d in hit.items()), reverse=True), 20)
sp, rp = [], []
for p, al in apps.items():
    s25 = [a['pts'] for a in al if a['season'] == 2025 and a['start']]
    r25 = [a['pts'] for a in al if a['season'] == 2025 and not a['start']]
    if len(s25) >= 10:
        sp.append((st.mean(s25) * min(len(s25), 24), p))
    if len(r25) >= 20:
        rp.append((sum(r25), p))
starters, relievers = snake(sorted(sp, reverse=True), 10), snake(sorted(rp, reverse=True), 3)

H, P, used, start_pts, qs_n = {}, {}, [], [], 0
for t in range(T):
    for w in weeks:
        H[(t, w)] = sum(sorted((hit[p][(2026, w)] for p in hitters[t] if (2026, w) in hit[p]), reverse=True)[:9])
        mine = []
        for p in starters[t]:
            for a in sorted((a for a in apps[p] if a['season'] == 2026 and a['wk'] == w and a['start']), key=lambda a: a['day']):
                if len(mine) < STARTS:
                    mine.append(a)
        relief = 0.0
        for p in [q for q in relievers[t] if any(a['season'] == 2026 and a['wk'] == w for a in apps[q])][:2]:
            for a in (a for a in apps[p] if a['season'] == 2026 and a['wk'] == w):
                if a['outs'] >= 9 or a['start']:
                    if len(mine) < STARTS:
                        mine.append(a)
                else:
                    relief += a['pts']
        P[(t, w)] = sum(a['pts'] for a in mine) + relief
        used.append(len(mine))
        start_pts += [a['pts'] for a in mine]
        qs_n += sum(a['qs'] for a in mine)

mh, sh, mp, sp_ = st.mean(H.values()), st.pstdev(H.values()), st.mean(P.values()), st.pstdev(P.values())
print(f"{len(weeks)} weeks of 2026. In category-win points, before scaling to runs:")
print(f"   a team's hitters earn {mh:.1f} a week (swing {sh:.1f}); its pitchers take off {mp:.1f} (swing {sp_:.1f})")
print(f"   starts filled {st.mean(used):.1f} of {STARTS}; quality starts {qs_n / len(start_pts) * 100:.0f}% of starts; a start scores {st.mean(start_pts):+.2f} on average, negative {100 * sum(x < 0 for x in start_pts) / len(start_pts):.0f}% of the time")
odd, even = weeks[::2], weeks[1::2]
print(f"   steadiness (odd weeks vs even weeks): hitting {corr([st.mean(H[(t, w)] for w in odd) for t in range(T)], [st.mean(H[(t, w)] for w in even) for t in range(T)]):.2f}, pitching {corr([st.mean(P[(t, w)] for w in odd) for t in range(T)], [st.mean(P[(t, w)] for w in even) for t in range(T)]):.2f}")


def play(label, pitch_scale):
    scale = 4.5 / (mh - pitch_scale * mp)                      # so the average team scores 4.5
    games, hit_more = [], 0
    for w in weeks:
        for a in range(T):
            for b in range(a + 1, T):
                ra = scale * (H[(a, w)] - pitch_scale * P[(b, w)])
                rb = scale * (H[(b, w)] - pitch_scale * P[(a, w)])
                games.append((ra, rb))
                hit_more += abs(H[(a, w)] - H[(b, w)]) > pitch_scale * abs(P[(a, w)] - P[(b, w)])
    g = len(games)
    floor = [(max(0, math.floor(a)), max(0, math.floor(b))) for a, b in games]
    up = [(max(0, math.ceil(a)), max(0, math.ceil(b))) for a, b in games]
    each = [max(0, x) for s in games for x in s]
    common = collections.Counter(tuple(sorted(s, reverse=True)) for s in floor).most_common(8)
    print(f"\n== {label}")
    print(f"   a run is {1 / scale:.2f} points; hitting matters more than pitching in {100 * hit_more / g:.0f}% of games")
    print(f"   average score {st.mean(each):.2f}; a team held to nothing (pitchers took every run off) in {100 * sum(min(a, b) <= 0 for a, b in games) / g:.1f}% of games; both teams held to nothing in {100 * sum(max(a, b) <= 0 for a, b in games) / g:.2f}%")
    print(f"   shown as whole runs, rounded down: ties {100 * sum(a == b for a, b in floor) / g:.0f}%, 0-0 games {100 * sum(a == b == 0 for a, b in floor) / g:.1f}%; most common " + ', '.join(f"{a}-{b} ({100 * k / g:.0f}%)" for (a, b), k in common))
    print(f"   shown as whole runs, rounded up:   ties {100 * sum(a == b for a, b in up) / g:.0f}%, 0-0 games {100 * sum(a == b == 0 for a, b in up) / g:.1f}%, 1-0 games {100 * sum(sorted(s) == [0, 1] for s in up) / g:.1f}%")
    print(f"   decided by decimals (under a tenth of a run) {100 * sum(abs(a - b) < 0.1 for a, b in games) / g:.1f}%; by under a run {100 * sum(abs(a - b) < 1 for a, b in games) / g:.0f}%; blowouts of 6 or more {100 * sum(abs(max(0,a) - max(0,b)) >= 6 for a, b in games) / g:.0f}%")
    q = sorted(start_pts)
    swing = scale * pitch_scale * (st.mean(start_pts) - q[len(q) // 10])
    print(f"   one bad start (bottom 10% instead of average) hands the other team {swing:.2f} runs; that flips {100 * sum(abs(a - b) < swing for a, b in games) / g:.0f}% of games")


play("Point values exactly as the 20 categories give them", 1.0)
play("Pitching scaled up so it swings a game as much as hitting does", sh / sp_)


# ---------------------------------------------------------------------------------------------
# Baseball-shaped version. As the 20 categories value things, an average minor league start scores
# below zero (starts are 4.2 innings, and the values were tuned on major league starts), so pitchers
# would add to the other team's score. Here every start carries a fixed credit for taking the ball,
# so an average start takes runs off, and the two sides are sized so each swings a game equally and
# scores spread like real ones (hitters earn about 7 a week, pitchers take off about 2.5).
def baseball(spread=2.2, earn=6.9, target=4.5):
    run = sh / spread                                           # points per run, set by the hitters
    earned = {k: v / run + (earn - mh / run) for k, v in H.items()}
    n_starts = dict(zip(((t, w) for t in range(T) for w in weeks), used))
    best = None
    for credit in [x / 20 for x in range(0, 61)]:               # credit per start, in points
        raw = {k: P[k] + credit * n_starts[k] for k in P}
        m = spread / st.pstdev(raw.values())
        off = m * st.mean(raw.values())
        if best is None or abs(off - (earn - target)) < abs(best[2] - (earn - target)):
            best = (credit, m, off, raw)
    credit, m, off, raw = best
    taken = {k: m * v for k, v in raw.items()}
    games = [(earned[(a, w)] - taken[(b, w)], earned[(b, w)] - taken[(a, w)]) for w in weeks for a in range(T) for b in range(a + 1, T)]
    g = len(games)
    floor = [(max(0, math.floor(a)), max(0, math.floor(b))) for a, b in games]
    up = [(max(0, math.ceil(a)), max(0, math.ceil(b))) for a, b in games]
    each = [max(0, x) for s in games for x in s]
    q = sorted(start_pts)
    swing = m * (st.mean(start_pts) - q[len(q) // 10])
    print("\n== Baseball-shaped: a credit per start, pitching sized to match hitting")
    print(f"   a run is {run:.2f} hitting points; each start begins with {credit:.2f} points for taking the ball; one pitching point takes off {m:.2f} runs")
    print(f"   hitters earn {st.mean(earned.values()):.1f} runs a week on average (from {min(earned.values()):.1f} to {max(earned.values()):.1f}); pitchers take off {st.mean(taken.values()):.1f} (from {min(taken.values()):.1f} to {max(taken.values()):.1f})")
    print(f"   average score {st.mean(each):.2f}; a team held to nothing in {100 * sum(min(a, b) <= 0 for a, b in games) / g:.1f}% of games; both held to nothing {100 * sum(max(a, b) <= 0 for a, b in games) / g:.2f}%")
    for name, sc in (("rounded down", floor), ("rounded up", up)):
        common = collections.Counter(tuple(sorted(s, reverse=True)) for s in sc).most_common(8)
        print(f"   whole runs, {name}: ties {100 * sum(a == b for a, b in sc) / g:.0f}%; 0-0 {100 * sum(a == b == 0 for a, b in sc) / g:.1f}%; 1-0 {100 * sum(sorted(s) == [0, 1] for s in sc) / g:.1f}%; shutouts {100 * sum(min(s) == 0 for s in sc) / g:.0f}%; 10+ runs {100 * sum(max(s) >= 10 for s in sc) / g:.0f}%")
        print("      most common: " + ', '.join(f"{a}-{b} ({100 * k / g:.0f}%)" for (a, b), k in common))
    print(f"   decided by decimals (under a tenth of a run) {100 * sum(abs(a - b) < 0.1 for a, b in games) / g:.1f}%; by under a run {100 * sum(abs(a - b) < 1 for a, b in games) / g:.0f}%")
    print(f"   one bad start hands the other team {swing:.2f} runs and flips {100 * sum(abs(a - b) < swing for a, b in games) / g:.0f}% of games; an unfilled start costs {m * (credit + st.mean(start_pts)):.2f} runs")
    wins = collections.Counter()
    i = 0
    for w in weeks:
        for a in range(T):
            for b in range(a + 1, T):
                wins[a if games[i][0] > games[i][1] else b] += 1
                i += 1
    print("   season records over all pairings, best to worst: " + ' '.join(f"{wins[t] / (len(weeks) * (T - 1)):.3f}" for t in sorted(range(T), key=lambda t: -wins[t])))


baseball()
