# Minor league game: rules draft 1

For Zach to mark up. Written 2026-12-13 from his decisions and the simulations in `analysis/`.
Nothing here is built. "Open" marks what he has not decided.

## The league

- Runs on the website, outside the dynasty league. It changes nobody's dynasty roster or ownership.
- Players: everyone in AAA, AA, High-A and Single-A. No rookie or complex leagues.
- Each manager may keep five of his dynasty minor leaguers. Everyone else goes into a full redraft.
- Order on the site: Keeper selection, then Draft, then League. Trades, an auction and waivers run
  during the season.
- Weekly head-to-head. Games are Tuesday to Sunday; Monday is for setting lineups.
- No call-up rule: it is for a lockout year.

## A week's score

Each team's hitters earn runs. The other team's pitchers take runs off the board.

    your score = runs your hitters earned - runs their pitchers took off

Shown as whole runs, rounded down, never below zero. The decimals break a tie, so a 0-0 pitching duel
still has a winner. Tuned on the 2026 season: the average score is 4.5, about one game in eight has a
shutout, and about one in nine is tied at whole runs and goes to the decimals.

## What hitters earn

Values are what each stat is worth in the dynasty league's 20 categories, converted to runs.

| | Runs |
|---|---|
| Hit | +0.065 |
| Each total base | +0.029 |
| Home run, on top of the hit and bases | +0.011 |
| Run scored | +0.038 |
| RBI | +0.034 |
| Walk | +0.031 |
| Stolen base | +0.088 |
| At-bat | -0.019 |
| Strikeout, on top of the at-bat | -0.023 |

Put together: a single is about +0.075, a double +0.10, a solo home run about a quarter of a run, a
steal a little more than a single, a walk less than half a single, a strikeout about -0.04.

## What pitchers take off

| | Runs |
|---|---|
| Clean inning (a full inning, no run) | +0.204 |
| Strikeout | +0.064 |
| Appearance | +0.077 |
| Out recorded | +0.009 |
| Hit allowed | -0.022 |
| Each total base allowed | -0.018 |
| Walk or hit batter | -0.068 |
| Earned run | -0.084 |
| Home run allowed, on top of the hit, bases and run | -0.101 |

No quality start. A bad start takes runs off your own side of the ledger: about a quarter of starts
score below zero, and swapping an average start for a poor one costs about a run.

## Level weights

The same performance is worth less at a lower level (AAA = 1.00).

| | A | High-A | AA | AAA |
|---|---|---|---|---|
| What a hitter earns (positive stats) | 0.81 | 0.89 | 0.98 | 1.00 |
| A pitcher's strikeout | 0.61 | 0.71 | 0.83 | 1.00 |
| A pitcher's outs and clean innings | 0.69 | 0.77 | 0.85 | 1.00 |
| What a pitcher allows | 1.44x | 1.30x | 1.18x | 1.00x |

## Lineups

- Pitching: five starts a week, chosen by the manager, and two reliever slots that stay in all week.
  A relief outing of three innings or more counts as a start, and does not count once the five are used.
- Hitting: nine hitters. **Open:** by position, or any nine?
- **Open:** roster size. The simulation needed about 20 hitters and 10 starters to field a full
  lineup most weeks, because minor league rosters churn.

## Open

1. Every team starts the week with 1.35 runs already on the board. It is a scaling constant: it
   changes no result, but it is odd on a scoreboard. It can be removed by re-scaling, or kept and
   shown as nothing.
2. Lineup positions and roster size (above).
3. How the five keepers and the redraft work: draft order, rounds, clock.
4. Waivers, trades and the auction: the dynasty league's rules, or simpler ones.
5. Playoffs: how many teams, how many weeks.
6. Level weights are the middle of a measured range (`analysis/levels2.py`); they should be looked at
   again after a few weeks of real play.
