-- The "would you rather" player rater (Zach, 2026-12-25).
--
-- Before a draft every manager gets a short run of head-to-head choices between two players he might
-- draft. Each manager sees different pairs. The answers are combined into one order, which becomes that
-- draft's ranking (best available, autopick). The answers are used for nothing else.
--
-- Only the choices are stored. The order is worked out from them each time it is read
-- (league/rater.py), so there is no second copy of it to fall out of step.

create table rater_pools (
  pool_id     text primary key,                      -- e.g. 'keeper-2027'
  season      int  not null,
  label       text not null,
  target      int  not null default 20 check (target > 0),   -- choices asked of each manager
  created_by  text not null,
  created_at  timestamptz not null default now(),
  closed_at   timestamptz                             -- no more choices once set
);

create table rater_players (
  pool_id    text not null references rater_pools,
  upid       text not null references players,
  seed_rank  int  not null check (seed_rank > 0),     -- where he starts, from the ranking the pool was built with
  primary key (pool_id, upid),
  unique (pool_id, seed_rank)
);

create table rater_choices (
  id         bigserial primary key,
  pool_id    text not null references rater_pools,
  team_abbr  text not null references teams,
  winner     text,                                    -- null: the manager skipped the pair
  loser      text,
  first_upid  text not null,                          -- the pair, smaller upid first, so a pair is asked of a manager once
  second_upid text not null,
  created_at timestamptz not null default now(),
  check (first_upid < second_upid),
  check ((winner is null) = (loser is null)),
  check (winner is null or (winner in (first_upid, second_upid) and loser in (first_upid, second_upid) and winner <> loser)),
  foreign key (pool_id, first_upid)  references rater_players (pool_id, upid),
  foreign key (pool_id, second_upid) references rater_players (pool_id, upid),
  unique (pool_id, team_abbr, first_upid, second_upid)
);
create index rater_choices_pool_idx on rater_choices (pool_id, id);
