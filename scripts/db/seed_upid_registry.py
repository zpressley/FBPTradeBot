"""One-time: carry the "approved duplicate" flags from data/upid_database.json into Postgres.

Those flags are Zach's hand-made list of different players who share a name. Without them
every such pair shows up as a suspected duplicate. Writing them also marks the registry as
managed in Postgres: from then on import_json.py leaves players and player_aliases alone.
Safe to run twice.
"""
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from psycopg.types.json import Jsonb  # noqa: E402

from scripts.db.common import connect  # noqa: E402


def seed(conn, upid_db) -> int:
    flagged = [upid for upid, rec in upid_db.get("by_upid", {}).items()
               if str(rec.get("approved_dupes", "")).upper() == "TRUE"]
    with conn.transaction():
        rows = conn.execute("""update players set approved_duplicate = true
                                where upid = any(%s) and not approved_duplicate and merged_into is null
                            returning upid""", (flagged,)).fetchall()
        for (upid,) in rows:
            conn.execute("insert into upid_audit (by, action, upid, detail) values ('seed', 'approved_duplicate', %s, %s)",
                         (upid, Jsonb({"approved": True, "from": "data/upid_database.json"})))
    return len(rows)


if __name__ == "__main__":
    with connect() as conn:
        n = seed(conn, json.loads((REPO_ROOT / "data" / "upid_database.json").read_text(encoding="utf-8")))
        print(f"marked {n} player(s) as approved duplicates")
