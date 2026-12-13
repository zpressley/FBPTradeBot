# Minor league fantasy: analysis lab

Exploration for a minor league fantasy game that would run on the website outside the dynasty
league (Zach, 2026-12-13). Nothing here touches the dynasty league's data or database.

`pull_stats.py` reads the public MLB Stats API, which carries every affiliated minor league
(AAA, AA, High-A, Single-A) with the same live game data as the majors. It saves player lines to
`out/` as gzipped JSON lines; the workflow "MiLB stats pull" saves them to the `milb-data` branch
so the main branch stays small.

## Analysis so far (`analysis/`)

Get the data with `git fetch origin milb-data && git archive FETCH_HEAD milb_data | tar -x`, then run
any script with `MILB_DATA=milb_data` (needs numpy for `levels.py`).

- `levels.py`: run environment by level, the run value of each event, and how the same player's
  numbers change between adjacent levels in one season.
- `sim.py`: first pass. Twelve teams drafted on 2025, playing the real 2026 weeks, pitching scored on
  all innings. Showed pitching was mostly noise week to week.
- `sim2.py`: Zach's model (2026-12-13). Hitting and pitching in bases, four bases to a run, scores in
  quarter runs; pitching is seven starts a week plus two relievers, a relief outing of three innings
  or more counting as a start.

- `levels2.py`: level weights corrected for the hot streak that gets a player promoted. Each step up
  costs a hitter 5 to 12% of his bases per plate appearance from A to High-A and High-A to AA, and
  0 to 5% from AA to AAA. A pitcher allows 6 to 16% more bases at each of the first two steps and
  14 to 22% more from AA to AAA, and loses 12 to 19% of his strikeouts at every step. The low end
  of each range is the corrected figure and the high end is as measured; the correction pulls
  promoted players toward the league average, which is a little too far, so the truth is between.

The weights used in `sim.py` and `sim2.py` were set before `levels2.py` at half the first measured
gap; they land close to the middle of those ranges.

## Decided by Zach, 2026-12-13

- Weekly head-to-head, Tuesday to Sunday (nobody plays on Monday).
- AAA, AA, High-A and Single-A only. No rookie or complex leagues for now.
- No call-up rule needed: the game is for a lockout year.
- Scores are in quarter runs: four bases make a run, so 3.75 reads as "3, runner on third".
- Score shown as "my offense against your pitching".
- Pitching: five starts a week and two reliever slots. A relief outing of three innings or more counts
  as a start, and is not counted once the five are used.
- No days-as-innings display.

With five starts and ten starters drafted on last year's numbers, a team filled 4.0 to 4.3 of its five
starts a week and all five in 51 to 61% of weeks, before any in-season pickups.

## Hitters against pitchers on the 20 categories (`analysis/sim3.py`)

Zach, 2026-12-13: point values come from the dynasty league's 20 categories (what one of each stat is
worth there, fitted on its 2024-2026 matchups), quality starts included. Each team's hitters earn runs
and the other team's pitchers take them off the board; decimals decide a tie.

Applied as they are, those values make the average minor league start negative (starts are 4.2
innings and the values were tuned on major league starts), so the script's last section gives every
start a fixed credit for taking the ball and sizes pitching to swing a game as much as hitting does.

## Clean innings instead of quality starts (`analysis/sim5.py`)

Zach, 2026-12-13: no quality start; a pitcher earns points for each clean inning (a full inning with
no run). The pulled data has outing totals only, so clean innings are estimated from outs and runs;
the exact count needs the inning-by-inning game feed. `sim4.py` is the earlier comparison that still
had the quality start.

## The clean-inning estimate holds up (`check_clean_innings.py`)

Checked against 505 real 2026 games read inning by inning (3,847 pitching lines): starters average
2.93 real clean innings an outing against 2.97 estimated, relievers 0.94 against 1.02. The estimate
is exact for 64% of starts and within one inning for 96%. It is a little generous at two runs
allowed and too harsh at five or more, which roughly cancel. Live scoring would count them exactly.

Settled after that (Zach, 2026-12-13): 0.40 points per clean inning, no quality start, and the
scale set so about one game in eight has a shutout. See `RULES_DRAFT.md`.

## Draft 2 numbers (`analysis/sim6.py`)

Zach's lineup (C, 1B, 2B, SS, 3B, CF, OF, OF, utility), 25-man rosters, and a score that starts 0-0.

- Why lineups were hard to fill in the earlier runs: call-ups. Of the 168 best hitters by 2025
  numbers, 99 played in the majors in 2026. Drafting only from players who stayed in the minors (run
  with `POOL=stayed`, the default; `POOL=all` for everyone) fills 8.7 of 9 spots and 4.9 of 5 starts.
- Taking the head start off the scoreboard by re-scaling alone left pitching worth almost nothing. It
  comes off cleanly when pitching points average near zero: 0.25 a clean inning and no point for
  appearing.

## Relievers (`analysis/sim7.py`)

Tested ways to make the reliever spots count for more: saves, holds and blown saves; inherited
runners stranded or let in; a relief-only appearance point; a doubled clean inning for relievers; and
a third reliever spot (`RP_SLOTS=3`). Categories with a matching penalty (saves with blown saves,
stranded with let in) and a third spot add weight without bringing back the head start. A flat
appearance point or a bigger clean inning brings it back.
