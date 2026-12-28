"""Tests for the universal bot-owner permission override.

A configured bot owner (OWNER_IDS) with ZERO Discord roles and ZERO Discord
permissions must be able to use every Pulse command and moderation action in
any server, while regular members without permissions stay blocked and
owner-only commands stay locked to bot owners (global admins excluded).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core import Core  # noqa: E402
from ext.admins import BOT_OWNER_LEVEL, is_bot_owner  # noqa: E402
from plugins import access_control as ac  # noqa: E402
from plugins import checks as checks_plugin  # noqa: E402
from plugins import custom_commands as cc  # noqa: E402
from plugins import honeypot as hp  # noqa: E402
from plugins import infractions as inf  # noqa: E402
from plugins import nickname as nick  # noqa: E402
from plugins import nickname_requests as nr  # noqa: E402
from plugins import reports as rp  # noqa: E402
from plugins import self_roles as sr  # noqa: E402
from plugins import setup as setup_plugin  # noqa: E402
from plugins import suggestions as sg  # noqa: E402
from community_fakes import FakeRole, make_ctx  # noqa: E402

OWNER_ID = 1
GLOBAL_ADMIN_ID = 2
MEMBER_ID = 3
GUILD_OWNER_ID = 4

GUILD_CONFIG = {
	"access_control": {
		"500": {"level": 90, "overwrites": {}},
		"600": {"level": 100, "overwrites": {}},
		# The owner's command is explicitly disabled for @everyone via overwrites.
		"everyone": {"level": 0, "overwrites": {"ban": False, "kick": False, "case": False}},
	},
	"infractions": {"mute_role": 555},
}


def zero_perms():
	return SimpleNamespace(
		administrator=False, manage_guild=False, manage_roles=False, kick_members=False,
		ban_members=False, manage_messages=False, manage_nicknames=False, manage_channels=False,
		send_messages=True, embed_links=True, change_nickname=False,
	)


class Member:
	def __init__(self, uid, guild, position=0, roles=()):
		self.id = uid
		self.guild = guild
		self.roles = [guild.default_role, *roles]
		self.top_role = FakeRole(900 + uid, f"top{uid}", position=position)
		self.guild_permissions = zero_perms()
		self.mention = f"<@{uid}>"
		self.bot = False
		self.nick = None

	def __str__(self):
		return f"user{self.id}"


class Guild:
	def __init__(self):
		self.id = 1000
		self.name = "Test Guild"
		self.owner_id = GUILD_OWNER_ID
		self.roles_by_id = {
			500: FakeRole(500, "Mod", position=5),
			600: FakeRole(600, "Admin", position=6),
		}
		self.default_role = FakeRole(1000, "@everyone", position=0, default=True)
		self.me = SimpleNamespace(
			id=99, top_role=FakeRole(999, "Pulse", position=50),
			guild_permissions=SimpleNamespace(ban_members=True, kick_members=True, manage_roles=True, manage_channels=True),
		)
		self.owner = Member(GUILD_OWNER_ID, self, position=100)
		self.members = {}

	def get_role(self, role_id):
		if role_id in ("@everyone", "everyone"):
			return self.default_role
		return self.roles_by_id.get(role_id)

	def get_member(self, uid):
		return self.members.get(uid)

	def get_channel(self, cid):
		return None


async def load_bot(config=GUILD_CONFIG):
	bot = Core(loaded_config={
		"token": "t", "owner_ids": [OWNER_ID], "emojis": {}, "actions": {},
		"semi_public": {"gate_mode": "whitelist", "min_members": 50, "guild_allowlist": [], "guild_denylist": [], "check_on_startup": False},
	})
	await bot.setup_hook()
	bot.get_config = AsyncMock(return_value=config)

	async def fake_global_admin(user):
		return int(user.id) in (OWNER_ID, GLOBAL_ADMIN_ID)

	bot.is_global_admin = fake_global_admin
	return bot


def make_env(guild, author):
	channel = SimpleNamespace(id=10, guild=guild, permissions_for=lambda m: SimpleNamespace(send_messages=True))
	ctx = SimpleNamespace(
		bot=None, guild=guild, author=author, channel=channel, command=None,
		bot_permissions=SimpleNamespace(ban_members=True, kick_members=True, manage_roles=True, manage_channels=True, manage_messages=True),
	)
	return ctx


async def run_checks(bot, command_name, author, guild):
	"""Run global checks + the command's own checks like discord.py does."""

	command = bot.get_command(command_name)
	assert command is not None, command_name
	ctx = make_env(guild, author)
	ctx.bot = bot
	ctx.command = command
	cog = command.cog
	try:
		if cog is not None:
			await cog._inject(ctx) if hasattr(cog, "_inject") else None
	except Exception:
		pass
	for check in list(bot._checks):
		if not await discord.utils.maybe_coroutine(check, ctx):
			return False
	for check in command.checks:
		if not await discord.utils.maybe_coroutine(check, ctx):
			return False
	if cog is not None and hasattr(cog, "cog_check"):
		if not await discord.utils.maybe_coroutine(cog.cog_check, ctx):
			return False
	return True


