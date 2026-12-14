"""Picking performances after the fact: what it does to pitching, and where the best players are by level.

Three questions, all on the real 2026 minor league season (MILB_DATA points at the pulled files):
  A. Our format, five starts a week: starts named before they happen, against two hindsight options
     (keep or pass on each start the day after; or the site takes the best five of the week).
  B. The charter format: 20 pitchers, three pitching lines a day chosen the day after, five-start cap,
     unweighted categories. What happens to ERA, H/9 and BB/9, and can a team win by leaving slots empty.
  C. With no level weights, which levels do the best 240 hitters and pitchers come from.
"""
import collections
import gzip
import json
import os
import random
import statistics as st
from datetime import date, timedelta

S = os.environ.get('MILB_DATA', 'milb_data') + '/'
LH = {'A': .81, 'A+': .89, 'AA': .98, 'AAA': 1.0}
LA = {'A': 1.44, 'A+': 1.30, 'AA': 1.18, 'AAA': 1.0}
LK = {'A': .61, 'A+': .71, 'AA': .83, 'AAA': 1.0}
HIT_W = {'runs': .111, 'hits': .192, 'homeRuns': .031, 'rbi': .101, 'stolenBases': .258, 'baseOnBalls': .090, 'strikeOuts': -.068, 'totalBases': .084, 'atBats': -.055}
BAD = {'earnedRuns': -.166, 'homeRuns': -.199, 'totalBases': -.036, 'hits': -.044}
RUNS_PER_POINT = .50
T = 12
random.seed(7)


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


