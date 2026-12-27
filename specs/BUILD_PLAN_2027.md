# 2027 rebuild: build plan and status

Written 2026-11-03 from the specs in this directory. Status is kept here, not in the specs (the specs are the source of truth for *what*; this file tracks *where we are*). Flag anything wrong to Zach.

## Where things stand

| Spec | Status | What exists | What's left |
|---|---|---|---|
| 03a Top 100 snapshot | Done. `data/pipeline_snapshots/2026-11-01.json` is the official list (100 rows, 100 MLB IDs, 89 matched to UPIDs, scraped 2026-11-03 since the Nov 1 run had 96 rows and no IDs; `scraped_at` and the override reason are inside the file) | scraper (rankings table, MLB IDs, UPID match by ID then name+org then unique name), `scripts/bc_retention_report.py`, workflow inputs, unit tests, `scripts/output/bc_retention_2026-11-01.*` | Zach: spot-check 5 names, add the 11 unmatched prospects (this year's draft class plus a duplicate Brady Ebel row) to `combined_players.json` if any is owned, post the Discord block. Retention result: 49 retained, 25 must repurchase, 18 already graduated. |
| 01 Neon foundation | Built and verified on a local Postgres 16 | `db/migrations/0001_init.sql`, `scripts/db/{migrate,import_json,import_history,reconcile}.py`, `db/README.md`, `tests/db`, daily workflow step | Neon project **HUB 3.0** (`nameless-tooth-55559042`) exists with every migration applied and the JSON mirror imported; `reconcile.py --seed 1` passes 7/7 on branch `production` (see `db/README.md`). Still open: confirm the `DATABASE_URL` / `DATABASE_URL_DIRECT` repo secrets are set and that the daily run passes 3 days in a row. |
| 03 Rosters, contracts, WizBucks | Database layer built, reviewed and hardened; tests 1-12 plus hardening tests pass | migration `0003` (live ledger with append-only trigger, sign-by-kind check and a deferred no-overdraw trigger; rules tables; contracts; `league_windows` gating KAP/PAD/BC-finalization actions), `league/actions.py`, `scripts/db/cutover_contracts.py` (resolutions file, no guessing), `tests/league` | All six "Automatic jobs" built behind `FBP_LEAGUE_DB` (default off): nightly `prospect_status` refresh from the MLB Stats API, debut watch, graduation alerts plus forced All-Star-break graduations, phase close, installments and the nightly roster check into a new admin queue (migration `0008`, `league/jobs.py`, `commands/league_jobs.py`, 16 dispatcher tests + 21 database tests). Left: the team page, the API/Discord surfaces for the queue, and the cutover itself. Cutover Dec 15 needs Zach's resolutions file for every contract conflict and the 12 opening balances (`--confirm-balances`). Needs Zach: the APA/PTDA installment dates, the PAD/KAP credit trigger, the per-night roster-violation escalation and the MLB rookie limits in `0008`. |
| 02 Auction portal | Rules and service built; service tests 1-7 pass against a local Postgres | migration `0002`, `auction/rules.py`, `auction/service.py`, tests | Done behind `FBP_AUCTION_DB` (default off): read-only `GET /api/auction/current`, `X-FBP-Team` as the only team identity, admin routes checking `teams.role`, and `auction_tick` calling `resolve_week` + `mark_announced` (`tests/api`, 21 tests). Left: the Worker forwarding `X-FBP-Team`, `js/auction.js` reading the API, the Discord cog calling the service, deleting `auction_manager.py` / `resolve-auction.yml` at go-live, and a mock week on a Neon branch in early March. Needs Zach: the 2027 bid-priority source and the affordability drop order. |
| 05 Trade portal | Database layer built; spec tests 1-13 pass | migration `0005` (trades_live, parties, items, comments, T27-0001 ids), `trades/service.py` (one `validate()` for build/send/accept/approve, impact panel, counter/comment/withdraw/expire, idempotent `approve()` in one transaction, manual entry, void), `scripts/db/cutover_trades.py` (reshapes the 95 imported 2026 trades), `tests/trades` | FastAPI routes with real admin checks, Worker `dev_token` bypass removed, new phone-first builder and inbox UI, admin queue, Discord DMs from the outbox. Live by the KAP trade window (~Feb 17). |
| 04 Draft room | Database layer built; simulator runs both 2027 drafts with zero stalls | migration `0004` (drafts, draft_slots, draft_picks_live, clock, forklift, boards, rankings, overrides, notifications outbox, events, add requests, `draft_pool()` function), `draft/service.py` (make_pick / make_picks, autopick, undo/swap/void with makeup picks, clock_tick with the restart rule, search with unaccent + pg_trgm, speed awards), `scripts/draft/simulate.py`, `tests/draft` | Bot clock-runner loop calling `clock_tick` every second, notification sender, Discord DMs, admin ranking upload page, website draft room, pool-check week. Ready to test Jan 15. |
| 07 Team page, lineups | Database layer built; spec tests 1-11 pass | migration `0007` (slot types, position eligibility, lineups with versions and locks, mlb_games, mlb_roster_status, league_settings), `lineups/service.py`, `lineups/mlb_api.py` (never run live from here), `tests/lineups` | Scheduler jobs (carryover at midnight ET, game locks, eligibility and roster-status refresh from the Stats API), team page UI, switch `league.actions.roster_violations` to read `position_eligibility`. Feb 28. |
| 06 Preseason ops (PAD/KAP/APA) | Spec not written | | Needs a spec first. Several Spec 03 actions (`buy_draft_slot`, `keep_player`, `il_tag`, `reduce_a_tier`) are the building blocks. |
| 08 Scoring engine | Spec not written | | Needs a spec first. Spec 07's `lineups` and `mlb_games` tables are its input. |

## Order of work from here

1. **Finish 03a**: the two workflow runs above, then post the retention report in Discord.
2. **Neon live for 01** (Zach, ~10 minutes, see `db/README.md`): project `fbp`, branches `main` + `dev`, role `fbp_app`, both connection strings as repo secrets. The daily workflow does the rest. Nothing in the bot or website reads the database yet, so this is zero-risk.
3. **03 to the point of cutover readiness** (Nov 30): actions and tests passing, cutover script producing a clean conflict list, then wire the bot and API to the actions behind a feature flag so the JSON path stays the default until Dec 15.
4. **02 service + routes** (Dec 20), tested on a Neon branch with the local tests moved to run against it.
5. **05, 04, 07** in that order through January and February, each on its own worktree + Neon branch per `db/README.md`.

## How each spec gets built

Per `specs/README.md`: one worktree and one Neon branch per area, plan mapped to the spec's numbered tests, build, run the tests, PR, check against the acceptance criteria. Smaller well-bounded pieces (pure rule ports, loaders, report scripts) go to cheaper models in parallel; schema and transaction design stay with the lead.

## Decisions made while building 01 (report, not rules)

These are implementation choices where the data did not match the spec. None change league rules.

- **`players.mlb_id` is not unique** in v1. `combined_players.json` has 61 duplicated MLB IDs (one is Ohtani's two rows, the rest look like duplicate player stubs). Reconcile lists them. Add the unique constraint once they are cleaned.
- **`wb_ledger` txn ids**: 13 rows have no id and 3 ids are duplicated. Missing ids are generated (`gen_<sha1>`), duplicates get a `#n` suffix, and the original is kept in `source_txn_id`. Reported on every run.
- **`FBP_Team` is `null` on 30 rows**, not the string `"None"` the spec describes. Treated as blank and reported as `fbp_team_none`.
- **manager vs FBP_Team**: with the `Jeppie Torrs -> JEP` alias, Arroyo and Bradfield agree. The two real disagreements are Michael Brantley and Wander Franco (`manager = PLAY`, a 2024 team, `FBP_Team` blank). Both import with `team_abbr` null; reconcile prints their latest player events as evidence.
- **Historical teams** from `team_mappings_<year>.json` are inserted into `teams` with `active = false` so historical rosters and standings can reference them. Where the mapping file's abbreviation collides (`THE ` names two 2015/2016 teams) an abbreviation is synthesized from the name and flagged. 67 owner names in `transactions_history.json` match no mapping file; they stay as `owner_raw` with `owner_abbr` null.
- **2025 Yahoo roster key `I'LL`** was paired with JEP as the only unclaimed mapping team. Flagged as `history_roster_key`; Zach should confirm.
- **`data/historical/2025/top100_prospects.json`** has no distinct commit date, so it is stored as `2025-12-31` and flagged.
- The Nov 1 2025 CSV row for **Leo De Vries** did not match a UPID by name (likely an accent or spelling difference); the row is imported with `upid` null and flagged.

## Open items for Zach

1. Neon project + secrets (step 2 above).
2. Run the scraper workflow twice as described under 03a, spot-check 5 names, post the retention report.
3. Confirm the Nov 1 list governs even after MLB's January re-rank (Spec 03a open question).
4. Confirm the `I'LL -> JEP` pairing and whether the 61 duplicate MLB IDs should be cleaned in `combined_players.json` before cutover.
5. Spec 03 cutover inputs on Dec 15: the contract conflict list and the 12 opening balances.

Rule questions raised by the Spec 03 / Spec 02 code review (the code does the simplest reading; none of these were guessed silently):

6. **Season-boundary rollover.** The Constitution says "up to $25 per installment from the prior season (max $75)". The current `wb_rollover_caps` rows cap the whole carried balance at $25 into each of PAD, KAP and APA, which cannot express "per installment". How should leftover money be attributed to installments?
7. **DC to PC after an MLB debut.** `upgrade_prospect` allows DC to PC for $5 at any time; after a debut the same move is the $15 debut fee. Should the $5 upgrade be refused once `mlb_debut` is set?
8. **Auction affordability drop order.** When several teams are over budget at resolution, the code handles the worst-standings team first and drops its latest win (the OB's time for OB wins, the winning CB's time for CB wins). Confirm, since it can change who wins.
9. **Auction Friday 9pm to Saturday midnight.** The spec's phase table has no phase there; the code treats it as closed (no bids).
10. **Auction win contract.** Spec 02 says tier `P`; Spec 03 says auction wins are PC prospect contracts. The code opens a PC prospect contract.
11. **Two-way players** (one contract, two roster spots) are not modelled yet; `classify()` counts a two-way player as a pitcher.
12. **IL and NA at cutover.** The mirror has no slot data, so every keeper starts `active` and every prospect `farm`; IL/NA get set by hand after cutover.
13. **Fastest-drafter tie rounding.** Ties split the combined prize in whole dollars and the remainder goes unpaid (two tied for 6th get $2 each, $1 unpaid). Confirm or pick a rule.
14. **Trade "bought into round N"** is read as: a keeper-draft slot in that round with `original_team = team` and no skip reason, so a team that traded its own pick away is still bought in. Confirm.
15. **Trades of IL/NA players** do not move the roster slot, so a trade can push the receiving team past the IL (5) or NA (2) cap. Spec 03 should say what happens.
16. **Test drafts on Neon:** the database cannot know which branch it is on. `league_settings` row `branch = 'test'` (SQL in `db/README.md`) is what lets `is_test` drafts and the simulator run; never set it on `main`.
17. **2026 big boards** import into the 2027 prospect draft as "Any pick" lists (`draft.service.import_boards_from_app_state`); confirm that is the intended home.
19. **Trade offers and promised WizBucks.** Sending an offer is blocked when the WB it gives, plus WB already promised in the team's other pending or accepted offers, exceeds the balance. The spec only says "within balance"; decide whether this should warn instead.
20. **Trade deadline instant.** A window's `closes_at` is the exact cut-off; a window meant to allow 11:59 PM must close at 00:00 ET the next day. The findings' "KAP trade window closes 3 days before the keeper deadline" rule is not implemented; it is just a `closes_at` the admin sets.
21. **Imported 2026 trades** show in history but can't be voided or previewed in full (their picks and money predate the live tables). Who approved 11 of the 63 is recorded as 'ADMIN' (the old data said "zpressley", "ADMIN" or "ADMIN_BACKFILL"); say if "zpressley" should become WIZ.
22. **Auction prospects owned since bidding** (signed, traded, drafted) are recorded as unsold at resolution instead of passed to the next bidder. Confirm.
23. **Auction calendar:** `calendar["start"]` must be the Monday of the pre-season auction week, not Opening Day.
18. **Cutover order for the draft rename:** `scripts/db/cutover_draft_rename.sql` renames the mirror and the live picks table; the daily import's `draft_picks` reload and one table name in `trades/service.py` must change in the same step.

## Answers, 2026-11-28

From Zach, and from reading the open items above against the Constitution. Numbers are the items above.

Settled by the Constitution, code already right: **9** (challenge bids end Friday 9pm and the OB match is "on Saturday", Art. V s04.2), **10** (auction wins get a Purchased Contract, Art. III s03.3; Spec 02's "tier `P`" wording is stale), **14** (a buy-in is a one-time entry fee, Art. IV s05.6.3.1), **22** (contracted prospects are protected from the Auction Portal, Art. III s01.5).

- **7. Zach: the Constitution is wrong here.** Purchasing a debuted DC is a $5 increase, the same DC-to-PC step as before a debut, not $15. `0010_debut_fee.sql` sets `wb_prices.debut_fee` to 5; the 7-day window and the void for missing it are unchanged. **Spec 03 still says $15** (the prices seed, the `pay_debut_fee` row and test 7), and so does Art. III s02.3. Zach to edit both.
- **11. Built** as migration `0009_two_way.sql`; see `db/README.md`. Zach confirmed both readings in it: "optioned" is a roster slot that does not count toward the 26, and adding one half as a free agent uses an option on the other.
- **6. Built** as migration `0011_season_rollover.sql`; see `db/README.md`. Managers declare up to $25 into each of PAD, KAP and APA before PAD opens (Art. I s02.2, Art. IV s02.3.1). Zach to confirm the default: a team that declares nothing carries the most the caps allow, PAD first, instead of forfeiting everything.
- **20.** Zach: no automatic rule; give the admins a calendar in the website's admin section. Not built. It needs the calendar in the database (today the dates are split between `config/season_dates.json`, `league_windows` and nowhere at all for the APA and PTDA installments) and a page in fbp-hub.
- **13.** Dropped for now. Zach: it is a thought, not a rule.
- **19.** Stays a block. Zach: no speculative trades, you can't send out more than you have.
- **21.** "zpressley" is Zach, and his team is WAR. WIZ is Kyle, the commissioner. Never map zpressley to WIZ. The import keeps those approvals as `ADMIN`, which is still accurate.
- **15, and roster penalties.** Zach: live rosters must always follow the rules. An add or a trade that would break a roster rule does not complete, so roster penalties should not exist. The rules themselves have to be editable in admin settings, and a change has to be loud and not something an admin can change and change back midseason. **Not built, because it contradicts two specs:** Spec 05 says roster limits warn and do not block (its rules table and test 6), and Spec 03 has the nightly violation queue with a pre-filled penalty (migration `0008`). Free-agent adds, activations and the IL and NA maximums already block; `transfer` moves a traded player with no roster check at all. Zach to change the specs before this is built. On the rule settings, Zach added: a change needs a second admin, and it shows as a banner on every manager page.
- **17.** Zach: start with blank draft boards. `import_boards_from_app_state` is removed. **Spec 04 still says** "Existing boards import as 'Any pick'"; Zach to edit.
- **12.** Explained to Zach; his call.

Found while building:

- `scripts/db/reconcile.py` had a backslash inside an f-string expression, a syntax error before Python 3.12. The workflows run 3.10, so the daily reconcile step could not have started. Fixed.
- Two tests in `tests/league/test_jobs.py` (`test_reconcile_queues_violations_and_charges_nothing`, `test_reconcile_twice_in_one_night_is_one_row_and_one_night`) fail on a freshly imported database, before and after this work: they expect 2 queued violations and get 13, because every team with no catcher on its (empty, pre-cutover) roster gets a `catcher_min` row. Left alone, since the queue itself is in question.

## Answers, 2026-12-07

From Zach. These supersede the 11-28 notes on **15**, **20** and **12** above.

- **Roster legality. Built** as `0013_roster_legality.sql`; see `db/README.md`. Zach: prevent the move first. When a roster goes illegal anyway, tell the team; it can make no other roster move until it is fixed; it has until the next Monday ("if it happens on a Sunday they have to make the drop by Monday; on a Tuesday they have the rest of the week"); it can't go into a second week illegal, and the website makes the manager choose who to drop. After a forced graduation the manager picks a drop to keep the graduate, or drops the graduate.
- **Rule changes. Built** as `0014_rule_changes.sql`. Second admin required. The banner goes on the home page, stays a week and can be dismissed; every manager gets a Discord DM.
- **20, the calendar. Built** as `0012_league_calendar.sql` plus the League Calendar tab in the admin portal.
- **6, the rollover step.** The website page is built (dashboard card). Zach confirmed the default: managers declare, and a team that declares nothing carries the most the caps allow.
- **12.** At cutover every keeper is active. IL and NA are set after the keeper draft; managers set those and then add free agents.

Spec lines these rulings contradict, for Zach to edit:

- Spec 03: the nightly violation queue and its pre-filled penalty (replaced by 0013), and the two `roster_violation` prices (deleted).
- Spec 05: "roster limits warn and do not block" (rules table and test 6). In season they block at accept and approve.
- Constitution Art. V s06.1, wherever it describes roster penalties.

Open after this build:

- Zach, later on 12-07: no automatic drop. The prompt is embedded in the manager's page (not a pop-up), the team stays locked, and an error shows any time the manager tries a roster or lineup action. Auction bids and WizBucks purchases are not roster actions and are not blocked.
- Zach, later on 12-07: a team short a catcher can add no player except a catcher. Built: drops stay open so it can make room. Dropping or trading away the only catcher is still allowed and starts the clock.
- The Cloudflare Worker has to be redeployed from `fbp-hub/docs/cloudflare_worker/worker.js` before the website can reach the new routes.
- The existing `/api/admin/*` Worker routes forward no identity and accept `dev_token_` logins. The new league routes do not, but the old ones should be moved to the same check.
- `fbp_db.auction_calendar()` and `_il_ineligible_until` still read dates from `config/season_dates.json`.


## Answers, 2026-12-25

From Zach, while starting the trade portal and draft room builds.

- **Cutover state** (read from production with `db-report.yml`): the contracts cutover has run (575 contracts, 12 ledger rows, 558 roster slots). `trades_live` is empty and the mirror `trades` still holds the 95 2026 trades, so `cutover_trades.py` has not run. No `drafts` rows, no `league_windows` rows, and the draft picks rename has not run.
- **Speed awards: dropped for now.** Every pick still records `seconds_used` so times can be audited later. Built: `draft.service.PAY_SPEED_AWARDS = False`; nothing is paid or announced when a draft completes. **Spec 04 still describes the awards and a Speed tab**; Zach to edit.
- **Ranking coverage:** the uploaded ranking covers the top 500 players; anyone else is found by search. Built: `preflight` needs `RANKING_MIN = 500` ranked eligible players (or all of them, if the pool is smaller) instead of every eligible player. A timeout with the ranking exhausted still pauses the draft.
- **No draft channel in Discord.** The draft happens on the website. Channel kinds (`pick_made`, `draft_paused`, `draft_resumed`, `draft_complete`, `correction`, `player_added`) get no sender; the service still writes the rows. **Spec 04's "Pick made (draft channel)" and the DM-failure channel tag are out**; Zach to edit. Open: what happens when a manager's DMs are off (spec test 7 assumed a channel tag).
- **2027 draft order:** undecided, left as an open feature. Zach: both the draft order and the player ranking start from Yahoo. Yahoo's final 2026 standings are in `config/managers.json` (`standing`). The player ranking comes from `yahoo-ranks-pull.yml` into `data/yahoo_player_ranks.json` (top 500 by actual season rank, matched to UPIDs by Yahoo id). Nothing turns either into draft slots or a `draft_rankings` upload yet.
- **Trades and the roster limits: drops ride along. Built** as `0017_trade_drops.sql`. Zach: a team names the players it drops when it sends and when it accepts, and "approvals should be done deals". The drops are released in the same transaction as the approval, before the players move. The IL and NA maximums are now checked after a trade too (a traded player keeps his slot). In season these still block at accept and approve until a drop makes the roster legal; out of season they warn. Voiding a trade does not bring a dropped player back. **Spec 05 has no drops**; Zach to edit.
- **DMs turned off during a draft:** Zach: that fallback can run in Discord. Which channel is not decided.

Built on 2026-12-25:

- `api_trades.py`: the trade routes under `/api/league/trades` (the Worker already forwards `/api/league/*` with the verified team, so no new Worker rule). `trades/service.py` gained `list_for_team`, `builder_data` and a stage on the impact preview (a pending offer is checked at `accept`, an accepted one at `approve`). `tests/api/test_trade_routes.py` covers spec 05 test 9 over HTTP.
- The old `/api/trade/admin/approve` and `/reject` routes and the Discord admin buttons now check for an admin and fail closed. The Worker source no longer accepts `dev_token_<TEAM>`; **it has to be redeployed by hand to take effect.**
- Live standings and the weekly IP reminder only run from `week_1_start` to `playoffs_end`.

## 2026-12-25, later

- **Trade desk on the website: built** (fbp-hub `trade.html`, `js/trade.js`, `css/trade.css`, the admin Trades tab in `admin.html` + `js/admin-trades.js`). Builder (two or three teams, players, prospects, picks, WizBucks, drops), review sheet with the impact panel, inbox with accept (5-second undo), counter, reject and comments, sent, history, the `?offer=` link the DMs use, and hand entry at `trade.html?manual=1` for admins. A 1-for-1 is 5 taps to send. Checked in a browser against a local database at 393 and 1440 wide; not checked against production.
- Not done for trades: "Trade for" on the roster page, the home page / front office / transactions readers that still read `trades.json`, the Discord admin card's buttons (the card is a link to the admin tab), retiring the 2026 trade code, and `cutover_trades.py` for the 2026 history.
- **Player rankings:** `scripts/build_player_rankings.py` writes `data/player_rankings.json`: a z-score over the league's categories (quality starts left out, the MLB season line has none), players who missed time scored on their pace, and each player placed at the better of that and Yahoo's rank (`data/yahoo_player_ranks.json`).
- **The "would you rather" player rater: built** (migration `0018_player_rater.sql`, `league/rater.py`, `api_rater.py`, fbp-hub `rater.html` + `js/rater.js`). Zach: the pool is the players likely to be drafted, and the result replaces the z-score ranking as the draft's ranking. Each manager gets his own run of head-to-head choices (20 by default, and he may keep going to 60); no pair is asked twice. Only the choices are stored; the order is worked out from them on every read. Every player starts from his place in the seed order (`data/player_rankings.json`) and each choice moves the two players, so a result carries to players who were never compared. 240 answers cannot sort a few hundred players from nothing, which is why it starts from the seed and asks about players who are close: in a simulation where the league's true order was the seed shuffled by about a round, 240 answers cut the average miss from 8.6 places to 4.0 with 120 players, and from 9.3 to 6.8 with 250 (4.7 at 40 answers each).
  - Open one after the keeper deadline: `python3 scripts/draft/create_rater_pool.py --pool keeper-2027 --label "Keeper Draft" --top 200 --by WAR` (the best 200 players on no team).
  - Invite: `POST /api/league/rater/admin/{pool}/invite` queues one Discord DM per team with the link. The page says the answers are only used for the draft rankings.
  - Load the result into the draft: the same script with `--apply-to-draft keeper-2027` (rated players first, then the rest of `player_rankings.json`).
  - Not built: an admin page for these steps (they are a script and API routes today), and a rater for the Prospect Draft's pool.

## 2026-12-26: the draft room

Built and pushed. Checked in a browser against a local database (start, picks from a phone, a 2 Time locked in together, big board lists, an autopick when a 9-second clock ran out, pause / undo / resume, the pool tab); not run against production, and no simulator run of the two full 2027 drafts yet.

- **Service:** `draft_pool()` reads ownership from `contracts` only and leaves out merged UPIDs (`0019`); a player added mid-draft is created by `league.identity.create_player`; `drafts()`, `pool()`, `excluded()`, `events()` for the room.
- **Routes:** `api_draft.py` under `/api/league/draft` (state, pool, excluded, search, pick, board, forklift, MLB lookup, add requests, and the admin controls). `tests/api/test_draft_routes.py` covers spec tests 4 and 10a over HTTP.
- **Clock:** `draft/runner.py`, a thread started with the API (not a Discord task), ticking every live or paused draft once a second. The state route pauses the draft if the runner's heartbeat is stale.
- **Discord:** DMs for on the clock, on deck, the 60-second warning, forklift off and the answer to an add request; admin alerts and add requests go to the admin log channel. Clock DMs are dropped once stale. Nothing is posted to a draft channel.
- **Website:** fbp-hub `draft-room.html`, `js/draft-room.js`, `css/draft-room.css`: scoreboard with the server-corrected clock, ticker, player finder (search, position chips, best available with a break every 25 ranks), player card, picking, the 2 Time tray, a big board list per pick plus Any pick with Likely / Risky / No chance / Gone, Barrel and Classic views with the projection, the Pool tab (left out and why, "Missing someone?"), sound, and an admin panel (start, pause, resume, corrections, forklift, add requests, ranking paste-in, overrides, log). The old `draft.html` (2026 results, JSON) is untouched; the site's Draft links still point at it.
- **Rankings:** `scripts/draft/create_rater_pool.py` takes `--draft` so the rater pool and the uploaded ranking only hold players that draft allows.

Not built: the Rainbow view, the announcer voice and the sniped / horn sounds, browser notifications, a DM-off fallback in Discord (which channel is undecided), creating a real 2027 draft and its order (open), retiring the 2026 draft code and the unauthenticated `/api/draft/*` Worker routes, and spec tests 7 and 8 (Discord delivery).

## 2026-12-27: simulator run and security

- **Spec 04 test 12, the simulator: passed for both drafts** on a local scratch database with the new pool function and registry path in place. Both used the 2026 order (`--setup`), a 1-second clock, forced runner restarts and admin pauses. Prospect Draft: 52 picks in 74s, 29 autopicks, 8 restarts, longest gap 5.5s. Keeper Draft: 139 picks in 178s, 59 autopicks, 6 forklift picks, 19 restarts, longest gap 6.5s. Every check passed (complete, every slot filled, nobody picked twice, contracts match picks, no stall). No 2 Time came up in either order. The simulator runs its own clock loop, so this does not exercise `draft/runner.py`'s thread; that was exercised in the browser run on 12-26.
- **Worker (source only, needs a redeploy):** `/api/admin/*` and every write to `/api/upid` now need a verified Discord login for an admin team (WIZ, SAD, WAR, TBB); the 2026 draft's write routes need a login. Before this the Worker forwarded them for anyone.
- **API key in the website:** removed from `js/main.js` (it was sent only by the team planner, whose route the Worker does not forward). It is still in the site's git history, so `BOT_API_KEY` should be rotated on Railway and in the Worker.
- **Yahoo credentials: not fixed, and cannot be from here.** The repo secrets `YAHOO_CLIENT_ID` and `YAHOO_CLIENT_SECRET` are NOT SET (checked with `yahoo-ranks-pull.yml`, sort `secrets`, which prints only set / not set). Every Yahoo workflow is running on the hardcoded fallback in `data_pipeline/token_manager.py` and `get_token.py`, so deleting it would break them. `SECURITY_YAHOO_CREDENTIALS.md` has the steps; they need the repo owner.
- **A league mock on real phones** cannot run on the production database: an `is_test` draft is refused there. It needs a Neon test branch and a bot instance pointed at it.

## 2026-12-27: what the trade desk left undone

- **Approved trades are public: built.** `GET /api/league/trades/public` (`trades.service.public_trades`) lists approved and voided trades, newest first: id, season, status, teams, the two dates, what each team receives, who each team dropped, and for a 2026 import its old id. It needs the API key but no team, and it carries no open, rejected, withdrawn, expired or countered offer, no comments, no notes and no impact panel (`tests/api/test_trade_routes.py`). The Worker source forwards that one path without a login; **the Worker has to be redeployed by hand** before a logged-out visitor gets it. Until then the pages fall back to `trades.json`.
- **A 2026 import shows the lines posted in 2026.** `receives()` returns `raw.receives` for a `source = 'import'` trade that has it (all 95 do, and the line counts match the items), instead of rebuilding the lines from today's contracts, which gave the wrong contract label.
- **Website (fbp-hub):** the transactions feed (transactions page, home page, dashboard) reads the public route and adds any approved `trades.json` trade the database does not already hold, matched by the old id, so it is right before and after `cutover_trades.py`; a voided trade is labelled "Trade voided". "Needs you" on the home page and the front office read the trade desk's inbox (open offers are not public, so this is the logged-in inbox route, not the public one) and fall back to `trades.json`. The rosters page: a logged-in manager taps a row and one line opens under it, "Trade for" on another team's player or "Trade away" on his own; the desk holds a player traded away until a team is picked.
- **`cutover_trades.py` on a local copy of the 2026 data:** 95 trades, 366 items (approved 63, expired 5, rejected 7, withdrawn 20), ids T26-0001 to T26-0095, the 2026 sequence set to 96, one note (B2J's acceptance on T26-0028 is synthesized), nothing left out as open work. A second run refuses. Not run on production; that is Zach's.
- Left: `tests/trades/test_service.py::test_14_structure_and_cap_rules` takes "the first trade in `trades_live`" to be its own, so it fails on any database where the cutover has run (it passes on an empty `trades_live`). History shows a comment box on closed trades, the 2026 ones included. Still open from before: the Discord admin card's buttons and retiring the 2026 trade code.

## 2026-12-27: draft room finished, rater admin page

Built and pushed. Checked in a browser against a local seeded database at 393 and 1440 wide (no console errors, no sideways page scroll); not run against production.

- **Rainbow view** (fbp-hub `js/draft-room.js`, `css/draft-room.css`): the full grid, rounds down the side and pick position across. A made pick carries the site's position badge for its group (catcher, infield, outfield, pitcher) above the player's name; a slot with no pick is dashed and says Kept, Taxed or No buy-in; a 2 Time is tagged on its first cell and a 3 Time gets the louder tag (also in Barrel and Classic). On a phone the grid scrolls inside its own frame.
- **Sound:** the speaker button now opens a "Sound and alerts" panel: sound on/off, volume, a checkbox per sound, the announcer, "Test sounds". Saved on the device; off by default. New sounds: ticks for the last 10 seconds of your own pick, a horn when a 2 Time comes up for you and a bigger one for a 3 Time, a sad trombone when your top live target for your next pick is taken by someone else, and the announcer (`speechSynthesis`; team names from the site's own list; a 2 Time locked in together is read as one sentence; at most the last four picks are read after a gap). **Nobody has listened to any of it.** The check was a count of the oscillators each event starts in a headless browser, which proves the right sound fires at the right time and nothing about how it sounds.
- **Browser notification** ("You're on the clock, 3.03"): permission is asked only when the manager turns it on in that panel, and it fires only when the tab is hidden. Checked with a stand-in for the browser's Notification; not checked on a real phone. iPhone Safari only allows these for a site added to the home screen, and a browser slows a hidden tab's polling, so it can arrive late. The Discord DM stays the main alert.
- A pick sound no longer replays when the page reloads its state for another reason (saving a big board list).
- **Rater admin:** `league/rater.py` gained `build_pool` (the best N ranked players with no open contract, optionally only those a draft allows), `apply_to_draft` (rated players first, then the rest of `data/player_rankings.json`, only players the draft allows) and `pools`; `scripts/draft/create_rater_pool.py` calls them. Routes in `api_rater.py`: `GET admin/pools`, `POST admin/preview` (writes nothing), `POST admin/pool` (now builds the pool itself from `top` and `draft_id`), `POST admin/{pool}/apply` (dry run by default). The admin page has a **Rater** tab (`js/admin-rater.js`): preview and open a pool, send the invites, who has answered and the order so far, close, and check-then-save into a draft.
- **Spec 04 test 8** (`tests/draft/test_notify_outage.py`): with sends failing for two minutes, every queued draft row is tried once, waits out the backoff, and is delivered exactly once when Discord is back. What the code does with the short-lived kinds, stated exactly: the 60-second warning (worth 2 minutes) is dropped; on the clock and on deck are worth 10 minutes (`notify.SHORT_LIVED`), so after a 2-minute outage they still arrive, about 2 minutes late, and are dropped only when the outage outlasts 10 minutes (second test). **For Zach:** with a 3-minute clock, is an on-the-clock DM 2 minutes late still wanted, or should its life be shorter than the clock?

Not built: the DM-off fallback in Discord (spec test 7; the channel is still undecided), Barrel's labelled box around a 2 Time run, the brief highlight after the your-next-pick jump, a rater for the Prospect Draft's pool, creating the real 2027 drafts and their order, and retiring the 2026 draft code. The seeded local pool has about 490 ranked eligible players, under `RANKING_MIN`, so the browser run started its draft through the service without the preflight.

## 2026-12-27: team page and daily lineups (Spec 07)

Built and pushed. Checked with tests and in a browser against a local database with made-up games (rows put straight into `mlb_games`); **no real MLB schedule was used, and the MLB Stats API has still never been called from this code.**

- **Routes:** `api_lineups.py` under `/api/league/team` (the Worker already forwards `/api/league/*` with the verified team, so no new Worker rule): `GET /{abbr}?date=` (the day's lineup, bench, IL, NA, each player's eligibility, game, lock and MLB status), `PUT /{abbr}/lineup` (the whole day, with the version it was loaded at; a stale save is a 409), `POST /{abbr}/lineup/optimize` (a proposal, nothing saved), `POST /{abbr}/move` (to the IL, to NA, back to active). Any logged-in manager reads any team; only the team itself or an admin writes. `lineups.service.team_page` is the read. `tests/api/test_lineup_routes.py` (9 tests) covers spec tests 5 and 7 over HTTP, the 403 for another manager, and the locked-roster refusal.
- **Jobs:** five in `league/jobs.py`, on the existing dispatcher (job_runs, the backoff ladder, no retry loop): `lineup_carryover` (every pass, so it lands within 5 minutes of 12:00 AM ET), `mlb_schedule` (today and the next 7 days once a day, then today every 15 minutes while today has a game), `lineup_locks` (every pass, from the stored start times), `mlb_roster_status` and `position_eligibility` (nightly after 6 AM ET; eligibility runs before the roster check). Each MLB job takes its fetcher from the dispatcher; tests use stubs (`tests/league/test_lineup_jobs.py`, 12 tests; `tests/api/test_league_jobs_cog.py`, 2). The three all-day jobs do not post to the admin channel unless they fail or recover.
- **Off by default: `FBP_LINEUP_JOBS`.** The bot's loop leaves these five jobs out until that flag is on (with `FBP_LEAGUE_DB`). Before turning it on, check `lineups/mlb_api.py` against one live response each for the schedule, fielding and people calls (its own header says the shapes were written blind). The eligibility job fills `position_eligibility`, which the roster limits read, so a wrong parse would change who counts as an SP.
- **The jobs tick now runs in a worker thread** (`commands/league_jobs.py`), so a slow Stats API answer cannot stall the bot. This applies to the existing Spec 03 jobs too.
- **Website:** fbp-hub `team.html` (`team.html?team=WAR`), `js/team.js`, `css/team.css`, beside the existing pages; nothing links to it yet and `rosters.html` and `dashboard.html` are unchanged. The Lineup tab only: a day picker (today and 7 days ahead), batters, pitchers, bench, IL and NA, each player's eligible positions, game time and opponent, No game, Postponed, probable starter, Locked, and the MLB injured-list and minors alerts. Tap a player and the slots he can fill are outlined; tap one and he moves, with the other player swapping back if he fits or going to the bench. Optimize, Save and Undo; Move to IL / NA when MLB's status allows it; Activate. Read-only on another team's page. The existing roster-legality notice shows on a manager's own page, and a locked team is told why at the first tap. Checked at 393 and 1440 wide, light and dark: no console errors, no sideways scroll, no control under 40px.
- **Already done, the plan above was stale:** `league.actions.roster_violations` reads `position_eligibility` (`classify(..., eligibility)`, `tests/league/test_hardening.py`). One difference left: the roster limits count a position from the night it is earned, the lineup from the next day (`earned_on`).

Spec 07 status: tests 1-11 pass in the service; 4, 5, 6 and 3 also through the jobs, and 5 and 7 over HTTP. Acceptance: "every lineup write goes through `lineup_service`" holds (the routes and jobs call nothing else); "works for every team, read-only for non-owners" holds in the browser check; "a full day's lineup in under a minute, Optimize under 10 seconds" was not timed on a real phone.

Not built: the Roster, Farm, Money and Picks tabs; the header's record, standings spot, WizBucks balance and alerts; release from the team page (the roster-legality notice's Drop is the only one); a player optioned as half of a two-way pair is not shown; an admin page for adding eligibility by hand (`admin_add_eligibility` has no route); links to the page from the site menu.

Open, for Zach:

- The spec says anyone can view any team. The Worker only forwards `/api/league/*` for a logged-in manager, so the page asks for a login. Making it public needs one Worker rule for `GET /api/league/team/*`.
- The first save on a day nobody has saved, after one of the team's games has started, is answered "Lineup changed, here's the latest" once (the save itself is what first locks the started players). With the carryover and locks jobs running this should be rare; with `FBP_LINEUP_JOBS` off it happens every such day.
- Lineup slots exist for 2027 only, and a day's lineup never carries over from the year before, so the page shows the roster with "no lineup to set" until January 1, and spring-training days work like any other day. Say if lineups should only open at a calendar date.
- The spec's "IL or NA alert" and the IL / NA moves read `mlb_roster_status`, which is only refreshed nightly. A player placed on the IL in the afternoon can't be moved to the IL slot until the next morning.

## 2026-12-27: the auction's Worker, page, Discord commands and a mock week

Everything here is behind `FBP_AUCTION_DB` (still off in production). Checked on a local database only; nothing was sent to Discord and nothing ran against production.

Built:

- **Worker (source only, needs a redeploy by hand):** `/api/auction/bid` and `/api/auction/match` go through the verified login and carry `X-FBP-Team`; `GET /api/auction/current` stays public and carries the team only when the request has a login Discord still vouches for; `/api/admin/auction/*` carry the acting admin's team (the bot checks the role); new `GET /api/auction/prospects`. `fbp-hub/docs/cloudflare_worker/worker.test.mjs` (7 tests, Discord and the bot stubbed).
- **Service and routes:** `get_board` now also returns each prospect's position, the two minimums from `wb_prices`, the stored `summary` once the week is resolved, and a committed amount of $0 after resolution (it used to keep counting bids that had already been paid for). `search_prospects` and `GET /api/auction/prospects?q=` list the Farm players that can take an opening bid (404 with the flag off). `find_prospect` turns what a manager types in Discord (a UPID, or one exact name) into a UPID and refuses a name two players share.
- **Page** (`fbp-hub/js/auction.js`, `css/auction.css`): when the API answers with the database board the page shows that board and bids through it; with the 2026 JSON answer it renders as before (compared against `main` on the same data at 393 and 1440 wide: the page's markup is identical in all five phases). On the database board: the week's own priority order, high bidder and amounts as the service gives them, the clock from `phase_ends_at` on the server's time, the manager's balance / committed / available on the scoreboard and beside the bid box, the service's own message after a bid and its refusal inside the dialog, prospect search from the API, the Match or Forfeit once made ("This is final"), Friday 9pm to Saturday shown as "Challenges are closed", final results from the stored summary, and the rules text as the service enforces them. No other team's balance is shown or sent. No $5-increment or balance check on the page: every rule is the service's.
- **Discord** (`commands/auction.py`): with the flag on `/auction` reads the board (phase, the caller's WizBucks, the prospects he leads) and `/bid` calls `service.place_bid` as a `discord` bid, then logs to the auction channel after the commit. The flag-off path is untouched. `tests/api/test_auction_cog.py` (8 tests with stubs).
- **Mock week:** `scripts/auction/mock_week.py` (local databases only). One week through the real routes with a set clock and the bot's `auction_tick` database path with a stand-in channel: 11 accepted bids, 13 refusals (one per rule), a priority match, a Friday raise, a Match, a Forfeit, a prospect with no decision, and a team whose balance drops before Sunday. 44 checks pass: five results, five ledger debits ($120), five PC contracts, five player events, the announcement once and `announced_at` set, a second tick and a second resolve-now change nothing, zero git commits, and zero outbox rows (the auction announces through `auction_weeks.announced_at`, as Spec 02 says, not the notifications outbox).

Spec 02 against this build:

- Rule tests and service tests 1-7: pass (`auction/tests`, 93). Route, scheduler and cog wiring: `tests/api` (40 auction tests).
- Acceptance criteria met on a local database: the migration applies, rule and service tests pass, no git commit in the auction flow, the page reads the API on its 30-second poll and right after the manager's own bid, and a mock week completes with correct winners, debits and contracts.
- Not met: "`resolve-auction.yml` and `auction_manager.py` are deleted" (the go-live step); "web, Discord and admin tools all go through the service" holds only with the flag on; the mock week with league volunteers on a Neon branch.

Left, and what go-live needs:

1. Redeploy the Worker from `fbp-hub/docs/cloudflare_worker/worker.js` before the flag is turned on. Until then bids from the page would be refused (no `X-FBP-Team`).
2. `config/season_dates.json` still holds the 2026 auction calendar; `auction.start` must be the Monday of the first 2027 auction week (item 23), and `wb_prices` only has 2027 rows.
3. The admin Auction tab (`fbp-hub/js/admin-auction.js`) was not opened in a browser against the database routes. Its "edit amount" is refused there by design.
4. With the flag on the bot posts only what Spec 02's "One scheduler" lists (OB window open, resolution, the 11am alert). The 2026 extras are not sent: OB closed, CB open, CB closed, the daily summary, the Saturday summary and the Saturday DM asking the opening bidder to match. There is no Match or Forfeit in Discord (Spec 02 mentions buttons; the cog never had any), only on the page.
5. Spec 02's "Data migration" (the last 2026 week and the 66 ledger wins into `auction_results`) is not built.
6. Delete `auction_manager.py`, `scripts/resolve_auction.py`, `.github/workflows/resolve-auction.yml` and the JSON branches in `health.py` and `commands/auction.py` at go-live.

Still Zach's to decide (none guessed; the code does what is described):

- **Bid priority for 2027** (Spec 02 says division draft seeding, then FBP standings). `fbp_db.priority_order` still reads the 2026 order from `data/standings.json`.
- **Item 8, the affordability drop order** (worst standings first, that team's latest win dropped).
- **A forfeit, then the challenger cannot pay.** In the mock week the opening bidder forfeited, the only challenger was dropped for affordability, and the prospect went back to the opening bidder at his own opening bid. Confirm, or say it should go unsold.
- **Held WizBucks after a Match.** Until Sunday the board still counts the matched amount against the challenger (the high bidder) and not against the opening bidder who matched. No bids can be placed by then, so only the scoreboard is affected.
- **The Saturday match reminder** (item 4 above): should the database path send it, and as a channel post or a DM?

## 2026-12-27: the Neon compute limit

The HUB 3.0 project hit its compute limit. Cause: timers in the bot that asked the database "anything to do?" around the clock, so its compute never slept. The outbox sender had polled every 30 seconds since the league flag went on (12-11), the league jobs every 5 minutes, and from 12-26 the draft clock every second and the sender every 5 seconds.

Fixed (`league/activity.py` explains the rule: nothing polls the database on a timer while the league is quiet):

- **Draft clock** (`draft/runner.py`): ticks only while a draft is live. Otherwise it waits to be woken: the start and resume routes kick it, and reading a live draft's state wakes it. Checked on a local database: one look at boot, ticking through a 4-pick test draft with a 3-second clock, zero looks after it completed.
- **Outbox sender** (`commands/notifications.py`): looks only after something was written (any non-GET API call, a scheduled job that ran, a clock tick that did something), and keeps looking while a row is still waiting or backing off (`notify.outstanding`). A DM queued by a script outside the bot process waits for the next write or the hourly jobs pass.
- **League jobs**: one pass an hour while `FBP_LINEUP_JOBS` is off (it was every 5 minutes). With the lineup jobs on it is every 5 minutes again, and the database will be awake most of the day in season; that needs a plan that allows it.
- **Public reads** (rosters, calendar, the rule banner, done trades): cached in the bot for up to 15 minutes and dropped on any write, so page views do not each wake the database.

Still wakes the database: each manager action, the first public page view after a write or after 15 minutes, the daily import, and the settings routes when `FBP_SETTINGS_DB` is on (not cached). When `FBP_AUCTION_DB` goes on, `auction_tick` will read the database every minute during the auction season.
