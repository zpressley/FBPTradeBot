"""The model after Zach's changes of 2026-12-13/14, on the real 2026 season.

Different from sim7.py:
  * lineups change daily and lock at game time (daily hitting lines, position by position);
  * starts: STARTS_RULE=best5 (the site takes the best five of the week, all five count) or named
    (five named before the games, as before);
  * a clean inning is three up, three down, counted from play-by-play (CLEAN=perfect), or the old
    no-run meaning (CLEAN=scoreless);
  * level weights softened: every weight raised to the power LEVEL_F (1 = the measured step, 0 = none);
  * no more than three players from one minor league club on a roster.
The clean-inning value is then searched for the one that lets the score start at 0-0.
"""
import collections
import gzip
import json
import math
import os
import statistics as st
from datetime import date, timedelta

S = os.environ.get('MILB_DATA', 'milb_data') + '/'
F = float(os.environ.get('LEVEL_F', 1 / 3))
RULE = os.environ.get('STARTS_RULE', 'best5')
CLEAN = os.environ.get('CLEAN', 'perfect')
CAP = int(os.environ.get('CLUB_CAP', 3))
STARTS, T = 5, 12
NS, NR, RP_SLOTS = int(os.environ.get('NS', 8)), int(os.environ.get('NR', 4)), int(os.environ.get('RP_SLOTS', 3))
AB_F = float(os.environ.get('AB_F', .5))          # how much of the at-bat penalty to keep (1 = as fitted)
LONG = os.environ.get('LONG', 'ignore')           # an outing of 3+ innings from a reliever spot: ignore (Zach, 2026-12-14) or start
SOLVE = os.environ.get('SOLVE', 'out')        # which value is searched so the score starts 0-0: clean inning or out
NH = int(os.environ.get('HITTERS', 16))      # nine starters and their backups (Zach, 2026-12-14)
HIT_W = {'runs': .111, 'hits': .192, 'homeRuns': .031, 'rbi': .101, 'stolenBases': .258, 'baseOnBalls': .090, 'strikeOuts': -.068, 'totalBases': .084, 'atBats': -.055}
BAD = {'earnedRuns': -.166, 'homeRuns': -.199, 'totalBases': -.036, 'hits': -.044}
WALK, K_W, OUT_W = -.134, .126, .017
HIT_W['atBats'] *= AB_F
# FIXED: a finished table of point values (100 points to a run) to play as given, with no re-fitting.
# The league's table (Zach, 2026-12-15): whole points, 100 points to a run. Tuned on 2026 from the fitted
# values so the average score stays 4.5 from a 0-0 start. FIT=1 goes back to fitting values instead.
POINTS = {'hit': {'hits': 7, 'totalBases': 3, 'homeRuns': 2, 'runs': 5, 'rbi': 5, 'baseOnBalls': 4, 'stolenBases': 10, 'atBats': -1, 'strikeOuts': -3},
          'pit': {'out': 3, 'k': 7, 'clean': 25, 'hits': -3, 'totalBases': -2, 'walk': -7, 'earnedRuns': -10, 'homeRuns': -10}}
FIXED = json.loads(os.environ['FIXED']) if os.environ.get('FIXED') else None if os.environ.get('FIT') else POINTS
if FIXED:
    HIT_W = {k: v / 100 for k, v in FIXED['hit'].items()}
    BAD = {k: FIXED['pit'][k] / 100 for k in BAD}
    WALK, K_W = FIXED['pit']['walk'] / 100, FIXED['pit']['k'] / 100
LH = {lv: v ** F for lv, v in {'A': .81, 'A+': .89, 'AA': .98, 'AAA': 1.0}.items()}
LA = {lv: v ** F for lv, v in {'A': 1.44, 'A+': 1.30, 'AA': 1.18, 'AAA': 1.0}.items()}
LK = {lv: v ** F for lv, v in {'A': .61, 'A+': .71, 'AA': .83, 'AAA': 1.0}.items()}
SLOTS = ['C', 'SS', '2B', '3B', '1B', 'CF', 'OF', 'OF', 'UT']


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


