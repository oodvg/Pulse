"""Tests for -case, -reason, -history and paginated infraction listings."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core import Core  # noqa: E402
from plugins import infractions as inf  # noqa: E402
from community_fakes import FakeGuild, FakeMember, make_bot, make_ctx, make_interaction, needs_pg  # noqa: E402

PG_DSN = os.environ.get("PULSE_TEST_PG")
GUILD_ID = 1000
OTHER_GUILD = 2000


def _row(id, type_id=3, target=50, actor=60, reason="spam", guild=GUILD_ID):
	return {"id": id, "guild_id": guild, "target_id": target, "actor_id": actor, "type_id": type_id,
		"reason": reason, "created_at": datetime(2026, 12, 1, 12, 0, 0)}


def test_case_embed_contents():
	guild = FakeGuild()
	guild.members[50] = FakeMember(50)
	embed = inf.build_case_embed(guild, _row(7, 0, reason="raid"), "Recorded")
	assert "Case #7" in embed.title and "Ban" in embed.title
	assert embed.colour.value == inf.CASE_TYPE_COLOURS[0]
	fields = {f.name: f.value for f in embed.fields}
	assert "<@50>" in fields["Target"] and "`50`" in fields["Target"]
	assert "`60`" in fields["Moderator"]
	assert ":F>" in fields["When"] and ":R>" in fields["When"]
	assert fields["Reason"] == "raid"
	assert fields["Status"] == "Recorded"


def test_history_pages_split_and_footer():
	guild = FakeGuild()
	cases = [_row(i, i % 4, reason="x" * 300) for i in range(1, 15)]
	pages = inf.build_history_pages(guild, cases, "History")
	assert len(pages) == 3
	assert all(len(p.fields) <= inf.CASE_PAGE_SIZE for p in pages)
	assert sum(len(p.fields) for p in pages) == 14
	assert "Page 2 of 3" in pages[1].footer.text and "14 infractions" in pages[1].footer.text
	assert all(p.colour.value == 0x5865F2 for p in pages)
	assert "..." in pages[0].fields[0].value
	assert len(inf.build_history_pages(guild, [], "History")) == 1


def test_history_view_buttons_and_bounds():
	pages = inf.build_history_pages(FakeGuild(), [_row(i) for i in range(1, 14)], "History")
	view = inf.CaseHistoryView(pages, author_id=5)
	assert view.timeout == 180
	labels = [c.label for c in view.children]
	assert labels == ["Previous", "Page 1 of 3", "Next"]
	assert view.previous_button.disabled and not view.next_button.disabled
	view.index = 2
	view._sync()
	assert view.next_button.disabled and not view.previous_button.disabled
	assert view.page_button.label == "Page 3 of 3"


async def _pg_setup():
	import asyncpg

	pool = await asyncpg.create_pool(PG_DSN)
	async with pool.acquire() as con:
		await con.execute("DROP TABLE IF EXISTS infractions; DROP TABLE IF EXISTS timers;")
		await con.execute("""CREATE TABLE infractions (id SERIAL PRIMARY KEY, guild_id BIGINT, actor_id BIGINT,
			target_id BIGINT, type_id BIGINT, reason TEXT, created_at TIMESTAMP);""")
		await con.execute("CREATE TABLE timers (id SERIAL PRIMARY KEY, event TEXT, expire_at TIMESTAMP, extras JSONB);")
		base = datetime(2026, 12, 1, 10, 0, 0)
		for i in range(14):
			await con.execute(
				"INSERT INTO infractions (guild_id, actor_id, target_id, type_id, reason, created_at) VALUES ($1,$2,$3,$4,$5,$6);",
				GUILD_ID, 60, 50 if i % 2 == 0 else 51, i % 4, f"reason {i + 1}", base + timedelta(minutes=i),
			)
		await con.execute(
			"INSERT INTO infractions (guild_id, actor_id, target_id, type_id, reason, created_at) VALUES ($1,$2,$3,$4,$5,$6);",
			OTHER_GUILD, 60, 50, 0, "other guild", base,
		)
	bot = make_bot({}, pool)
	guild = FakeGuild(GUILD_ID)
	channel = guild.add_channel(10)
	mod = FakeMember(60)
	cog = inf.Plugin(bot)
	return pool, bot, guild, channel, mod, cog


@needs_pg
async def test_case_shows_details_and_status():
	pool, bot, guild, channel, mod, cog = await _pg_setup()
	try:
		async with pool.acquire() as con:
			await con.execute(
				"INSERT INTO timers (event, expire_at, extras) VALUES ('temp_mute', $1, $2::jsonb);",
				datetime(2026, 12, 2, 10, 0, 0), '{"target_id": 50, "guild_id": 1000, "case_id": 3}',
			)
		ctx = make_ctx(bot, guild, mod, channel)
		await inf.Plugin.case.callback(cog, ctx, 3)
		embed = ctx.sent[-1][1]["embed"]
		assert "Case #3" in embed.title
		fields = {f.name: f.value for f in embed.fields}
		assert fields["Reason"] == "reason 3"
		assert "Temporary mute active" in fields["Status"]

		ctx = make_ctx(bot, guild, mod, channel)
		await inf.Plugin.case.callback(cog, ctx, 15)  # belongs to the other guild
		assert ctx.sent[-1][0].startswith("ERROR") and "#15" in ctx.sent[-1][0]
		ctx = make_ctx(bot, guild, mod, channel)
		await inf.Plugin.case.callback(cog, ctx, 999)
		assert "No case **#999**" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, mod, channel)
		await inf.Plugin.inf_search.callback(cog, ctx, 4)
		assert "Case #4" in ctx.sent[-1][1]["embed"].title
	finally:
		await pool.close()


@needs_pg
async def test_reason_updates_case():
	pool, bot, guild, channel, mod, cog = await _pg_setup()
	try:
		ctx = make_ctx(bot, guild, mod, channel)
		await inf.Plugin.reason.callback(cog, ctx, 2, new_reason="  better reason  ")
		embed = ctx.sent[-1][1]["embed"]
		fields = {f.name: f.value for f in embed.fields}
		assert fields["Old reason"] == "reason 2" and fields["New reason"] == "better reason"
		assert "Updated by" in embed.footer.text and embed.colour.value == 0x5865F2
		assert await pool.fetchval("SELECT reason FROM infractions WHERE id = 2") == "better reason"

		for case_id, text, needle in ((2, "   ", "provide"), (2, "x" * 1001, "too long"), (15, "nope", "#15")):
			ctx = make_ctx(bot, guild, mod, channel)
			await inf.Plugin.reason.callback(cog, ctx, case_id, new_reason=text)
			assert ctx.sent[-1][0].startswith("ERROR") and needle in ctx.sent[-1][0]
		assert await pool.fetchval("SELECT reason FROM infractions WHERE id = 15") == "other guild"
	finally:
		await pool.close()


@needs_pg
async def test_history_pagination_and_author_only():
	pool, bot, guild, channel, mod, cog = await _pg_setup()
	try:
		target = FakeMember(50)
		ctx = make_ctx(bot, guild, mod, channel)
		await inf.Plugin.inf_search.callback(cog, ctx, target)
		content, kwargs = ctx.sent[-1]
		embed, view = kwargs["embed"], kwargs["view"]
		assert isinstance(view, inf.CaseHistoryView)
		assert len(embed.fields) == 6 and "Page 1 of 2" in embed.footer.text and "7 infractions" in embed.footer.text
		assert embed.fields[0].name == "Case #13"  # newest first

		interaction = make_interaction(bot, guild, FakeMember(999))
		assert await view.interaction_check(interaction) is False
		interaction = make_interaction(bot, guild, mod)
		interaction.response.edit_message = AsyncMock()
		assert await view.interaction_check(interaction) is True
		await view.next_button.callback(interaction)
		assert view.index == 1 and view.next_button.disabled
		shown = interaction.response.edit_message.call_args.kwargs["embed"]
		assert len(shown.fields) == 1 and "Page 2 of 2" in shown.footer.text
		await view.on_timeout()
		assert all(c.disabled for c in view.children)

		ctx = make_ctx(bot, guild, mod, channel)
		await inf.Plugin.inf_recent.callback(cog, ctx)
		embed = ctx.sent[-1][1]["embed"]
		assert "Recent infractions" in embed.title and "14 infractions" in embed.footer.text

		ctx = make_ctx(bot, guild, mod, channel)
		await inf.Plugin.history.callback(cog, ctx, None)
		assert "Infraction history" in ctx.sent[-1][1]["embed"].title and "user60" in ctx.sent[-1][1]["embed"].title

		ctx = make_ctx(bot, guild, mod, channel)
		with pytest.raises(Exception):
			await inf.Plugin.inf_search.callback(cog, ctx, FakeMember(12345))
	finally:
		await pool.close()


async def _load_bot():
	bot = Core(loaded_config={
		"token": "t", "owner_ids": [1], "emojis": {}, "actions": {},
		"semi_public": {"gate_mode": "whitelist", "min_members": 50, "guild_allowlist": [], "guild_denylist": [], "check_on_startup": False},
	})
	await bot.setup_hook()
	return bot


async def test_case_commands_registered_without_collisions():
	bot = await _load_bot()
	try:
		case = bot.get_command("case")
		assert case is not None and set(case.aliases) == {"infinfo", "caseinfo"}
		reason = bot.get_command("reason")
		assert reason is not None and set(reason.aliases) == {"editreason", "casereason"}
		history = bot.get_command("history")
		assert history is not None
		inf_group = bot.get_command("inf")
		assert {c.name for c in inf_group.commands} == {"search", "recent", "clear"}
		assert bot.get_command("infractions") is inf_group
		seen = {}
		for cmd in bot.walk_commands():
			if cmd.parent is not None:
				continue
			for name in [cmd.name, *cmd.aliases]:
				assert name not in seen, f"collision on {name}"
				seen[name] = cmd.qualified_name
		from plugins import help as help_plugin
		moderation = [c for c in help_plugin.build_categories(bot, owner=False) if c.key == "moderation"][0]
		assert case in moderation.commands and reason in moderation.commands
	finally:
		await bot.close()
