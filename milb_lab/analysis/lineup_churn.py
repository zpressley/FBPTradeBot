"""How much work is a nine-man minor league lineup? (Zach, 2026-12-14)

On the real 2026 season, for twelve drafted teams: how often a manager's first-choice hitter is not
in his club's game that day, how many swaps a week it takes to keep nine spots full, what a manager
who never touches his lineup loses, and what a deeper bench of hitters buys. HITTERS sets the number
of hitters on a roster (the draft so far has 14).
"""
import collections
import gzip
import json
import os
import statistics as st
from datetime import date, timedelta

S = os.environ.get('MILB_DATA', 'milb_data') + '/'
T, F = 12, 1 / 3
HIT_W = {'runs': .111, 'hits': .192, 'homeRuns': .031, 'rbi': .101, 'stolenBases': .258, 'baseOnBalls': .090, 'strikeOuts': -.068, 'totalBases': .084, 'atBats': -.055}
LH = {lv: v ** F for lv, v in {'A': .81, 'A+': .89, 'AA': .98, 'AAA': 1.0}.items()}
SLOTS = ['C', 'SS', '2B', '3B', '1B', 'CF', 'OF', 'OF', 'UT']
PER_RUN = 2.22


def n(s, k):
    try:
        return float(s.get(k) or 0)
    except (TypeError, ValueError):
        return 0.0


