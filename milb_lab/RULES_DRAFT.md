# Minor league game: rules draft 8

For Zach to mark up. Draft 8, 2026-12-14, from his decisions and the simulations in `analysis/`
(`sim8.py` with 16 hitters is the one behind the presentation; the tables below are from the 14-hitter run
and move by a few thousandths; `retro.py` has the comparisons). Nothing here is built. "Open" marks what is undecided.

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

- 28 players: 16 hitters and 12 pitchers, and the split is fixed (Zach, 2026-12-14). A hitter spot
  cannot hold a pitcher, so nobody stacks extra starters on the bench. Any of the 12 pitchers can go in
  a reliever spot.
- No minimum from each level. The level weights do that job, and the three-per-club cap stops stacking.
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
- **A normal claim** is an opening bid of $0, posted for the league to see. If nobody bids within 24
  hours the claimer gets the player free (Zach, 2026-12-14; it was three days). A bid of $1 or more in
  that time turns it into an auction that runs three more days. Every bid is visible. When it closes,
  the claimer has 24 hours to match the highest bid; if he does not, the highest bidder gets the player.
- **A buyout claim** is for when a manager just needs the player. He posts an amount with the claim.
  Nobody else can see it. If nobody bids more than that by the next day, the claim clears then and he
  pays the amount: the price of speed. If somebody does bid more, it becomes a normal three-day
  auction and the claimer keeps his right to match. The posted amount is never shown.
- Money in every open bid, a hidden buyout amount included, counts against the $100 until that
  auction is settled. The site keeps track; a bid a manager cannot cover is refused.

Assumed, say if wrong: the three-a-day limit covers both kinds of claim together; the three days run from the original claim, not from the bid that turned a
buyout into an auction; and a bid at or below a hidden buyout amount simply does not stop it.

## Lineup

- Starters and backups (Zach, 2026-12-14): the manager names nine starters and puts the other hitters
  in a backup order. When a starter is not in his club's starting lineup, the first backup who fits the
  spot and is starting counts instead, with no action from the manager. Lineups reach the feed about an
  hour before first pitch (`check_lineup_timing.py`); the box score settles it afterwards. A Discord
  message says what changed. On 2026 a first-choice nine has 2.8 men sitting a day
  (`analysis/lineup_churn.py`); with backups 49.4 of 54 spots fill.
- Lineups can be changed all week. A player is locked for the day once his game starts. (Zach,
  2026-12-13. The simulations set one lineup a week; scores need re-running with daily changes.)
- Hitters: C, 1B, 2B, SS, 3B, CF, OF, OF and a DH/utility spot that any hitter can fill.
- Positions go by starts: ten starts at a position last season makes a player eligible there, and
  ten starts this season adds a position as the year goes on. A centre fielder can also play OF. OF
  takes ten starts across left, centre and right. Anyone can fill the utility spot, and a player with
  no position at ten starts is utility only.
- Pitchers: five starts a week and three reliever spots that stay in all week. The site counts the
  team's best five starts of the week, and all five count, good or bad. (Claude's pick of the two Zach
  liked; the other, keep or pass on each start the day after with all five used, plays almost the
  same but needs a daily login. Letting a manager skip bad starts was tested and rejected: staffs
  come out alike and hitting decides about 70% of games.) A relief outing of three innings or more
  goes into the same pool of starts.

## A week's score

Both teams start at 0-0. Each team's hitters earn runs; the other team's pitchers take runs off.

    your score = runs your hitters earned - runs their pitchers took off

Shown as whole runs, rounded down, never below zero. Decimals break a tie, so a 0-0 pitching duel
still has a winner.

Pitching cuts both ways: a good week takes runs off the other team and a bad one hands them runs.
Over a season the average staff comes out near zero.

## What hitters earn

What each stat is worth in the dynasty league's 20 categories, in runs (`sim8.py`, 2026-12-14).

| | Runs |
|---|---|
| Hit | +0.072 |
| Each total base | +0.032 |
| Home run, on top of the hit and bases | +0.012 |
| Run scored | +0.042 |
| RBI | +0.038 |
| Walk | +0.034 |
| Stolen base | +0.097 |
| At-bat | -0.010 |
| Strikeout, on top of the at-bat | -0.026 |