@pytest.fixture
def guild():
	return Guild()


@pytest.fixture
def owner(guild):
	return Member(OWNER_ID, guild, position=0)


@pytest.fixture
def member(guild):
	return Member(MEMBER_ID, guild, position=0)


@pytest.fixture
def global_admin(guild):
	return Member(GLOBAL_ADMIN_ID, guild, position=0)


# --- helper ------------------------------------------------------------------


async def test_is_bot_owner_helper_only_matches_configured_owners():
	bot = await load_bot()
	try:
		assert await is_bot_owner(bot, SimpleNamespace(id=OWNER_ID))
		assert not await is_bot_owner(bot, SimpleNamespace(id=GLOBAL_ADMIN_ID))
		assert not await is_bot_owner(bot, None)
		assert not await is_bot_owner(None, SimpleNamespace(id=OWNER_ID))
		broken = SimpleNamespace(is_owner=AsyncMock(side_effect=RuntimeError("boom")), configured_owner_ids={OWNER_ID})
		assert await is_bot_owner(broken, SimpleNamespace(id=OWNER_ID))
		assert BOT_OWNER_LEVEL > ac.Plugin.Level.ADMIN
	finally:
		await bot.close()


# --- access_control ----------------------------------------------------------


@pytest.mark.parametrize("level", [0, 10, 50, 90, 100])
async def test_owner_passes_access_control_at_every_level(guild, owner, level):
	bot = await load_bot()
	try:
		config = await ac.Config.new(bot, guild)
		proxy = bot.get_cog("Access Control")
		predicate = ac.Plugin.require(proxy, level).predicate
		ctx = make_env(guild, owner)
		ctx.bot = bot
		ctx.command = SimpleNamespace(qualified_name="ban")
		assert await predicate(ctx) is True
		assert await config.allows(bot, owner, ctx.command, level) is True
		assert await config.level_for(bot, owner) == BOT_OWNER_LEVEL
		assert config.member_level(owner) == 0
	finally:
		await bot.close()


@pytest.mark.parametrize("level", [10, 50, 90, 100])
async def test_regular_member_still_blocked_by_access_control(guild, member, level):
	bot = await load_bot()
	try:
		proxy = bot.get_cog("Access Control")
		predicate = ac.Plugin.require(proxy, level).predicate
		ctx = make_env(guild, member)
		ctx.bot = bot
		ctx.command = SimpleNamespace(qualified_name="something")
		assert await predicate(ctx) is False
	finally:
		await bot.close()


async def test_owner_bypasses_command_overwrites_but_member_does_not(guild, owner, member):
	bot = await load_bot()
	try:
		config = await ac.Config.new(bot, guild)
		ban = SimpleNamespace(qualified_name="ban")
		assert config.can_use(member, ban, 0) is False  # overwrite disables ban for @everyone
		assert await config.allows(bot, member, ban, 0) is False
		assert await config.allows(bot, owner, ban, 90) is True
		assert await run_checks(bot, "ban", owner, guild) is True
		assert await run_checks(bot, "ban", member, guild) is False
	finally:
		await bot.close()


async def test_access_control_handles_missing_guild_config(guild, owner, member):
	bot = await load_bot(config=None)
	try:
		config = await ac.Config.new(bot, guild)
		assert config.levels == []
		assert await run_checks(bot, "kick", owner, guild) is True
	finally:
		await bot.close()


async def test_owner_passes_checks_in_unconfigured_server(guild, owner, member):
	bot = await load_bot(config={})
	try:
		cog = checks_plugin.Plugin.__new__(checks_plugin.Plugin)
		cog.bot = bot
		ctx = make_env(guild, owner)
		assert await cog.is_configured(ctx) is True
		ctx = make_env(guild, member)
		with pytest.raises(checks_plugin.NotConfigured):
			await cog.is_configured(ctx)
		for name in ("ban", "kick", "mute", "warn", "case", "reason", "history", "lockdown", "setup"):
			assert await run_checks(bot, name, owner, guild) is True, name
	finally:
		await bot.close()


