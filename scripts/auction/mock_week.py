"""A full mock auction week on a LOCAL database, through the API and the scheduler (Spec 02, "Dry run").

    DATABASE_URL=postgresql://fbp:fbp@127.0.0.1:5432/fbp_x python3 scripts/auction/mock_week.py [--keep]
    DATABASE_URL=... python3 scripts/auction/mock_week.py --cleanup        # remove a kept run

It refuses any database that is not on this machine: it funds teams, bids, resolves, and then deletes
what it made (the WizBucks ledger is append-only, so the clean-up uses the ledger maintenance switch).

What runs: the real FastAPI routes in health.py with FBP_AUCTION_DB on and a controlled clock (team
identity is the X-FBP-Team header, as the Worker sends it), then the bot's auction_tick database path
with a stand-in Discord channel. Nothing is sent to Discord and nothing is committed to git; both are
replaced, counted and reported.

The week is Mon 2027-04-05. Five teams (T1 = worst standings ... T5) and five unowned Farm prospects:
opening bids, refused bids for each rule, challenges including a priority match and a Friday raise, a
Match, a Forfeit, one prospect with no decision, a team whose balance drops before Sunday so it cannot
pay for both its wins, the Sunday 10:00am resolution, and the announcement retry guard.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

ET = ZoneInfo("America/New_York")
CAL = {"start": "2027-03-08", "all_star_break_start": "2027-07-12", "restart": "2027-07-19",
       "playoffs_start": "2027-11-29", "season": 2027}
WEEK = date(2027, 4, 5)
BY = "auction-mock"
OPENING = (60, 40, 100, 50, 30)          # T1..T5
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def at(day, hour, minute=0):
    return datetime(2027, 4, 5 + day, hour, minute, tzinfo=ET)


class Report:
    def __init__(self):
        self.failed = []

    def check(self, ok, what):
        print(("  ok    " if ok else "  FAIL  ") + what)
        if not ok:
            self.failed.append(what)


def cleanup(conn, upids=None):
    """Remove the mock week in one transaction, so a failure leaves all of it for another try."""
    with conn.transaction():
        if upids is None:
            upids = [r[0] for r in conn.execute("select distinct upid from auction_bids where week_start = %s", (WEEK,))]
        upids = list(upids)
        conn.execute("delete from auction_results where week_start = %s", (WEEK,))
        conn.execute("delete from auction_decisions where week_start = %s", (WEEK,))
        conn.execute("delete from auction_bids where week_start = %s", (WEEK,))
        conn.execute("delete from auction_weeks where week_start = %s", (WEEK,))
        conn.execute("delete from player_events where update_type = 'auction_win' and upid = any(%s) and ts >= %s",
                     (upids, at(0, 0)))
        won = "upid = any(%s) and acquired_via = 'auction' and valid_from >= %s"      # this week's wins only
        conn.execute(f"delete from roster_slots where upid in (select upid from contracts where {won})", (upids, at(0, 0)))
        conn.execute(f"delete from contracts where {won}", (upids, at(0, 0)))
        conn.execute("set fbp.ledger_maintenance = 'on'")       # append-only ledger; local clean-up only
        conn.execute("delete from wb_ledger where created_by = %s or (ref_type = 'auction' and ref_id = %s)",
                     (BY, WEEK.isoformat()))
        conn.execute("reset fbp.ledger_maintenance")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--keep", action="store_true", help="leave the week in the database (to look at the page)")
    ap.add_argument("--cleanup", action="store_true", help="only remove a kept run")
    args = ap.parse_args()

    url = os.environ.get("DATABASE_URL", "")
    host = urlparse(url).hostname or ""
    if host not in LOCAL_HOSTS:
        raise SystemExit(f"mock_week.py only runs against a local database; DATABASE_URL points at {host or 'nothing'!r}.")

    import psycopg

    db = psycopg.connect(url, autocommit=True)
    if args.cleanup:
        cleanup(db)
        print("Removed the mock week.")
        return 0
    if db.execute("select 1 from auction_weeks where week_start = %s", (WEEK,)).fetchone():
        raise SystemExit(f"An auction week starting {WEEK} already exists. Run with --cleanup first.")

    # The API, in this process: flag on, a clock we set, the 2027 calendar, no Discord, no git.
    os.environ["FBP_AUCTION_DB"] = "1"
    os.environ.setdefault("DISCORD_TOKEN", "mock-week")
    os.environ.setdefault("BOT_API_KEY", "mock-week-key")
    import fbp_db
    import health
    from commands.auction import Auction
    from fastapi.testclient import TestClient

    clock = {"now": at(0, 16)}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"].astimezone(tz) if tz else clock["now"]

    git_commits, discord_posts = [], []
    health.datetime = Clock
    health._commit_and_push = lambda *a, **k: git_commits.append(a) or True
    health._schedule_bot_coro = lambda coro: (discord_posts.append("api"), coro.close())
    fbp_db.auction_calendar = lambda: CAL

    order = fbp_db.priority_order()
    t1, t2, t3, t4, t5 = order[:5]
    roles = dict(db.execute("select abbr, role from teams where active").fetchall())
    admin = next(t for t in order if roles.get(t) == "admin")
    plain = next(t for t in order if roles.get(t) != "admin")
    prospects = db.execute("""
        select p.upid, p.name from players p
         where p.player_type = 'Farm' and p.merged_into is null
           and not exists (select 1 from contracts c where c.upid = p.upid and c.valid_to is null)
           and not exists (select 1 from roster_assignments a where a.upid = p.upid and a.valid_to is null)
         order by p.rank nulls last, p.name, p.upid limit 5""").fetchall()
    (p1, n1), (p2, n2), (p3, n3), (p4, n4), (p5, n5) = prospects
    upids = [p1, p2, p3, p4, p5]
    names = dict(prospects)
    print(f"Priority (worst first): {', '.join(order)}")
    print("Teams: " + ", ".join(f"T{i + 1}={t} ${amt}" for i, (t, amt) in enumerate(zip(order[:5], OPENING))))
    print("Prospects: " + ", ".join(f"p{i + 1}={n} ({u})" for i, (u, n) in enumerate(prospects)))

    rep = Report()
    client = TestClient(health.app)
    key = os.environ["BOT_API_KEY"]
    outbox_before = db.execute("select count(*) from notifications").fetchone()[0]

    def balance(team):
        return db.execute("select coalesce(sum(balance), 0)::int from wb_balances where team_abbr = %s", (team,)).fetchone()[0]

    def bid(team, upid, bid_type, amount, body_team=None):
        headers = {"X-API-Key": key}
        if team:
            headers["X-FBP-Team"] = team
        return client.post("/api/auction/bid", headers=headers, json={
            "team": body_team or team or "WAR", "prospect_id": upid, "amount": amount, "bid_type": bid_type})

    def accepted(label, resp):
        rep.check(resp.status_code == 200, f"{label}: accepted" + ("" if resp.status_code == 200 else f" -- got {resp.status_code} {resp.text}"))

    def refused(label, resp, needle, status=400):
        detail = str(resp.json().get("detail", "")) if resp.headers.get("content-type", "").startswith("application/json") else resp.text
        rep.check(resp.status_code == status and needle.lower() in detail.lower(),
                  f"{label}: refused ({resp.status_code}) \"{detail}\"")

    def decide(team, upid, decision):
        return client.post("/api/auction/match", headers={"X-API-Key": key, "X-FBP-Team": team},
                           json={"team": team, "prospect_id": upid, "decision": decision})

    try:
        # Set the five balances exactly, whatever the teams hold now.
        for team, target in zip(order[:5], OPENING):
            diff = target - balance(team)
            if diff > 0:
                db.execute("select wb_credit(%s, %s, 'opening_balance', 'IN_SEASON', 2027, null, null, null, 'auction mock week', %s)", (team, diff, BY))
            elif diff < 0:
                db.execute("select wb_spend(%s, %s, 'admin_adjustment', 'IN_SEASON', 2027, null, null, null, 'auction mock week', %s)", (team, -diff, BY))

        print("\nMonday 4:00pm ET, opening bids")
        refused("a bid with no verified team", bid(None, p1, "OB", 10), "X-FBP-Team", status=401)
        accepted(f"{t3} opens {n1} at $10", bid(t3, p1, "OB", 10))
        refused(f"{t3} tries a second opening bid", bid(t3, p2, "OB", 10), "already placed an originating bid")
        refused(f"{t4} tries to open {n1} too", bid(t4, p1, "OB", 10), "already has an originating bid")
        r = bid(t4, p2, "OB", 25, body_team=t1)
        accepted(f"{t4} opens {n2} at $25 (the request body claimed {t1})", r)
        rep.check(r.status_code == 200 and r.json()["team"] == t4, f"the bid is {t4}'s: the header is the identity, not the body")
        accepted(f"{t5} opens {n3} at $10", bid(t5, p3, "OB", 10))
        refused(f"{t1} opens {n4} at $5", bid(t1, p4, "OB", 5), "at least $10")
        accepted(f"{t1} opens {n4} at $10", bid(t1, p4, "OB", 10))
        accepted(f"{t2} opens {n5} at $40 (all its WizBucks)", bid(t2, p5, "OB", 40))
        refused(f"{t2} challenges during the opening window", bid(t2, p1, "CB", 20), "Challenge bids are only allowed")

        print("\nWednesday noon, challenges")
        clock["now"] = at(2, 12)
        refused(f"{t3} challenges its own prospect", bid(t3, p1, "CB", 20), "own OB")
        refused(f"{t1} challenges {n1} at $12", bid(t1, p1, "CB", 12), "at least $5 above")
        accepted(f"{t1} challenges {n1} at $15", bid(t1, p1, "CB", 15))
        refused(f"{t2} (nothing left) challenges {n1} at $20", bid(t2, p1, "CB", 20), "")
        accepted(f"{t5} challenges {n1} at $20", bid(t5, p1, "CB", 20))
        refused(f"{t1}, outbid, challenges {n1} again the same day", bid(t1, p1, "CB", 25), "today")
        accepted(f"{t1} priority-matches {n2} at $25 (lower seed than {t4})", bid(t1, p2, "CB", 25))
        accepted(f"{t3} challenges {n3} at $15", bid(t3, p3, "CB", 15))

        print("\nThursday noon")
        clock["now"] = at(3, 12)
        accepted(f"{t1} raises on {n1} to $25 (every dollar now committed)", bid(t1, p1, "CB", 25))
        refused(f"{t1} challenges {n3} at $20 with $0 available", bid(t1, p3, "CB", 20), "")
        me = client.get("/api/auction/current", headers={"X-API-Key": key, "X-FBP-Team": t1}).json()["me"]
        rep.check((me["balance"], me["committed"], me["available"]) == (60, 60, 0), f"{t1}'s board: balance $60, committed $60, available $0 -- got {me}")

        print("\nFriday noon")
        clock["now"] = at(4, 12)
        refused(f"{t4} makes a first challenge on {n3} on Friday", bid(t4, p3, "CB", 20), "Friday")
        accepted(f"{t5} raises on {n1} to $30 (it challenged earlier in the week)", bid(t5, p1, "CB", 30))

        print("\nFriday 9:30pm")
        clock["now"] = at(4, 21, 30)
        refused(f"{t1} challenges after the close", bid(t1, p1, "CB", 35), "")

        print("\nSaturday 10:00am, match or forfeit")
        clock["now"] = at(5, 10)
        refused(f"{t5} tries to decide {t3}'s prospect", decide(t5, p1, "match"), "Only the originating manager")
        accepted(f"{t3} matches $30 on {n1}", decide(t3, p1, "match"))
        refused(f"{t3} changes its mind", decide(t3, p1, "forfeit"), "final")
        accepted(f"{t4} forfeits {n2}", decide(t4, p2, "forfeit"))
        print(f"        ({t5} records no decision on {n3})")

        # T1 spends elsewhere before Sunday: it can no longer pay for both its wins.
        db.execute("select wb_spend(%s, 30, 'admin_adjustment', 'IN_SEASON', 2027, null, null, null, 'auction mock week', %s)", (t1, BY))
        print(f"        ({t1}'s balance drops to ${balance(t1)}: it leads {n2} at $25 and {n4} at $10)")

        # ---- the scheduler: the cog's database tick with a stand-in channel
        class Channel:
            def __init__(self):
                self.sent = []

            async def send(self, content):
                self.sent.append(content)

        class Cog:
            _ob_open_week = None
            _db_alert_week = None
            auction_channel, admin_channel = Channel(), Channel()

            async def _send_ob_open_alert(self):
                pass

            async def _get_auction_channel(self):
                return self.auction_channel

            async def _get_admin_log_channel(self):
                return self.admin_channel

            def _admin_mention(self):
                return "@admin"

        cog = Cog()

        def week_row():
            return db.execute("select status, resolved_by, announced_at from auction_weeks where week_start = %s", (WEEK,)).fetchone()

        print("\nSunday 9:59am, scheduler tick")
        asyncio.run(Auction._auction_tick_db(cog, at(6, 9, 59)))
        rep.check(week_row()[0] == "open", "the week is still open one minute before the deadline")

        print("\nSunday 10:00am, scheduler tick")
        clock["now"] = at(6, 10)
        asyncio.run(Auction._auction_tick_db(cog, at(6, 10)))
        status, resolved_by, announced_at = week_row()
        rep.check(status == "resolved" and resolved_by == "scheduler", f"the week is resolved by the scheduler -- {status}, {resolved_by}")
        rep.check(len(cog.auction_channel.sent) == 1 and announced_at is not None, "one announcement was handed to the (stand-in) channel and announced_at is set")
        for line in (cog.auction_channel.sent[0].split("\n") if cog.auction_channel.sent else []):
            print("        | " + line)
        asyncio.run(Auction._auction_tick_db(cog, at(6, 10, 1)))
        rep.check(len(cog.auction_channel.sent) == 1, "a second tick announces nothing and resolves nothing")

        r = client.post("/api/admin/auction/resolve-now", headers={"X-API-Key": key, "X-FBP-Team": plain}, json={"announce_discord": False})
        rep.check(r.status_code == 403, f"{plain} (not an admin) pressing resolve-now: {r.status_code}")
        r = client.post("/api/admin/auction/resolve-now", headers={"X-API-Key": key, "X-FBP-Team": admin}, json={"announce_discord": False})
        rep.check(r.status_code == 200 and r.json()["already_resolved"] is True, f"{admin} (admin) pressing resolve-now: already resolved, nothing changes")

        # ---- what the database holds
        print("\nResults")
        expected = {p1: (t3, 30, "OB_MATCH", []), p2: (t4, 25, "OB_ONLY", [t1]), p3: (t3, 15, "CB_WIN", []),
                    p4: (t1, 10, "OB_ONLY", []), p5: (t2, 40, "OB_ONLY", [])}
        got = {u: (t, a, o, d or []) for u, t, a, o, d in db.execute(
            "select upid, team_abbr, amount, outcome, dropped from auction_results where week_start = %s", (WEEK,))}
        for u in upids:
            t, a, o, d = got.get(u, (None, None, None, None))
            note = f", after {', '.join(d)} could not pay" if d else ""
            print(f"        {names[u]}: {t} ${a} {o}{note}")
        rep.check(got == expected, "auction_results: the five winners, amounts and outcomes are as the rules say")

        ledger = {u: (t, a) for u, t, a in db.execute(
            "select upid, team_abbr, -amount from wb_ledger where kind = 'auction_win' and ref_type = 'auction' and ref_id = %s", (WEEK.isoformat(),))}
        rep.check(ledger == {u: v[:2] for u, v in expected.items()}, f"wb_ledger: one auction_win debit per winner, ${sum(a for _, a in ledger.values())} in all")
        after = {t: balance(t) for t in order[:5]}
        want = dict(zip(order[:5], (20, 0, 55, 25, 30)))
        rep.check(after == want, f"balances after: {after}")
        contracts = {u: (t, pt, via) for u, t, pt, via in db.execute(
            "select upid, team_abbr, prospect_type, acquired_via from contracts where upid = any(%s) and valid_to is null", (upids,))}
        rep.check(contracts == {u: (v[0], "PC", "auction") for u, v in expected.items()}, "contracts: each winner holds the prospect on a Purchased Contract (PC, acquired_via auction)")
        events = db.execute("select count(*) from player_events where update_type = 'auction_win' and upid = any(%s) and ts >= %s", (upids, at(0, 0))).fetchone()[0]
        rep.check(events == 5, f"player_events: {events} auction_win events")
        bids_n = db.execute("select count(*) from auction_bids where week_start = %s", (WEEK,)).fetchone()[0]
        rep.check(bids_n == 11, f"auction_bids: {bids_n} accepted bids kept (history is never deleted)")

        board = client.get("/api/auction/current", headers={"X-API-Key": key}).json()
        rep.check(board["week_status"] == "resolved" and len(board["summary"]["results"]) == 5 and "me" not in board,
                  "GET /api/auction/current with no login: the resolved week and its results, and no team's money")
        counts = [db.execute(f"select count(*) from {t}").fetchone()[0] for t in ("auction_bids", "auction_results", "wb_ledger", "contracts", "player_events")]
        for _ in range(25):
            client.get("/api/auction/current", headers={"X-API-Key": key, "X-FBP-Team": t3})
        rep.check(counts == [db.execute(f"select count(*) from {t}").fetchone()[0] for t in ("auction_bids", "auction_results", "wb_ledger", "contracts", "player_events")],
                  "25 more reads of the board wrote nothing")

        outbox = db.execute("select count(*) from notifications").fetchone()[0] - outbox_before
        print(f"        notifications outbox rows written by the week: {outbox} (the auction announces through auction_weeks.announced_at, not the outbox)")
        rep.check(git_commits == [], f"git commits attempted: {len(git_commits)}")
        print(f"        Discord posts the API would have queued (replaced, not sent): {len(discord_posts)}")
    finally:
        if args.keep:
            print("\nKept. Remove with --cleanup.")
        else:
            cleanup(db, upids)
            print("\nCleaned up: the mock week, its ledger rows and its contracts are gone.")
        fbp_db.close_pool()

    print(f"\n{len(rep.failed)} check(s) failed." if rep.failed else "\nMock week passed.")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