The at-bat penalty is half of what the categories imply (Claude's pick, not yet confirmed by Zach). At
the full penalty an average lineup earned 5.9 runs and an average staff took off 1.4, which made
pitching look as if it hardly mattered. At half, lineups earn 7.1 and staffs take off 2.6, with the
same average score. With no penalty it is 8.5 and 3.9, but making an out then costs nothing.

## What pitchers take off

| | Runs |
|---|---|
| Clean inning (three up, three down) | +0.233 |
| Strikeout | +0.072 |
| Out recorded | +0.026 |
| Hit allowed | -0.025 |
| Each total base allowed | -0.021 |
| Walk or hit batter | -0.077 |
| Earned run | -0.095 |
| Home run allowed, on top of the hit, bases and run | -0.114 |

A clean inning is a full inning by one pitcher in which he faces three batters and retires all three:
no hit, walk, hit batter or error (Zach, 2026-12-14). Extra innings do not count. Counted from the
play-by-play of every 2026 game: 30% of full innings are clean this way.

The value of an out is what was searched for so that the score starts at 0-0 with nothing added.
No quality start, no saves or holds, and no point for appearing.

## Level weights

The same performance is worth a little less at a lower level (AAA = 1.00).

| | A | High-A | AA | AAA |
|---|---|---|---|---|
| What a hitter earns (positive stats) | 0.93 | 0.96 | 0.99 | 1.00 |
| A pitcher's strikeout | 0.85 | 0.89 | 0.94 | 1.00 |
| A pitcher's outs and clean innings | 0.89 | 0.92 | 0.95 | 1.00 |
| What a pitcher allows | 1.13x | 1.09x | 1.06x | 1.00x |

These are one third of the step measured when the same player moves up a level. At the full step
(draft 7) Single-A was unplayable: of the best 240 pitchers on 2026 numbers 1% were in Single-A and
69% in AAA. At a third, Single-A has 12-14% of the best 240 hitters and pitchers and AAA about 40%.

## How it played on the 2026 season

Twelve teams of 16 hitters, 8 starters and 4 relievers, drafted on 2025 numbers from players who were
not called up in 2026, three to a club at most, backups stepping in for starters who sit, the best
five starts counted, every pairing every week:

- Average score 4.5: lineups earn 7.1, staffs take off 2.6.
- A shutout in 12% of games; 0-0 in 0.1%; tied at whole runs 11%; decided by under a run 21%.
- Hitting decides 46% of games, pitching 54%.
- About seven starts a week to draw the five from. A poor start in place of an average one costs about
  0.7 runs and flips 14% of games. 18% of counted starts cost the team runs.
- The three reliever spots swing a week by 0.8 runs and decide one game in five. A reliever spot is
  worth about +0.2 runs a week; leaving the spots empty costs 0.5 to 1.0 (`analysis/stacking.py`).
- Hitters fill 49.4 of the 54 lineup spots in a week.

## Rulings (Zach, 2026-12-14)

- **Doubleheaders:** everything counts. All of a hitter's stats on a day go to his line. (Rainouts are
  often made up the next day, so this also settles those.)
- **Promotions:** each game is weighted at the level it was played.
- **Postponed and suspended games:** whatever stats come over from the feed are counted, on the day
  the feed puts them.
- **Stat corrections:** the week ends when Sunday's last game is final. A win is not taken back for a
  later correction. Open: whether a very large correction is an exception, and how large.
- **Standings and playoff tiebreakers:** the FBP rules, unchanged.
- **Relievers:** three reliever spots, held all week, open to any of the 12 pitchers. An outing of
  three innings or more from a reliever spot does not count at all (Zach, 2026-12-14). When such an
  outing counted as a start, carrying 11 or 12 starters was worth 0.4 to 0.6 runs a week, because the
  site then had about ten starts to take its best five from.

## Open

1. The prize.
2. Level weights are a third of the measured step (`analysis/levels2.py`, `sim8.py` with `LEVEL_F`);
   look again after a few weeks of real play.
3. Whether relievers can be swapped daily like hitters, or stay in all week as written.
4. When a hitter locks: at his own game's start (as written) or at the day's first game.


## Why $100

The dynasty league's 2026 prospect auction: 66 players won over 23 weeks for $805 in WizBucks.
48 of the 66 (73%) went for the $10 minimum with no challenge, and the top price was $25. Teams won
between 1 and 15 players; the busiest spent $160, sixteen times the minimum bid, and the average team
spent about seven times the minimum.

Here uncontested claims are free and the minimum contested bid is $1, so $100 is a hundred minimum
bids. That is deliberately roomy, because this budget also buys draft position and covers every
pickup, not a handful of prospects. It is also the usual size for a season-long free-agent budget.