# --- command checks ----------------------------------------------------------

COMMANDS = [
	"ban", "tempban", "unban", "kick", "mute", "tempmute", "unmute", "warn",
	"clearstrikes", "case", "reason", "history", "inf search", "inf recent", "inf clear",
	"lockdown", "lockdown end", "lockdown start", "purge", "setup", "customcmd", "rolepanel", "honeypot",
	"reports", "reportinfo", "suggeststatus", "nickname add", "archive",
]


@pytest.mark.parametrize("name", COMMANDS)
async def test_owner_with_zero_perms_passes_command_checks(guild, owner, name):
	bot = await load_bot()
	try:
		assert await run_checks(bot, name, owner, guild) is True
	finally:
		await bot.close()


MOD_COMMANDS = [
	"ban", "tempban", "unban", "kick", "mute", "tempmute", "unmute", "warn",
	"clearstrikes", "case", "reason", "history", "inf search", "inf recent", "inf clear",
	"lockdown start", "lockdown end", "purge here", "purge user", "nickname add", "archive here",
]


@pytest.mark.parametrize("name", MOD_COMMANDS)
async def test_regular_member_blocked_on_mod_commands(guild, member, name):
	bot = await load_bot()
	try:
		assert await run_checks(bot, name, member, guild) is False
	finally:
		await bot.close()


async def test_owner_only_commands_stay_owner_only(guild, owner, member, global_admin):
	bot = await load_bot()
	try:
		for name in ("eval", "sql", "debug", "reloadall", "gate", "setupsupport"):
			if bot.get_command(name) is None:
				continue
			assert await run_checks(bot, name, owner, guild) is True, name
			assert await run_checks(bot, name, member, guild) is False, name
			assert await run_checks(bot, name, global_admin, guild) is False, name
	finally:
		await bot.close()


# --- moderation hierarchy ----------------------------------------------------


def high_target(guild):
	return Member(50, guild, position=80)  # above the bot's top role (50)? 80 > 50 yes


def mid_target(guild):
	return Member(51, guild, position=20)  # above a roleless owner (0) but below the bot


async def test_owner_bypasses_author_hierarchy_against_higher_members(guild, owner, member):
	bot = await load_bot()
	try:
		cog = inf.Plugin(bot)
		target = mid_target(guild)
		await cog.check_perms(owner, target)
		with pytest.raises(inf.CannotPunish):
			await cog.check_perms(member, target)

		handler = inf.Handler(bot, guild, GUILD_CONFIG)
		assert await handler.hierarchy_denied(owner, target) is False
		assert await handler.hierarchy_denied(member, target) is True
	finally:
		await bot.close()


async def test_owner_still_blocked_when_bot_role_too_low(guild, owner):
	bot = await load_bot()
	try:
		cog = inf.Plugin(bot)
		with pytest.raises(inf.CannotPunish) as excinfo:
			await cog.check_perms(owner, high_target(guild))
		assert "My highest role" in excinfo.value.reason
	finally:
		await bot.close()


async def test_server_owner_and_self_still_protected_from_bot_owner(guild, owner):
	bot = await load_bot()
	try:
		cog = inf.Plugin(bot)
		with pytest.raises(inf.CannotPunish):
			await cog.check_perms(owner, guild.owner)
		with pytest.raises(inf.CannotPunish):
			await cog.check_perms(owner, owner)
		handler = inf.Handler(bot, guild, GUILD_CONFIG)
		assert await handler.hierarchy_denied(owner, guild.owner) is True
	finally:
		await bot.close()


async def test_non_owner_cannot_punish_bot_owner(guild, owner):
	bot = await load_bot()
	try:
		cog = inf.Plugin(bot)
		mod = Member(60, guild, position=30, roles=[guild.get_role(500)])
		with pytest.raises(inf.CannotPunish) as excinfo:
			await cog.check_perms(mod, owner)
		assert "bot owner" in excinfo.value.reason
		handler = inf.Handler(bot, guild, GUILD_CONFIG)
		assert await handler.hierarchy_denied(mod, owner) is True
		# Automated actions by the bot itself are unaffected.
		assert await handler.hierarchy_denied(guild.me, owner) is False
	finally:
		await bot.close()


async def test_owner_can_warn_and_mute_higher_member_through_handler(guild, owner, member):
	bot = await load_bot()
	try:
		handler = inf.Handler(bot, guild, GUILD_CONFIG)
		handler.insert = AsyncMock(return_value=1)
		target = mid_target(guild)
		target.add_roles = AsyncMock()
		target.roles = []
		with pytest.raises(Exception):
			await handler.warn(member, target, "nope")
		assert await handler.warn(owner, target, "owner warn") == 1
	finally:
		await bot.close()


