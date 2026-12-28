"""Tests for persistent reminders."""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import timedelta
from pathlib import Path

import pytest

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core.constants import PLUGINS  # noqa: E402
from plugins import reminders as rm  # noqa: E402
from community_fakes import (  # noqa: E402
	FakeGuild, FakeMember, make_bot, make_ctx, make_pool, needs_pg, utcnow,
)


def test_plugin_registered():
	assert "plugins.reminders" in PLUGINS


@pytest.mark.parametrize("text,seconds", [
	("10m", 600),
	("2h30m", 9000),
	("1d", 86400),
	("1w", 604800),
	("45s", 45),
	("1d12h", 129600),
	("2 hours", 7200),
	("1 week 2 days", 9 * 86400),
])
def test_parse_duration(text, seconds):
	assert rm.parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "soon", "10", "5x", "m10", "2h30"])
def test_parse_duration_invalid(text):
	assert rm.parse_duration(text) is None


def test_split_duration_leading_tokens():
	assert rm.split_duration("2h 30m check the oven") == (9000, "check the oven")
	assert rm.split_duration("10m stretch") == (600, "stretch")
	assert rm.split_duration("1d12h") == (129600, "")
	assert rm.split_duration("later maybe") == (None, "later maybe")
	# a message starting with a number is not swallowed
	assert rm.split_duration("15 minutes 3 things")[0] == 900


def test_duration_limits():
	assert rm.duration_error(None)
	assert "at least" in rm.duration_error(5)
	assert rm.duration_error(10) is None
	assert rm.duration_error(365 * 86400) is None
	assert "365" in rm.duration_error(366 * 86400)


def test_format_duration_and_preview():
	assert rm.format_duration(9000) == "2 hours, 30 minutes"
	assert rm.preview("a   b") == "a b"
	assert len(rm.preview("x" * 200)) == 80


def test_commands_and_aliases():
	cog = rm.Plugin(make_bot())
	commands = {c.name: c for c in cog.get_commands()}
	assert set(commands) == {"remindme", "reminders", "delreminder"}
	assert set(commands["remindme"].aliases) == {"remind", "reminder", "rm"}
	assert commands["reminders"].aliases == ["myreminders"]
	assert set(commands["delreminder"].aliases) == {"cancelreminder", "rmdel"}


async def test_delivery_loop_not_started_when_skip_connect():
	bot = make_bot()
	cog = rm.Plugin(bot)
	await cog.cog_load()
	assert not cog.delivery_loop.is_running()
	pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and "delivery_loop" in repr(t.get_coro())]
	assert pending == []


def test_reminder_embed():
	now = utcnow()
	row = {"id": 4, "message": "Drink water", "created_at": now, "guild_id": 1, "channel_id": 2}
	embed = rm.build_reminder_embed(row)
	assert embed.colour.value == 0x5865F2
	assert embed.description == "Drink water"
	assert "Reminder #4" in embed.footer.text
	assert "couldn't DM" in rm.build_reminder_embed(row, fallback=True).footer.text


# ------------------------------------------------------------ database tests

async def _setup():
	pool = await make_pool()
	bot = make_bot({}, pool)
	guild = FakeGuild()
	channel = guild.add_channel(321)
	user = FakeMember(70)
	cog = rm.Plugin(bot)
	await cog.ensure_schema()
	return pool, bot, guild, channel, user, cog


