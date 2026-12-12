# Spec 09: UPID registry

**Status: DRAFT, written 2026-12-11 for Zach to mark up. Nothing here is built. No code until he approves it.**

The rule this serves is in `WARP.md`, "Data Identity: UPID is the gold standard". This spec is how the system enforces that rule so it cannot drift, the same way Spec 03 made the WizBucks ledger impossible to misalign.

## What went wrong before

- The registry is a JSON file (`data/upid_database.json`) edited through `/api/upid/*` and saved by a git commit. Two saves close together can lose one (the same "A, then C, B lost" failure the WizBucks ledger had).
- Creating a UPID is not guarded. A failed create that is retried makes a second UPID: Luis García Jr. is 2899 (original), 8696 and 8697.
- Ingest code matches on whatever is nearest. `merge_players.py` matches by exact name and creates a record with a blank UPID when the name differs by an accent or "Jr.". `roster_sync.py` has its own four-step matcher. Each feed has its own copy of the logic.
- As of 2026-12-11: 84 groups of UPIDs share a Yahoo or MLB ID (35 already linked by an alternate name, 49 not), and one UPID (2899) holds two different players' data.

## Design

Everything below is Postgres. The JSON file stops being written to and becomes an export.

### 1. Tables (migration `0016_upid_registry.sql`)

- `players` stays the registry: one row per UPID. Add `approved_duplicate boolean not null default false`, `merged_into text references players`, `merged_at`, `merged_by`.
- `player_aliases` stays the list of every spelling, normalized. Add `alias_raw text` (the spelling as seen) and `source text`.
- New `player_external_ids (source, external_id, upid)`, primary key `(source, external_id)`: one outside ID points at one UPID. Sources: `mlb`, `yahoo`, `fangraphs`, `bbref`. The ID columns on `players` are filled from it. Two-way twins (Ohtani batter/pitcher) are the one allowed exception and are modelled through `two_way_options`, not by sharing an ID.
- New `player_review_queue`: a player seen in a feed that could not be matched. Holds the raw name, team, position, any outside IDs, the feed it came from, how many times it has been seen, and the admin's decision (linked to UPID X / new UPID created / ignored).
- New `upid_audit`: append-only log of every create, edit, alias add, merge and approved-duplicate change, with who and when.
- New `upid_seq` sequence: the only source of new UPIDs.

Constraints, not conventions:
- A normalized alias may belong to more than one UPID only if every one of those UPIDs has `approved_duplicate = true` (trigger).
- A row with `merged_into` set can hold no open contract, roster slot or lineup slot (trigger).
- `upid_audit` and merged rows cannot be updated or deleted.

### 2. One resolver

`identity.resolve(conn, *, name=None, team=None, position=None, mlb_id=None, yahoo_id=None, fangraphs_id=None, bbref_id=None, source)` returns exactly one of:

- `matched(upid)`, by, in order: (a) an outside ID already in `player_external_ids`; (b) the normalized name against `player_aliases`, when exactly one live UPID has it; (c) when several do, MLB team then position (compared through `mlb_team_aliases` and position groups).
- `unresolved`, and a row is added to `player_review_queue` (or its seen-count is raised).

It never creates a UPID. A merged UPID resolves to its survivor. When a match is made by name, any outside ID that came with it is recorded on the UPID, and a new spelling is added as an alias, so the next lookup is exact.

Normalization is one SQL function used everywhere: lowercase, accents stripped (`unaccent`), punctuation removed, suffixes (Jr, Sr, II, III) dropped, spaces collapsed.

Every ingest path calls this and nothing else: Yahoo roster sync, the nightly merge, MLB status refresh, Top 100 import, draft pool and ranking uploads, the auction, trade import. Their private matchers are deleted.

### 3. Creating a UPID

One action, admins only: `identity.create_player(...)`. In one transaction, under an advisory lock on the normalized name:
1. Runs the resolver. If it matches, it refuses and shows the match.
2. Looks for the same normalized name with no team/position agreement. If found, it refuses unless the admin ticks "this is a different player", which sets `approved_duplicate` on both and requires team and position on both.
3. Takes the next value of `upid_seq`.
A create carries a request ID from the page; the same request sent twice returns the first UPID instead of making a second.

