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

Level weights in the simulations are half the measured gap between levels, because promoted players
were picked for being hot and some of the drop is them cooling off. Provisional.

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
