"""Spec 03's automatic jobs, and Spec 07's lineup jobs, on the bot's loop.

A thin cog: every decision lives in `league/jobs.py`, which is why that module can be
tested without a bot or a Discord connection. This file only supplies the clock, the
database connection, the MLB Stats API fetcher and the All-Star break date, then reports
what happened to the admin channel.

Gated on FBP_LEAGUE_DB, which defaults to off. With the flag unset the loop does nothing
at all, so the bot behaves exactly as it did before this cog existed.
Spec 07's lineup jobs (carryover, MLB schedule, game locks, MLB roster status, position
eligibility) are left out of every pass until FBP_LINEUP_JOBS is on as well.
"""

from __future__ import annotations

import asyncio
import traceback
from datetime import datetime

import discord
from discord.ext import commands, tasks

import fbp_db
from auction_manager import ET
# One fact in one place: the admin-task-log channel id already lives in the auction cog.
from commands.auction import ADMIN_LOG_CHANNEL_ID

#: How often the dispatcher looks for due work. The jobs themselves decide what is due
#: (nightly after 6am ET, or a window date), so this only has to be finer than that.
TICK_MINUTES = 5
#: Minutes between passes while the lineup jobs are off.
QUIET_MINUTES = 60


class LeagueJobs(commands.Cog):
    """The scheduler for Spec 03: prospect refresh, debut watch, graduation, phase
    close, installments and the nightly roster check."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.league_jobs_tick.start()

    def cog_unload(self) -> None:
        self.league_jobs_tick.cancel()

    # ------------------------------------------------------------------ helpers

    async def _get_admin_channel(self) -> "discord.TextChannel | None":
        channel = self.bot.get_channel(ADMIN_LOG_CHANNEL_ID)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(ADMIN_LOG_CHANNEL_ID)
            except Exception as exc:
                print(f"Failed to resolve admin log channel {ADMIN_LOG_CHANNEL_ID}: {exc}")
                return None
        return channel if isinstance(channel, discord.TextChannel) else None

    def _all_star_break_start(self):
        """The ET date the All-Star break begins, for the forced graduations."""
        from datetime import date

        raw = (fbp_db.auction_calendar() or {}).get("all_star_break_start")
        return date.fromisoformat(raw) if raw else None

    # --------------------------------------------------------------------- loop

    @tasks.loop(minutes=TICK_MINUTES)
    async def league_jobs_tick(self) -> None:
        """Run whatever Spec 03 job is due. Safe to run on every tick: each job checks
        its own due-ness and every one of them is idempotent."""
        if not fbp_db.league_enabled():
            return

        now = datetime.now(tz=ET)
        # Every pass reads the database, and a read every five minutes keeps its compute awake all day. The
        # lineup jobs need that pace; without them (the off-season) once an hour is enough for everything else.
        if not fbp_db.lineup_jobs_enabled():
            last = getattr(self, "_last_pass", None)
            if last is not None and (now - last).total_seconds() < QUIET_MINUTES * 60:
                return
        self._last_pass = now
        try:
            from league import activity, jobs
            from lineups import mlb_api

            break_start = self._all_star_break_start()
            only = None if fbp_db.lineup_jobs_enabled() else [n for n in jobs.JOB_ORDER if n not in jobs.LINEUP_JOBS]

            def run():
                with fbp_db.connection() as conn:
                    return jobs.run_due_jobs(
                        conn,
                        now=now,
                        fetch_prospect_stats=mlb_api.fetch_prospect_stats,
                        all_star_break_start=break_start,
                        fetch_schedule=mlb_api.fetch_schedule,
                        fetch_player_positions=mlb_api.fetch_player_positions,
                        fetch_fielding=mlb_api.fetch_fielding,
                        only=only,
                    )

            # In a worker thread: the jobs make MLB Stats API calls (30 s timeout each), and the schedule
            # job runs all day. On the event loop a slow answer would stall the whole bot.
            report = await asyncio.to_thread(run)
            if any(r.get("ran") for r in report.values()):
                activity.wrote()         # a job may have queued DMs or changed what the public pages show
        except Exception as exc:
            # A failure here is the dispatcher itself (no connection, bad config), not a
            # job -- a failing job is recorded in job_runs with its backoff instead.
            print(f"League jobs tick failed: {exc}")
            traceback.print_exc()
            return

        await self._report(report)

    @league_jobs_tick.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    async def _report(self, report: dict) -> None:
        """Post only news to the admin channel: a job whose result is different from its last
        one, and a job's first failure. `changed` comes from job_runs, so a restart of the bot
        does not repeat anything, and a quiet night produces no messages at all.
        """
        lines = []
        for name, res in report.items():
            if not res.get("ran"):
                continue
            if "error" in res:
                if res["consecutive_failures"] == 1:
                    lines.append(f"⚠️ `{name}` failed: {res['error']} (it will keep retrying; "
                                 "this is the only notice until it recovers)")
            elif res.get("changed"):
                lines.append(f"✅ `{name}`: {res['message']}")
        if not lines:
            return

        body = "\n".join(lines)
        channel = await self._get_admin_channel()
        if channel:
            await channel.send(f"**League jobs**\n{body}")
        else:
            print(f"League jobs:\n{body}")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LeagueJobs(bot))
