-- draft_pool() after the contracts cutover and the UPID registry.
--
--  * Ownership is read from `contracts` only. The open roster_assignments row was the stand-in until the
--    cutover (0004 marked it "remove at cutover"); it is the 2026 mirror now, and a player released since
--    would still read as owned.
--  * A player whose UPID was merged into another (players.merged_into, migration 0016) is left out. He
--    could show as eligible, and a pick of him would fail on the contracts trigger and pause the draft.
--
-- scripts/db/cutover_draft_rename.sql carries the same function for the renamed picks table; a test keeps
-- the two copies identical.

create or replace function draft_pool(p_draft_id text, for_round int default null)
returns table (
  upid text, name text, eligible boolean, reason text,
  player_type text, positions text, mlb_team text, fypd boolean,
  draft_rank int, drafted_overall int, owner text,
  eligible_rounds text, round_note text
) language sql stable as $$
  select p.upid, p.name, x.reason is null, x.reason,
         p.player_type, p.positions, p.mlb_team, p.fypd,
         r.rank, dp.overall, oc.team_abbr,
         case when x.base_reason is not null then 'none'
              when x.fypd_blocked then 'open_rounds_only'
              else 'all' end,
         case when x.base_reason is null and x.fypd_blocked then x.fypd_text end
    from drafts d
   cross join players p
    left join draft_picks_live dp on dp.draft_id = d.draft_id and dp.upid = p.upid
    left join draft_pool_overrides o on o.draft_id = d.draft_id and o.upid = p.upid
    left join draft_rankings r on r.draft_id = d.draft_id and r.upid = p.upid
    left join contracts oc on oc.upid = p.upid and oc.valid_to is null
   cross join lateral (
      select min(s.round) as lo, max(s.round) as hi, coalesce(bool_or(s.round = for_round), false) as is_round
        from draft_slots s where s.draft_id = d.draft_id and s.round_type = 'fypd'
   ) f
   cross join lateral (
      select case
        when dp.upid is not null then 'Already drafted (pick ' || dp.overall || ')'
        when o.action = 'exclude' then 'Excluded by admin: ' || o.reason
        when oc.upid is not null then 'Owned by ' || oc.team_abbr
        when o.action = 'include' then null
        when d.draft_type = 'prospect' and p.player_type is distinct from 'Farm'
          then 'Not a prospect (' || coalesce(p.player_type, 'no player type') || ')'
        when d.draft_type = 'keeper' and p.player_type is distinct from 'MLB'
          then 'Not an MLB player (' || coalesce(p.player_type, 'no player type') || ')'
        else null
      end as base_reason,
      -- would the FYPD rule keep him out of the FYPD rounds? (an admin include lifts it)
      (d.draft_type = 'prospect' and f.lo is not null and not coalesce(p.fypd, false)
        and o.action is distinct from 'include') as fypd_blocked,
      'Not FYPD eligible (' || case when f.lo = f.hi then 'round ' || f.lo else 'rounds ' || f.lo || '-' || f.hi end || ')' as fypd_text
   ) y
   cross join lateral (
      select y.base_reason, y.fypd_blocked, y.fypd_text,
             case when y.base_reason is not null then y.base_reason
                  when y.fypd_blocked and f.is_round then y.fypd_text
                  else null end as reason
   ) x
   where d.draft_id = p_draft_id
     and p.merged_into is null      -- a retired UPID is not a player any more (Spec 09)
$$;
