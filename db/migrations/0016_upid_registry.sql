-- 0016_upid_registry.sql
-- The UPID registry moves into Postgres (Spec 09, draft; WARP.md "Data Identity").
--
-- Until now the registry was data/upid_database.json, saved by git commits, with no guard on
-- creating a UPID: a retried create made a second one (Luis Garcia Jr. is 2899, 8696 and 8697).
-- Here `players` is the registry, `player_aliases` is every spelling, `player_external_ids` ties
-- each outside ID to one UPID, unmatched players wait in `player_review_queue`, and every change
-- is written to `upid_audit`. league/identity.py is the only code that writes any of it.
--
-- NOT enforced yet, on purpose: "an alias belongs to one UPID unless both are approved
-- duplicates". 84 groups of existing records break it today, so a constraint cannot be added.
-- league/identity.py refuses new violations and the integrity check lists the old ones; the
-- constraint follows in a later migration once the cleanup merges are done.

-- One normalization, used by every lookup. Stored aliases are already lowercase with accents and
-- punctuation removed; alias_key drops the generational suffix so "Bobby Witt Jr." = "Bobby Witt".
create function alias_key(t text) returns text language sql immutable as $$
  select btrim(regexp_replace(coalesce(t, ''), '\s+(jr|sr|ii|iii|iv)$', ''))
$$;
create function upid_norm(t text) returns text language sql stable as $$
  select alias_key(draft_norm(t))
$$;

alter table players
  add column approved_duplicate boolean not null default false,
  add column merged_into text references players,
  add column merged_at   timestamptz,
  add column merged_by   text,
  add constraint players_merge_complete check ((merged_into is null) = (merged_at is null)),
  add constraint players_not_merged_into_self check (merged_into <> upid);

alter table player_aliases
  add column alias_raw text,
  add column source    text;
create index player_aliases_key_idx on player_aliases (alias_key(alias_normalized));

-- One outside ID points at one UPID.
create table player_external_ids (
  source      text not null check (source in ('mlb', 'yahoo', 'fangraphs', 'bbref')),
  external_id text not null check (external_id <> ''),
  upid        text not null references players,
  added_at    timestamptz not null default now(),
  primary key (source, external_id)
);
create index player_external_ids_upid_idx on player_external_ids (upid);

-- Seed with every ID that exactly one player holds. An ID two records share is a suspected
-- duplicate: it is left out and shows up in the integrity check until an admin merges them.
insert into player_external_ids (source, external_id, upid)
select 'mlb', mlb_id::text, min(upid) from players where mlb_id is not null group by mlb_id having count(*) = 1
union all
select 'yahoo', yahoo_id, min(upid) from players where coalesce(yahoo_id, '') <> '' group by yahoo_id having count(*) = 1
union all
select 'fangraphs', fangraphs_id, min(upid) from players where coalesce(fangraphs_id, '') <> '' group by fangraphs_id having count(*) = 1
union all
select 'bbref', bbref_id, min(upid) from players where coalesce(bbref_id, '') <> '' group by bbref_id having count(*) = 1;

-- A player a feed sent that could not be matched. Never given a UPID automatically.
create table player_review_queue (
  id           bigserial primary key,
  name_raw     text not null,
  name_key     text not null,
  mlb_team     text not null default '',
  position     text not null default '',
  external_ids jsonb not null default '{}',
  source       text not null,
  seen_count   int  not null default 1,
  first_seen   timestamptz not null default now(),
  last_seen    timestamptz not null default now(),
  decision     text check (decision in ('linked', 'created', 'ignored')),
  decided_upid text references players,
  decided_by   text,
  decided_at   timestamptz,
  check ((decision is null) = (decided_at is null))
);
create unique index player_review_queue_open on player_review_queue (name_key, mlb_team, position)
  where decision is null;

-- Every change to the registry. Rows are only added.
create table upid_audit (
  id     bigserial primary key,
  at     timestamptz not null default now(),
  by     text not null,
  action text not null,
  upid   text not null,
  detail jsonb not null default '{}'
);
create function upid_audit_append_only() returns trigger language plpgsql as $$
begin
  raise exception 'upid_audit is append-only';
end $$;
create trigger upid_audit_no_update_delete before update or delete on upid_audit
  for each row execute function upid_audit_append_only();

-- The only source of new UPIDs, started above every number in use.
create sequence upid_seq;
select setval('upid_seq', greatest((select coalesce(max(upid::bigint), 0) from players where upid ~ '^\d+$'), 1));

-- A create request sent twice (a double tap, a retry after a timeout) returns the first UPID.
create table upid_create_requests (
  request_id text primary key,
  upid       text not null references players,
  created_at timestamptz not null default now()
);

-- A merged UPID is retired: it keeps its history and can never hold a contract again.
create function contracts_not_for_merged_player() returns trigger language plpgsql as $$
begin
  if new.valid_to is null and exists (select 1 from players where upid = new.upid and merged_into is not null) then
    raise exception 'UPID % was merged into another player and cannot hold a contract', new.upid;
  end if;
  return new;
end $$;
create trigger contracts_not_for_merged_player before insert or update on contracts
  for each row execute function contracts_not_for_merged_player();
