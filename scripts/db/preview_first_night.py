"""What would the nightly jobs do the first time FBP_LEAGUE_DB is on?

Run against a THROWAWAY database that has been migrated, imported and cut over (the
"First-night preview" workflow builds one). It runs the real jobs once, with live MLB
Stats API data, exactly as the bot's loop would, then prints every contract they ended
and every notice they queued. Refuses to run against anything but localhost.
"""
import os
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

import fbp_db  # noqa: E402
from league import jobs, notify  # noqa: E402
from lineups.mlb_api import fetch_fielding, fetch_player_positions, fetch_prospect_stats, fetch_schedule  # noqa: E402

url = os.environ["DATABASE_URL"]
if (urlparse(url).hostname or "") not in ("localhost", "127.0.0.1", "::1"):
    sys.exit("preview_first_night.py only runs against a local throwaway database")

ET = ZoneInfo("America/New_York")
now = datetime.now(tz=ET).replace(hour=7, minute=0, second=0, microsecond=0)   # after the nightly hour

with psycopg.connect(url, autocommit=True) as conn:
    # Every argument the bot's loop passes (commands/league_jobs.py), from the same sources.
    break_start = (fbp_db.auction_calendar() or {}).get("all_star_break_start")
    report = jobs.run_due_jobs(conn, now=now, fetch_prospect_stats=fetch_prospect_stats,
                               all_star_break_start=date.fromisoformat(break_start) if break_start else None,
                               fetch_schedule=fetch_schedule, fetch_player_positions=fetch_player_positions,
                               fetch_fielding=fetch_fielding)
    print(f"== jobs, as of {now:%Y-%m-%d %H:%M} ET ==")
    for name, res in report.items():
        print(f"  {name}: " + (res.get("message") or res.get("error") or res.get("reason") or ""))

    cur = conn.cursor(row_factory=dict_row)
    cur.execute("""select c.team_abbr, p.name, c.kind, coalesce(c.prospect_type, c.tier) as what, c.end_reason,
                          s.mlb_debut, s.pa, s.ip, s.appearances, s.age
                     from contracts c join players p using (upid) left join prospect_status s using (upid)
                    where c.valid_to is not null order by c.end_reason, c.team_abbr, p.name""")
    ended = cur.fetchall()
    print(f"\n== contracts ended: {len(ended)} ==")
    for r in ended:
        print(f"  {r['end_reason']:10} {r['team_abbr']:4} {r['name']:26} {r['what']:3} debut {r['mlb_debut']} "
              f"PA {r['pa']} IP {r['ip']} G {r['appearances']} age {r['age']}")

    cur.execute("""select kind, team_abbr, payload->>'player' as player, payload->>'debut' as debut,
                          payload->>'over' as over, payload->>'detail' as detail
                     from notifications order by kind, team_abbr, 3""")
    notes = cur.fetchall()
    print(f"\n== notices queued (each one becomes a Discord DM): {len(notes)} ==")
    for r in notes:
        print(f"  {r['kind']:20} {r['team_abbr'] or '':4} {r['player'] or '':26} {r['debut'] or r['over'] or r['detail'] or ''}")

    dms = notify.due(conn, now, limit=1000)
    print(f"\n== Discord DMs the bot would send, word for word: {len(dms)} ==")
    for d in dms:
        print(f"--- to {d['team']}\n{d['text']}")

    cur.execute("select kind, count(*) as n, sum(amount) as total from wb_ledger where kind <> 'opening_balance' group by 1")
    print("\n== WizBucks rows written ==")
    for r in cur.fetchall() or [{"kind": "none", "n": 0, "total": 0}]:
        print(f"  {r['kind']}: {r['n']} row(s), ${r['total']}")

    cur.execute("""select c.prospect_type, count(*) as n, count(s.mlb_debut) as debuted
                     from contracts c left join prospect_status s using (upid)
                    where c.valid_to is null and c.kind = 'prospect' group by 1 order by 1""")
    print("\n== prospects still under contract ==")
    for r in cur.fetchall():
        print(f"  {r['prospect_type']}: {r['n']} ({r['debuted']} have an MLB debut on record)")
