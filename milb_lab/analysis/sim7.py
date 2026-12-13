"""Giving relievers more to do (Zach, 2026-12-13).

Same league as sim6.py: position lineup, 25-man rosters, score starts 0-0, clean inning 0.25, no
appearance point. Here the two reliever spots are scored on more things, to see how much each adds:
saves and holds (and blown saves), inherited runners stranded or let in, and a relief-only appearance
point. Each version reports the head start it would need; the aim is still zero.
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
pos_seen = collections.defaultdict(collections.Counter)
for line in gzip.open(S + 'weekly_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['pos'] == 'P' and n(s, 'plateAppearances') < 3:
        continue
    hit[r['player_id']][(r['season'], r['week'])] += sum(w * n(s, k) * (LH[r['level']] if w > 0 else 1) for k, w in HIT_W.items())
    pos_seen[r['player_id']][r['pos']] += 1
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
                                'sv': n(s, 'saves'), 'hld': n(s, 'holds'), 'bs': n(s, 'blownSaves'),
                                'stranded': n(s, 'inheritedRunners') - n(s, 'inheritedRunnersScored'), 'let_in': n(s, 'inheritedRunnersScored'),
                                'bad': LA[lv] * (sum(w * n(s, k) for k, w in BAD.items()) - .134 * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen')))})
weeks = sorted(w for (y, w), c in seen.items() if y == 2026 and c > 1400)
odd, even = weeks[::2], weeks[1::2]
snake = lambda ranked, rounds: [[ranked[r * T + (t if r % 2 == 0 else T - 1 - t)][1] for r in range(rounds)] for t in range(T)]
SLOTS = ['C', 'SS', '2B', '3B', '1B', 'CF', 'OF', 'OF', 'UT']       # scarce spots are filled first
RP_SLOTS = int(os.environ.get('RP_SLOTS', 2))
NH, NS, NR = (14, 8, 3) if RP_SLOTS == 2 else (14, 8, 4)       # 25 with two reliever spots, 26 with three (Zach's choice)
FITS = {'C': {'C'}, '1B': {'1B'}, '2B': {'2B'}, 'SS': {'SS'}, '3B': {'3B'}, 'CF': {'CF', 'OF'}, 'OF': {'OF', 'CF', 'LF', 'RF'}}
pos = {p: c.most_common(1)[0][0] for p, c in pos_seen.items()}
# Position eligibility by starts (Zach, 2026-12-13): ten starts at a position last season. A centre
# fielder can also play OF; OF takes ten starts across left, centre and right; anyone can be utility.
MIN_STARTS = int(os.environ.get('MIN_STARTS', 10))
starts_at = collections.defaultdict(collections.Counter)
for line in gzip.open(S + 'season_fielding.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['season'] == 2025:
        starts_at[r['player_id']][r['pos']] += int(r['stat'].get('gamesStarted') or 0)
elig = {}
for p, c in starts_at.items():
    e = {x for x in ('C', '1B', '2B', 'SS', '3B', 'CF') if c[x] >= MIN_STARTS}
    if c['LF'] + c['CF'] + c['RF'] + c['OF'] >= MIN_STARTS:
        e.add('OF')
    elig[p] = e
centre = {p for p, e in elig.items() if 'CF' in e}
fits = lambda p, slot: slot == 'UT' or slot in elig.get(p, ())
# A lockout keeps everyone in the minors. The nearest thing in 2026 is the players who were not called
# up: hitters who played in at least 70% of the minor league weeks, starters with 15 or more starts.
STAYED = os.environ.get('POOL', 'stayed') == 'stayed'
in_pool = lambda p: not STAYED or sum(1 for w in weeks if (2026, w) in hit[p]) >= 0.7 * len(weeks)
ranked = [p for v, p in sorted(((sum(x for (y, w), x in d.items() if y == 2025), p) for p, d in hit.items()), reverse=True) if in_pool(p)]
hitters, taken_ = [[] for _ in range(T)], set()
for rnd in range(NH):
    for t in (range(T) if rnd % 2 == 0 else reversed(range(T))):
        need = None
        if rnd < len(SLOTS):                                   # the first nine picks cover the nine spots
            open_slots = list(SLOTS)
            for q in hitters[t]:
                for sl in list(open_slots):
                    if fits(q, sl):
                        open_slots.remove(sl)
                        break
            need = [sl for sl in open_slots if sl != 'UT'] or None
        pick = next(p for p in ranked if p not in taken_ and (need is None or any(fits(p, sl) for sl in need)))
        hitters[t].append(pick)
        taken_.add(pick)


def lineup(t, w):
    """The manager's lineup: each spot gets his highest pick who fits it and is playing that week."""
    avail = [p for p in hitters[t] if (2026, w) in hit[p]]
    total, filled = 0.0, 0
    for sl in SLOTS:
        p = next((q for q in avail if fits(q, sl)), None)
        if p is not None:
            avail.remove(p)
            total += hit[p][(2026, w)]
            filled += 1
    return total, filled