### 4. Merging

`identity.merge(source_upid, target_upid, by)`, one transaction:
- Every table that carries a UPID (26 today, listed by a test that fails when a new one is added without being handled) is repointed from source to target.
- If both hold an open contract, it refuses: the admin must release one first, so a merge never silently decides a contract.
- Source's name, aliases and outside IDs move to the target. Source row is kept with `merged_into = target`.
- Ledger rows are not rewritten (the ledger is append-only); `wb_ledger.upid` on old rows keeps the retired UPID, which resolves to the survivor.

### 5. Nightly integrity check

A job in the bot's loop, reporting to the admin channel only when the result changes:
- outside IDs claimed by two UPIDs; aliases shared by UPIDs not marked approved duplicates; approved duplicates whose team and position are identical (nothing left to tell them apart); players with no alias row; review-queue items waiting more than 3 days.

### 6. Admin page (UPID tab, rebuilt on these routes)

- **Search** by name (accent-blind), UPID or any outside ID. A record shows names, aliases, outside IDs, team, position, contract, and its audit trail.
- **Review queue**: each unmatched player with the closest candidates beside it. One tap: "it's him" (links and saves the spelling), "new player" (guarded create), or "ignore".
- **Suspected duplicates**: pairs side by side with what they share, and Merge (choose the survivor) or "different players" (approved duplicate).
- **Edit**: name, team, position, add or remove an alias, approved-duplicate switch.
- Works on a phone.

### 7. Cleanup, using the tool once it exists

1. The 35 groups already linked by an alternate name: merge, keeping the UPID that holds the contract, else the lower UPID.
2. The 49 others: reviewed by Zach in the Suspected duplicates view.
3. Luis García Jr.: 2899 is the original and survives; 8696 and 8697 merge into it; the Mets reliever's Yahoo ID and position now sitting on 2899 are moved to his own UPID.

## Tests (the definition of done)

1. Resolve by outside ID returns the UPID even when the name is spelled differently.
2. "José Ramírez", "Jose Ramirez" and "JOSE RAMIREZ JR." resolve to the same UPID.
3. Two approved duplicates with the same name resolve by team, then by position; with neither, the result is unresolved and queued, never a guess.
4. An unknown player is queued once; seeing him again raises the count and adds no row.
5. The resolver never inserts into `players`.
6. Creating a player whose normalized name or outside ID exists is refused.
7. The same create request sent twice yields one UPID.
8. Two creates of the same name at the same moment yield one UPID and one refusal.
9. An alias cannot be shared by two UPIDs unless both are approved duplicates.
10. One outside ID cannot be attached to two UPIDs.
11. Merge moves every reference in every table, in one transaction; a failure part-way leaves nothing changed.
12. Merge is refused when both UPIDs hold an open contract.
13. A merged UPID resolves to its survivor and cannot receive a contract or roster slot.
14. A new table with a `upid` column that merge does not handle fails the test suite.
15. Every create, edit and merge writes a `upid_audit` row; audit rows cannot be changed.
16. The integrity job reports each of its five conditions and stays silent when nothing changed.
17. Only admins reach the write routes; identity comes from the Worker's verified login.

## Decided by Zach, 2026-12-12

1. **The older (lower) UPID always survives a merge**, whichever record holds the contract. `identity.merge` takes the two UPIDs in either order and picks the survivor itself.
2. **Admins only.** Managers do not flag players into the review queue; that is handled ad hoc.
3. **Outside IDs come from ID maps**, the Smart Fantasy Baseball map first (`scripts/db/import_id_map.py`, workflow "UPID registry (Neon)"). Sites do not change a player's ID, so older maps are good sources too. An import only adds an ID to a player already on record.

## Built (branch `claude/upid-registry`)

Sections 1 to 5, the admin routes (`/api/league/upid/*`), the approved-duplicate seed and the ID map import. The website's UPID tab is on fbp-hub branch `claude/upid-admin`. Not built: moving each feed onto the resolver (section 2, last paragraph), and the alias-sharing constraint, which waits for the cleanup.

One change from the draft above: suspected duplicates are shown as linked groups, and a group can hold several different players who share a name (there are five Luis Garcias). So the page never offers "merge the group": the admin picks the two records that are one man.
