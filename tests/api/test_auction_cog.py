"""Spec 02, "Discord": /auction and /bid go through auction.service when FBP_AUCTION_DB is on.

Like test_auction_scheduler.py these call the cog's methods with a stand-in `self`, a fake
interaction and a stubbed service: no Discord connection, no cog construction and no database.
Nothing here sends anything to Discord.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

ET = ZoneInfo("America/New_York")
MON_16 = datetime(2026, 4, 13, 16, 0, tzinfo=ET)
WAR_DISCORD_ID = 664280448788201522


class FakeChannel:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send(self, content):
        if self.fail:
            raise RuntimeError("Discord is down")
        self.sent.append(content)


class FakeFollowup:
    def __init__(self):
        self.sent = []

    async def send(self, content=None, *, embed=None, ephemeral=False):
        self.sent.append({"content": content, "embed": embed, "ephemeral": ephemeral})


class FakeResponse:
    async def defer(self, ephemeral=False):
        pass


class FakeInteraction:
    def __init__(self, user_id=WAR_DISCORD_ID):
        self.user = type("U", (), {"id": user_id})()
        self.response = FakeResponse()
        self.followup = FakeFollowup()


class LegacyManagerMustNotBeUsed:
    def __getattr__(self, name):
        raise AssertionError(f"the JSON auction manager was used with the flag on (.{name})")


class FakeCog:
    def __init__(self, channel=None):
        self.manager = LegacyManagerMustNotBeUsed()
        self.channel = channel if channel is not None else FakeChannel()

    async def _get_auction_channel(self):
        return self.channel


@pytest.fixture
def stub_service(monkeypatch):
    import fbp_db
    from auction import service

    @contextlib.contextmanager
    def _connection():
        yield object()

    monkeypatch.setattr(fbp_db, "connection", _connection)
    calls = {"find": [], "place_bid": [], "get_board": []}
    state = {"find_raises": None, "bid_raises": None, "board": {}}

    def fake_find(conn, text):
        calls["find"].append(text)
        if state["find_raises"] is not None:
            raise state["find_raises"]
        return "9001"

    def fake_place_bid(conn, team, upid, bid_type, amount, source, now, calendar,
                       priority_source=None, actor=None):
        calls["place_bid"].append({"team": team, "upid": upid, "bid_type": bid_type, "amount": amount,
                                   "source": source, "now": now, "priority_source": priority_source})
        if state["bid_raises"] is not None:
            raise state["bid_raises"]
        return {"team": team, "upid": upid, "name": "Jo Doe", "bid_type": bid_type, "amount": amount,
                "message": f"Originating bid of ${amount} placed on Jo Doe. You now hold the high bid. "
                           "$90 WB available (total $100, committed $10)."}

    def fake_get_board(conn, now, calendar, team=None, priority_source=None):
        calls["get_board"].append({"team": team, "now": now})
        return state["board"]

    monkeypatch.setattr(service, "find_prospect", fake_find)
    monkeypatch.setattr(service, "place_bid", fake_place_bid)
    monkeypatch.setattr(service, "get_board", fake_get_board)
    return calls, state


def run_bid(cog, interaction, prospect="Jo Doe", amount=10, bid_type="OB"):
    from commands.auction import Auction

    asyncio.run(Auction._bid_db(cog, interaction, "WAR", prospect, amount, bid_type, MON_16))


def test_bid_goes_to_the_service_as_a_discord_bid(stub_service):
    calls, _ = stub_service
    cog, interaction = FakeCog(), FakeInteraction()

    run_bid(cog, interaction)

    assert calls["find"] == ["Jo Doe"]
    assert len(calls["place_bid"]) == 1
    bid = calls["place_bid"][0]
    assert (bid["team"], bid["upid"], bid["bid_type"], bid["amount"], bid["source"]) == ("WAR", "9001", "OB", 10, "discord")
    assert bid["now"] == MON_16 and callable(bid["priority_source"])
    # the manager gets the service's own message, privately
    assert interaction.followup.sent[0]["ephemeral"] is True
    assert "You now hold the high bid" in interaction.followup.sent[0]["content"]
    # and the auction channel gets one log line naming the team, amount and player
    assert len(cog.channel.sent) == 1
    assert "WAR" in cog.channel.sent[0] and "$10" in cog.channel.sent[0] and "upid=9001" in cog.channel.sent[0]


def test_a_refused_bid_shows_the_rule_and_posts_nothing(stub_service):
    from auction.rules import BidError

    calls, state = stub_service
    state["bid_raises"] = BidError("You have already placed an originating bid this week.")
    cog, interaction = FakeCog(), FakeInteraction()

    run_bid(cog, interaction)

    assert interaction.followup.sent[0]["content"] == (
        "Bid not placed. You have already placed an originating bid this week.")
    assert cog.channel.sent == []


def test_an_unknown_or_ambiguous_name_never_reaches_place_bid(stub_service):
    from auction.rules import BidError

    calls, state = stub_service
    state["find_raises"] = BidError("More than one player is named Jo Doe (UPIDs 9001, 9002). Bid with the UPID.")
    cog, interaction = FakeCog(), FakeInteraction()

    run_bid(cog, interaction)

    assert calls["place_bid"] == []
    assert "Bid with the UPID" in interaction.followup.sent[0]["content"]
    assert cog.channel.sent == []


def test_a_database_failure_says_the_bid_was_not_placed(stub_service):
    calls, state = stub_service
    state["bid_raises"] = RuntimeError("connection refused")
    cog, interaction = FakeCog(), FakeInteraction()

    run_bid(cog, interaction)

    assert "your bid was not placed" in interaction.followup.sent[0]["content"]
    assert "connection refused" not in interaction.followup.sent[0]["content"]
    assert cog.channel.sent == []


def test_the_bid_stands_when_the_channel_post_fails(stub_service):
    calls, _ = stub_service
    cog, interaction = FakeCog(channel=FakeChannel(fail=True)), FakeInteraction()

    run_bid(cog, interaction)  # must not raise

    assert len(calls["place_bid"]) == 1
    assert "You now hold the high bid" in interaction.followup.sent[0]["content"]


def test_bid_command_with_the_flag_on_never_touches_the_json_manager(stub_service, monkeypatch):
    """The /bid command itself: flag on -> service, and the team is the caller's Discord mapping."""
    from commands import auction as cog_mod

    calls, _ = stub_service
    monkeypatch.setenv("FBP_AUCTION_DB", "1")
    monkeypatch.setitem(cog_mod.DISCORD_ID_TO_TEAM, WAR_DISCORD_ID, "WAR")
    cog, interaction = FakeCog(), FakeInteraction()
    cog._bid_db = lambda *a: cog_mod.Auction._bid_db(cog, *a)
    choice = type("C", (), {"value": "CB"})()

    asyncio.run(cog_mod.Auction.bid.callback(cog, interaction, "9001", 25, choice))

    assert calls["place_bid"][0]["team"] == "WAR"
    assert calls["place_bid"][0]["bid_type"] == "CB" and calls["place_bid"][0]["amount"] == 25


