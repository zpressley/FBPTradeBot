"""Kyle's quota format on the real 2026 season (his Discord note of 2026-12-15).

40-man rosters, 20 hitters and 20 pitchers, ten players from each level. No lineups: every game a
rostered player plays is a line that can be banked toward a weekly cap on plate appearances and on
innings, with a minimum from each level. The site banks lines automatically as they come; a manager may
override, which means skipping a line he has seen. Scored on our point table with no level weights.

The question: how far apart are the manager who lets the site run and the manager who overrides?
PA_CAP, PA_MIN, IP_CAP, IP_MIN (per level) can be set in the environment.
"""
import collections
import gzip
import json
import os
import statistics as st
from datetime import date, timedelta

S = os.environ.get('MILB_DATA', 'milb_data') + '/'
PA_CAP, PA_MIN = int(os.environ.get('PA_CAP', 220)), int(os.environ.get('PA_MIN', 40))
OUT_CAP, OUT_MIN = 3 * int(os.environ.get('IP_CAP', 40)), 3 * int(os.environ.get('IP_MIN', 6))
T, LV = 12, ['A', 'A+', 'AA', 'AAA']
HIT = {'hits': 7, 'totalBases': 3, 'homeRuns': 2, 'runs': 5, 'rbi': 5, 'baseOnBalls': 4, 'stolenBases': 10, 'atBats': -1, 'strikeOuts': -3}
PIT = {'outs': 3, 'strikeOuts': 7, 'hits': -3, 'totalBases': -2, 'earnedRuns': -10, 'homeRuns': -10}


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


monday = lambda d: (date.fromisoformat(d) - timedelta(days=date.fromisoformat(d).weekday())).isoformat()
RAW = {}
perfect = collections.Counter()
for line in gzip.open(S + 'innings.jsonl.gz', 'rt'):
    r = json.loads(line)
    perfect[(r['player_id'], r['day'])] += r['perfect']
