"""Kyle's quota format with rosters built from top prospects, scored in his categories and in our points.

Twelve 40-man rosters, 20 hitters and 20 pitchers, ten from each level. Picks go to prospects first:
the league's top-100 list in rank order, then the minor leaguers FBP teams own, then every other
prospect in the registry; only when a level has no prospect left of the kind needed is the spot filled
with the busiest remaining player there (the site's auto-fill). ROSTER=production drafts on 2026
output instead, for comparison. Real 2026 season; caps as in quota.py.
"""
import collections
import gzip
import json
import os
import statistics as st
from datetime import date, timedelta

S = os.environ.get('MILB_DATA', 'milb_data') + '/'
REPO = os.path.join(os.path.dirname(__file__), '..', '..')
MODE = os.environ.get('ROSTER', 'prospects')
PA_CAP, PA_MIN, OUT_CAP, OUT_MIN = 220, 40, 120, 18
T, LV = 12, ['A', 'A+', 'AA', 'AAA']
HIT = {'hits': 7, 'totalBases': 3, 'homeRuns': 2, 'runs': 5, 'rbi': 5, 'baseOnBalls': 4, 'stolenBases': 10, 'atBats': -1, 'strikeOuts': -3}
PIT = {'outs': 3, 'strikeOuts': 7, 'hits': -3, 'totalBases': -2, 'earnedRuns': -10, 'homeRuns': -10}
HK = ('atBats', 'hits', 'runs', 'rbi', 'homeRuns', 'stolenBases', 'baseOnBalls', 'strikeOuts', 'totalBases', 'hitByPitch', 'sacFlies')
PK = ('outs', 'earnedRuns', 'homeRuns', 'strikeOuts', 'totalBases', 'hits', 'baseOnBalls')


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


monday = lambda d: (date.fromisoformat(d) - timedelta(days=date.fromisoformat(d).weekday())).isoformat()
perfect = collections.Counter()
for line in gzip.open(S + 'innings.jsonl.gz', 'rt'):
    r = json.loads(line)
    perfect[(r['player_id'], r['day'])] += r['perfect']
