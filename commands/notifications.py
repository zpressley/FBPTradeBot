"""Sends the notifications outbox as Discord DMs and, for the trade portal, channel posts.

A thin cog: which rows are due, what they say and the retry rule live in `league/notify.py`.
Gated on FBP_LEAGUE_DB, which defaults to off; with the flag unset the loop does nothing.
"""

from __future__ import annotations

import traceback
from datetime import datetime, timezone

from discord.ext import commands, tasks

import fbp_db
from commands.auction import ADMIN_LOG_CHANNEL_ID

TICK_SECONDS = 5          # a draft's on-the-clock DM has to arrive while the clock is still running


class Notifications(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.notifications_tick.start()

    def cog_unload(self) -> None:
        self.notifications_tick.cancel()

    async def _dm(self, discord_id, text) -> None:
        if not discord_id:
            raise RuntimeError("the team has no Discord id")
        user = self.bot.get_user(int(discord_id)) or await self.bot.fetch_user(int(discord_id))
        await user.send(text)

    async def _post(self, channel_name, text) -> None:
        # One fact in one place: the trade channel ids already live with the trade commands.
        from commands.trade_logic import TRADE_ADMIN_REVIEW_CHANNEL_ID, TRADE_CHANNEL_ID

        channel_id = {"trades": TRADE_CHANNEL_ID, "trade_admins": TRADE_ADMIN_REVIEW_CHANNEL_ID,
                      "admin_log": ADMIN_LOG_CHANNEL_ID}[channel_name]
        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        await channel.send(text)

    @tasks.loop(seconds=TICK_SECONDS)
    async def notifications_tick(self) -> None:
        if not fbp_db.league_enabled():
            return
        from league import activity, notify

        if not activity.outbox_pending():
            return               # nothing was written since the outbox was last empty: leave the database asleep
        try:
            activity.outbox_claim()
            with fbp_db.connection() as conn:
                rows = notify.due(conn, datetime.now(timezone.utc))
            for row in rows:
                try:
                    if row["channel"]:
                        await self._post(row["channel"], row["text"])
                    else:
                        await self._dm(row["discord_id"], row["text"])
                    error = None
                except Exception as exc:
                    error = exc
                now = datetime.now(timezone.utc)
                with fbp_db.connection() as conn:
                    if error is None:
                        notify.mark_sent(conn, row["id"], now)
                    elif notify.mark_failed(conn, row["id"], error, now):
                        await self._alert(f"⚠️ Could not reach {row['team'] or row['channel']} after {notify.MAX_ATTEMPTS} tries "
                                          f"(notification {row['id']}): {error}")
            with fbp_db.connection() as conn:
                if notify.outstanding(conn, datetime.now(timezone.utc)):
                    activity.wrote()     # more to send, or a retry waiting on its backoff: keep looking
        except Exception as exc:
            activity.wrote()             # look again next tick
            print(f"Notifications tick failed: {exc}")
            traceback.print_exc()

    @notifications_tick.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    async def _alert(self, text: str) -> None:
        channel = self.bot.get_channel(ADMIN_LOG_CHANNEL_ID)
        if channel:
            await channel.send(text)
        else:
            print(text)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Notifications(bot))