@needs_pg
async def test_remindme_saves_and_confirms():
	pool, bot, guild, channel, user, cog = await _setup()
	try:
		ctx = make_ctx(bot, guild, user, channel)
		await rm.Plugin.remindme.callback(cog, ctx, args="2h30m check the oven")
		embed = ctx.sent[-1][1]["embed"]
		assert embed.title == "\u23f0 Reminder #1 set"
		assert "<t:" in embed.fields[0].value and ":R>" in embed.fields[0].value and ":F>" in embed.fields[0].value
		row = await pool.fetchrow("SELECT * FROM reminders WHERE id = 1")
		assert row["message"] == "check the oven" and row["user_id"] == 70 and row["channel_id"] == 321
		assert row["delivered"] is False
		delta = row["remind_at"] - row["created_at"]
		assert abs(delta - timedelta(seconds=9000)) < timedelta(seconds=2)

		for args, needle in (("5s too soon", "at least"), ("soon maybe", "couldn't read"), ("10m", "What should"), ("400d far", "365")):
			ctx = make_ctx(bot, guild, user, channel)
			await rm.Plugin.remindme.callback(cog, ctx, args=args)
			assert ctx.sent[-1][0].startswith("ERROR") and needle in ctx.sent[-1][0], (args, ctx.sent)
		assert await pool.fetchval("SELECT COUNT(*) FROM reminders") == 1
	finally:
		await pool.close()


@needs_pg
async def test_active_cap_list_and_delete():
	pool, bot, guild, channel, user, cog = await _setup()
	try:
		await pool.execute(
			"""INSERT INTO reminders (user_id, guild_id, channel_id, message, remind_at)
			   SELECT 70, 1000, 321, 'r' || g, NOW() + INTERVAL '1 day' FROM generate_series(1, 25) g;"""
		)
		ctx = make_ctx(bot, guild, user, channel)
		await rm.Plugin.remindme.callback(cog, ctx, args="1h one too many")
		assert "25 pending" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, user, channel)
		await rm.Plugin.reminders.callback(cog, ctx)
		description = ctx.sent[-1][1]["embed"].description
		assert "**#1**" in description and ":R>" in description

		other = FakeMember(71)
		ctx = make_ctx(bot, guild, other, channel)
		await rm.Plugin.delreminder.callback(cog, ctx, reminder_id="1")
		assert "not found" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, other, channel)
		await rm.Plugin.reminders.callback(cog, ctx)
		assert "no pending reminders" in ctx.sent[-1][0]

		admin = FakeMember(72, administrator=True)
		ctx = make_ctx(bot, guild, admin, channel)
		await rm.Plugin.delreminder.callback(cog, ctx, reminder_id="#1")
		assert ctx.sent[-1][0].startswith("SUCCESS") and "set by <@70>" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, user, channel)
		await rm.Plugin.delreminder.callback(cog, ctx, reminder_id="2")
		assert ctx.sent[-1][0] == "SUCCESS Cancelled reminder #2."

		ctx = make_ctx(bot, guild, user, channel)
		await rm.Plugin.delreminder.callback(cog, ctx, reminder_id="abc")
		assert "Usage" in ctx.sent[-1][0]
		assert await pool.fetchval("SELECT COUNT(*) FROM reminders") == 23
	finally:
		await pool.close()


@needs_pg
async def test_delivery_dm_then_channel_fallback():
	pool, bot, guild, channel, user, cog = await _setup()
	try:
		closed = FakeMember(71)
		closed.dm_forbidden = True
		users = {70: user, 71: closed}
		bot.get_user = lambda uid: users.get(uid)
		bot.get_channel = lambda cid: guild.get_channel(cid)
		await pool.execute(
			"""INSERT INTO reminders (user_id, guild_id, channel_id, message, remind_at, created_at) VALUES
			   (70, 1000, 321, 'dm me', NOW() - INTERVAL '1 minute', NOW() - INTERVAL '1 hour'),
			   (71, 1000, 321, 'ping me', NOW() - INTERVAL '1 second', NOW() - INTERVAL '1 hour'),
			   (70, 1000, 321, 'later', NOW() + INTERVAL '1 hour', NOW());"""
		)
		assert await cog.deliver_due() == 2
		assert len(user.sent) == 1 and user.sent[0][1]["embed"].description == "dm me"
		assert len(channel.sent) == 1
		content, kwargs = channel.sent[0]
		assert content == "<@71>" and kwargs["embed"].description == "ping me"
		assert "couldn't DM" in kwargs["embed"].footer.text
		assert await pool.fetchval("SELECT COUNT(*) FROM reminders WHERE delivered") == 2
		assert await cog.deliver_due() == 0  # nothing delivered twice
	finally:
		await pool.close()