lines = {'h': collections.defaultdict(lambda: collections.defaultdict(list)), 'p': collections.defaultdict(lambda: collections.defaultdict(list))}
home, total, games_n = {'h': collections.defaultdict(collections.Counter), 'p': collections.defaultdict(collections.Counter)}, {'h': collections.Counter(), 'p': collections.Counter()}, {'h': collections.Counter(), 'p': collections.Counter()}
for line in gzip.open(S + 'daily_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['season'] != 2026 or r['pos'] == 'P' or n(s, 'plateAppearances') == 0:
        continue
    pts = sum(w * n(s, k) for k, w in HIT.items())
    lines['h'][r['player_id']][monday(r['day'])].append((r['day'], n(s, 'plateAppearances'), pts, [n(s, k) for k in HK]))
    home['h'][r['player_id']][r['level']] += 1
    total['h'][r['player_id']] += pts
    games_n['h'][r['player_id']] += 1
for line in gzip.open(S + 'daily_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['season'] != 2026 or (n(s, 'outs') == 0 and n(s, 'battersFaced') == 0):
        continue
    cl = perfect[(r['player_id'], r['day'])]
    pts = sum(w * n(s, k) for k, w in PIT.items()) - 7 * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen')) + 25 * cl
    lines['p'][r['player_id']][monday(r['day'])].append((r['day'], n(s, 'outs'), pts, [n(s, k) for k in PK] + [cl]))
    home['p'][r['player_id']][r['level']] += 1
    total['p'][r['player_id']] += pts
    games_n['p'][r['player_id']] += 1
weeks = sorted({w for d in lines['h'].values() for w in d})
weeks = [w for w in weeks if sum(1 for d in lines['h'].values() if w in d) > 1500]
level = {k: {p: c.most_common(1)[0][0] for p, c in home[k].items()} for k in 'hp'}

# ---------------------------------------------------------------- the prospect order
top100 = json.load(open(os.path.join(REPO, 'data', 'top100_prospects.json')))
cp = json.load(open(os.path.join(REPO, 'data', 'combined_players.json')))
order, seen = [], set()
def add(ids, tag):
    for i in ids:
        if i and i not in seen:
            seen.add(i)
            order.append((i, tag))
add([p.get('mlb_id') for p in sorted(top100, key=lambda p: p['rank'])], 'top 100')
add([p.get('mlb_id') for p in cp if p.get('player_type') == 'Farm' and p.get('manager')], 'owned by an FBP team')
add([p.get('mlb_id') for p in cp if p.get('player_type') == 'Farm'], 'other registry prospect')
tag_of = dict(order)
played = lambda i: 'h' if i in level['h'] and games_n['h'][i] >= games_n['p'][i] else 'p' if i in level['p'] else None
print(f"prospect list: {sum(t == 'top 100' for _, t in order)} top-100, {sum(t == 'owned by an FBP team' for _, t in order)} more owned by FBP teams, {sum(t == 'other registry prospect' for _, t in order)} other registry prospects")
print('   who played in the four levels in 2026: ' + ', '.join(f"{t} {sum(1 for i, tt in order if tt == t and played(i))}" for t in ('top 100', 'owned by an FBP team', 'other registry prospect')))

rosters = {'h': [[] for _ in range(T)], 'p': [[] for _ in range(T)]}
src = collections.Counter()
for kind in 'hp':
    for lv in LV:
        if MODE == 'prospects':
            pool = [i for i, _ in order if played(i) == kind and level[kind][i] == lv]
            rest = sorted((p for p in level[kind] if level[kind][p] == lv and p not in seen), key=lambda p: -games_n[kind][p])
            pool = (pool + rest)[:T * 5]
        else:
            pool = sorted((p for p in level[kind] if level[kind][p] == lv and games_n[kind][p] >= (70 if kind == 'h' else 18)), key=lambda p: -total[kind][p])[:T * 5]
        for i, p in enumerate(pool):
            rnd, k = divmod(i, T)
            rosters[kind][k if rnd % 2 == 0 else T - 1 - k].append(p)
            src[(lv, tag_of.get(p, 'not a prospect: filled by the site'))] += 1
if MODE == 'prospects':
    for lv in LV:
        print(f"   {lv:3s} roster spots (120): " + ', '.join(f"{t} {src[(lv, t)]}" for t in ('top 100', 'owned by an FBP team', 'other registry prospect', 'not a prospect: filled by the site')))


def play(kind, t, w, bar):
    cap, mn = (PA_CAP, PA_MIN) if kind == 'h' else (OUT_CAP, OUT_MIN)
    ls = sorted(((d, level[kind][p], vol, pts, raw) for p in rosters[kind][t] for (d, vol, pts, raw) in lines[kind][p].get(w, [])), key=lambda x: x[0])
    left = collections.Counter()
    for d, lv, vol, pts, raw in ls:
        left[lv] += vol
    have, got, tot, stats = collections.Counter(), 0, 0.0, None
    for d, lv, vol, pts, raw in ls:
        left[lv] -= vol
        if got >= cap:
            continue
        owed = sum(max(0, mn - have[x]) for x in LV if x != lv)
        if got + vol > cap - owed and have[lv] >= mn:
            continue
        need = have[lv] < mn and left[lv] < 1.6 * (mn - have[lv])
        if bar is not None and pts / max(vol, 1) < bar and not need:
            continue
        have[lv] += vol
        got += vol
        tot += pts
        stats = raw[:] if stats is None else [a + b for a, b in zip(stats, raw)]
    return {'pts': tot, 'vol': got, 'short': any(have[x] < mn for x in LV), 'raw': stats or [0.0] * (len(HK) if kind == 'h' else len(PK) + 1),
            'avail': sum(l[2] for l in ls)}


def cats(h, p):
    ab, hits, r, rbi, hr, sb, bb, k, tb, hbp, sf = h
    outs, er, phr, pk, ptb, ph, pbb, cl = p
    o = max(outs, 1)
    return {'R': r, 'H': hits, 'HR': hr, 'RBI': rbi, 'SB': sb, 'BB': bb, 'K (hit)': -k, 'TB': tb, 'AVG': hits / max(ab, 1), 'OPS': (hits + bb + hbp) / max(ab + bb + hbp + sf, 1) + tb / max(ab, 1),
            'IP': outs / 3, 'ER': -er, 'HR allowed': -phr, 'K': pk, 'TB allowed': -ptb, 'ERA': -27 * er / o, 'K/9': 27 * pk / o, 'H/9': -27 * ph / o, 'BB/9': -27 * pbb / o, 'Clean inn': cl}


fmt = {'AVG': '.3f', 'OPS': '.3f', 'ERA': '.2f', 'K/9': '.1f', 'H/9': '.1f', 'BB/9': '.1f', 'IP': '.1f'}
LOWER = {'K (hit)', 'ER', 'HR allowed', 'TB allowed', 'ERA', 'H/9', 'BB/9'}
print(f"\nROSTERS: {MODE}")
for label, bars in (('the site on its own', (None, None)), ('every manager overrides', (1.5, 1.5))):
    H = {(t, w): play('h', t, w, bars[0]) for t in range(T) for w in weeks}
    P = {(t, w): play('p', t, w, bars[1]) for t in range(T) for w in weeks}
    C = {k: cats(H[k]['raw'], P[k]['raw']) for k in H}
    pairs = [(a, b, w) for w in weeks for a in range(T) for b in range(a + 1, T)]
    sc = [(H[(a, w)]['pts'] - P[(b, w)]['pts'], H[(b, w)]['pts'] - P[(a, w)]['pts']) for a, b, w in pairs]
    fl = lambda x: max(0, int(x // 100))
    wl = []
    for a, b, w in pairs:
        ca, cb = C[(a, w)], C[(b, w)]
        win = sum(ca[c] > cb[c] for c in ca)
        tie = sum(ca[c] == cb[c] for c in ca)
        wl.append((max(win, 20 - win - tie), min(win, 20 - win - tie), tie))
    print(f"\n   {label.upper()}")
    print(f"   roster output a week: {st.mean(v['avail'] for v in H.values()):.0f} plate appearances and {st.mean(v['avail'] for v in P.values()) / 3:.0f} innings; "
          f"cap filled in {100 * st.mean(v['vol'] >= PA_CAP - 5 for v in H.values()):.0f}% (hitting) and {100 * st.mean(v['vol'] >= OUT_CAP - 3 for v in P.values()):.0f}% (pitching) of weeks; "
          f"a level minimum missed in {100 * st.mean(v['short'] for v in H.values()):.0f}% and {100 * st.mean(v['short'] for v in P.values()):.0f}%")
    print(f"   POINTS: hitters {st.mean(v['pts'] for v in H.values()):.0f}, pitchers take off {st.mean(v['pts'] for v in P.values()):.0f}; average score {st.mean(fl(x) for g in sc for x in g):.1f} runs "
          f"(winner {st.mean(fl(max(g)) for g in sc):.1f}, loser {st.mean(fl(min(g)) for g in sc):.1f}); shutouts {100 * st.mean(min(fl(a), fl(b)) == 0 for a, b in sc):.0f}%; decided by under a run {100 * st.mean(abs(a - b) < 100 for a, b in sc):.0f}%")
    print(f"   CATEGORIES: average result {st.mean(x[0] for x in wl):.1f}-{st.mean(x[1] for x in wl):.1f}-{st.mean(x[2] for x in wl):.1f} (winner-loser-ties out of 20); "
          f"matchups with 3+ tied categories {100 * st.mean(x[2] >= 3 for x in wl):.0f}%; matchups level on categories {100 * st.mean(x[0] == x[1] for x in wl):.0f}%")
    print('   a team\'s average week: ' + '  '.join(f"{c} {format(abs(st.mean(v[c] for v in C.values())), fmt.get(c, '.1f'))}" for c in next(iter(C.values()))))
    tied = collections.Counter()
    for a, b, w in pairs:
        for c in C[(a, w)]:
            tied[c] += C[(a, w)][c] == C[(b, w)][c]
    print('   categories tied most often: ' + ', '.join(f"{c} {100 * v / len(pairs):.0f}%" for c, v in tied.most_common(5)))
