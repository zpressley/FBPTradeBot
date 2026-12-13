"""Three ways to make an average minor league start worth something, side by side.

Same league as sim3.py (hitters against pitchers, 20-category values, five starts, two relievers).
  credit:   every start begins with a fixed credit for taking the ball
  outs:     no credit; an out is worth more, so innings earn their keep
  outs+QS5: the same, and a quality start is five innings with two earned runs or fewer
Each is sized so the average start is worth the same and pitching swings a game as much as hitting.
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
                                'bad': LA[lv] * (sum(w * n(s, k) for k, w in BAD.items()) - .134 * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen')))})
weeks = sorted(w for (y, w), c in seen.items() if y == 2026 and c > 1400)
odd, even = weeks[::2], weeks[1::2]
snake = lambda ranked, rounds: [[ranked[r * T + (t if r % 2 == 0 else T - 1 - t)][1] for r in range(rounds)] for t in range(T)]
hitters = snake(sorted(((sum(v for (y, w), v in d.items() if y == 2025), p) for p, d in hit.items()), reverse=True), 20)
H = {(t, w): sum(sorted((hit[p][(2026, w)] for p in hitters[t] if (2026, w) in hit[p]), reverse=True)[:9]) for t in range(T) for w in weeks}
mh, sh = st.mean(H.values()), st.pstdev(H.values())


def run(label, out_w, qs_outs, qs_er, credit, spread=2.2, earn=6.9):
    def pts(a):
        qs = a['start'] and a['outs'] >= qs_outs and a['er'] <= qs_er
        return (out_w * a['outs'] + .461 * qs) / LA[a['lv']] + .126 * a['k'] * LK[a['lv']] + .152 + a['bad'] + (credit if a['start'] or a['outs'] >= 9 else 0)
    sp, rp = [], []
    for p, al in raw.items():
        s25 = [pts(a) for a in al if a['season'] == 2025 and a['start']]
        r25 = [pts(a) for a in al if a['season'] == 2025 and not a['start']]
        if len(s25) >= 10:
            sp.append((st.mean(s25) * min(len(s25), 24), p))
        if len(r25) >= 20:
            rp.append((sum(r25), p))
    starters, relievers = snake(sorted(sp, reverse=True), 10), snake(sorted(rp, reverse=True), 3)
    P, used, each, qsn, innings = {}, [], [], 0, []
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
            qsn += sum(1 for a in mine if a['start'] and a['outs'] >= qs_outs and a['er'] <= qs_er)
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
    return [label, f"{st.mean(each):+.2f}", f"{100 * sum(x < 0 for x in each) / len(each):.0f}%", f"{100 * qsn / len(each):.0f}%", f"{st.mean(used):.1f}",
            f"{corr([st.mean(P[(t, w)] for w in odd) for t in range(T)], [st.mean(P[(t, w)] for w in even) for t in range(T)]):.2f}",
            f"{st.mean(taken.values()):.1f}", f"{st.mean(max(0, x) for s in games for x in s):.1f}", f"{100 * sum(min(s) == 0 for s in fl) / g:.0f}%",
            f"{100 * sum(a == b == 0 for a, b in fl) / g:.1f}%", f"{100 * sum(a == b for a, b in fl) / g:.0f}%", f"{bad:.2f}", f"{100 * sum(abs(a - b) < bad for a, b in games) / g:.0f}%",
            f"{m * st.mean(each):+.2f}", f"{long_short:.2f}"]


head = ['version', 'avg start', 'negative', 'quality starts', 'starts filled', 'steadiness', 'runs taken off', 'avg score', 'shutouts', '0-0', 'ties',
        'bad start costs', 'games it flips', 'filling a start is worth', 'longer start scores more (corr)']
rows = [run('credit of 1 per start', .017, 18, 3, 1.0),
        run('outs worth 0.10', .10, 18, 3, 0.0),
        run('outs worth 0.10, QS = 5 inn, 2 ER', .10, 15, 2, 0.0),
        run('outs 0.10, QS5, narrower spread', .10, 15, 2, 0.0, spread=1.7, earn=6.4)]
for i, h in enumerate(head):
    print(f"{h:34}" + ' | '.join(f"{r[i]:>32}" for r in rows))
