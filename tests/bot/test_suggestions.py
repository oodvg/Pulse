"""Tests for the suggestions board plugin."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import discord
import pytest

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core.constants import PLUGINS  # noqa: E402
from plugins import suggestions as sg  # noqa: E402
from community_fakes import (  # noqa: E402
	FakeGuild, FakeMember, FakeRole, make_bot, make_ctx, make_interaction, make_pool, needs_pg, reply_texts,
)

CHANNEL = 222222222222222229
STAFF_ROLE = 111111111111111140
MOD_ROLE = 111111111111111113

CONFIG = {
	"suggestions": {"channel": CHANNEL, "staff_roles": [STAFF_ROLE]},
	"access_control": {MOD_ROLE: {"level": 90}},
}


def test_plugin_registered():
	assert "plugins.suggestions" in PLUGINS


def test_settings_defaults_and_parsing():
	s = sg.SuggestionSettings({})
	assert not s.enabled and s.channel is None
	assert s.allow_threads is False and s.dm_author is True
	s = sg.SuggestionSettings({"suggestions": {"channel": str(CHANNEL), "staff_roles": [str(STAFF_ROLE), STAFF_ROLE], "allow_threads": "true", "dm_author": "no"}})
	assert s.enabled and s.channel == CHANNEL
	assert s.staff_roles == [STAFF_ROLE]
	assert s.allow_threads is True and s.dm_author is False
	assert not sg.SuggestionSettings({"suggestions": {"channel": CHANNEL, "enabled": False}}).enabled


def test_status_aliases():
	assert sg.normalize_status("approve") == "approved"
	assert sg.normalize_status("Denied") == "denied"
	assert sg.normalize_status("consider") == "considering"
	assert sg.normalize_status("reopen") == "open"
	assert sg.normalize_status("banana") is None


def test_vote_toggle_and_switch():
	assert sg.next_vote(None, 1) == 1
	assert sg.next_vote(1, 1) is None
	assert sg.next_vote(1, -1) == -1
	assert sg.next_vote(-1, -1) is None
	assert sg.next_vote(-1, 1) == 1
	assert sg.tally([1, 1, -1, 1]) == (3, 1)


def test_staff_permissions():
	settings = sg.SuggestionSettings(CONFIG)
	guild = FakeGuild(owner_id=42)
	member = FakeMember(10)
	assert not sg.can_manage_suggestions(member, settings, CONFIG, guild=guild)
	assert sg.can_manage_suggestions(FakeMember(11, [FakeRole(STAFF_ROLE)]), settings, CONFIG, guild=guild)
	assert sg.can_manage_suggestions(FakeMember(12, [FakeRole(MOD_ROLE)]), settings, CONFIG, guild=guild)
	assert sg.can_manage_suggestions(FakeMember(13, manage_guild=True), settings, CONFIG, guild=guild)
	assert sg.can_manage_suggestions(FakeMember(14, administrator=True), settings, CONFIG, guild=guild)
	assert sg.can_manage_suggestions(FakeMember(42), settings, CONFIG, guild=guild)
	assert sg.can_manage_suggestions(member, settings, CONFIG, guild=guild, bot_owner=True)
	low = {"access_control": {MOD_ROLE: {"level": 10}}}
	assert not sg.can_manage_suggestions(FakeMember(15, [FakeRole(MOD_ROLE)]), settings, low, guild=guild)


def test_embed_colours_and_fields():
	author = FakeMember(7)
	embed = sg.build_suggestion_embed(3, author, "More events")
	assert embed.title == "Suggestion #3"
	assert embed.colour.value == 0x5865F2
	fields = {f.name: f.value for f in embed.fields}
	assert "Open" in fields["Status"]
	assert fields["Votes"] == "\U0001f44d 0 \u00b7 \U0001f44e 0"
	assert embed.author.name == "user7"
	approved = sg.build_suggestion_embed(3, author, "More events", status="approved", up=4, down=1, staff=FakeMember(8), reason="Great idea")
	assert approved.colour == discord.Colour.green()
	assert approved.title == "Suggestion #3 - Approved"
	fields = {f.name: f.value for f in approved.fields}
	assert fields["Votes"] == "\U0001f44d 4 \u00b7 \U0001f44e 1"
	assert fields["Staff note"] == "Great idea"
	assert "Approved by" in fields
	assert sg.build_suggestion_embed(3, author, "x", status="denied").colour == discord.Colour.red()
	assert sg.build_suggestion_embed(3, author, "x", status="considering").colour == discord.Colour.gold()


def test_view_custom_ids_encode_suggestion_id():
	view = sg.suggestion_view(12, 5, 2)
	assert view.timeout is None
	ids = [child.item.custom_id for child in view.children]
	assert ids == [
		"pulse:suggest:up:12", "pulse:suggest:down:12", "pulse:suggest:approve:12",
		"pulse:suggest:consider:12", "pulse:suggest:deny:12",
	]
	assert view.children[0].item.label == "5" and view.children[1].item.label == "2"
	for cls, cid in zip(sg.DYNAMIC_ITEMS, ids):
		assert cls.__discord_ui_compiled_template__.fullmatch(cid), cid


def test_commands_and_aliases():
	cog = sg.Plugin(make_bot())
	commands = {c.name: c for c in cog.get_commands()}
	assert set(commands) == {"suggest", "suggeststatus"}
	assert commands["suggest"].aliases == ["suggestion"]
	assert set(commands["suggeststatus"].aliases) == {"suggestionstatus", "sstatus"}


async def test_cog_load_registers_dynamic_items_without_db():
	bot = make_bot()
	cog = sg.Plugin(bot)
	await cog.cog_load()
	bot.add_dynamic_items.assert_called_once_with(*sg.DYNAMIC_ITEMS)


# ------------------------------------------------------------ database tests

async def _setup(config=CONFIG):
	pool = await make_pool()
	bot = make_bot(config, pool)
	guild = FakeGuild()
	channel = guild.add_channel(CHANNEL)
	author = FakeMember(7)
	guild.members[7] = author
	cog = sg.Plugin(bot)
	bot.cogs_by_name["Suggestions"] = cog
	await cog.cog_load()
	return pool, bot, guild, channel, author, cog


@needs_pg
async def test_suggest_posts_embed_and_saves_message():
	pool, bot, guild, channel, author, cog = await _setup()
	try:
		ctx = make_ctx(bot, guild, author, channel)
		await sg.Plugin.suggest.callback(cog, ctx, content="Add a movie night")
		assert len(channel.messages) == 1
		message = channel.messages[0]
		assert message.embed.title == "Suggestion #1"
		assert message.view.children[0].custom_id == "pulse:suggest:up:1"
		assert message.threads == []
		row = await pool.fetchrow("SELECT * FROM suggestions WHERE id = 1")
		assert row["message_id"] == message.id and row["status"] == "open" and row["author_id"] == 7
		assert ctx.sent[-1][0].startswith("SUCCESS")

		ctx = make_ctx(bot, guild, author, channel)
		await sg.Plugin.suggest.callback(cog, ctx, content="   ")
		assert ctx.sent[-1][0].startswith("ERROR")
	finally:
		await pool.close()


@needs_pg
async def test_suggest_disabled_without_channel():
	pool, bot, guild, channel, author, cog = await _setup({"nickname": "x"})
	try:
		ctx = make_ctx(bot, guild, author, channel)
		await sg.Plugin.suggest.callback(cog, ctx, content="Hello")
		assert "not set up" in ctx.sent[-1][0]
		assert channel.messages == []
	finally:
		await pool.close()


@needs_pg
async def test_threads_created_when_enabled():
	config = {"suggestions": {"channel": CHANNEL, "allow_threads": True}}
	pool, bot, guild, channel, author, cog = await _setup(config)
	try:
		await sg.Plugin.suggest.callback(cog, make_ctx(bot, guild, author, channel), content="Thread me")
		assert channel.messages[0].threads[0]["name"] == "Suggestion #1"
	finally:
		await pool.close()


@needs_pg
async def test_voting_toggle_switch_and_live_update():
	pool, bot, guild, channel, author, cog = await _setup()
	try:
		await sg.Plugin.suggest.callback(cog, make_ctx(bot, guild, author, channel), content="Vote on me")
		message = channel.messages[0]
		voter = FakeMember(20)
		other = FakeMember(21)

		interaction = make_interaction(bot, guild, voter, message)
		await cog.handle_vote(interaction, 1, 1)
		assert "upvoted" in reply_texts(interaction)[-1]
		assert message.view.children[0].item.label == "1"

		interaction = make_interaction(bot, guild, other, message)
		await cog.handle_vote(interaction, 1, -1)
		assert message.view.children[1].item.label == "1"

		interaction = make_interaction(bot, guild, voter, message)
		await cog.handle_vote(interaction, 1, -1)  # switch
		assert message.view.children[0].item.label == "0" and message.view.children[1].item.label == "2"

		interaction = make_interaction(bot, guild, voter, message)
		await cog.handle_vote(interaction, 1, -1)  # toggle off
		assert "removed" in reply_texts(interaction)[-1]
		assert message.view.children[1].item.label == "1"
		fields = {f.name: f.value for f in message.embed.fields}
		assert fields["Votes"] == "\U0001f44d 0 \u00b7 \U0001f44e 1"
		assert await pool.fetchval("SELECT COUNT(*) FROM suggestion_votes") == 1

		interaction = make_interaction(bot, guild, voter, message)
		await cog.handle_vote(interaction, 999, 1)
		assert "no longer exists" in reply_texts(interaction)[-1]
	finally:
		await pool.close()


@needs_pg
async def test_staff_buttons_modal_and_status_updates():
	pool, bot, guild, channel, author, cog = await _setup()
	try:
		await sg.Plugin.suggest.callback(cog, make_ctx(bot, guild, author, channel), content="Review me")
		message = channel.messages[0]

		outsider = FakeMember(30)
		interaction = make_interaction(bot, guild, outsider, message)
		await cog.handle_staff_button(interaction, 1, "approved")
		assert interaction.modals == [] and "Only suggestion staff" in reply_texts(interaction)[-1]

		staff = FakeMember(31, [FakeRole(STAFF_ROLE)])
		interaction = make_interaction(bot, guild, staff, message)
		await cog.handle_staff_button(interaction, 1, "approved")
		assert len(interaction.modals) == 1

		submit = make_interaction(bot, guild, staff, message)
		await cog.apply_status(submit, 1, "approved", "Love it")
		row = await pool.fetchrow("SELECT * FROM suggestions WHERE id = 1")
		assert row["status"] == "approved" and row["staff_id"] == 31 and row["staff_reason"] == "Love it"
		assert message.embed.colour == discord.Colour.green()
		assert len(author.sent) == 1
		assert "Approved" in reply_texts(submit)[-1]

		author.dm_forbidden = True
		ctx = make_ctx(bot, guild, staff, channel)
		await sg.Plugin.suggeststatus.callback(cog, ctx, "#1", "deny", reason="Not now")
		row = await pool.fetchrow("SELECT * FROM suggestions WHERE id = 1")
		assert row["status"] == "denied" and row["staff_reason"] == "Not now"
		assert message.embed.colour == discord.Colour.red()
		assert "couldn't DM" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, staff, channel)
		await sg.Plugin.suggeststatus.callback(cog, ctx, "1", "consider")
		assert message.embed.colour == discord.Colour.gold()

		ctx = make_ctx(bot, guild, staff, channel)
		await sg.Plugin.suggeststatus.callback(cog, ctx, "1", "open")
		row = await pool.fetchrow("SELECT * FROM suggestions WHERE id = 1")
		assert row["status"] == "open" and row["staff_id"] is None
		assert message.embed.title == "Suggestion #1"

		ctx = make_ctx(bot, guild, outsider, channel)
		await sg.Plugin.suggeststatus.callback(cog, ctx, "1", "approve")
		assert ctx.sent[-1][0].startswith("ERROR")

		ctx = make_ctx(bot, guild, staff, channel)
		await sg.Plugin.suggeststatus.callback(cog, ctx, "55", "approve")
		assert "not found" in ctx.sent[-1][0]
	finally:
		await pool.close()


@needs_pg
async def test_dm_author_disabled():
	config = {"suggestions": {"channel": CHANNEL, "dm_author": False}}
	pool, bot, guild, channel, author, cog = await _setup(config)
	try:
		await sg.Plugin.suggest.callback(cog, make_ctx(bot, guild, author, channel), content="Quiet")
		staff = FakeMember(31, administrator=True)
		await sg.Plugin.suggeststatus.callback(cog, make_ctx(bot, guild, staff, channel), "1", "approve")
		assert author.sent == []
	finally:
		await pool.close()
