"""Pick one real matchup from sim8 and write everything behind it as JSON, for the league presentation."""
import gzip
import json
import math
import os
import runpy
import sys
from datetime import date, timedelta

g = runpy.run_path(os.path.join(os.path.dirname(__file__), 'sim8.py'))
R, S, weeks, hitters, T = g['RESULT'], g['S'], g['weeks'], g['hitters'], g['T']
n, monday, elig, club, ranked, rank25 = g['n'], g['monday'], g['elig'], g['club'], g['ranked'], g['rank25']
raw = g['raw']
best = None
for (a, b, w), (x, y) in R['games'].items():
    fa, fb = max(0, math.floor(x)), max(0, math.floor(y))
    if abs(fa - fb) != 1 or not 8 <= fa + fb <= 10 or weeks.index(w) < 6:
        continue
    cands = [sum(1 for p in R['starters'][t] for s in raw[p] if s['season'] == 2026 and s['wk'] == w and s['start']) for t in (a, b)]
    if min(cands) < 7:
        continue
    worst = min(R['pts'](s) for t in (a, b) for p in R['starters'][t] for s in raw[p] if s['season'] == 2026 and s['wk'] == w and s['start'])
    score = abs(R['earned'][(a, w)] - 6) + abs(R['earned'][(b, w)] - 6) + worst      # typical hitting, and one ugly start to drop
    if best is None or score < best[0]:
        best = (score, a, b, w, x, y)
_, ta, tb, wk, x, y = best
days = [(date.fromisoformat(wk) + timedelta(days=i)).isoformat() for i in range(1, 7)]
taken = {p for t in hitters for p in t}
free = [p for p in ranked if p not in taken][:60]
want_h = set(hitters[ta]) | set(hitters[tb]) | set(free)
want_p = {p for t in (ta, tb) for p in R['starters'][t] + R['relievers'][t]}
H, P, names, level, clubn = {}, {}, {}, {}, {}
for line in gzip.open(S + 'daily_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['player_id'] in want_h and r['season'] == 2026 and r['day'] <= days[-1]:
        names[r['player_id']], level[r['player_id']], clubn[r['player_id']] = r['name'], r['level'], r['team']
    if r['player_id'] in want_h and r['day'] in days and n(r['stat'], 'plateAppearances') > 0:
        s = r['stat']
        row = H.setdefault(r['player_id'], {}).setdefault(days.index(r['day']), [0] * 9)
        for i, k in enumerate(('atBats', 'hits', 'runs', 'rbi', 'homeRuns', 'stolenBases', 'baseOnBalls', 'strikeOuts', 'totalBases')):
            row[i] += int(n(s, k))
        names[r['player_id']], level[r['player_id']], clubn[r['player_id']] = r['name'], r['level'], r['team']
inn = {}
for line in gzip.open(S + 'innings.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['player_id'] in want_p and r['day'] in days:
        inn[(r['player_id'], r['day'])] = inn.get((r['player_id'], r['day']), 0) + r['perfect']
for line in gzip.open(S + 'daily_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['player_id'] in want_p and r['season'] == 2026 and r['day'] <= days[-1]:
        names[r['player_id']], level[r['player_id']], clubn[r['player_id']] = r['name'], r['level'], r['team']
    if r['player_id'] in want_p and r['day'] in days and (n(r['stat'], 'outs') or n(r['stat'], 'battersFaced')):
        s = r['stat']
        P.setdefault(r['player_id'], []).append({'d': days.index(r['day']), 'gs': int(n(s, 'gamesStarted') >= 1), 'outs': int(n(s, 'outs')), 'k': int(n(s, 'strikeOuts')),
                                                  'h': int(n(s, 'hits')), 'bb': int(n(s, 'baseOnBalls') + n(s, 'hitBatsmen')), 'er': int(n(s, 'earnedRuns')),
                                                  'hr': int(n(s, 'homeRuns')), 'tb': int(n(s, 'totalBases')), 'cl': inn.get((r['player_id'], r['day']), 0), 'lv': r['level']})
        names[r['player_id']], level[r['player_id']], clubn[r['player_id']] = r['name'], r['level'], r['team']
free = sorted((p for p in free if p in H), key=lambda p: -sum(v[8] + v[6] + v[5] for v in H[p].values()))[:8]
order = ['C', '1B', '2B', 'SS', '3B', 'CF', 'OF']


def hitter(p):
    return {'n': names.get(p, '?'), 'pos': [x for x in order if x in elig.get(p, ())], 'lv': level.get(p, ''), 'club': clubn.get(p, club.get(p, '')),
            'd': {str(k): v for k, v in H.get(p, {}).items()}}


def pitcher(p):
    return {'n': names.get(p, '?'), 'lv': level.get(p, ''), 'club': clubn.get(p, club.get(p, '')), 'apps': sorted(P.get(p, []), key=lambda a: a['d'])}


P_ = g['POINTS']          # the page works in points: 100 to a run
W = {'A': 100, 'B': .01, 'clean_w': P_['pit']['clean'], 'HIT_W': P_['hit'], 'BAD': {k: P_['pit'][k] for k in ('earnedRuns', 'homeRuns', 'totalBases', 'hits')},
     'WALK': P_['pit']['walk'], 'K_W': P_['pit']['k'], 'OUT_W': P_['pit']['out'], 'LH': g['LH'], 'LA': g['LA'], 'LK': g['LK']}
out = {'week': wk, 'days': days, 'W': W, 'check': [x, y],
       'teams': [{'hit': [hitter(p) for p in hitters[t]], 'sp': [pitcher(p) for p in R['starters'][t]], 'rp': [pitcher(p) for p in R['relievers'][t]]} for t in (ta, tb)],
       'fa': [hitter(p) for p in free]}
json.dump(out, open(sys.argv[1], 'w'), separators=(',', ':'))
print(f"week of {wk}: team {ta} {x:.2f}, team {tb} {y:.2f}; {os.path.getsize(sys.argv[1]) / 1024:.0f} KB")
for t in out['teams']:
    print('  hitters:', ', '.join(f"{h['n']} ({'/'.join(h['pos']) or 'UT'}, {h['lv']}, {len(h['d'])}g)" for h in t['hit']))
    print('  starters:', ', '.join(f"{p['n']} ({p['lv']}, {sum(a['gs'] for a in p['apps'])} st)" for p in t['sp']))
    print('  relievers:', ', '.join(f"{p['n']} ({p['lv']}, {len(p['apps'])} app)" for p in t['rp']))
print('  free agents:', ', '.join(f"{h['n']} ({'/'.join(h['pos']) or 'UT'}, {h['lv']})" for h in out['fa']))