lines = {'h': collections.defaultdict(lambda: collections.defaultdict(list)), 'p': collections.defaultdict(lambda: collections.defaultdict(list))}
home, total = {'h': collections.defaultdict(collections.Counter), 'p': collections.defaultdict(collections.Counter)}, {'h': collections.Counter(), 'p': collections.Counter()}
for line in gzip.open(S + 'daily_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['season'] != 2026 or r['pos'] == 'P' or n(s, 'plateAppearances') == 0:
        continue
    pts = sum(w * n(s, k) for k, w in HIT.items())
    RAW[(r['player_id'], r['day'], 'h')] = [n(s, k) for k in ('atBats', 'hits', 'baseOnBalls', 'hitByPitch', 'sacFlies', 'totalBases', 'homeRuns', 'runs', 'strikeOuts')]
    lines['h'][r['player_id']][monday(r['day'])].append((r['day'], r['level'], n(s, 'plateAppearances'), pts))
    home['h'][r['player_id']][r['level']] += 1
    total['h'][r['player_id']] += pts
for line in gzip.open(S + 'daily_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['season'] != 2026 or (n(s, 'outs') == 0 and n(s, 'battersFaced') == 0):
        continue
    pts = sum(w * n(s, k) for k, w in PIT.items()) - 7 * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen')) + 25 * perfect[(r['player_id'], r['day'])]
    RAW[(r['player_id'], r['day'], 'p')] = [n(s, k) for k in ('outs', 'earnedRuns', 'hits', 'baseOnBalls', 'strikeOuts', 'homeRuns')]
    lines['p'][r['player_id']][monday(r['day'])].append((r['day'], r['level'], n(s, 'outs'), pts))
    home['p'][r['player_id']][r['level']] += 1
    total['p'][r['player_id']] += pts
weeks = sorted({w for d in lines['h'].values() for w in d})
weeks = [w for w in weeks if sum(1 for d in lines['h'].values() if w in d) > 1500]
# A full week is one in which every level played close to its usual amount. The others (the first and
# last weeks of each level's season, the All-Star break) are counted separately: a level quota cannot
# be met when that level is not playing.
vol = collections.defaultdict(collections.Counter)
for d in lines['h'].values():
    for w, ls in d.items():
        for _, lv, pa_, _ in ls:
            vol[lv][w] += pa_
usual = {lv: st.median(vol[lv][w] for w in weeks) for lv in LV}
ALL_WEEKS = weeks
weeks = [w for w in weeks if all(vol[lv][w] >= .8 * usual[lv] for lv in LV)]
print(f"{len(ALL_WEEKS)} weeks in the 2026 season; all four levels play a full week in {len(weeks)} of them. Short weeks by level: "
      + ', '.join(f"{lv} {sum(vol[lv][w] < .8 * usual[lv] for w in ALL_WEEKS)}" for lv in LV) + '\n')

# rosters: five hitters and five pitchers from each level to every team, the best men at each level
# dealt round by round (on their 2026 totals, which flatters every team equally)
rosters = {'h': [[] for _ in range(T)], 'p': [[] for _ in range(T)]}
for kind in 'hp':
    for lv in LV:
        pool = [p for p, c in home[kind].items() if c.most_common(1)[0][0] == lv and sum(c.values()) >= (70 if kind == 'h' else 18)]
        pool.sort(key=lambda p: -total[kind][p])
        for i, p in enumerate(pool[:T * 5]):
            rnd, k = divmod(i, T)
            rosters[kind][k if rnd % 2 == 0 else T - 1 - k].append(p)


def week_lines(kind, t, w):
    # a line counts toward the level its player was rostered at: the roster is re-checked every Monday in
    # this format, so a man promoted in June is not held against his team for the rest of the year
    out = [(d, home[kind][p].most_common(1)[0][0], vol, pts) for p in rosters[kind][t] for (d, lv, vol, pts) in lines[kind][p].get(w, [])]
    return sorted(out, key=lambda x: x[0])


def play(kind, t, w, bar=None, away=()):
    """Bank lines in the order they happen. bar=None is the site on its own: it keeps everything, leaving
    only enough room for the level minimums still owed. With a bar, the manager skips any line worth
    less than `bar` points per plate appearance (or per out), unless a level minimum is in danger."""
    cap, mn = (PA_CAP, PA_MIN) if kind == 'h' else (OUT_CAP, OUT_MIN)
    ls = week_lines(kind, t, w)
    left = collections.Counter()
    for d, lv, vol, pts in ls:
        left[lv] += vol
    have, got, pts_got, used = collections.Counter(), 0, 0.0, []
    for d, lv, vol, pts in ls:
        left[lv] -= vol
        if got >= cap:
            continue
        owed = sum(max(0, mn - have[x]) for x in LV if x != lv)
        if got + vol > cap - owed and have[lv] >= mn:
            continue                                   # room is being held for other levels
        need = have[lv] < mn and left[lv] < 1.6 * (mn - have[lv])     # running out of chances at this level
        if bar is not None and d not in away and pts / max(vol, 1) < bar and not need:
            continue
        have[lv] += vol
        got += vol
        pts_got += pts
        used.append(lv)
    short = [x for x in LV if have[x] < mn]
    return pts_got, got, short, used


def season(kind, bar):
    return {(t, w): play(kind, t, w, bar) for t in range(T) for w in weeks}


unit = {'h': 'plate appearances', 'p': 'outs'}
res = {}
for kind, name in (('h', 'HITTING'), ('p', 'PITCHING')):
    cap, mn = (PA_CAP, PA_MIN) if kind == 'h' else (OUT_CAP, OUT_MIN)
    avail = [sum(v for _, _, v, _ in week_lines(kind, t, w)) for t in range(T) for w in weeks]
    auto = season(kind, None)
    best = max(((st.mean(v[0] for v in season(kind, b / 10).values()), b / 10) for b in range(-5, 16)), key=lambda x: x[0])[1]
    act = season(kind, best)
    globals().setdefault('BEST', {})[kind] = best
    res[kind] = (auto, act)
    print(f"{name}: cap {cap} {unit[kind]} a week, at least {mn} from each level; a roster produces {st.mean(avail):.0f} a week")
    for label, r_ in (('the site on its own', auto), (f'manager who overrides (skips lines under {best:+.1f} points per {unit[kind][:-1]})', act)):
        print(f"   {label:62s} {st.mean(v[0] for v in r_.values()):6.0f} points from {st.mean(v[1] for v in r_.values()):5.0f} {unit[kind]}; "
              f"cap filled in {100 * st.mean(v[1] >= cap - (5 if kind == 'h' else 3) for v in r_.values()):3.0f}% of weeks; a level minimum missed in {100 * st.mean(bool(v[2]) for v in r_.values()):4.1f}%")
    mix = collections.Counter(x for v in act.values() for x in v[3])
    print('   lines the overriding manager keeps, by level: ' + ', '.join(f"{x} {100 * mix[x] / sum(mix.values()):.0f}%" for x in LV))
    miss = collections.Counter(x for v in auto.values() for x in v[2])
    print('   level minimums the site could not meet: ' + (', '.join(f"{x} {c}" for x, c in miss.items()) or 'none') + f" (of {len(auto)} team-weeks)")

BARS = {}
(ha, hx), (pa, px) = res['h'], res['p']
pairs = [(a, b, w) for w in weeks for a in range(T) for b in range(T) if a != b]
def games(HA, PA_, HB, PB):
    """Team a uses (HA, PA_), team b uses (HB, PB). Returns a's results."""
    out = []
    for a, b, w in pairs:
        sa, sb = HA[(a, w)][0] - PB[(b, w)][0], HB[(b, w)][0] - PA_[(a, w)][0]
        out.append((sa, sb))
    return out
base = games(ha, pa, ha, pa)
edge = games(hx, px, ha, pa)
both = games(hx, px, hx, px)
fl = lambda x: max(0, int(x // 100))
print(f"\nMATCHUPS (100 points to a run)")
print(f"   everyone lets the site run:      average score {st.mean(fl(x) for g in base for x in g):.1f}, shutouts {100 * st.mean(min(fl(a), fl(b)) == 0 for a, b in base):.0f}%")
print(f"   everyone overrides:              average score {st.mean(fl(x) for g in both for x in g):.1f}, shutouts {100 * st.mean(min(fl(a), fl(b)) == 0 for a, b in both):.0f}%")
print(f"   one manager overrides, the other does not: the overrider wins {100 * st.mean(a > b for a, b in edge):.0f}% of the time, by {st.mean(a - b for a, b in edge) / 100:.1f} runs on average "
      f"(score {st.mean(fl(a) for a, b in edge):.1f} to {st.mean(fl(b) for a, b in edge):.1f})")
gain_h = st.mean(hx[k][0] - ha[k][0] for k in ha)
gain_p = st.mean(px[k][0] - pa[k][0] for k in pa)
print(f"   what overriding is worth in a week: {gain_h:+.0f} points of hitting and {gain_p:+.0f} of pitching, {(gain_h + gain_p) / 100:.1f} runs in all")

# ---------------------------------------------------------------- the manager who misses a day or two
import random
random.seed(11)
print("\nA MANAGER WHO OVERRIDES BUT MISSES SOME DAYS (the site banks everything from the days he misses)")
def partial(k):
    H, P = {}, {}
    for t in range(T):
        for w in weeks:
            days = [(date.fromisoformat(w) + timedelta(days=i)).isoformat() for i in range(1, 7)]
            away = set(random.sample(days, k)) if isinstance(k, int) else {days[i] for i in k}
            H[(t, w)] = play('h', t, w, BEST['h'], away)
            P[(t, w)] = play('p', t, w, BEST['p'], away)
    return H, P
for label, k in (('misses one day a week', 1), ('misses two days a week', 2), ('misses three days a week', 3), ('misses the weekend (Sat, Sun)', (4, 5))):
    H, P = partial(k)
    vs_full, vs_auto = games(H, P, hx, px), games(H, P, ha, pa)
    pts = st.mean(H[k_][0] + P[k_][0] for k_ in H)
    full = st.mean(hx[k_][0] + px[k_][0] for k_ in hx)
    print(f"   {label:30s} {pts:5.0f} points a week ({(pts - full) / 100:+.1f} runs against never missing); "
          f"beats a manager who never misses {100 * st.mean(a > b for a, b in vs_full):2.0f}% of the time, average {st.mean(fl(a) for a, b in vs_full):.1f} to {st.mean(fl(b) for a, b in vs_full):.1f}; "
          f"beats the site on its own {100 * st.mean(a > b for a, b in vs_auto):2.0f}%")

# ---------------------------------------------------------------- what the kept lines look like as baseball stats
print("\nTHE STAT LINES BEHIND IT (a team's week, averaged)")
def statline(bar):
    h, p = [0.0] * 9, [0.0] * 6
    for t in range(T):
        for w in weeks:
            for kind, acc, b in (('h', h, bar and BEST['h']), ('p', p, bar and BEST['p'])):
                cap, mn = (PA_CAP, PA_MIN) if kind == 'h' else (OUT_CAP, OUT_MIN)
                ls = sorted(((d, home[kind][q].most_common(1)[0][0], vol, pts, q) for q in rosters[kind][t] for (d, lv, vol, pts) in lines[kind][q].get(w, [])), key=lambda x: x[0])
                left = collections.Counter()
                for d, lv, vol, pts, q in ls:
                    left[lv] += vol
                have, got = collections.Counter(), 0
                for d, lv, vol, pts, q in ls:
                    left[lv] -= vol
                    if got >= cap:
                        continue
                    owed = sum(max(0, mn - have[x]) for x in LV if x != lv)
                    if got + vol > cap - owed and have[lv] >= mn:
                        continue
                    need = have[lv] < mn and left[lv] < 1.6 * (mn - have[lv])
                    if b is not None and b is not False and pts / max(vol, 1) < b and not need:
                        continue
                    have[lv] += vol
                    got += vol
                    for i, v in enumerate(RAW[(q, d, kind)]):
                        acc[i] += v
    k = T * len(weeks)
    ab, hits, bb, hbp, sf, tb, hr, runs, so = h
    outs, er, ph, pbb, pk, phr = p
    return (f"AVG {hits / ab:.3f}  OPS {(hits + bb + hbp) / (ab + bb + hbp + sf) + tb / ab:.3f}  HR {hr / k:4.1f}  R {runs / k:4.1f}  K {so / k:4.1f}   |   "
            f"ERA {27 * er / outs:4.2f}  WHIP {3 * (ph + pbb) / outs:4.2f}  K/9 {27 * pk / outs:4.1f}  HR allowed {phr / k:3.1f}  IP {outs / 3 / k:4.1f}")
print("   the site on its own:    " + statline(False))
print("   manager who overrides:  " + statline(True))
