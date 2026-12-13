"""Level weights, corrected for the hot streak that gets a player promoted.

A player is promoted after playing well, and some of that was luck, so his numbers fall at the next
level even if the level were no harder. Before comparing, each player's lower-level rate is pulled
toward the level average by how reliable a sample of that size is (measured here from odd and even
weeks of the weekly data). What is left is the level itself.
"""
import collections
import gzip
import json
import math
import statistics as st

S = __import__('os').environ.get('MILB_DATA', 'milb_data') + '/'  # a checkout of the milb-data branch
LV = ['A', 'A+', 'AA', 'AAA']


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


def corr(x, y):
    mx, my = st.mean(x), st.mean(y)
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sum((a - mx) ** 2 for a in x) * sum((b - my) ** 2 for b in y))


HIT = {'bases': lambda s: n(s, 'totalBases') + n(s, 'baseOnBalls') + n(s, 'hitByPitch') + n(s, 'stolenBases') - n(s, 'caughtStealing')}
PIT = {'bases allowed': lambda s: n(s, 'totalBases') + n(s, 'baseOnBalls') + n(s, 'hitBatsmen'), 'strikeouts': lambda s: n(s, 'strikeOuts')}


def reliability(group, opp, stats):
    """Sample size at which half of a player's rate is real: k in r = n / (n + k)."""
    halves = collections.defaultdict(lambda: [collections.Counter(), collections.Counter()])
    weeks = {}
    for line in gzip.open(S + f'weekly_{group}.jsonl.gz', 'rt'):
        r = json.loads(line)
        i = weeks.setdefault((r['season'], r['week']), len(weeks)) % 2
        c = halves[(r['player_id'], r['season'], r['level'])][i]
        c['n'] += n(r['stat'], opp)
        for name, f in stats.items():
            c[name] += f(r['stat'])
    out = {}
    for name in stats:
        rows = [(a[name] / a['n'], b[name] / b['n'], (a['n'] + b['n']) / 2) for a, b in halves.values() if a['n'] >= 100 and b['n'] >= 100]
        r = corr([x[0] for x in rows], [x[1] for x in rows])
        half = st.mean(x[2] for x in rows)
        out[name] = half * (1 - r) / r
        print(f"   {group} {name}: {len(rows)} player-seasons, halves of {half:.0f}; correlation {r:.2f}; half real at {out[name]:.0f}")
    return out


def steps(group, opp, stats, k, floor):
    lines = [json.loads(line) for line in gzip.open(S + f'season_{group}.jsonl.gz', 'rt')]
    by = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
    for r in lines:
        c = by[(r['player_id'], r['season'])][r['level']]
        c['n'] += n(r['stat'], opp)
        for name, f in stats.items():
            c[name] += f(r['stat'])
    result = {}
    for name in stats:
        mean = {lv: sum(d[lv][name] for d in by.values() if lv in d) / sum(d[lv]['n'] for d in by.values() if lv in d) for lv in LV}
        for lo, hi in zip(LV, LV[1:]):
            raw = [0.0, 0.0]
            fixed = [0.0, 0.0]
            count = 0
            for d in by.values():
                if lo in d and hi in d and d[lo]['n'] >= floor and d[hi]['n'] >= floor:
                    w = min(d[lo]['n'], d[hi]['n'])
                    lo_rate, hi_rate = d[lo][name] / d[lo]['n'], d[hi][name] / d[hi]['n']
                    r = d[lo]['n'] / (d[lo]['n'] + k[name])
                    raw[0] += w * hi_rate
                    raw[1] += w * lo_rate
                    fixed[0] += w * hi_rate
                    fixed[1] += w * (mean[lo] + r * (lo_rate - mean[lo]))
                    count += 1
            result[(name, lo, hi)] = fixed[0] / fixed[1]
            print(f"   {name:14} {lo:3} to {hi:3} ({count} players): as measured x{raw[0] / raw[1]:.3f}, corrected x{fixed[0] / fixed[1]:.3f}")
    return result


print('How big a sample before half of a rate is real')
kh = reliability('hitting', 'plateAppearances', HIT)
kp = reliability('pitching', 'battersFaced', PIT)
print('\nThe same hitter in one season, lower level against higher (per plate appearance)')
h = steps('hitting', 'plateAppearances', HIT, kh, 100)
print('\nThe same pitcher in one season (per batter faced)')
p = steps('pitching', 'battersFaced', PIT, kp, 100)


def chain(res, name, invert=False):
    w = {'AAA': 1.0}
    for lo, hi in reversed(list(zip(LV, LV[1:]))):
        step = res[(name, lo, hi)]
        w[lo] = w[hi] * (step if not invert else 1 / step)
    return {lv: round(w[lv], 2) for lv in LV}


print('\nWeights, AAA = 1.00')
print('   a hitter\'s base is worth:          ', chain(h, 'bases'))
print('   a base allowed costs a pitcher:    ', chain(p, 'bases allowed', invert=True), '(more at lower levels: it will be more at AAA)')
print('   a pitcher\'s strikeout is worth:    ', chain(p, 'strikeouts'))
