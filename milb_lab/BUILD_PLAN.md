# Minor league game: build plan

Written 2026-12-13 against `RULES_DRAFT.md` (draft 7 plus the claim limits). Nothing is built. The
rules can still change; this is the order of work and what each piece needs.

## What we already know works

- **Stats source.** The public MLB Stats API carries AAA, AA, High-A and Single-A with the same game
  data as the majors. Audited on 2026 dates (`check_data_source.py`):
  - 61 games a day Tuesday to Sunday, none on Monday.
  - A game's box score is about 0.18 MB and its full play-by-play feed 0.7 MB; each answers in about
    0.2 seconds. The feed itself asks to be polled no more than every 10 seconds.
  - One day's totals from the bulk stats call matched the box scores added up, stat for stat.
  - The box score gives every player's batting-order slot and positions played, so starts by position
    come straight from it. (The bulk fielding call does not work for a single day.)
  - The feed keeps a list of every moment a game changed, and can send only the changes since a
    given moment.
- **Scoring.** Simulated on the real 2026 season (`analysis/sim7.py`).
- **Not known:** how quickly the feed updates during a live game. There are no games in December.
  First check when spring games start.
- **Terms.** The feed carries MLB Advanced Media's copyright line and terms link. Those terms allow
  individual, non-commercial use. A private league site with no money changing hands through it fits
  that reading, but it is not a licence. If the game ever charged entry through the site, look again.

## Decisions needed before building

1. **Player identity: decided (Zach, 2026-12-13).** One player database. Every player in this game
   is a UPID, the same registry as the dynasty league. Of the 5,540 players who appeared at the four
   levels in 2026, 2,481 already have a UPID that carries their MLB id. The other 3,059 go through the
   registry's own path: match by MLB id first, then by name, team and position against the 1,635
   registry records that have no MLB id yet (filling in the id), and only then create a new UPID.
   Anything ambiguous goes to the admin review queue; nothing is matched on name alone. New players
   who appear during the season get a UPID the same way, in the nightly pass.
2. **The stats and weights** (the proposal with the admins).
3. **The prize.**
4. Whether this is built before or alongside the dynasty league's remaining 2027 work (pre-season
   forms, trade portal, draft room, team page). Both want the same weeks before the season.

## Pieces, in build order

Each is its own area with its own tables (prefix `milb_`), behind its own switch, so nothing can touch
the dynasty league.

1. **Stats in.** Schedule and box scores into Postgres. During games, each live game refreshed every
   two to three minutes (about 60 games, a few hundred megabytes a day). A nightly pass re-reads every
   game from the last seven days and replaces what changed, which is how stat corrections arrive.
   Clean innings from the play-by-play feed, once per finished game. Starts by position from box scores.
   *Test:* load all of 2026 and match the bulk season totals already pulled.
2. **Scoring engine.** A player's game line to points (values and level weights in tables, changed
   only by two admins, like league rules). Lineup rules applied: nine hitting spots, five starts, three
   relievers, the three-inning rule. Team hitting minus the other team's pitching, rounded down,
   decimals kept. *Test:* replay 2026 and reproduce the simulation's results.
3. **League core.** Teams, 26-man rosters, the five keepers (tradable, not droppable), position
   eligibility by ten starts, weekly lineups set by Monday, schedule, standings, top-four playoffs.
4. **Draft.** The auction for draft position (from the $100), then the snake draft on a three-minute
   clock. The dynasty league's draft-room engine already does picks, a clock and autopick; this is a
   second draft on it, not a second engine.
5. **Pickups.** One auction per claimed player: the $0 opening bid, the three-day window, the hidden
   buyout that clears the next day, 24 hours to match, three claims a day, one bid a day per auction,
   and every open bid held against the budget. This is new; the dynasty auction is weekly and cannot
   be reused.
6. **Trades.** The dynasty league's trade engine, pointed at this league's rosters and budget.
7. **The site.** Its own menu: Keeper selection, Draft, League (scoreboard, matchup, standings), Team,
   Players, Pickups, Trades. Scores shown as whole runs with the decimals available.
   The matchup page shows everything that feeds the score, in three views of the same lineup lines
   (Zach, 2026-12-14). Points decide the game; the other two are there so a manager can see why.
   - *Stats*: the raw totals for both teams in every stat that counts (R, H, HR, RBI, SB, BB, K, TB,
     AB; outs, clean innings, K, H, TB, BB/HBP, ER, HR allowed), with the familiar rates beside them
     (AVG, OPS, ERA, K/9, H/9, BB/9) for reading only.
   - *Weighted*: the same table after the level weights, so a Single-A homer shows as 0.93 of one.
   - *Runs*: each stat times its run value, summing to hitters earned, pitchers took off, and the score.
   **What it would take** (Zach, 2026-12-14). Categories tell a manager "two more hits and I take the
   category"; a run total does not. The matchup page therefore says, for the team that is behind:
   - the gap in runs, to two decimals;
   - what is left: his hitter-games still to play, his starts still to come, and the other side's, with
     what that many games and starts are usually worth (from the season so far);
   - the gap in plain stats: about how many singles, or one home run plus so many hits, or a start of a
     given line, would close it;
   - the nearest thing: the single stat where the two teams are closest in runs, and the swing.
   It is arithmetic on the run values and the weights already stored for the week.
   The same three views per player on the team page. The engine must therefore keep each lineup line's
   raw stats, its level, and the weights and run values in force that week, not only the total.

8. **Dress rehearsal.** A replayed week of 2026 run end to end with the admins as managers.

## Rough size

Pieces 1 and 2 are the heart of it and are the same two things the dynasty league still lacks (a live
stats connection and a scoring engine), so they pay twice. Pieces 3, 5 and 7 are the bulk of the new
work. Minor league seasons start in the first days of April; keeper selection and the draft need to be
ready about three weeks before that.