async def test_owner_nickname_hierarchy_bypass(guild, owner, member):
	bot = await load_bot()
	try:
		cog = nick.Plugin(bot)
		target = mid_target(guild)
		await cog.check_perms(owner, target)
		with pytest.raises(nick.CannotNick):
			await cog.check_perms(member, target)
	finally:
		await bot.close()


@pytest.mark.parametrize("level", [10, 90, 100])
async def test_global_admin_without_owner_keeps_existing_access_control(guild, global_admin, level):
	"""Global admins who are not bot owners do not get the owner override."""

	bot = await load_bot()
	try:
		proxy = bot.get_cog("Access Control")
		predicate = ac.Plugin.require(proxy, level).predicate
		ctx = make_env(guild, global_admin)
		ctx.bot = bot
		ctx.command = SimpleNamespace(qualified_name="something")
		assert await predicate(ctx) is False
	finally:
		await bot.close()


# --- plugin-level gates ------------------------------------------------------


async def test_owner_passes_plugin_permission_gates(guild, owner, member):
	bot = await load_bot()
	try:
		assert setup_plugin.can_run_setup(owner, guild, bot_owner=True)
		assert not setup_plugin.can_run_setup(member, guild, bot_owner=False)

		ctx = make_ctx(bot, guild, owner, SimpleNamespace(id=10))
		assert setup_plugin.can_run_setup(owner, guild, bot_owner=await bot.is_owner(owner))

		cc_cog = cc.Plugin(bot)
		assert await cc_cog._allowed(ctx) is True
		ctx_member = make_ctx(bot, guild, member, SimpleNamespace(id=10))
		assert await cc_cog._allowed(ctx_member) is False

		sr_cog = sr.Plugin.__new__(sr.Plugin)
		sr_cog.bot = bot
		assert await sr_cog._is_admin(ctx) is True
		assert await sr_cog._is_admin(ctx_member) is False

		hp_cog = hp.Plugin.__new__(hp.Plugin)
		hp_cog.bot = bot
		assert await hp_cog._is_admin(ctx) is True
		assert await hp_cog._is_admin(ctx_member) is False

		rp_cog = rp.Plugin.__new__(rp.Plugin)
		rp_cog.bot = bot
		assert await rp_cog._is_staff(owner, guild) is True
		assert await rp_cog._is_staff(member, guild) is False

		sg_cog = sg.Plugin.__new__(sg.Plugin)
		sg_cog.bot = bot
		assert await sg_cog._is_staff(owner, guild) is True
		assert await sg_cog._is_staff(member, guild) is False

		inf_cog = inf.Plugin(bot)
		sctx = make_env(guild, owner)
		sctx.command = SimpleNamespace(qualified_name="strikes")
		assert await inf_cog._is_mod(sctx) is True
		sctx = make_env(guild, member)
		sctx.command = SimpleNamespace(qualified_name="strikes")
		assert await inf_cog._is_mod(sctx) is False

		assert nr.can_review(owner, [], bot_owner=True) is True
		assert nr.can_review(member, []) is False
	finally:
		await bot.close()


# --- invoking commands (callbacks) ------------------------------------------


async def test_setup_refuses_member_but_not_owner(guild, owner, member):
	bot = await load_bot(config={})
	try:
		cog = setup_plugin.Plugin(bot)
		ctx = make_ctx(bot, guild, member, SimpleNamespace(id=10))
		await setup_plugin.Plugin.setup_command.callback(cog, ctx)
		assert any(str(text).startswith("ERROR") for text, _ in ctx.sent)

		ctx = make_ctx(bot, guild, owner, SimpleNamespace(id=10))
		ctx.send = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))
		try:
			await setup_plugin.Plugin.setup_command.callback(cog, ctx)
		except Exception:
			pass
		assert not any(str(text).startswith("ERROR") and "permission" in str(text).lower() for text, _ in ctx.sent)
	finally:
		await bot.close()


async def test_customcmd_gate_allows_owner_and_blocks_member(guild, owner, member):
	bot = await load_bot()
	try:
		cc_cog = cc.Plugin(bot)
		ctx = make_ctx(bot, guild, member, SimpleNamespace(id=10))
		assert await cc_cog._allowed(ctx) is False
		assert any(str(text).startswith("ERROR") for text, _ in ctx.sent)
		ctx = make_ctx(bot, guild, owner, SimpleNamespace(id=10))
		assert await cc_cog._allowed(ctx) is True
	finally:
		await bot.close()