def test_bid_command_with_the_flag_off_uses_the_json_manager(stub_service, monkeypatch):
    from commands import auction as cog_mod

    calls, _ = stub_service
    monkeypatch.delenv("FBP_AUCTION_DB", raising=False)
    monkeypatch.setitem(cog_mod.DISCORD_ID_TO_TEAM, WAR_DISCORD_ID, "WAR")
    used = []

    class Manager:
        def get_current_phase(self):
            used.append("phase")
            return cog_mod.AuctionPhase.OFF_WEEK

    cog, interaction = FakeCog(), FakeInteraction()
    cog.manager = Manager()
    choice = type("C", (), {"value": "OB"})()

    asyncio.run(cog_mod.Auction.bid.callback(cog, interaction, "9001", 10, choice))

    assert used == ["phase"]
    assert calls["find"] == [] and calls["place_bid"] == []
    assert "not accepting bids" in interaction.followup.sent[0]["content"]


def test_auction_status_reads_the_board_for_the_callers_team(stub_service):
    from commands.auction import Auction

    calls, state = stub_service
    state["board"] = {
        "phase": "cb_window",
        "me": {"team": "WAR", "balance": 100, "committed": 25, "available": 75},
        "prospects": [{"name": "Jo Doe", "high_team": "WAR", "high_amount": 25},
                      {"name": "Al Roe", "high_team": "WIZ", "high_amount": 40}],
    }

    embed = Auction._auction_status_embed_db(FakeCog(), "WAR", MON_16)

    assert calls["get_board"] == [{"team": "WAR", "now": MON_16}]
    assert "Challenge bids are open" in embed.description
    text = " | ".join(f"{f.name}: {f.value}" for f in embed.fields)
    assert "$75 available (total $100, committed $25)" in text
    assert "Jo Doe: $25" in text and "Al Roe" not in text