def monday(day):
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()


def corr(x, y):
    mx, my = st.mean(x), st.mean(y)
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sum((a - mx) ** 2 for a in x) * sum((b - my) ** 2 for b in y))


def est_scoreless(outs, runs):
    full, partial = int(outs // 3), outs % 3 > 0
    if runs <= 0:
        return full
    scoring = min(max(1, round(runs / 1.85)), full + partial)
    return max(0, full - (scoring - (1 if partial else 0)))


hpts = lambda s, lv: sum(w * n(s, k) * (LH[lv] if w > 0 else 1) for k, w in HIT_W.items())
club = collections.defaultdict(collections.Counter)
rank25 = collections.Counter()
for line in gzip.open(S + 'weekly_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['season'] == 2025 and not (r['pos'] == 'P' and n(r['stat'], 'plateAppearances') < 3):
        rank25[r['player_id']] += hpts(r['stat'], r['level'])
hday = collections.defaultdict(lambda: collections.defaultdict(float))      # player -> day -> points
hweeks = collections.defaultdict(set)
for line in gzip.open(S + 'daily_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['season'] != 2026 or n(r['stat'], 'plateAppearances') == 0 or r['pos'] == 'P':
        continue
    hday[r['player_id']][r['day']] += hpts(r['stat'], r['level'])
    hweeks[r['player_id']].add(monday(r['day']))
    club[r['player_id']][r['team']] += 1
innings = {}
try:
    for line in gzip.open(S + 'innings.jsonl.gz', 'rt'):
        r = json.loads(line)
        k = (r['player_id'], r['day'])
        a = innings.setdefault(k, [0, 0])
        a[0] += r['perfect']
        a[1] += r['scoreless']
except FileNotFoundError:
    pass
tp, ts = sum(v[0] for v in innings.values()), sum(v[1] for v in innings.values())
RATIO = tp / ts if ts else .55
raw, missing = collections.defaultdict(list), 0
for line in gzip.open(S + 'daily_pitching.jsonl.gz', 'rt'):
    r = json.loads(line)
    s = r['stat']
    if n(s, 'outs') == 0 and n(s, 'battersFaced') == 0:
        continue
    lv, est = r['level'], est_scoreless(n(s, 'outs'), n(s, 'runs'))
    real = innings.get((r['player_id'], r['day'])) if r['season'] == 2026 else None
    missing += r['season'] == 2026 and real is None and n(s, 'outs') >= 3
    if CLEAN == 'perfect':
        clean = real[0] if real else est * RATIO
    else:
        clean = real[1] if real else est
    raw[r['player_id']].append({'day': r['day'], 'wk': monday(r['day']), 'season': r['season'], 'lv': lv, 'start': n(s, 'gamesStarted') >= 1,
                                'outs': n(s, 'outs'), 'k': n(s, 'strikeOuts'), 'clean': clean,
                                'bad': LA[lv] * (sum(w * n(s, k) for k, w in BAD.items()) + WALK * (n(s, 'baseOnBalls') + n(s, 'hitBatsmen')))})
    if r['season'] == 2026:
        club[r['player_id']][r['team']] += 1
club = {p: c.most_common(1)[0][0] for p, c in club.items()}
count = collections.Counter(a['wk'] for al in raw.values() for a in al if a['season'] == 2026)
weeks = sorted(w for w, c in count.items() if c > 1500)
days_of = {w: [(date.fromisoformat(w) + timedelta(days=i)).isoformat() for i in range(7)] for w in weeks}
print(f"level weights at {F:.2f} of the measured step: hitters " + ' '.join(f"{lv} {LH[lv]:.2f}" for lv in LH) + '; allowed x' + ' x'.join(f"{LA[lv]:.2f}" for lv in LA)
      + '; strikeout ' + ' '.join(f"{LK[lv]:.2f}" for lv in LK))
if innings:
    print(f"clean innings from play-by-play: {tp} three up three down, {ts} scoreless ({100 * RATIO:.0f}%); {missing} 2026 outings had no play-by-play and use the estimate")
else:
    print('NO play-by-play file: clean innings are estimates')

starts_at = collections.defaultdict(collections.Counter)
for line in gzip.open(S + 'season_fielding.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['season'] == 2025:
        starts_at[r['player_id']][r['pos']] += int(r['stat'].get('gamesStarted') or 0)
elig = {}
for p, c in starts_at.items():
    e = {x for x in ('C', '1B', '2B', 'SS', '3B', 'CF') if c[x] >= 10}
    if c['LF'] + c['CF'] + c['RF'] + c['OF'] >= 10:
        e.add('OF')
    elig[p] = e
fits = lambda p, slot: slot == 'UT' or slot in elig.get(p, ()) or (slot == 'OF' and 'CF' in elig.get(p, ()))

# ------------------------------------------------------------------ the draft, with the club cap
clubs = [collections.Counter() for _ in range(T)]
ok = lambda t, p: clubs[t][club.get(p)] < CAP
ranked = [p for p, _ in rank25.most_common() if len(hweeks[p]) >= .7 * len(weeks)]
hitters, taken = [[] for _ in range(T)], set()
for rnd in range(NH):
    for t in (range(T) if rnd % 2 == 0 else reversed(range(T))):
        need = None
        if rnd < len(SLOTS):
            open_slots = list(SLOTS)
            for q in hitters[t]:
                for sl in list(open_slots):
                    if fits(q, sl):
                        open_slots.remove(sl)
                        break
            need = [sl for sl in open_slots if sl != 'UT'] or None
        else:                                   # the bench: a backup for each position before anything else
            have = collections.Counter(sl for q in hitters[t] for sl in ('C', 'SS', 'CF', '2B', '3B', '1B') if fits(q, sl))
            need = [sl for sl in ('C', 'SS', 'CF', '2B', '3B', '1B') if have[sl] < 2] or None
        pick = next(p for p in ranked if p not in taken and ok(t, p) and (need is None or any(fits(p, sl) for sl in need)))
        hitters[t].append(pick)
        taken.add(pick)
        clubs[t][club.get(pick)] += 1
hit_clubs = [collections.Counter(c) for c in clubs]


def lineup(t, w):
    total, filled, games = 0.0, 0, 0
    for day in days_of[w]:
        avail = [p for p in hitters[t] if day in hday[p]]
        if not any(day in hday[p] for p in hday if False) and not avail:
            continue
        for sl in SLOTS:
            p = next((q for q in avail if fits(q, sl)), None)
            if p is not None:
                avail.remove(p)
                total += hday[p][day]
                filled += 1
    return total, filled


LINE = {(t, w): lineup(t, w) for t in range(T) for w in weeks}
H = {k: v[0] for k, v in LINE.items()}
mh, sh = st.mean(H.values()), st.pstdev(H.values())
print(f"hitting, {NH} hitters, a backup steps in when a starter sits: {st.mean(v[1] for v in LINE.values()):.1f} hitter-games a week of a possible 54")


def run(clean_w, target=1 / 8, full=False, out_w=OUT_W):
    def pts(a):
        return (out_w * a['outs'] + clean_w * a['clean']) / LA[a['lv']] + K_W * a['k'] * LK[a['lv']] + a['bad']
    sp, rp = [], []
    for p, al in raw.items():
        s25 = [pts(a) for a in al if a['season'] == 2025 and a['start']]
        r25 = [pts(a) for a in al if a['season'] == 2025 and not a['start']]
        s26, r26 = sum(1 for a in al if a['season'] == 2026 and a['start']), sum(1 for a in al if a['season'] == 2026 and not a['start'])
        if len(s25) >= 10 and s26 >= 15:
            sp.append((st.mean(s25) * min(len(s25), 24), p))
        if len(r25) >= 20 and r26 >= 25:
            rp.append((sum(r25), p))
    for c, h in zip(clubs, hit_clubs):
        c.clear()
        c.update(h)
    def snake(pairs, rounds):
        teams, gone = [[] for _ in range(T)], set()
        order = [p for _, p in sorted(pairs, reverse=True)]
        for rnd in range(rounds):
            for t in (range(T) if rnd % 2 == 0 else reversed(range(T))):
                pick = next(p for p in order if p not in gone and ok(t, p))
                teams[t].append(pick)
                gone.add(pick)
                clubs[t][club.get(pick)] += 1
        return teams
    starters, relievers = snake(sp, NS), snake(rp, NR)
    P, used, each, rel, relapps, avail_n = {}, [], [], [], [], []
    for t in range(T):
        for w in weeks:
            cand = [a for p in starters[t] for a in raw[p] if a['season'] == 2026 and a['wk'] == w and a['start']]
            relief = 0.0
            for p in [q for q in relievers[t] if any(a['season'] == 2026 and a['wk'] == w for a in raw[q])][:RP_SLOTS]:
                for a in (a for a in raw[p] if a['season'] == 2026 and a['wk'] == w):
                    if a['outs'] >= 9 or a['start']:
                        if LONG == 'start':             # the old rule: a long outing from a reliever spot is a start
                            cand.append(a)
                    else:
                        relief += pts(a)
                        relapps.append(pts(a))
            if RULE == 'best5':
                mine = sorted(cand, key=pts, reverse=True)[:STARTS]
            else:
                order = {p: i for i, p in enumerate(starters[t] + relievers[t])}
                mine = sorted(cand, key=lambda a: a['day'])[:STARTS]
            avail_n.append(len(cand))
            P[(t, w)] = sum(pts(a) for a in mine) + relief
            used.append(len(mine))
            each += [pts(a) for a in mine]
            rel.append(relief)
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
    if FIXED:
        A, B, head = 1.0, 1.0, 0.0
    if not full:
        return head
    PAIRS = [(a, b, w) for w in weeks for a in range(T) for b in range(a + 1, T)]
    earned, off = {k: v / A for k, v in H.items()}, {k: B * v for k, v in P.items()}     # no head start: 0-0
    games = [(earned[(a, w)] - off[(b, w)], earned[(b, w)] - off[(a, w)]) for a, b, w in PAIRS]
    g, fl = len(games), [(max(0, math.floor(a)), max(0, math.floor(b))) for a, b in games]
    q = sorted(each)
    bad = B * (st.mean(each) - q[len(q) // 10])
    REL = dict(zip(((t, w) for t in range(T) for w in weeks), rel))
    print(f"\nSETTLED: clean inning {clean_w:.3f} points; head start left over {head:+.2f} (played as 0-0 below)")
    print(f"   starts: {st.mean(avail_n):.1f} to choose from, {st.mean(used):.1f} used; an average counted start takes off {B * st.mean(each):+.2f} runs; {100 * sum(x < 0 for x in each) / len(each):.0f}% of counted starts are negative")
    print(f"   average score {st.mean(max(0, x) for s in games for x in s):.1f}; hitters earn {st.mean(earned.values()):.1f}, pitchers take off {st.mean(off.values()):.1f}")
    print(f"   shutout in {100 * sum(min(s) == 0 for s in fl) / g:.0f}% of games; 0-0 in {100 * sum(a == b == 0 for a, b in fl) / g:.1f}%; tied at whole runs {100 * sum(a == b for a, b in fl) / g:.0f}%; "
          f"decided by under a run {100 * sum(abs(a - b) < 1 for a, b in games) / g:.0f}%; a team scores 10+ in {100 * sum(max(fl_) >= 10 for fl_ in fl) / g:.0f}%")
    print(f"   hitting decides {100 * sum(abs(earned[(a, w)] - earned[(b, w)]) > abs(off[(a, w)] - off[(b, w)]) for a, b, w in PAIRS) / g:.0f}% of games; "
          f"a poor start (bottom tenth) in place of an average one costs {bad:.2f} runs and flips {100 * sum(abs(a - b) < bad for a, b in games) / g:.0f}%")
    print(f"   relievers: swing a week by {B * st.pstdev(rel):.2f} runs, decide {100 * sum(abs(B * (REL[(a, w)] - REL[(b, w)])) > abs(x - y) for (x, y), (a, b, w) in zip(games, PAIRS)) / g:.0f}% of games")
    print(f"   steadiness of a staff (odd weeks against even): {corr([st.mean(P[(t, w)] for w in weeks[::2]) for t in range(T)], [st.mean(P[(t, w)] for w in weeks[1::2]) for t in range(T)]):.2f}")
    lv = collections.Counter(a['lv'] for t in range(T) for p in starters[t] + relievers[t] for a in raw[p][-1:])
    print(f"   drafted pitchers by level: " + ', '.join(f"{k} {v}" for k, v in sorted(lv.items())) + f"; most from one club on a roster: {max(max(c.values()) for c in clubs)}")
    print(f"\n   RUN VALUES ({A:.2f} hitting points to a run, {B:.2f} runs to a pitching point)")
    print('   hitting:  ' + ', '.join(f"{k} {w / A:+.3f}" for k, w in HIT_W.items()))
    out = {'A': A, 'B': B, 'clean_w': clean_w, 'starters': starters, 'relievers': relievers, 'games': dict(zip(PAIRS, games)), 'earned': earned, 'off': off, 'pts': pts}
    print(f"   pitching: clean inning {B * clean_w:+.3f}, strikeout {B * K_W:+.3f}, out {B * out_w:+.3f}, hit {B * BAD['hits']:+.3f}, total base {B * BAD['totalBases']:+.3f}, "
          f"walk/HBP {B * WALK:+.3f}, earned run {B * BAD['earnedRuns']:+.3f}, home run {B * BAD['homeRuns']:+.3f}")
    print(f"SUMMARY ab_f={AB_F} ns={NS} nr={NR} slots={RP_SLOTS} | hitters earn {st.mean(earned.values()):.1f}, pitchers take off {st.mean(off.values()):.1f}, avg score {st.mean(max(0, x) for s in games for x in s):.1f}, "
          f"shutouts {100 * sum(min(s) == 0 for s in fl) / g:.0f}%, 10+ {100 * sum(max(f_) >= 10 for f_ in fl) / g:.0f}%, ties {100 * sum(a == b for a, b in fl) / g:.0f}%, under a run {100 * sum(abs(a - b) < 1 for a, b in games) / g:.0f}%, "
          f"hitting decides {100 * sum(abs(earned[(a, w)] - earned[(b, w)]) > abs(off[(a, w)] - off[(b, w)]) for a, b, w in PAIRS) / g:.0f}%, out {B * out_w:+.3f}, clean {B * clean_w:+.3f}, head {head:+.2f}, "
          f"sd of a team's week: score {st.pstdev([x for s in games for x in s]):.2f}")
    out['out_w'] = out_w
    return out


if FIXED:
    SOLVED = dict(clean_w=FIXED['pit']['clean'] / 100, out_w=FIXED['pit']['out'] / 100)
elif SOLVE == 'out':                       # a bigger out value lifts every staff: pitchers take more off, on average
    CW = float(os.environ.get('CLEAN_W', .406))
    lo, hi = -.05, .40
    for _ in range(18):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if run(CW, out_w=mid) > 0 else (mid, hi)
    SOLVED = dict(clean_w=CW, out_w=round((lo + hi) / 2, 4))
else:
    lo, hi = 0.0, 2.0
    for _ in range(18):                     # a bigger clean-inning value makes pitching worth more and the head start bigger
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if run(mid) > 0 else (mid, hi)
    SOLVED = dict(clean_w=round((lo + hi) / 2, 3), out_w=OUT_W)
print(f"rule for the five starts: {RULE}; clean inning: {CLEAN}; club cap {CAP}")
RESULT = run(SOLVED['clean_w'], full=True, out_w=SOLVED['out_w'])