LINE = {(t, w): lineup(t, w) for t in range(T) for w in weeks}
H = {k: v[0] for k, v in LINE.items()}
mh, sh = st.mean(H.values()), st.pstdev(H.values())
pool_elig = [elig.get(p, set()) for p in ranked]
print(f"eligibility at {MIN_STARTS}+ starts in 2025, among the {len(ranked)} hitters in the pool: " + ', '.join(f"{x} {sum(x in e for e in pool_elig)}" for x in ('C', '1B', '2B', 'SS', '3B', 'CF', 'OF'))
      + f"; two or more positions {sum(len(e - {'OF'} | ({'OF'} if e & {'OF'} else set())) >= 2 for e in pool_elig)}; utility only {sum(not e for e in pool_elig)}")
print(f"hitting lineup: {st.mean(v[1] for v in LINE.values()):.1f} of 9 spots filled; all nine in {100 * sum(v[1] == 9 for v in LINE.values()) / len(LINE):.0f}% of team-weeks")
gone = [p for t in range(T) for p in hitters[t] if not any(y == 2026 for (y, w) in hit[p])]
part = [sum(1 for w in weeks if (2026, w) in hit[p]) / len(weeks) for t in range(T) for p in hitters[t] if any(y == 2026 for (y, w) in hit[p])]
print(f"of the {NH * T} hitters drafted on 2025: {len(gone)} never played a minor league game in 2026; the rest played in {100 * st.mean(part):.0f}% of the weeks")
try:
    mlb = {json.loads(line)['player_id']: n(json.loads(line)['stat'], 'plateAppearances') for line in gzip.open(S + 'mlb_hitting.jsonl.gz', 'rt')}
    drafted = [p for t in range(T) for p in hitters[t]]
    print(f"   in the majors in 2026: {sum(1 for p in gone if mlb.get(p, 0) > 0)} of those {len(gone)} who never played in the minors, and {sum(1 for p in drafted if mlb.get(p, 0) > 0)} of all {len(drafted)} drafted; "
          f"{sum(1 for p in drafted if mlb.get(p, 0) >= 200)} had 200 or more major league plate appearances")
except FileNotFoundError:
    print('   (no major league file yet: cannot say how many were called up)')


