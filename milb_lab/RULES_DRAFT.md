# Minor league game: rules draft 7

For Zach to mark up. Draft 7, 2026-12-13, from his decisions and the simulations in `analysis/`
(`sim7.py` with `RP_SLOTS=3` is the one behind these numbers). Nothing here is built. "Open" marks what is undecided.

## The league

- Runs on the website, outside the dynasty league, under its own menu. It changes nobody's dynasty
  roster or ownership, and nothing carries over from one year to the next.
- Players: everyone in AAA, AA, High-A and Single-A. No rookie or complex leagues.
- Site order: Keeper selection, then Draft, then League.
- Weekly head-to-head. The minor leagues play Tuesday to Sunday and schedule nothing on Monday
  (their off day, not a league rule). A Monday game that is played counts.
- Playoffs: the top four teams, two weeks, taken off the end of the regular season (2026 would have
  been 21 weeks and 2 of playoffs).
- A prize for winning. **Open:** what it is.
- No call-up rule: it is for a lockout year.

## Rosters

- 26 players.
- No more than three players from the same minor league club (Zach, 2026-12-14, from Kyle's charter).
- Keepers: each manager picks five from his dynasty minor league roster. A keeper cannot be dropped.
  He can be traded.
- Everyone else comes from a full redraft. It is a snake draft with a three-minute clock. Draft
  position is settled by an auction, paid from the same $100.
- Trades work as they do in the dynasty league.
- Budget: $100 a team for the season, for this league only. It has nothing to do with WizBucks. It
  pays for draft position and for every contested pickup. Bids are whole dollars.

## Pickups

Every pickup goes through an auction on that one player; there are no separate waivers.

- **A claim** names the player wanted and the player to drop. A keeper cannot be the drop.
- Up to three claims a day per team, normal or buyout. A team may bid on another team's claim once a
  day per auction. A day is the calendar day in Eastern time.
- **A normal claim** is an opening bid of $0. It opens a three-day window. Anyone may bid, $1 or more,
  and every bid is visible. If nobody bids, the claimer gets the player free. If somebody does, the
  claimer has 24 hours after the window closes to match the highest bid; if he does not, the highest
  bidder gets the player.
- **A buyout claim** is for when a manager just needs the player. He posts an amount with the claim.
  Nobody else can see it. If nobody bids more than that by the next day, the claim clears then and he
  pays the amount: the price of speed. If somebody does bid more, it becomes a normal three-day
  auction and the claimer keeps his right to match. The posted amount is never shown.
- Money in every open bid, a hidden buyout amount included, counts against the $100 until that
  auction is settled. The site keeps track; a bid a manager cannot cover is refused.

Assumed, say if wrong: the three-a-day limit covers both kinds of claim together; the three days run from the original claim, not from the bid that turned a
buyout into an auction; and a bid at or below a hidden buyout amount simply does not stop it.

## Lineup

- Lineups can be changed all week. A player is locked for the day once his game starts. (Zach,
  2026-12-13. The simulations set one lineup a week; scores need re-running with daily changes.)
- Hitters: C, 1B, 2B, SS, 3B, CF, OF, OF and a DH/utility spot that any hitter can fill.
- Positions go by starts: ten starts at a position last season makes a player eligible there, and
  ten starts this season adds a position as the year goes on. A centre fielder can also play OF. OF
  takes ten starts across left, centre and right. Anyone can fill the utility spot, and a player with
  no position at ten starts is utility only.
- Pitchers: five starts a week, chosen by the manager, and three reliever spots that stay in all week.
  A relief outing of three innings or more counts as a start, and does not count once the five are used.

## A week's score

Both teams start at 0-0. Each team's hitters earn runs; the other team's pitchers take runs off.

    your score = runs your hitters earned - runs their pitchers took off

Shown as whole runs, rounded down, never below zero. Decimals break a tie, so a 0-0 pitching duel
still has a winner.

Pitching cuts both ways: a good week takes runs off the other team and a bad one hands them runs.
Over a season the average staff comes out near zero.

## What hitters earn

What each stat is worth in the dynasty league's 20 categories, in runs.

| | Runs |
|---|---|
| Hit | +0.084 |
| Each total base | +0.037 |
| Home run, on top of the hit and bases | +0.014 |
| Run scored | +0.049 |
| RBI | +0.044 |
| Walk | +0.039 |
| Stolen base | +0.113 |
| At-bat | -0.024 |
| Strikeout, on top of the at-bat | -0.030 |

Put together: a single is about +0.10, a double +0.13, a solo home run about +0.31, a steal a little
more than a single, a walk less than half a single, a strikeout about -0.05.

## What pitchers take off

| | Runs |
|---|---|
| Clean inning (see note) | +0.135 |
| Strikeout | +0.063 |
| Out recorded | +0.009 |
| Hit allowed | -0.022 |
| Each total base allowed | -0.018 |
| Walk or hit batter | -0.067 |
| Earned run | -0.083 |
| Home run allowed, on top of the hit, bases and run | -0.100 |

Clean inning: changed by Zach, 2026-12-14, to three up, three down: a full inning with no hit, walk or
hit batter. The +0.135 was fitted to the old meaning (no run scored) and has to be re-fitted; the strict
kind is rarer and cannot be estimated from a box score, so it needs the play-by-play for the season.

No quality start, no saves or holds, and no point for appearing. Relievers score on the same things
as starters. (Those two, and a higher clean-inning value, were what
made a head start on the scoreboard necessary. With these values the score starts at 0-0.)

## Level weights

The same performance is worth less at a lower level (AAA = 1.00).

| | A | High-A | AA | AAA |
|---|---|---|---|---|
| What a hitter earns (positive stats) | 0.81 | 0.89 | 0.98 | 1.00 |
| A pitcher's strikeout | 0.61 | 0.71 | 0.83 | 1.00 |
| A pitcher's outs and clean innings | 0.69 | 0.77 | 0.85 | 1.00 |
| What a pitcher allows | 1.44x | 1.30x | 1.18x | 1.00x |

## How it played on the 2026 season

Twelve teams of 14 hitters, 8 starters and 4 relievers, drafted on 2025 numbers from players who were
not called up in 2026 (the nearest thing to a lockout), every pairing every week:

- Average score about 4.4. A shutout in about one game in eight. 0-0 in about one game in 300.
- Tied at whole runs, decided by decimals: about one game in eight.
- Decided by less than a run: about one game in four.
- Hitting and pitching each decide about half the games.
- A poor start in place of an average one costs about 0.9 runs and flips about one game in five.
- The three relievers swing a week by about two-thirds of a run and decide about one game in six.
- Lineups: 8.8 of the 9 hitting spots and 4.9 of the 5 starts filled in an average week. Of the 1,232
  hitters in that pool, 563 were eligible at two or more positions and 218 were utility only. By
  position: C 191, 1B 202, 2B 259, SS 214, 3B 258, CF 213, OF 422.

## Open

1. The prize.
2. Level weights are the middle of a measured range (`analysis/levels2.py`); look again after a few
   weeks of real play.

The run values were re-fitted for the settled rules (positions by starts, three relievers): a clean
inning is 0.27 points before conversion to runs, and the score starts 0-0 with no adjustment.

## Why $100

The dynasty league's 2026 prospect auction: 66 players won over 23 weeks for $805 in WizBucks.
48 of the 66 (73%) went for the $10 minimum with no challenge, and the top price was $25. Teams won
between 1 and 15 players; the busiest spent $160, sixteen times the minimum bid, and the average team
spent about seven times the minimum.

Here uncontested claims are free and the minimum contested bid is $1, so $100 is a hundred minimum
bids. That is deliberately roomy, because this budget also buys draft position and covers every
pickup, not a handful of prospects. It is also the usual size for a season-long free-agent budget.
