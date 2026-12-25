"""The sender's half of the notifications outbox (Spec 04, "Discord"; migration 0004).

Actions queue rows in `notifications` inside their own transaction and send nothing. This module
decides which rows are due and what each one says; `commands/notifications.py` is the thin cog that
hands the text to Discord and reports back. A row is marked sent only after Discord accepts it, a
failure retries with backoff, and after MAX_ATTEMPTS the row is left for an admin to look at.

Only the kinds with a template below are sent. Rows of other kinds (the draft's) wait in the outbox
until their own templates are written.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row

ET = ZoneInfo("America/New_York")
SITE = "https://www.pantheonleagues.com"
MAX_ATTEMPTS = 5


def _rule_change(p):
    return (f"**League rule change**\n{p['label']} is now **{p['new_value']}** (was {p['old_value']}).\n"
            f"Why: {p['reason']}\n{SITE}/")


def _roster_illegal(p):
    due = datetime.fromisoformat(p["due_at"]).astimezone(ET)
    due_text = f"{due:%A, %B} {due.day} at {due:%I:%M %p} ET".replace(" 0", " ")
    return (f"**Your roster is over a limit**: {p['detail']}.\n"
            f"You have until {due_text} to fix it. Until then the only roster moves you can make are ones "
            "that fix it. After that your roster and lineup are locked until you drop a player.\n"
            f"{SITE}/dashboard.html")


def _day(iso):
    d = datetime.fromisoformat(iso)
    return f"{d:%A, %B} {d.day}"


def _debut_fee_due(p):
    head = f"**{p['player']} made his MLB debut** on {_day(p['debut'])}."
    if p["september_exempt"]:
        return (f"{head}\nIt was a September debut, so there is no debut fee and his contract is not voided. "
                "He can't go on your roster until he is upgraded to a Purchased Contract.")
    return (f"{head}\nHe is on a Development Contract, so a ${p['fee']} debut fee is due by {_day(p['deadline'])}. "
            "If it isn't paid by then, his contract is voided.\n"
            "The site can't take this payment yet: ask a league admin to record it.")


def _graduation_eligible(p):
    return (f"**{p['player']} is over the prospect limits**: {', '.join(p['over'])}.\n"
            "He can be graduated to a keeper contract now. If he is still a prospect at the All-Star break, "
            "he is graduated then.")


# ---- the trade portal (Spec 05, "Notifications"). Every DM links straight to the offer.

def _offer(p):
    return f"{SITE}/trade.html?offer={p['trade_id']}"


def _trade_offer(p):
    return f"**New trade offer from {p['from_team']}** ({p['trade_id']}).\n{_offer(p)}"


def _trade_countered(p):
    return f"**{p['from_team']} countered** your offer {p['countered_from']} with {p['trade_id']}.\n{_offer(p)}"


def _trade_comment(p):
    return f"**{p['by']} commented** on trade {p['trade_id']}.\n{_offer(p)}"


def _trade_accepted(p):
    tail = " Everyone has accepted, so it now waits on an admin." if p.get("fully_accepted") else ""
    return f"**{p['by']} accepted** trade {p['trade_id']}.{tail}\n{_offer(p)}"


def _trade_rejected(p):
    return f"**{p['by']} rejected** trade {p['trade_id']}: {p['reason']}\n{_offer(p)}"


def _trade_withdrawn(p):
    if p.get("auto"):
        return f"**Trade {p['trade_id']} was withdrawn automatically**: {p['reason']}\n{_offer(p)}"
    return f"**{p['by']} withdrew** trade {p['trade_id']}.\n{_offer(p)}"


def _trade_expired(p):
    return f"**Your offer {p['trade_id']} expired** after 7 days with no answer.\n{_offer(p)}"


def _trade_approved(p):
    return f"**Trade {p['trade_id']} is approved** (by {p['approved_by']}) and has been applied.\n{_offer(p)}"


def _trade_voided(p):
    return f"**Trade {p['trade_id']} was voided** by {p['by']}: {p['reason']}\n{_offer(p)}"


def _trade_admin_card(p):
    return f"**Trade {p['trade_id']} is accepted by every team** and waits on an admin.\n{SITE}/admin.html#trades"


def _trade_post(p):
    return p["text"]


def _rater_invite(p):
    return (f"**Would you rather? {p['label']}**\n{p['target']} quick picks between two players. Your picks are different "
            "from everyone else's, and together they set the draft rankings (best available and autopick). "
            f"They are used for nothing else.\n{SITE}/rater.html")


# graduation_eligible is written but not switched on. The first night would send about two dozen of
# them at once, in December, and there is no page yet where a manager can graduate a player. Add it
# here when there is; the queued rows wait in the outbox until then.
TEMPLATES = {"rule_change": _rule_change, "roster_illegal": _roster_illegal, "debut_fee_due": _debut_fee_due,
             "trade_offer": _trade_offer, "trade_countered": _trade_countered, "trade_comment": _trade_comment,
             "trade_accepted": _trade_accepted, "trade_rejected": _trade_rejected, "trade_withdrawn": _trade_withdrawn,
             "trade_expired": _trade_expired, "trade_approved": _trade_approved, "trade_voided": _trade_voided,
             "trade_admin_card": _trade_admin_card, "trade_post": _trade_post, "rater_invite": _rater_invite}

# Kinds that go to a channel instead of a team's DMs: the name the cog maps to a channel id.
CHANNELS = {"trade_post": "trades", "trade_admin_card": "trade_admins"}


def due(conn, now, limit=25):
    """Unsent rows this module can send, oldest first: [{'id', 'team', 'discord_id', 'channel', 'text'}].
    `channel` is None for a DM, else a name from CHANNELS."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""select n.id, n.kind, n.team_abbr, n.payload, t.discord_id
                         from notifications n left join teams t on t.abbr = n.team_abbr
                        where n.sent_at is null and n.kind = any(%s) and n.attempts < %s
                          and (n.next_attempt_at is null or n.next_attempt_at <= %s)
                        order by n.id limit %s""", (list(TEMPLATES), MAX_ATTEMPTS, now, limit))
        rows = cur.fetchall()
    return [{"id": r["id"], "team": r["team_abbr"], "discord_id": r["discord_id"], "channel": CHANNELS.get(r["kind"]),
             "text": TEMPLATES[r["kind"]](r["payload"])} for r in rows]


def mark_sent(conn, notification_id, now):
    conn.execute("update notifications set sent_at = %s, last_error = null where id = %s", (now, notification_id))


def mark_failed(conn, notification_id, error, now):
    """Record a failed send and when to try again (2, 4, 8, 16 minutes). True when that was the last try."""
    row = conn.execute("""update notifications
                             set attempts = attempts + 1, last_error = %s,
                                 next_attempt_at = %s + make_interval(mins => (2 ^ (attempts + 1))::int)
                           where id = %s returning attempts""", (str(error)[:500], now, notification_id)).fetchone()
    return row[0] >= MAX_ATTEMPTS