def run(label, relief_w, out_w=.017, clean_w=.25, app_w=0.0, target=1 / 8):
    def pts(a):
        base = (out_w * a['outs'] + clean_w * a['clean']) / LA[a['lv']] + .126 * a['k'] * LK[a['lv']] + app_w + a['bad']
        if a['start']:
            return base
        return base + relief_w.get('app', 0) + (relief_w.get('sv', 0) * a['sv'] + relief_w.get('hld', 0) * a['hld'] + relief_w.get('stranded', 0) * a['stranded']
                                         + relief_w.get('clean_extra', 0) * a['clean']) / LA[a['lv']] + (relief_w.get('bs', 0) * a['bs'] + relief_w.get('let_in', 0) * a['let_in']) * LA[a['lv']]
    sp, rp = [], []
    for p, al in raw.items():
        s25 = [pts(a) for a in al if a['season'] == 2025 and a['start']]
        r25 = [pts(a) for a in al if a['season'] == 2025 and not a['start']]
        s26, r26 = sum(1 for a in al if a['season'] == 2026 and a['start']), sum(1 for a in al if a['season'] == 2026 and not a['start'])
        if len(s25) >= 10 and (not STAYED or s26 >= 15):
            sp.append((st.mean(s25) * min(len(s25), 24), p))
        if len(r25) >= 20 and (not STAYED or r26 >= 25):
            rp.append((sum(r25), p))
    starters, relievers = snake(sorted(sp, reverse=True), NS), snake(sorted(rp, reverse=True), NR)
    P, used, each, qsn, innings, rel, relapps = {}, [], [], 0, [], [], []
    for t in range(T):
        for w in weeks:
            mine = []
            for p in starters[t]:
                for a in sorted((a for a in raw[p] if a['season'] == 2026 and a['wk'] == w and a['start']), key=lambda a: a['day']):
                    if len(mine) < STARTS:
                        mine.append(a)
            relief = 0.0
            for p in [q for q in relievers[t] if any(a['season'] == 2026 and a['wk'] == w for a in raw[q])][:RP_SLOTS]:
                for a in (a for a in raw[p] if a['season'] == 2026 and a['wk'] == w):
                    if a['outs'] >= 9 or a['start']:
                        if len(mine) < STARTS:
                            mine.append(a)
                    else:
                        relief += pts(a)
                        relapps.append(pts(a))
            P[(t, w)] = sum(pts(a) for a in mine) + relief
            used.append(len(mine))
            each += [pts(a) for a in mine]
            innings += [a['outs'] / 3 for a in mine]
            qsn += sum(a['clean'] for a in mine)
            rel.append(relief)
    # Hitting and pitching sized to swing a game equally (one spread for both), the spread set so the
    # share of games with a shutout hits the target, and whatever is then needed to make the average
    # score 4.5 reported as the head start. The aim is point values that leave it at zero.
    Pm, Ps = st.mean(P.values()), st.pstdev(P.values())
    def shape(spread):
        A, B = sh / spread, spread / Ps
        head = 4.5 - (mh / A - B * Pm)
        gs = [(H[(a, w)] / A - B * P[(b, w)] + head, H[(b, w)] / A - B * P[(a, w)] + head) for w in weeks for a in range(T) for b in range(a + 1, T)]
        return A, B, head, sum(min(x, y) < 1 for x, y in gs) / len(gs)
    lo, hi = 0.5, 4.0
    for _ in range(40):
        spread = (lo + hi) / 2
        A, B, head, share = shape(spread)
        lo, hi = (lo, spread) if share > target else (spread, hi)
    run_pts, m = A, B
    REL = dict(zip(((t, w) for t in range(T) for w in weeks), rel))
    PAIRS = [(a, b, w) for w in weeks for a in range(T) for b in range(a + 1, T)]
    earned = {k: v / A + head for k, v in H.items()}
    taken = {k: B * v for k, v in P.items()}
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
            f"{m * st.mean(each):+.2f}", f"{long_short:.2f}", f"{m * st.mean(rel):+.2f}", f"{run_pts:.2f}", f"{m:.2f}", f"{100 * sum(max(0, math.floor(max(a, b))) >= 10 for a, b in games) / g:.0f}%",
            f"{st.mean(earned.values()):.1f}", f"{100 * sum(abs(earned[(a, w)] - earned[(b, w)]) > abs(taken[(a, w)] - taken[(b, w)]) for w in weeks for a in range(T) for b in range(a + 1, T)) / g:.0f}%",
            f"{100 * sum(abs(a - b) < 1 for a, b in games) / g:.0f}%", f"{head:+.2f}",
            f"{m * st.pstdev(rel):.2f}", f"{st.mean(relapps):+.2f}", f"{len(relapps) / len(rel):.1f}",
            f"{100 * sum(abs(m * (REL[(a, w)] - REL[(b, w)])) > abs(x - y) for (x, y), (a, b, w) in zip(games, PAIRS)) / g:.0f}%"]


head = ['version', 'avg start', 'negative', 'clean innings per start', 'starts filled', 'steadiness', 'runs taken off', 'avg score', 'shutouts', '0-0', 'ties',
        'bad start costs', 'games it flips', 'filling a start is worth', 'longer start scores more (corr)', 'the relievers take off', 'hitting points per run',
        'runs per pitching point', 'a team scores 10+', 'hitters earn (incl. head start)', 'hitting matters more', 'decided by under a run', 'HEAD START NEEDED',
        'relievers swing a week by', 'points per relief outing', 'relief outings a week', 'games the relievers decide']
keep = [0, 15, 23, 24, 25, 26, 4, 1, 2, 11, 12, 20, 8, 9, 10, 21, 22, 16, 17]
rows = [run('draft 3: three relievers, 26', {})]
for i in keep:
    print(f"{head[i]:32}" + ' | '.join(f"{r[i]:>30}" for r in rows))
