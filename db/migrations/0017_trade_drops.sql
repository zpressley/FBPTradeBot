-- Drops that ride along with a trade (Zach, 2026-12-25).
--
-- A trade that would leave a roster over a limit is not simply refused: the manager names the
-- player(s) he will drop to make it legal, when he sends the offer or when he accepts it. The
-- drops happen in the same transaction as the approval, so an approved trade is a done deal.
-- A drop is not a trade item (nothing moves between teams), so it gets its own table.

create table trade_drops (
  trade_id   text not null references trades_live,
  team_abbr  text not null references teams,
  upid       text not null references players,
  added_at   timestamptz not null default now(),
  primary key (trade_id, upid),
  -- only a team in the trade names drops, and only its own
  foreign key (trade_id, team_abbr) references trade_parties (trade_id, team_abbr)
);
-- like items and parties, drops only change while the trade is pending
create trigger trade_drops_frozen before insert or update or delete on trade_drops
  for each row execute function trade_children_frozen_check();