monday = lambda day: (date.fromisoformat(day) - timedelta(days=date.fromisoformat(day).weekday())).isoformat()
hpts = lambda s, lv: sum(w * n(s, k) * (LH[lv] if w > 0 else 1) for k, w in HIT_W.items())
rank25 = collections.Counter()
for line in gzip.open(S + 'weekly_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['season'] == 2025 and r['pos'] != 'P':
        rank25[r['player_id']] += hpts(r['stat'], r['level'])
hday, pa, hweeks, club_of, club_days = collections.defaultdict(dict), collections.defaultdict(dict), collections.defaultdict(set), {}, collections.defaultdict(set)
for line in gzip.open(S + 'daily_hitting.jsonl.gz', 'rt'):
    r = json.loads(line)
    if r['season'] != 2026 or n(r['stat'], 'plateAppearances') == 0:
        continue
    club_days[r['team']].add(r['day'])
    if r['pos'] == 'P':
        continue
    p = r['player_id']
    hday[p][r['day']] = hday[p].get(r['day'], 0) + hpts(r['stat'], r['level'])
    pa[p][r['day']] = pa[p].get(r['day'], 0) + n(r['stat'], 'plateAppearances')
    hweeks[p].add(monday(r['day']))
    club_of[(p, r['day'])] = r['team']
count = collections.Counter(monday(d) for p in hday for d in hday[p])
weeks = sorted(w for w, c in count.items() if c > 4000)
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
ranked = [p for p, _ in rank25.most_common() if len(hweeks[p]) >= .7 * len(weeks)]


def draft(nh):
    teams, taken = [[] for _ in range(T)], set()
    for rnd in range(nh):
        for t in (range(T) if rnd % 2 == 0 else reversed(range(T))):
            open_slots = list(SLOTS)
            for q in teams[t]:
                for sl in list(open_slots):
                    if fits(q, sl):
                        open_slots.remove(sl)
                        break
            need = [sl for sl in open_slots if sl != 'UT'] if rnd < 9 else None
            if rnd >= 9:                                   # bench: cover the positions with no backup yet first
                have = collections.Counter(sl for q in teams[t] for sl in ('C', 'SS', '2B', '3B', '1B', 'CF', 'OF') if fits(q, sl))
                need = [sl for sl in ('C', 'SS', 'CF', '2B', '3B', '1B') if have[sl] < 2] or None
            pick = next(p for p in ranked if p not in taken and (not need or any(fits(p, sl) for sl in need)))
            teams[t].append(pick)
            taken.add(pick)
    return teams


def first_choice(team):
    left, out = list(team), {}
    for i, sl in enumerate(SLOTS):
        p = next(q for q in left if fits(q, sl))
        left.remove(p)
        out[i] = p
    return out


def week(team, w, mode):
    """Hitter-games counted and points, for a manager who never changes (set), always changes (active),
    or leaves it to the site: when a first choice sits, his listed backup's game counts (backup)."""
    nine = first_choice(team)
    got = pts = swaps = swap_days = 0
    sat = collections.Counter()
    for i in range(1, 7):                                  # Tuesday to Sunday
        day = (date.fromisoformat(w) + timedelta(days=i)).isoformat()
        out = [i_ for i_, p in nine.items() if day not in hday[p]]
        for i_ in out:
            sat[SLOTS[i_]] += 1
        playing = [p for p in nine.values() if day in hday[p]]
        got += len(playing)
        pts += sum(hday[p][day] for p in playing)
        if mode != 'set' and out:
            bench = [p for p in team if p not in nine.values() and day in hday[p]]
            filled = 0
            for i_ in sorted(out, key=lambda x: SLOTS[x] == 'UT'):
                q = next((b for b in bench if fits(b, SLOTS[i_])), None)
                if q is not None:
                    bench.remove(q)
                    got += 1
                    pts += hday[q][day]
                    filled += 1
            swaps += filled
            swap_days += filled > 0
    return got, pts, swaps, swap_days, sat


print('1. HOW OFTEN A REGULAR IS IN THE LINEUP (2026, hitters who played in 70%+ of the weeks)')
rate, start_rate, by_pos = [], [], collections.defaultdict(list)
for p in ranked:
    mine = sorted(hday[p])
    open_days = set()
    for d in mine:
        open_days |= {x for x in club_days[club_of[(p, d)]] if mine[0] <= x <= mine[-1] and monday(x) == monday(d)}
    if len(open_days) < 60:
        continue
    r_ = len(mine) / len(open_days)
    rate.append(r_)
    start_rate.append(sum(1 for d in mine if pa[p][d] >= 3) / len(open_days))
    for x in elig.get(p, ()) or {'UT only'}:
        by_pos[x].append(r_)
rate.sort()
print(f"   a regular appears in {100 * st.mean(rate):.0f}% of his club's games and gets 3+ plate appearances in {100 * st.mean(start_rate):.0f}%; "
      f"the most-used tenth {100 * rate[int(len(rate) * .9)]:.0f}%, the least-used tenth {100 * rate[int(len(rate) * .1)]:.0f}%")
print('   by position: ' + ', '.join(f"{k} {100 * st.mean(v):.0f}%" for k, v in sorted(by_pos.items(), key=lambda kv: st.mean(kv[1]))))
club_week = [len({d for d in ds if monday(d) == w}) for ds in club_days.values() for w in weeks]
club_week = [c for c in club_week if c]
print(f"   a club plays {st.mean(club_week):.1f} days a week; fewer than six in {100 * sum(c < 6 for c in club_week) / len(club_week):.0f}% of club-weeks (rain, travel, breaks)")

for nh in [int(x) for x in os.environ.get('HITTERS', '14,16,18').split(',')]:
    teams = draft(nh)
    res = {m: [week(t, w, m) for t in teams for w in weeks] for m in ('set', 'active')}
    s_, a_ = res['set'], res['active']
    sat = collections.Counter()
    for r_ in s_:
        sat.update(r_[4])
    holes = [54 - r_[0] for r_ in s_]
    print(f"\n2. A ROSTER OF {nh} HITTERS ({nh - 9} on the bench)")
    print(f"   first-choice nine: {st.mean(r_[0] for r_ in s_):.1f} of 54 spots have a man playing; {st.mean(holes):.1f} empty spots a week, "
          f"{st.mean(holes) / 6:.1f} a day; a full nine on {100 * sum(1 for t in teams for w in weeks for i in range(1, 7) if all((date.fromisoformat(w) + timedelta(days=i)).isoformat() in hday[p] for p in first_choice(t).values())) / (len(s_) * 6):.0f}% of days")
    n_tw = len(s_)
    print('   empty per spot per week: ' + ', '.join(f"{sl} {sat[sl] / n_tw / (2 if sl == 'OF' else 1):.1f}" for sl in ('C', '1B', '2B', 'SS', '3B', 'CF', 'OF', 'UT')))
    print(f"   never touch it:      {st.mean(r_[0] for r_ in s_):.1f} spots filled, {st.mean(r_[1] for r_ in s_) / PER_RUN:.2f} runs a week")
    print(f"   swap in the bench:   {st.mean(r_[0] for r_ in a_):.1f} spots filled, {st.mean(r_[1] for r_ in a_) / PER_RUN:.2f} runs a week; "
          f"{st.mean(r_[2] for r_ in a_):.1f} swaps a week on {st.mean(r_[3] for r_ in a_):.1f} of the six days")
    lost = (st.mean(r_[1] for r_ in a_) - st.mean(r_[1] for r_ in s_)) / PER_RUN
    print(f"   a manager who never looks gives up {lost:.2f} runs a week ({100 * lost * PER_RUN / st.mean(r_[1] for r_ in a_):.0f}% of his hitting)")
