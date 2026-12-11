"""Undo the forced graduations of 2026-12-11 (an admin correction, one transaction).

The graduation job treated last season's All-Star break date as "now" and graduated every
prospect over a limit the night the jobs were switched on. For every contract that ended as
'graduated' at or after --since:

  * if the keeper contract the graduation opened is still open: delete it, reopen the prospect
    contract exactly as it was, and put the player back in the farm slot;
  * if that keeper contract has since been released (the player is a free agent on purpose):
    leave him a free agent and clear the keeper tier the graduation left him carrying.

    python scripts/db/undo_graduations.py --since 2026-12-11T00:00:00Z --by WAR [--dry-run]
"""
import argparse
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from psycopg.rows import dict_row  # noqa: E402

from league import actions  # noqa: E402
from scripts.db.common import connect  # noqa: E402


class _DryRun(Exception):
    pass


def undo(conn, since, by):
    actions.require_admin(conn, by)
    cur = conn.cursor(row_factory=dict_row)
    cur.execute("""select o.id, o.upid, o.team_abbr, o.prospect_type, o.valid_to, p.name
                     from contracts o join players p using (upid)
                    where o.end_reason = 'graduated' and o.valid_to >= %s
                    order by o.team_abbr, p.name for update of o""", (since,))
    restored = freed = 0
    for o in cur.fetchall():
        cur.execute("""select id, tier, valid_to, end_reason from contracts
                        where upid = %s and acquired_via = 'graduation' and valid_from >= %s
                        order by id""", (o["upid"], o["valid_to"]))
        made = cur.fetchall()
        if len(made) != 1:
            raise SystemExit(f"{o['name']} ({o['upid']}): expected one graduation contract, found {len(made)}; nothing changed")
        n = made[0]
        if n["valid_to"] is None:
            cur.execute("select count(*) as n from contracts where upid = %s and id > %s", (o["upid"], n["id"]))
            if cur.fetchone()["n"]:
                raise SystemExit(f"{o['name']} ({o['upid']}): has a later contract; nothing changed")
            cur.execute("delete from contracts where id = %s", (n["id"],))
            cur.execute("update contracts set valid_to = null, end_reason = null where id = %s", (o["id"],))
            cur.execute("""insert into roster_slots (upid, slot) values (%s, 'farm')
                           on conflict (upid) do update set slot = 'farm', updated_at = now()""", (o["upid"],))
            what = f"back to a {o['prospect_type']} prospect on {o['team_abbr']} (farm)"
            restored += 1
        else:
            cur.execute("update players set carried_tier = null where upid = %s and carried_tier = %s", (o["upid"], n["tier"]))
            what = f"stays a free agent ({n['end_reason']}); carried tier {n['tier']} cleared"
            freed += 1
        text = f"Correction: the 2026-12-11 forced graduation of {o['name']} was a system error and is undone: {what}."
        cur.execute("""insert into player_events (id, season, ts, update_type, event, source, admin, upid, player_name,
                                                  owner_abbr, source_file, id_generated)
                       values (%s, %s, %s, 'correction', %s, %s, %s, %s, %s, %s, %s, false)""",
                    (str(uuid.uuid4()), actions._season(conn, None), datetime.now(timezone.utc), text,
                     actions.EVENT_SOURCE, by, o["upid"], o["name"], o["team_abbr"], actions.EVENT_SOURCE))
        print(f"  {o['team_abbr']:4} {o['name']:26} {what}")
    return restored, freed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True)
    ap.add_argument("--by", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    since = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
    with connect() as conn:
        try:
            with conn.transaction():
                restored, freed = undo(conn, since, args.by)
                if args.dry_run:
                    raise _DryRun()
        except _DryRun:
            print(f"--dry-run: would restore {restored} prospect contract(s) and clear {freed} carried tier(s). Nothing written.")
            return
    print(f"restored {restored} prospect contract(s); cleared {freed} carried tier(s).")


if __name__ == "__main__":
    main()
