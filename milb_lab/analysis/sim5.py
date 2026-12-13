"""Pitching without the quality start: points for clean innings instead (Zach, 2026-12-13).

Same league as sim3.py (hitters against pitchers, 20-category values, five starts, two relievers).
A clean inning is a full inning with no run scored. The pulled data has each outing's totals, not
its innings, so clean innings are estimated here: when a team scores in an inning it scores about
1.85 runs, so R runs make about R / 1.85 scoring innings (at least one), and an inning the pitcher
did not finish is taken to be one of them. The exact count needs the inning-by-inning game feed.
"""
import collections
import gzip
import json
import math
import os
import statistics as st
from datetime import date, timedelta

S = os.environ.get('MILB_DATA', 'milb_data') + '/'
STARTS, T = 5, 12
HIT_W = {'runs': .111, 'hits': .192, 'homeRuns': .031, 'rbi': .101, 'stolenBases': .258, 'baseOnBalls': .090, 'strikeOuts': -.068, 'totalBases': .084, 'atBats': -.055}
BAD = {'earnedRuns': -.166, 'homeRuns': -.199, 'totalBases': -.036, 'hits': -.044}
LH = {'A': .81, 'A+': .89, 'AA': .98, 'AAA': 1.0}
LA = {'A': 1.44, 'A+': 1.30, 'AA': 1.18, 'AAA': 1.0}
LK = {'A': .61, 'A+': .71, 'AA': .83, 'AAA': 1.0}


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


def corr(x, y):
    mx, my = st.mean(x), st.mean(y)
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sum((a - mx) ** 2 for a in x) * sum((b - my) ** 2 for b in y))


