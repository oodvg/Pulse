"""Tests for -customcmd management and custom command dispatch."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
import yaml

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core import Core  # noqa: E402
from plugins import custom_commands as cc  # noqa: E402
from community_fakes import FakeChannel, FakeGuild, FakeMember, FakeRole, make_bot, make_ctx, needs_pg  # noqa: E402

PG_DSN = os.environ.get("PULSE_TEST_PG")
ADMIN_ROLE = 111
MOD_ROLE = 112
LEVEL_ADMIN_ROLE = 113

CONFIG = {
	"access_control": {MOD_ROLE: {"level": 90}, LEVEL_ADMIN_ROLE: {"level": 100}, "everyone": {"level": 0}},
	"custom_commands": [
		{"name": "rules", "action": 0, "value": "Read the rules!"},
		{"name": "notify", "action": 1, "value": 555},
	],
}


def test_name_and_response_validation():
	assert cc.validate_name("Rules") == ("rules", None)
	assert cc.validate_name("-faq")[0] == "faq"
	assert cc.validate_name("a_b-1")[0] == "a_b-1"
	assert cc.validate_name("bad name")[1]
	assert cc.validate_name("nope!")[1]
	assert cc.validate_name("x" * 33)[1]
	assert cc.validate_name("")[1]
	assert cc.validate_response("  hi ") == ("hi", None)
	assert cc.validate_response("   ")[1]
	assert cc.validate_response("x" * 1901)[1]


def test_permissions():
	guild = SimpleNamespace(owner_id=1)
	assert cc.can_manage_custom_commands(FakeMember(2, administrator=True), guild, CONFIG)
	assert cc.can_manage_custom_commands(FakeMember(2, manage_guild=True), guild, CONFIG)
	assert cc.can_manage_custom_commands(FakeMember(1), guild, CONFIG)
	assert cc.can_manage_custom_commands(FakeMember(3, roles=[FakeRole(LEVEL_ADMIN_ROLE)]), guild, CONFIG)
	assert cc.can_manage_custom_commands(FakeMember(4), guild, CONFIG, bot_owner=True)
	assert not cc.can_manage_custom_commands(FakeMember(5, roles=[FakeRole(MOD_ROLE)]), guild, CONFIG)
	assert not cc.can_manage_custom_commands(FakeMember(6), guild, CONFIG)


def test_yaml_entries_support_list_and_mapping():
	assert set(cc.yaml_entries(CONFIG)) == {"rules", "notify"}
	mapped = cc.yaml_entries({"custom_commands": {"hello": "hi", "yo": {"response": "sup"}}})
	assert mapped["hello"].value == "hi" and mapped["yo"].value == "sup"
	assert cc.yaml_entries({"custom_commands": "junk"}) == {}


def test_render_response_tolerates_braces():
	assert cc.render_response("use {unknown} braces", None) == "use {unknown} braces"
	msg = SimpleNamespace()
	assert cc.render_response("hi {ctx.author}", SimpleNamespace(author="bob")) == "hi bob"


class IncomingMessage:
	def __init__(self, guild, channel, author, content):
		self.guild = guild
		self.channel = channel
		self.author = author
		self.content = content
		self.webhook_id = None


async def _setup(config=None):
	import asyncpg

	pool = await asyncpg.create_pool(PG_DSN)
	async with pool.acquire() as con:
		await con.execute("DROP TABLE IF EXISTS custom_commands;")
	bot = make_bot(config if config is not None else CONFIG, pool)
	bot.custom_emojis = {}
	bot.user = SimpleNamespace(mention="<@1>")
	bot.is_owner = None

	async def is_owner(user):
		return False

	bot.is_owner = is_owner
	bot.walk_commands = lambda: [
		SimpleNamespace(name="ban", aliases=[], parent=None),
		SimpleNamespace(name="help", aliases=["commands"], parent=None),
		SimpleNamespace(name="setup", aliases=["wizard"], parent=None),
	]
	guild = FakeGuild(1000, owner_id=1)
	channel = guild.add_channel(10)
	admin = FakeMember(20, administrator=True)
	cog = cc.Plugin(bot)
	await cog.ensure_schema()
	return pool, bot, guild, channel, admin, cog


async def _invoke(guild, channel, author, content):
	return IncomingMessage(guild, channel, author, content)


@needs_pg
async def test_add_dispatch_edit_remove():
	pool, bot, guild, channel, admin, cog = await _setup()
	try:
		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_add.callback(cog, ctx, "Socials", response="Follow us @everyone!")
		assert ctx.sent[-1][0].startswith("SUCCESS")
		row = await pool.fetchrow("SELECT * FROM custom_commands WHERE guild_id = 1000 AND name = 'socials'")
		assert row["response"] == "Follow us @everyone!" and row["created_by"] == 20 and row["deleted"] is False

		member = FakeMember(30)
		await cog.on_message(await _invoke(guild, channel, member, "-socials"))
		content, kwargs = channel.sent[-1]
		assert content == "Follow us @everyone!"
		am = kwargs["allowed_mentions"]
		assert am.everyone is False and am.roles is False

		# duplicate, builtin, invalid
		for name, needle in (("socials", "already exists"), ("ban", "built-in"), ("commands", "built-in"), ("bad name", "only contain")):
			ctx = make_ctx(bot, guild, admin, channel)
			await cc.Plugin.customcmd_add.callback(cog, ctx, name, response="x")
			assert ctx.sent[-1][0].startswith("ERROR") and needle in ctx.sent[-1][0], name
		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_add.callback(cog, ctx, "rules", response="x")
		assert "already exists" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_edit.callback(cog, ctx, "socials", response="New text")
		assert ctx.sent[-1][0].startswith("SUCCESS")
		await cog.on_message(await _invoke(guild, channel, member, "-socials please"))
		assert channel.sent[-1][0] == "New text"

		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_edit.callback(cog, ctx, "missing", response="x")
		assert "No custom command" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_remove.callback(cog, ctx, "socials")
		assert ctx.sent[-1][0].startswith("SUCCESS")
		assert await pool.fetchval("SELECT COUNT(*) FROM custom_commands WHERE name = 'socials'") == 0
		before = len(channel.sent)
		await cog.on_message(await _invoke(guild, channel, member, "-socials"))
		assert len(channel.sent) == before

		# survives "restart": a fresh cog reads the same table
		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_add.callback(cog, ctx, "persist", response="still here")
		fresh = cc.Plugin(bot)
		await fresh.on_message(await _invoke(guild, channel, member, "-persist"))
		assert channel.sent[-1][0] == "still here"
	finally:
		await pool.close()


@needs_pg
async def test_yaml_commands_override_and_removal_keep_yaml():
	pool, bot, guild, channel, admin, cog = await _setup()
	try:
		member = FakeMember(30)
		await cog.on_message(await _invoke(guild, channel, member, "-rules"))
		assert channel.sent[-1][0] == "Read the rules!"

		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_edit.callback(cog, ctx, "rules", response="New rules")
		assert "overrides the YAML" in ctx.sent[-1][0]
		await cog.on_message(await _invoke(guild, channel, member, "-rules"))
		assert channel.sent[-1][0] == "New rules"

		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_remove.callback(cog, ctx, "rules")
		assert "YAML" in ctx.sent[-1][0]
		before = len(channel.sent)
		await cog.on_message(await _invoke(guild, channel, member, "-rules"))
		assert len(channel.sent) == before
		assert await pool.fetchval("SELECT deleted FROM custom_commands WHERE name = 'rules'") is True

		# re-adding clears the hidden marker
		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_add.callback(cog, ctx, "rules", response="Back again")
		assert ctx.sent[-1][0].startswith("SUCCESS")
		await cog.on_message(await _invoke(guild, channel, member, "-rules"))
		assert channel.sent[-1][0] == "Back again"

		entries = {e["name"]: e for e in await cog.merged(guild)}
		assert entries["notify"]["action"] == 1 and entries["notify"]["source"] == "yaml"
	finally:
		await pool.close()


@needs_pg
async def test_list_info_and_permissions():
	pool, bot, guild, channel, admin, cog = await _setup()
	try:
		for i in range(16):
			ctx = make_ctx(bot, guild, admin, channel)
			await cc.Plugin.customcmd_add.callback(cog, ctx, f"cmd{i:02d}", response=f"response {i}")

		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd.callback(cog, ctx)
		embed, view = ctx.sent[-1][1]["embed"], ctx.sent[-1][1]["view"]
		assert embed.colour.value == 0x5865F2
		assert "18 custom commands" in embed.footer.text and "Page 1 of 2" in embed.footer.text
		assert view is not None
		assert "(YAML)" in embed.description or "(Discord)" in embed.description

		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_info.callback(cog, ctx, "cmd03")
		embed = ctx.sent[-1][1]["embed"]
		fields = {f.name: f.value for f in embed.fields}
		assert "response 3" in fields["Response"]
		assert fields["Source"] == "Created in Discord"
		assert "<@20>" in fields["Created by"] and "<t:" in fields["Last updated"]

		ctx = make_ctx(bot, guild, admin, channel)
		await cc.Plugin.customcmd_info.callback(cog, ctx, "notify")
		fields = {f.name: f.value for f in ctx.sent[-1][1]["embed"].fields}
		assert "Toggles the role" in fields["Response"] and fields["Source"] == "Server YAML config"

		mod = FakeMember(40, roles=[FakeRole(MOD_ROLE)])
		for call in (
			lambda ctx: cc.Plugin.customcmd.callback(cog, ctx),
			lambda ctx: cc.Plugin.customcmd_add.callback(cog, ctx, "nope", response="x"),
			lambda ctx: cc.Plugin.customcmd_remove.callback(cog, ctx, "cmd01"),
		):
			ctx = make_ctx(bot, guild, mod, channel)
			await call(ctx)
			assert ctx.sent[-1][0].startswith("ERROR") and "Administrators" in ctx.sent[-1][0]
		assert await pool.fetchval("SELECT COUNT(*) FROM custom_commands WHERE name = 'nope'") == 0
		assert await pool.fetchval("SELECT COUNT(*) FROM custom_commands WHERE name = 'cmd01'") == 1

		owner = FakeMember(1)
		ctx = make_ctx(bot, guild, owner, channel)
		await cc.Plugin.customcmd_list.callback(cog, ctx)
		assert "embed" in ctx.sent[-1][1]
	finally:
		await pool.close()


async def test_customcmd_group_registered_without_collisions():
	bot = Core(loaded_config={
		"token": "t", "owner_ids": [1], "emojis": {}, "actions": {},
		"semi_public": {"gate_mode": "whitelist", "min_members": 50, "guild_allowlist": [], "guild_denylist": [], "check_on_startup": False},
	})
	await bot.setup_hook()
	try:
		group = bot.get_command("customcmd")
		assert group is not None and set(group.aliases) == {"cc", "customcmds", "customcommand"}
		subs = {c.name: set(c.aliases) for c in group.commands}
		assert set(subs) == {"add", "edit", "remove", "list", "info"}
		assert subs["remove"] == {"delete", "del", "rm"}
		assert subs["info"] == {"show"}
		seen = {}
		for cmd in bot.walk_commands():
			if cmd.parent is not None:
				continue
			for name in [cmd.name, *cmd.aliases]:
				assert name not in seen, f"collision on {name}"
				seen[name] = cmd.qualified_name
		from plugins import help as help_plugin
		utility = [c for c in help_plugin.build_categories(bot, owner=False) if c.key == "utility"][0]
		assert group in utility.commands
	finally:
		await bot.close()
