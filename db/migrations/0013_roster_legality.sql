-- 0013_roster_legality.sql
-- Rosters have to stay legal (Zach, 2026-11-28 and 2026-12-07). This replaces 0008's
-- roster_violation_queue, which queued a WizBucks fine for an admin to confirm.
--
--   * A move that would break a roster rule does not complete (league.actions).
--   * A roster can still go illegal with no move by the manager: a forced graduation at the
--     All-Star break, a reliever earning SP eligibility. While the regular season is on
--     (the SEASON calendar entry), that opens a row here and the team is told.
--   * Until it is fixed the team can only make roster moves that fix it.
--   * It has until the next Monday. From due_at on the team is locked: no lineup changes
--     either, and the website makes the manager pick who to drop.
--   * No fines. The roster_violation prices are removed.

drop table roster_violation_queue;
delete from wb_prices where item in ('roster_violation', 'roster_violation_daily');

create table roster_violations (
  id           bigserial primary key,
  season       int  not null,
  team_abbr    text not null references teams,
  rule         text not null,                  -- league.actions.roster_violations(): active_max, sp_max, ...
  over_by      int  not null check (over_by > 0),
  detail       text not null,
  opened_at    timestamptz not null,
  due_at       timestamptz not null,           -- 12:00 AM ET on the Monday after opened_at
  last_seen_at timestamptz not null,
  cleared_at   timestamptz,
  check (due_at > opened_at),
  check (last_seen_at >= opened_at)
);

-- one open row per team per rule, so the nightly check and the checks after each move
-- update the same row and never add a second one
create unique index roster_violations_open_idx on roster_violations (season, team_abbr, rule)
  where cleared_at is null;
create index roster_violations_team_idx on roster_violations (team_abbr, season);
