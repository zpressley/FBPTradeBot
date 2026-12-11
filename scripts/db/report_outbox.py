"""Read-only: every Discord DM the bot would send from the live outbox, word for word."""
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from league import notify  # noqa: E402
from scripts.db.common import connect  # noqa: E402

with connect() as conn:
    conn.execute("set transaction read only")
    counts = conn.execute("""select kind, count(*) filter (where sent_at is null), count(*) filter (where sent_at is not null)
                               from notifications group by 1 order by 1""").fetchall()
    print("== outbox: kind, unsent, sent ==")
    for kind, unsent, sent in counts:
        print(f"  {kind:22} {unsent:4} {sent:4}" + ("" if kind in notify.TEMPLATES else "   (no template: never sent)"))
    dms = notify.due(conn, datetime.now(timezone.utc), limit=1000)
    print(f"== DMs due now: {len(dms)}; per team: {dict(Counter(d['team'] for d in dms))} ==")
    for d in dms:
        print(f"--- to {d['team']}" + ("" if d["discord_id"] else "  (NO DISCORD ID: cannot be delivered)"))
        print(d["text"])
