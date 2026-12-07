-- 0014_rule_changes.sql
-- League rules are settings, and changing one is loud (Zach, 2026-11-28 and 2026-12-07).
--
-- The rules already live in tables (roster_limits, prospect_limits, wb_prices,
-- wb_installments, wb_rollover_caps, wb_finish_rewards, contract_tiers). Until now a rule
-- changed by editing a row, silently. From here:
--
--   * One admin proposes a change with a reason; a different admin approves it. The
--     database refuses an approval by the proposer.
--   * Approval is what writes the new value (league.actions.decide_rule_change), and it
--     queues a Discord DM to every team. The website shows approved changes as a banner
--     for a week.
--   * A rules table can't be updated or have a row deleted any other way: the trigger
--     below refuses unless the approving transaction has set fbp.rule_change. Inserts stay
--     open, so a migration can seed a new season. A migration that has to correct a value
--     sets fbp.rule_change itself, as the one deliberate exception.

create table rule_changes (
  id          bigserial primary key,
  table_name  text    not null,
  column_name text    not null,
  row_key     jsonb   not null,                -- the row the rule lives in, e.g. {"season": 2027}
  label       text    not null,                -- what managers read: "SP maximum (2027)"
  old_value   numeric,
  new_value   numeric not null check (new_value >= 0),
  reason      text    not null check (btrim(reason) <> ''),
  proposed_by text    not null references teams,
  proposed_at timestamptz not null,
  status      text    not null default 'proposed' check (status in ('proposed', 'approved', 'rejected')),
  decided_by  text    references teams,
  decided_at  timestamptz,
  check (old_value is distinct from new_value),
  check ((status = 'proposed') = (decided_at is null)),
  check ((decided_at is null) = (decided_by is null)),
  -- the second admin: nobody approves a change they proposed (they may withdraw it, as a rejection)
  constraint rule_changes_second_admin check (status <> 'approved' or decided_by <> proposed_by)
);

-- one open proposal per rule at a time
create unique index rule_changes_one_open on rule_changes (table_name, column_name, row_key)
  where status = 'proposed';
create index rule_changes_approved_idx on rule_changes (decided_at) where status = 'approved';

create function rules_change_guard() returns trigger language plpgsql as $$
begin
  if current_setting('fbp.rule_change', true) = 'on' then
    if tg_op = 'DELETE' then return old; end if;
    return new;
  end if;
  raise exception 'league rules in % change only through an approved rule change', tg_table_name
    using errcode = 'P0001';
end $$;

create trigger rules_change_guard before update or delete on roster_limits
  for each row execute function rules_change_guard();
create trigger rules_change_guard before update or delete on prospect_limits
  for each row execute function rules_change_guard();
create trigger rules_change_guard before update or delete on wb_prices
  for each row execute function rules_change_guard();
create trigger rules_change_guard before update or delete on wb_installments
  for each row execute function rules_change_guard();
create trigger rules_change_guard before update or delete on wb_rollover_caps
  for each row execute function rules_change_guard();
create trigger rules_change_guard before update or delete on wb_finish_rewards
  for each row execute function rules_change_guard();
create trigger rules_change_guard before update or delete on contract_tiers
  for each row execute function rules_change_guard();