def clean_innings(outs, runs):
    full, partial = int(outs // 3), outs % 3 > 0
    if runs <= 0:
        return full
    scoring = min(max(1, round(runs / 1.85)), full + partial)
    return max(0, full - (scoring - (1 if partial else 0)))


def our_runs(s, lv):
    """Runs a pitching line takes off the other team in our format (settled values, level weights on)."""
    pts = (.017 * n(s, 'outs') + .27 * clean_innings(n(s, 'outs'), n(s, 'runs'))) / LA[lv] + .126 * n(s, 'strikeOuts') * LK[lv] \
        + LA[lv] * (sum(w * n(s, k) for k, w in BAD.items()) - .134 * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen')))
    return pts * RUNS_PER_POINT


apps = collections.defaultdict(list)
for line in gzip.open(S + 'daily_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if n(s, 'outs') == 0 and n(s, 'battersFaced') == 0:
        continue
    d = date.fromisoformat(r['day'])
    apps[r['player_id']].append({'season': r['season'], 'day': r['day'], 'wk': (d - timedelta(days=d.weekday())).isoformat(), 'lv': r['level'],
                                 'start': n(s, 'gamesStarted') >= 1, 'outs': n(s, 'outs'), 'er': n(s, 'earnedRuns'), 'k': n(s, 'strikeOuts'),
                                 'h': n(s, 'hits'), 'bb': n(s, 'baseOnBalls'), 'hr': n(s, 'homeRuns'), 'tb': n(s, 'totalBases'),
                                 'val': our_runs(s, r['level'])})


def pool(start, need25, need26, size):
    out = []
    for p, al in apps.items():
        a25 = [a['val'] for a in al if a['season'] == 2025 and a['start'] == start]
        a26 = sum(1 for a in al if a['season'] == 2026 and a['start'] == start)
        if len(a25) >= need25 and a26 >= need26:
            out.append((st.mean(a25) * min(len(a25), 24 if start else 45), p))
    return [p for _, p in sorted(out, reverse=True)[:size]]


def deal(players, each):
    teams = [[] for _ in range(T)]
    for i, p in enumerate(players[:T * each]):
        rnd, k = divmod(i, T)
        teams[k if rnd % 2 == 0 else T - 1 - k].append(p)
    return teams


weeks = sorted({a['wk'] for al in apps.values() for a in al if a['season'] == 2026})
weeks = [w for w in weeks if sum(1 for al in apps.values() for a in al if a['wk'] == w) > 1500]
by_week = collections.defaultdict(lambda: collections.defaultdict(list))
for p, al in apps.items():
    for a in al:
        if a['season'] == 2026:
            by_week[p][a['wk']].append(a)

# ---------------------------------------------------------------- A. our format, how the five starts are chosen
print('A. OUR FORMAT: FIVE STARTS A WEEK, THREE WAYS TO CHOOSE THEM')
sp_teams = deal(pool(True, 10, 15, T * 8), 8)


def named_before(team, wk):
    got = []
    for p in team:                                   # the manager's order of preference: his draft order
        for a in sorted((a for a in by_week[p][wk] if a['start']), key=lambda a: a['day']):
            if len(got) < 5:
                got.append(a['val'])
    return got


def day_after(team, wk, bar, must=False):
    starts = sorted((a for p in team for a in by_week[p][wk] if a['start']), key=lambda a: a['day'])
    got = []
    for i, a in enumerate(starts):
        left = len(starts) - i                        # he does not know this exactly; a fair manager knows roughly
        if len(got) < 5 and (a['val'] >= bar or left <= 5 - len(got) and (must or a['val'] > 0)):
            got.append(a['val'])
    return got


def best_five(team, wk, must=True):
    top = sorted((a['val'] for p in team for a in by_week[p][wk] if a['start']), reverse=True)[:5]
    return top if must else [v for v in top if v > 0]


def show(label, fn):
    tot = [sum(fn(t, w)) for t in sp_teams for w in weeks]
    used = st.mean(len(fn(t, w)) for t in sp_teams for w in weeks)
    print(f"   {label:58s} runs taken off {st.mean(tot):5.2f} a week, spread between teams {st.pstdev(tot):4.2f}, starts used {used:.1f}")
    return st.mean(tot), st.pstdev(tot)


base = show('named before the games (as drafted now)', named_before)
bar = max((st.mean(sum(day_after(t, w, b / 100)) for t in sp_teams for w in weeks), b / 100) for b in range(0, 120, 5))[1]
after = show(f'keep or pass the day after, may leave starts unused', lambda t, w: day_after(t, w, bar))
bar2 = max((st.mean(sum(day_after(t, w, b / 100, True)) for t in sp_teams for w in weeks), b / 100) for b in range(0, 120, 5))[1]
after5 = show(f'keep or pass the day after, all five must be used', lambda t, w: day_after(t, w, bar2, True))
best = show('the site takes the best five of the week, all count', best_five)
best0 = show('the site takes the best five, bad ones dropped', lambda t, w: best_five(t, w, False))
print(f"   (the keep-or-pass manager does best keeping any start worth {bar:.2f}+ runs if he may leave slots empty, {bar2:.2f}+ if all five must be used)")
avail = st.mean(sum(1 for p in t for a in by_week[p][w] if a['start']) for t in sp_teams for w in weeks)
every = [a['val'] for t in sp_teams for w in weeks for p in t for a in by_week[p][w] if a['start']]
print(f"   (eight starters give {avail:.1f} starts a week to choose from; an average start is worth {st.mean(every):.2f} runs, "
      f"a top-quarter start {sorted(every)[int(len(every) * .75)]:.2f}, a bottom-quarter start {sorted(every)[int(len(every) * .25)]:.2f})")
# Hitting and pitching decide games in proportion to how much they vary between teams. At the settled
# values pitching decided 53% of games, so hitting's variance is base_sd^2 * 47/53 (relievers folded in).
hv = base[1] ** 2 * 47 / 53
for label, (m, sd) in (('named before', base), ('day after, may skip', after), ('day after, all five', after5), ('best five, all count', best), ('best five, bad dropped', best0)):
    print(f"   {label:22s}: average score moves by {-(m - base[0]):+.1f} runs; pitching would decide about {100 * sd ** 2 / (sd ** 2 + hv):.0f}% of games")

# ---------------------------------------------------------------- B. the charter format, pitching
print('\nB. CHARTER FORMAT: 20 PITCHERS, THREE LINES A DAY PICKED THE DAY AFTER, FIVE-START CAP, NO LEVEL WEIGHTS')
staffs = [a + b for a, b in zip(deal(pool(True, 10, 15, T * 10), 10), deal(pool(False, 20, 25, T * 10), 10))]


def week_lines(team, wk):
    days = collections.defaultdict(list)
    for p in team:
        for a in by_week[p][wk]:
            days[a['day']].append(a)
    return days


def blind(team, wk):
    """Lines named before the games: three of the men who pitch that day, no knowledge of the result."""
    got, starts = [], 0
    for day, lines in sorted(week_lines(team, wk).items()):
        random.shuffle(lines)
        took = 0
        for a in lines:
            if took < 3 and (not a['start'] or starts < 5):
                got.append(a)
                took += 1
                starts += a['start']
    return got


def hindsight(team, wk, zero_only=False):
    got, starts = [], 0
    for day, lines in sorted(week_lines(team, wk).items()):
        took = 0
        for a in sorted(lines, key=lambda a: (a['er'], -(a['outs'] + 2 * a['k'] - 2 * (a['h'] + a['bb'])))):
            if took >= 3:
                break
            if a['start']:
                if starts >= 5 or a['er'] > (0 if zero_only else 1) or a['outs'] < 15:
                    continue
            elif a['er'] > 0 or (not zero_only and a['h'] + a['bb'] > 1 and a['k'] < 2):
                continue
            got.append(a)
            took += 1
            starts += a['start']
    return got


def cats(lines):
    outs = sum(a['outs'] for a in lines) or 1
    return {'IP': outs / 3, 'ER': sum(a['er'] for a in lines), 'K': sum(a['k'] for a in lines), 'ERA': 27 * sum(a['er'] for a in lines) / outs,
            'H9': 27 * sum(a['h'] for a in lines) / outs, 'BB9': 27 * sum(a['bb'] for a in lines) / outs, 'K9': 27 * sum(a['k'] for a in lines) / outs,
            'HR': sum(a['hr'] for a in lines), 'lines': len(lines), 'starts': sum(a['start'] for a in lines)}


def report(label, fn):
    rows = [cats(fn(t, w)) for t in staffs for w in weeks]
    era = sorted(r['ERA'] for r in rows)
    pairs = [(w, a, b) for w in range(len(weeks)) for a in range(T) for b in range(a + 1, T)]
    close = st.mean(abs(rows[a * len(weeks) + w]['ERA'] - rows[b * len(weeks) + w]['ERA']) < .50 for w, a, b in pairs)
    er_tie = st.mean(abs(rows[a * len(weeks) + w]['ER'] - rows[b * len(weeks) + w]['ER']) <= 1 for w, a, b in pairs)
    print(f"   {label:36s} ERA {st.mean(era):4.2f} (middle team {era[len(era) // 2]:4.2f}; under 1.00 in {100 * st.mean(e < 1 for e in era):3.0f}% of weeks)  "
          f"H/9 {st.mean(r['H9'] for r in rows):4.1f}  BB/9 {st.mean(r['BB9'] for r in rows):3.1f}  K/9 {st.mean(r['K9'] for r in rows):4.1f}  "
          f"IP {st.mean(r['IP'] for r in rows):4.1f}  ER {st.mean(r['ER'] for r in rows):4.1f}  lines {st.mean(r['lines'] for r in rows):4.1f} of 18")
    print(f"   {'':36s} two teams within half a run of ERA in {100 * close:.0f}% of matchups; within one earned run in {100 * er_tie:.0f}%")
    return rows


report('lines named before the games', blind)
report('lines picked the day after', hindsight)
zero = report('only scoreless lines submitted', lambda t, w: hindsight(t, w, True))
print(f"   a team that only ever submits scoreless lines still banks {st.mean(r['IP'] for r in zero):.0f} innings and {st.mean(r['K'] for r in zero):.0f} strikeouts a week, "
      f"and gives up no earned runs in {100 * st.mean(r['ER'] == 0 for r in zero):.0f}% of weeks")
per_day = [len(l) for t in staffs for w in weeks for l in week_lines(t, w).values()]
relief = [sum(1 for l in week_lines(t, w).values() for a in l if not a['start']) for t in staffs for w in weeks]
print(f"   20 pitchers throw on {st.mean(len(week_lines(t, w)) for t in staffs for w in weeks):.1f} days a week, {st.mean(per_day):.1f} lines a day; "
      f"relief outings a week {st.mean(relief):.1f} (13 are needed to fill every slot; fewer than 13 in {100 * st.mean(r < 13 for r in relief):.0f}% of weeks)")

# ---------------------------------------------------------------- C. levels
print('\nC. WHERE THE BEST PLAYERS ARE, BY LEVEL (2026 season lines; a player counts at each level he qualified at)')
ORDER = ['A', 'A+', 'AA', 'AAA']


def z(rows, key, sign=1):
    vals = [r[key] for r in rows]
    m, sd = st.mean(vals), st.pstdev(vals) or 1
    for r in rows:
        r['z'] = r.get('z', 0) + sign * (r[key] - m) / sd


hit = []
for line in gzip.open(S + 'season_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['season'] != 2026 or n(s, 'plateAppearances') < 250:
        continue
    row = {k: n(s, k) for k in ('runs', 'hits', 'homeRuns', 'rbi', 'stolenBases', 'baseOnBalls', 'strikeOuts', 'totalBases', 'atBats', 'plateAppearances', 'gamesPlayed')}
    row.update(lv=r['level'], avg=row['hits'] / max(row['atBats'], 1), ops=n(s, 'ops'))
    row['ours'] = sum(w * row[k] * (LH[r['level']] if w > 0 else 1) for k, w in HIT_W.items())
    row['flat'] = sum(w * row[k] for k, w in HIT_W.items())
    hit.append(row)
for key in ('runs', 'hits', 'homeRuns', 'rbi', 'stolenBases', 'baseOnBalls', 'totalBases', 'avg', 'ops'):
    z(hit, key)
z(hit, 'strikeOuts', -1)
pit = []
for line in gzip.open(S + 'season_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if r['season'] != 2026 or n(s, 'outs') < 150:
        continue
    o = n(s, 'outs')
    row = {'lv': r['level'], 'ip': o / 3, 'er': n(s, 'earnedRuns'), 'hr': n(s, 'homeRuns'), 'k': n(s, 'strikeOuts'), 'tb': n(s, 'totalBases'),
           'era': 27 * n(s, 'earnedRuns') / o, 'k9': 27 * n(s, 'strikeOuts') / o, 'h9': 27 * n(s, 'hits') / o, 'bb9': 27 * n(s, 'baseOnBalls') / o}
    row['ours'] = our_runs(s, r['level'])
    pit.append(row)
for key, sign in (('ip', 1), ('k', 1), ('k9', 1), ('er', -1), ('hr', -1), ('tb', -1), ('era', -1), ('h9', -1), ('bb9', -1)):
    z(pit, key, sign)


def split(label, rows, key, top=240):
    share = collections.Counter(r['lv'] for r in rows)
    best = collections.Counter(r['lv'] for r in sorted(rows, key=lambda r: -r[key])[:top])
    print(f"   {label:52s}" + '  '.join(f"{lv} {100 * best[lv] / top:3.0f}% (pool {100 * share[lv] / len(rows):2.0f}%)" for lv in ORDER))


print(f"   league rates:   " + '  '.join(
    f"{lv}: SB/100 games {100 * sum(r['stolenBases'] for r in hit if r['lv'] == lv) / sum(r['gamesPlayed'] for r in hit if r['lv'] == lv):.0f}, "
    f"K/9 {st.mean(r['k9'] for r in pit if r['lv'] == lv):.1f}, BB/9 {st.mean(r['bb9'] for r in pit if r['lv'] == lv):.1f}" for lv in ORDER))
split('best 240 hitters, charter categories, no weights', hit, 'z')
split('best 240 hitters, our run values, no weights', hit, 'flat')
split('best 240 hitters, our run values, level weights on', hit, 'ours')
split('best 240 pitchers, charter categories, no weights', pit, 'z')
split('best 240 pitchers, our run values, level weights on', pit, 'ours')
top_sb = sorted(hit, key=lambda r: -r['stolenBases'])[:50]
top_k9 = sorted(pit, key=lambda r: -r['k9'])[:50]
print('   top 50 base stealers: ' + ', '.join(f"{lv} {sum(1 for r in top_sb if r['lv'] == lv)}" for lv in ORDER)
      + '     top 50 by K/9: ' + ', '.join(f"{lv} {sum(1 for r in top_k9 if r['lv'] == lv)}" for lv in ORDER))

# ---------------------------------------------------------------- D. hitters picked the day after
if os.path.exists(S + 'daily_hitting.jsonl.gz'):
    print('\nD. HITTERS (positions ignored, which flatters every option equally)')
    KEYS = ('runs', 'hits', 'homeRuns', 'rbi', 'stolenBases', 'baseOnBalls', 'strikeOuts', 'totalBases', 'atBats', 'hitByPitch', 'sacFlies')
    rank25 = collections.Counter()
    for line in gzip.open(S + 'weekly_hitting.jsonl.gz', 'rt'):
        r = json.loads(line)
        if r['season'] == 2025 and r['pos'] != 'P':
            rank25[r['player_id']] += sum(w * n(r['stat'], k) for k, w in HIT_W.items())
    hday, played26 = collections.defaultdict(lambda: collections.defaultdict(list)), collections.Counter()
    for line in gzip.open(S + 'daily_hitting.jsonl.gz', 'rt'):
        r = json.loads(line)
        s = r['stat']
        if r['pos'] == 'P' or n(s, 'plateAppearances') == 0:
            continue
        d = date.fromisoformat(r['day'])
        row = {k: n(s, k) for k in KEYS}
        row['day'] = r['day']
        row['ours'] = sum(w * row[k] * (LH[r['level']] if w > 0 else 1) for k, w in HIT_W.items()) * (1 / 2.29)
        hday[r['player_id']][(d - timedelta(days=d.weekday())).isoformat()].append(row)
        played26[r['player_id']] += 1
    stayed = [p for p, _ in rank25.most_common() if played26[p] >= 80]

    def hcats(lines):
        ab = sum(a['atBats'] for a in lines) or 1
        h, bb, hbp, sf, tb = (sum(a[k] for a in lines) for k in ('hits', 'baseOnBalls', 'hitByPitch', 'sacFlies', 'totalBases'))
        return {'AVG': h / ab, 'OPS': (h + bb + hbp) / (ab + bb + hbp + sf) + tb / ab, 'K': sum(a['strikeOuts'] for a in lines),
                'HR': sum(a['homeRuns'] for a in lines), 'R': sum(a['runs'] for a in lines), 'lines': len(lines), 'ours': sum(a['ours'] for a in lines)}

    def lineup(team, wk, mode, size=9):
        days = collections.defaultdict(list)
        for i, p in enumerate(team):
            for a in hday[p][wk]:
                days[a['day']].append((i, a))
        got = []
        for day, lines in days.items():
            if mode == 'after':                       # the nine best lines, seen afterwards
                lines.sort(key=lambda x: -(x[1]['totalBases'] + x[1]['baseOnBalls'] + x[1]['stolenBases'] + x[1]['runs'] + x[1]['rbi'] - x[1]['strikeOuts']))
            else:                                     # his nine best-ranked men who play that day
                lines.sort(key=lambda x: x[0])
            got += [a for _, a in lines[:size]]
        return got

    def weekly(team, wk, size=9):
        """One lineup for the week: his nine best-ranked men who play at all that week, every game they play."""
        playing = [p for p in team if hday[p][wk]][:size]
        return [a for p in playing for a in hday[p][wk]]

    def hshow(label, teams, fn):
        rows = [hcats(fn(t, w)) for t in teams for w in weeks]
        print(f"   {label:44s} AVG {st.mean(r['AVG'] for r in rows):.3f}  OPS {st.mean(r['OPS'] for r in rows):.3f}  K {st.mean(r['K'] for r in rows):4.1f}  "
              f"HR {st.mean(r['HR'] for r in rows):4.1f}  R {st.mean(r['R'] for r in rows):4.1f}  lines {st.mean(r['lines'] for r in rows):4.1f} of 54  our runs {st.mean(r['ours'] for r in rows):4.2f}")
        return rows

    print('   charter format, 20 hitters:')
    big = deal(stayed, 20)
    hshow('nine named before each day\'s games', big, lambda t, w: lineup(t, w, 'before'))
    hshow('nine best lines picked the day after', big, lambda t, w: lineup(t, w, 'after'))
    print('   our format, 14 hitters:')
    ours = deal(stayed, 14)
    a = hshow('one lineup for the week (as simulated so far)', ours, weekly)
    b = hshow('lineup changed daily, locked at game time', ours, lambda t, w: lineup(t, w, 'before'))
    print(f"   daily changes lift our hitting by {100 * (st.mean(r['ours'] for r in b) / st.mean(r['ours'] for r in a) - 1):.0f}%")
