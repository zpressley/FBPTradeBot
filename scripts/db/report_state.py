"""Read-only: row counts that show how far the cutover has gone. Prints counts only."""
import os

import psycopg

TABLES = ["contracts", "wb_ledger", "roster_slots", "prospect_draft_slots", "trades_live", "trades",
          "drafts", "draft_slots", "draft_picks_live", "draft_picks", "league_windows", "upid_audit"]


def main():
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        for t in TABLES:
            if conn.execute("select to_regclass(%s)", (t,)).fetchone()[0] is None:
                print(f"{t:24} (no such table)")
                continue
            print(f"{t:24} {conn.execute(f'select count(*) from {t}').fetchone()[0]}")
        print("migrations:", conn.execute("select max(version) from schema_migrations").fetchone()[0])
        for row in conn.execute("select draft_id, status, is_test from drafts order by 1"):
            print("draft:", *row)
        for row in conn.execute("select season, window_name, opens_at, closes_at from league_windows order by opens_at"):
            print("window:", *row)


if __name__ == "__main__":
    main()
