-- 0012_league_calendar.sql
-- The admin calendar (Zach, 2026-11-28: "just give us a calendar in the admin section").
--
-- league_windows already is the league's calendar for PAD, BC_FINALIZATION, KAP and TRADE,
-- and every gated action and job reads it. The other dates the scheduler needs lived in
-- config/season_dates.json or nowhere: the APA and PTDA installments had no date at all
-- (league.jobs reported them as "unscheduled"), the All-Star break came from the JSON file,
-- and nothing said when the regular season is on.
--
-- This makes league_windows the one calendar: the names it accepts move from a CHECK to a
-- lookup table, so the admin page can list every entry with a label, and four entries are
-- added. Admins edit rows through league.actions.open_window / close_window.

create table league_window_types (
  window_name text primary key,
  label       text not null,
  effect      text not null,          -- what the system does with this entry, shown to admins
  sort_order  int  not null unique
);

insert into league_window_types (window_name, label, effect, sort_order) values
  ('PAD',             'Prospect Assignment Day',       'PAD actions are allowed. When it opens, the season rollover is applied and PAD money is credited.', 10),
  ('BC_FINALIZATION', 'Post-draft finalization',       'Upgrades to Blue Chip are allowed.', 20),
  ('KAP',             'Keeper Assignment Period',      'Keeper actions are allowed. When it opens, KAP money is credited. It closes at the keeper deadline.', 30),
  ('TRADE',           'Trade window',                  'Trades can be sent, accepted and approved.', 40),
  ('APA',             'Auction Portal Allotment',      'When it opens, APA money is credited.', 50),
  ('SEASON',          'Regular season',                'Roster rules are enforced week to week: an illegal roster has until the next Monday.', 60),
  ('ALL_STAR_BREAK',  'All-Star break',                'When it opens, prospects over the FBP limits are graduated.', 70),
  ('PTDA',            'Post-Trade Deadline Allotment', 'When it opens, PTDA money is credited.', 80);

alter table league_windows drop constraint league_windows_window_name_check;
alter table league_windows add constraint league_windows_window_name_fkey
  foreign key (window_name) references league_window_types;
