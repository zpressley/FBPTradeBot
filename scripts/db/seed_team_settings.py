"""Copy team colours and themes from the JSON files into team_settings (migration 0015).

Run it once, right before FBP_SETTINGS_DB is switched on. Safe to run again while the flag is
still off; do not run it after, or it puts the JSON files' older values back.

    python scripts/db/seed_team_settings.py
"""
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from league import team_settings  # noqa: E402
from scripts.db.common import connect  # noqa: E402

if __name__ == "__main__":
    with connect() as conn:
        with conn.transaction():
            done = team_settings.seed_from_json(conn, REPO_ROOT)
    print(f"team_settings: {done['colors']} colour sets, {done['themes']} themes"
          + (f"; skipped unknown teams {done['skipped']}" if done["skipped"] else ""))
