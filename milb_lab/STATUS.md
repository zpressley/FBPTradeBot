# Minor league game: on hold

Parked by Zach on 2026-12-19 so the dynasty league's 2027 build comes first. Nothing here is built;
it is analysis, a rules draft and a presentation. Pick it up from this file.

## Where it stands

- **Rules:** `RULES_DRAFT.md` (draft 9). Zach's design: owned rosters of 28 (16 hitters, 12 pitchers),
  five keepers, snake draft with an auction for draft position, $100 budget, pickups by per-player
  auction, starters with ordered backups, best five starts, three reliever spots, whole-number points
  with 100 to a run, level weights at a third of the measured step, three players per club.
- **Model:** `analysis/sim8.py` plays those rules on the real 2026 season: average score 4.5 from a
  0-0 start, lineups about 760 points, staffs take off about 310.
- **Build plan:** `BUILD_PLAN.md` (eight pieces, stats feed and scoring engine first).
- **Presentation:** `presentation/src.html` + `week.json`; published at
  https://pantheonleagues.com/farm-league.html (unlisted, public) and as a claude.ai artifact.
- **Admin documents (Google Drive, Zach's):** "FBP minor league game: stats and weights proposal"
  (out of date: decimal run values and older rules), and "The case against picking performances
  after the fact".
- **Players:** every 2026 minor leaguer at the four levels has a UPID except 108 on the admin
  worklist tab "Minor league UPIDs".

## Not settled

1. **The format itself.** Kyle (commissioner) asked on 2026-12-15 that the proposal not go to the
   league yet. His alternative: 40-man rosters, ten per level, weekly caps on plate appearances and
   innings with an override, no lineups, no weights, no pickups budget. Tested in `analysis/quota.py`
   and `analysis/prospects.py`; the override decides 99% of matchups. Two of his ideas work without it
   and are untested in Zach's model: a weekly cap on plate appearances, and level quotas in place of
   weights.
2. Zach has not confirmed the half at-bat penalty behind the point table.
3. The prize. Whether relievers can be swapped daily. When a hitter locks. Large stat corrections.
4. The level weights and the point table should be looked at again after four weeks of real play.
5. How fast the stats feed moves during a live game (no games to test against until spring).
6. The admin Google Doc needs rewriting to the point table before it is shown to anyone.

## To resume

Read `RULES_DRAFT.md`, then `BUILD_PLAN.md`. Data is on the `milb-data` branch (`milb_data/`); run any
analysis script with `MILB_DATA=<checkout>/milb_data`. The first build pieces (stats in, scoring
engine) are the same ones the dynasty league's Spec 08 needs.
