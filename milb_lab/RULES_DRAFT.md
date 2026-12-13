# Minor league game: rules draft 6

For Zach to mark up. Draft 6, 2026-12-13, from his decisions and the simulations in `analysis/`
(`sim7.py` with `RP_SLOTS=3` is the one behind these numbers). Nothing here is built. "Open" marks what is undecided.

## The league

- Runs on the website, outside the dynasty league, under its own menu. It changes nobody's dynasty
  roster or ownership, and nothing carries over from one year to the next.
- Players: everyone in AAA, AA, High-A and Single-A. No rookie or complex leagues.
- Site order: Keeper selection, then Draft, then League.
- Weekly head-to-head. Games are Tuesday to Sunday; Monday is for setting lineups.
- Playoffs: the top four teams, two weeks, taken off the end of the regular season (2026 would have
  been 21 weeks and 2 of playoffs).
- A prize for winning. **Open:** what it is.
- No call-up rule: it is for a lockout year.

## Rosters

- 26 players.
- Keepers: each manager picks five from his dynasty minor league roster. A keeper cannot be dropped.
  He can be traded.
- Everyone else comes from a full redraft. It is a snake draft with a three-minute clock. Draft
  position is settled by an auction, paid from the same $100.
- Trades work as they do in the dynasty league.
- Budget: $100 a team for the season, for this league only. It has nothing to do with WizBucks. It
  pays for draft position and for every contested pickup.
- Every pickup goes through the auction; there are no separate waivers. Claiming a free agent is an
  opening bid of $0. If nobody else bids, the claim is free. If someone does, it becomes an auction
  under the usual rules, and the manager who claimed first can match the top bid to keep the player.
- **Proposed, not yet confirmed:** auctions run one player at a time. A claim opens a three-day
  window on that player. Anyone may bid during it. When it closes the claimer may match the highest
  bid; if he does not, the highest bidder gets the player. Bids are in whole dollars, $1 minimum.
- **Proposed (Zach, 2026-12-13): the buyout.** For when a manager just needs the player. He posts an
  amount with the claim. If nobody bids more than that by the next day, the claim clears then, two days
  sooner than a normal one. It also stops another team bidding only to make a team in need pay more:
  to interfere, they have to beat the posted amount. **Open:** whether the claimer pays the posted
  amount when nobody tops it, and what happens when somebody does.

## Lineup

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
| Clean inning (a full inning, no run) | +0.130 |
| Strikeout | +0.066 |
| Out recorded | +0.009 |
| Hit allowed | -0.023 |
| Each total base allowed | -0.019 |
| Walk or hit batter | -0.070 |
| Earned run | -0.086 |
| Home run allowed, on top of the hit, bases and run | -0.103 |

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

- Average score 4.5. A shutout in about one game in eight. 0-0 in about one game in 200.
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
2. Rolling auctions (above): confirm, and settle the details. Does a claim name the player to drop?
   How long does the claimer have to match? Are bids visible while the window is open? Does money
   in an open bid count as spent until it resolves?
3. The run values above were fitted before positions went by starts. Fuller lineups lift the average
   score from 4.5 to about 4.7, so the values get one last re-fit once the rules are settled.
4. Level weights are the middle of a measured range (`analysis/levels2.py`); look again after a few
   weeks of real play.

## Why $100

The dynasty league's 2026 prospect auction: 66 players won over 23 weeks for $805 in WizBucks.
48 of the 66 (73%) went for the $10 minimum with no challenge, and the top price was $25. Teams won
between 1 and 15 players; the busiest spent $160, sixteen times the minimum bid, and the average team
spent about seven times the minimum.

Here uncontested claims are free and the minimum contested bid is $1, so $100 is a hundred minimum
bids. That is deliberately roomy, because this budget also buys draft position and covers every
pickup, not a handful of prospects. It is also the usual size for a season-long free-agent budget.
