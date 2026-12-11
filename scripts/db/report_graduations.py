"""Read-only: every contract the jobs graduated, and what the player holds now."""
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from psycopg.rows import dict_row  # noqa: E402

from scripts.db.common import connect  # noqa: E402

with connect() as conn:
    conn.execute("set transaction read only")
    cur = conn.cursor(row_factory=dict_row)
    cur.execute("""select o.upid, p.name, o.team_abbr, o.prospect_type, o.valid_to as graduated_at,
                          n.id as new_id, n.tier as new_tier, n.valid_to as new_ended, n.end_reason as new_end_reason,
                          rs.slot, p.carried_tier
                     from contracts o join players p using (upid)
                     left join contracts n on n.upid = o.upid and n.acquired_via = 'graduation' and n.valid_from >= o.valid_to
                     left join roster_slots rs on rs.upid = o.upid
                    where o.end_reason = 'graduated' order by o.team_abbr, p.name""")
    rows = cur.fetchall()
    print(f"== {len(rows)} graduated contract(s) ==")
    for r in rows:
        state = f"released ({r['new_end_reason']}), carried tier {r['carried_tier']}" if r["new_ended"] else f"keeper {r['new_tier']}, slot {r['slot']}"
        print(f"  {r['team_abbr']:4} {r['name']:26} upid {r['upid']:>5} was {r['prospect_type']} graduated {r['graduated_at']:%Y-%m-%d %H:%M} -> now {state}")
    cur.execute("select job_name, last_run_at, last_result, consecutive_failures, last_error from job_runs order by 1")
    print("== job_runs ==")
    for r in cur.fetchall():
        print(f"  {r['job_name']}: {r['last_run_at']} | {r['last_result'] or r['last_error']}")
    cur.execute("select kind, count(*) n, count(sent_at) sent from notifications group by 1 order by 1")
    print("== notifications ==")
    for r in cur.fetchall():
        print(f"  {r['kind']}: {r['n']} queued, {r['sent']} sent")
    cur.execute("select team_abbr, rule, detail, due_at, cleared_at from roster_violations order by 1")
    print("== roster_violations ==")
    for r in cur.fetchall():
        print(f"  {r['team_abbr']} {r['rule']} {r['detail']} due {r['due_at']} cleared {r['cleared_at']}")
    cur.execute("select kind, count(*) n, sum(amount) total from wb_ledger group by 1 order by 1")
    print("== wb_ledger ==")
    for r in cur.fetchall():
        print(f"  {r['kind']}: {r['n']} rows, ${r['total']}")