def clean_innings(outs, runs):
    full, partial = int(outs // 3), outs % 3 > 0
    if runs <= 0:
        return full
    scoring = min(max(1, round(runs / 1.85)), full + partial)
    return max(0, full - (scoring - (1 if partial else 0)))


hit, seen = collections.defaultdict(lambda: collections.defaultdict(float)), collections.Counter()
for line in gzip.open(S + 'weekly_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['pos'] == 'P' and n(s, 'plateAppearances') < 3:
        continue
    hit[r['player_id']][(r['season'], r['week'])] += sum(w * n(s, k) * (LH[r['level']] if w > 0 else 1) for k, w in HIT_W.items())
    seen[(r['season'], r['week'])] += 1
raw = collections.defaultdict(list)
for line in gzip.open(S + 'daily_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if n(s, 'outs') == 0 and n(s, 'battersFaced') == 0:
        continue
    d = date.fromisoformat(r['day'])
    lv = r['level']
    raw[r['player_id']].append({'day': r['day'], 'wk': (d - timedelta(days=d.weekday())).isoformat(), 'season': r['season'], 'lv': lv,
                                'start': n(s, 'gamesStarted') >= 1, 'outs': n(s, 'outs'), 'er': n(s, 'earnedRuns'), 'k': n(s, 'strikeOuts'),
                                'clean': clean_innings(n(s, 'outs'), n(s, 'runs')),
                                'bad': LA[lv] * (sum(w * n(s, k) for k, w in BAD.items()) - .134 * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen')))})
weeks = sorted(w for (y, w), c in seen.items() if y == 2026 and c > 1400)
odd, even = weeks[::2], weeks[1::2]
snake = lambda ranked, rounds: [[ranked[r * T + (t if r % 2 == 0 else T - 1 - t)][1] for r in range(rounds)] for t in range(T)]
hitters = snake(sorted(((sum(v for (y, w), v in d.items() if y == 2025), p) for p, d in hit.items()), reverse=True), 20)
H = {(t, w): sum(sorted((hit[p][(2026, w)] for p in hitters[t] if (2026, w) in hit[p]), reverse=True)[:9]) for t in range(T) for w in weeks}
mh, sh = st.mean(H.values()), st.pstdev(H.values())


def run(label, out_w, clean_w, spread=2.2, earn=6.9, target=None):
    def pts(a):
        return (out_w * a['outs'] + clean_w * a['clean']) / LA[a['lv']] + .126 * a['k'] * LK[a['lv']] + .152 + a['bad']
    sp, rp = [], []
    for p, al in raw.items():
        s25 = [pts(a) for a in al if a['season'] == 2025 and a['start']]
        r25 = [pts(a) for a in al if a['season'] == 2025 and not a['start']]
        if len(s25) >= 10:
            sp.append((st.mean(s25) * min(len(s25), 24), p))
        if len(r25) >= 20:
            rp.append((sum(r25), p))
    starters, relievers = snake(sorted(sp, reverse=True), 10), snake(sorted(rp, reverse=True), 3)
    P, used, each, qsn, innings, rel = {}, [], [], 0, [], []
    for t in range(T):
        for w in weeks:
            mine = []
            for p in starters[t]:
                for a in sorted((a for a in raw[p] if a['season'] == 2026 and a['wk'] == w and a['start']), key=lambda a: a['day']):
                    if len(mine) < STARTS:
                        mine.append(a)
            relief = 0.0
            for p in [q for q in relievers[t] if any(a['season'] == 2026 and a['wk'] == w for a in raw[q])][:2]:
                for a in (a for a in raw[p] if a['season'] == 2026 and a['wk'] == w):
                    if a['outs'] >= 9 or a['start']:
                        if len(mine) < STARTS:
                            mine.append(a)
                    else:
                        relief += pts(a)
            P[(t, w)] = sum(pts(a) for a in mine) + relief
            used.append(len(mine))
            each += [pts(a) for a in mine]
            innings += [a['outs'] / 3 for a in mine]
            qsn += sum(a['clean'] for a in mine)
            rel.append(relief)
    if target is not None:                                      # narrow or widen until shutouts hit the target
        lo, hi = 0.8, 3.0
        for _ in range(30):
            spread = (lo + hi) / 2
            m_ = spread / st.pstdev(P.values())
            rp_ = sh / spread
            e_ = 4.5 + m_ * st.mean(P.values())
            gs = [((H[(a, w)] - mh) / rp_ + e_ - m_ * P[(b, w)], (H[(b, w)] - mh) / rp_ + e_ - m_ * P[(a, w)]) for w in weeks for a in range(T) for b in range(a + 1, T)]
            share = sum(min(x, y) < 1 for x, y in gs) / len(gs)
            lo, hi = (lo, spread) if share > target else (spread, hi)
    earn = 4.5 + (spread / st.pstdev(P.values())) * st.mean(P.values())   # so the average score is 4.5
    run_pts = sh / spread
    m = spread / st.pstdev(P.values())
    earned = {k: v / run_pts + (earn - mh / run_pts) for k, v in H.items()}
    taken = {k: m * v for k, v in P.items()}
    games = [(earned[(a, w)] - taken[(b, w)], earned[(b, w)] - taken[(a, w)]) for w in weeks for a in range(T) for b in range(a + 1, T)]
    g = len(games)
    fl = [(max(0, math.floor(a)), max(0, math.floor(b))) for a, b in games]
    q = sorted(each)
    bad = m * (st.mean(each) - q[len(q) // 10])
    long_short = corr(innings, each)
    return [label, f"{st.mean(each):+.2f}", f"{100 * sum(x < 0 for x in each) / len(each):.0f}%", f"{qsn / len(each):.1f}", f"{st.mean(used):.1f}",
            f"{corr([st.mean(P[(t, w)] for w in odd) for t in range(T)], [st.mean(P[(t, w)] for w in even) for t in range(T)]):.2f}",
            f"{st.mean(taken.values()):.1f}", f"{st.mean(max(0, x) for s in games for x in s):.1f}", f"{100 * sum(min(s) == 0 for s in fl) / g:.0f}%",
            f"{100 * sum(a == b == 0 for a, b in fl) / g:.1f}%", f"{100 * sum(a == b for a, b in fl) / g:.0f}%", f"{bad:.2f}", f"{100 * sum(abs(a - b) < bad for a, b in games) / g:.0f}%",
            f"{m * st.mean(each):+.2f}", f"{long_short:.2f}", f"{m * st.mean(rel):+.2f}", f"{sh / spread:.2f}", f"{m:.2f}", f"{100 * sum(max(0, math.floor(max(a, b))) >= 10 for a, b in games) / g:.0f}%"]


head = ['version', 'avg start', 'negative', 'clean innings per start', 'starts filled', 'steadiness', 'runs taken off', 'avg score', 'shutouts', '0-0', 'ties',
        'bad start costs', 'games it flips', 'filling a start is worth', 'longer start scores more (corr)', 'two relievers take off', 'hitting points per run',
        'runs per pitching point', 'a team scores 10+']
rows = [run('clean inning 0.30', .017, .30),
        run('clean inning 0.40', .017, .40),
        run('clean inning 0.50', .017, .50),
        run('0.40, shutouts 1 in 15', .017, .40, target=1 / 15),
        run('0.40, shutouts 1 in 8', .017, .40, target=1 / 8)]
for i, h in enumerate(head):
    print(f"{h:32}" + ' | '.join(f"{r[i]:>24}" for r in rows))
