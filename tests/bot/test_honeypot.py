"""Tests for the honeypot anti-spam trap channel."""

from __future__ import annotations

import asyncio
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
import yaml
from discord.ext import commands

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
ROOT = Path(__file__).resolve().parents[2]
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

import core.constants as constants  # noqa: E402
from core import Core  # noqa: E402
from plugins import honeypot as hp  # noqa: E402
from community_fakes import FakeChannel, FakeGuild, FakeMember, FakeRole, make_bot, make_ctx  # noqa: E402

TRAP = 222222222222222230
LOG = 222222222222222221
MOD_ROLE = 111111111111111113
ADMIN_ROLE = 111111111111111112
IGNORED_ROLE = 111111111111111140
MUTE_ROLE = 111111111111111114

NOW = datetime.now(timezone.utc)


def base_config(**honeypot):
	block = {"channel": TRAP, "log_channel": LOG}
	block.update(honeypot)
	return {
		"access_control": {
			ADMIN_ROLE: {"level": 100},
			MOD_ROLE: {"level": 90},
			"everyone": {"level": 0},
		},
		"infractions": {"mute_role": MUTE_ROLE},
		"logs": {LOG: ["MEMBER_BAN", "MEMBER_KICK"]},
		"honeypot": block,
	}


class Guild(FakeGuild):
	def __init__(self):
		super().__init__(owner_id=1)
		self.banned = []
		self.unbanned = []
		self.kicked = []
		self.me = SimpleNamespace(
			id=42,
			top_role=FakeRole(999, "Pulse", position=50),
			guild_permissions=SimpleNamespace(
				ban_members=True, kick_members=True, manage_roles=True, manage_messages=True,
			),
		)
		self.roles_by_id[MUTE_ROLE] = FakeRole(MUTE_ROLE, "Muted", position=2)
		self.trap = self.add_channel(TRAP)
		self.log = self.add_channel(LOG)
		self.trap.bot_perms = SimpleNamespace(view_channel=True, manage_messages=True, send_messages=True, embed_links=True)

	async def ban(self, user, reason=None, delete_message_seconds=None, **kwargs):
		self.banned.append((user.id, reason, delete_message_seconds))

	async def unban(self, user, reason=None):
		self.unbanned.append((user.id, reason))

	async def kick(self, user, reason=None):
		self.kicked.append((user.id, reason))


def member(user_id=500, roles=(), **perms):
	m = FakeMember(user_id, roles=roles, **perms)
	m.created_at = NOW - timedelta(days=3)
	m.joined_at = NOW - timedelta(hours=2)
	m.top_role = max(roles, key=lambda r: r.position) if roles else FakeRole(1, "@everyone", position=0)
	return m


def trap_message(guild, author, content="free nitro http://spam.example", channel=None, **kwargs):
	msg = SimpleNamespace()
	msg.id = 9001
	msg.guild = guild
	msg.author = author
	msg.channel = channel or guild.trap
	msg.content = content
	msg.attachments = kwargs.get("attachments", [])
	msg.stickers = []
	msg.webhook_id = kwargs.get("webhook_id")
	msg.deleted = False

	async def delete():
		if kwargs.get("delete_fails"):
			raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "nope")
		msg.deleted = True

	msg.delete = delete
	return msg


def make(config=None):
	guild = Guild()
	bot = make_bot(config if config is not None else base_config())
	bot.is_owner = AsyncMock(return_value=False)
	bot.is_global_admin = AsyncMock(return_value=False)
	bot.postgres = None
	cog = hp.Plugin(bot)
	return guild, bot, cog


def log_embeds(guild):
	return [kwargs.get("embed") for _, kwargs in guild.log.sent]


def field(embed, name):
	for f in embed.fields:
		if f.name == name:
			return f.value
	return None


# ------------------------------------------------------------------ config

def test_plugin_registered_and_count():
	assert "plugins.honeypot" in constants.PLUGINS
	assert len(constants.PLUGINS) == 39


def test_config_defaults():
	cfg = hp.HoneypotConfig({"honeypot": {"channel": TRAP}})
	assert cfg.enabled
	assert cfg.action == "softban"
	assert cfg.mute_duration == 3600
	assert cfg.delete_message_seconds == 3600
	assert cfg.dm_user is True
	assert cfg.reason == hp.DEFAULT_REASON
	assert cfg.dm_message == hp.DEFAULT_DM_MESSAGE
	assert not hp.HoneypotConfig({}).enabled
	assert not hp.HoneypotConfig({"honeypot": "nope"}).enabled


def test_config_parsing_and_clamps():
	cfg = hp.HoneypotConfig({"honeypot": {
		"channel": str(TRAP), "action": "Soft-Ban", "delete_message_seconds": 9999999,
		"ignored_roles": [IGNORED_ROLE, "bad"], "ignored_users": "123", "dm_user": "false",
		"mute_duration": "60", "reason": "trap",
	}})
	assert cfg.channel == TRAP
	assert cfg.action == "softban"
	assert cfg.delete_message_seconds == 604800
	assert cfg.ignored_roles == {IGNORED_ROLE}
	assert cfg.ignored_users == {123}
	assert cfg.dm_user is False
	assert cfg.mute_duration == 60
	assert cfg.reason == "trap"
	assert hp.HoneypotConfig({"honeypot": {"delete_message_seconds": -5}}).delete_message_seconds == 0
	assert hp.normalize_action("BAN") == "ban"
	assert hp.normalize_action("weird") == "softban"


def test_fallback_log_channel_prefers_mod_logs():
	cfg = hp.HoneypotConfig({"logs": {111: ["MESSAGE_EDIT"], 222: ["MEMBER_JOIN", "MEMBER_BAN"]}})
	assert cfg.fallback_log_channel() == 222
	assert hp.HoneypotConfig({"logs": {111: ["MESSAGE_EDIT"]}}).fallback_log_channel() is None


# --------------------------------------------------------------- triggering

async def test_softban_default_bans_then_unbans_and_logs():
	guild, bot, cog = make()
	author = member()
	msg = trap_message(guild, author, attachments=[object(), object()])
	await cog.honeypot_trap(msg)

	assert msg.deleted
	assert guild.banned == [(author.id, f"{guild.me}: {hp.DEFAULT_REASON}", 3600)]
	assert guild.unbanned == [(author.id, hp.SOFTBAN_UNBAN_REASON)]
	assert guild.kicked == []
	assert len(author.sent) == 1
	assert "honeypot" in author.sent[0][0]
	embeds = log_embeds(guild)
	assert len(embeds) == 1
	embed = embeds[0]
	assert "Honeypot triggered" in embed.title
	assert embed.colour.value == hp.ALERT_COLOUR
	assert str(author.id) in field(embed, "User")
	assert "Softban" in field(embed, "Action")
	assert "3d" in field(embed, "Account created")
	assert "2 attachment" in field(embed, "Message")
	assert field(embed, "DM notice") == "Delivered"


async def test_custom_delete_seconds_and_reason():
	guild, bot, cog = make(base_config(delete_message_seconds=86400, reason="Trap sprung"))
	author = member()
	await cog.honeypot_trap(trap_message(guild, author))
	assert guild.banned[0][1:] == (f"{guild.me}: Trap sprung", 86400)


async def test_ban_action_does_not_unban():
	guild, bot, cog = make(base_config(action="ban", delete_message_seconds=600))
	author = member()
	await cog.honeypot_trap(trap_message(guild, author))
	assert guild.banned == [(author.id, f"{guild.me}: {hp.DEFAULT_REASON}", 600)]
	assert guild.unbanned == []
	assert field(log_embeds(guild)[0], "Action").startswith("Ban")


async def test_kick_action():
	guild, bot, cog = make(base_config(action="kick"))
	author = member()
	await cog.honeypot_trap(trap_message(guild, author))
	assert guild.kicked == [(author.id, f"{guild.me}: {hp.DEFAULT_REASON}")]
	assert guild.banned == []
	assert field(log_embeds(guild)[0], "Action") == "Kick"


async def test_mute_action_adds_mute_role_and_schedules_unmute(monkeypatch):
	guild, bot, cog = make(base_config(action="mute", mute_duration=1800))
	timers = SimpleNamespace(new=AsyncMock())
	monkeypatch.setattr(hp.state, "timer_handler", timers)
	author = member()
	await cog.honeypot_trap(trap_message(guild, author))
	assert author.added and author.added[0][0].id == MUTE_ROLE
	assert guild.banned == [] and guild.kicked == []
	assert timers.new.await_count == 1
	kwargs = timers.new.await_args.kwargs
	assert kwargs["event"] == "temp_mute"
	assert kwargs["extras"]["target_id"] == author.id
	assert "Mute" in field(log_embeds(guild)[0], "Action")
	assert "30m" in field(log_embeds(guild)[0], "Action")


async def test_mute_without_mute_role_reports_failure():
	config = base_config(action="mute")
	config["infractions"] = {}
	guild, bot, cog = make(config)
	await cog.honeypot_trap(trap_message(guild, member()))
	embed = log_embeds(guild)[0]
	assert "Failed" in field(embed, "Action")
	assert "mute role" in field(embed, "Warning")


async def test_dm_happens_before_action():
	guild, bot, cog = make(base_config(action="ban"))
	author = member()
	order = []
	original_send = author.send
	original_ban = guild.ban

	async def send(*a, **k):
		order.append("dm")
		return await original_send(*a, **k)

	async def ban(*a, **k):
		order.append("ban")
		return await original_ban(*a, **k)

	author.send = send
	guild.ban = ban
	await cog.honeypot_trap(trap_message(guild, author))
	assert order == ["dm", "ban"]


async def test_dm_failure_does_not_block_enforcement():
	guild, bot, cog = make()
	author = member()
	author.dm_forbidden = True
	msg = trap_message(guild, author)
	await cog.honeypot_trap(msg)
	assert len(guild.banned) == 1 and len(guild.unbanned) == 1
	assert field(log_embeds(guild)[0], "DM notice") == "Failed (DMs closed)"


async def test_dm_disabled():
	guild, bot, cog = make(base_config(dm_user=False))
	author = member()
	await cog.honeypot_trap(trap_message(guild, author))
	assert author.sent == []
	assert len(guild.banned) == 1
	assert field(log_embeds(guild)[0], "DM notice") == "Not sent (disabled)"


async def test_custom_dm_message():
	guild, bot, cog = make(base_config(dm_message="Hey, {guild}: you were {action}."))
	author = member()
	await cog.honeypot_trap(trap_message(guild, author))
	assert author.sent[0][0].startswith("Hey, Test Guild: you were removed")


async def test_delete_failure_still_enforces():
	guild, bot, cog = make()
	await cog.honeypot_trap(trap_message(guild, member(), delete_fails=True))
	assert len(guild.banned) == 1


async def test_infraction_recorded_when_db_available(monkeypatch):
	guild, bot, cog = make()
	bot.postgres = object()
	inserts = []

	class FakeHandler:
		mute_role = None

		async def insert(self, actor, target, event, reason):
			inserts.append((actor, target.id, event, reason))
			return 77

	async def new(bot_, guild_):
		return FakeHandler()

	monkeypatch.setattr(hp.InfractionHandler, "new", staticmethod(new))
	await cog.honeypot_trap(trap_message(guild, member()))
	assert inserts == [(guild.me, 500, "kick", f"Softban: {hp.DEFAULT_REASON}")]


async def test_log_falls_back_to_mod_log_channel():
	config = base_config()
	del config["honeypot"]["log_channel"]
	guild, bot, cog = make(config)
	await cog.honeypot_trap(trap_message(guild, member()))
	assert len(guild.log.sent) == 1


async def test_no_log_channel_skips_cleanly():
	config = base_config()
	del config["honeypot"]["log_channel"]
	config["logs"] = {}
	guild, bot, cog = make(config)
	await cog.honeypot_trap(trap_message(guild, member()))
	assert len(guild.banned) == 1
	assert guild.log.sent == []


# --------------------------------------------------------------- ignores

async def test_ignores_dms_other_channels_disabled_and_webhooks():
	guild, bot, cog = make()
	dm = trap_message(guild, member())
	dm.guild = None
	await cog.honeypot_trap(dm)

	other = guild.add_channel(123)
	await cog.honeypot_trap(trap_message(guild, member(), channel=other))

	await cog.honeypot_trap(trap_message(guild, member(), webhook_id=999))

	bot.get_config = AsyncMock(return_value={"honeypot": {}})
	await cog.honeypot_trap(trap_message(guild, member()))
	assert guild.banned == [] and guild.trap.sent == []


@pytest.mark.parametrize("kind", ["bot", "owner", "bot_owner", "administrator", "moderator", "ignored_role", "ignored_user"])
async def test_exemptions(kind):
	config = base_config(ignored_roles=[IGNORED_ROLE], ignored_users=[777])
	guild, bot, cog = make(config)
	author = member()
	if kind == "bot":
		author.bot = True
	elif kind == "owner":
		author.id = guild.owner_id
	elif kind == "bot_owner":
		bot.is_owner = AsyncMock(return_value=True)
	elif kind == "administrator":
		author.guild_permissions.administrator = True
	elif kind == "moderator":
		author.roles = [FakeRole(MOD_ROLE, "Mod", position=5)]
	elif kind == "ignored_role":
		author.roles = [FakeRole(IGNORED_ROLE, "Trusted", position=5)]
	elif kind == "ignored_user":
		author.id = 777
	msg = trap_message(guild, author)
	await cog.honeypot_trap(msg)
	assert guild.banned == [] and guild.kicked == []
	assert not msg.deleted
	assert guild.log.sent == []


async def test_global_admin_exempt():
	guild, bot, cog = make()
	bot.is_global_admin = AsyncMock(return_value=True)
	await cog.honeypot_trap(trap_message(guild, member()))
	assert guild.banned == []


async def test_helper_level_is_not_exempt():
	config = base_config()
	config["access_control"][IGNORED_ROLE] = {"level": 10}
	guild, bot, cog = make(config)
	author = member(roles=[FakeRole(IGNORED_ROLE, "Helper", position=5)])
	await cog.honeypot_trap(trap_message(guild, author))
	assert len(guild.banned) == 1


async def test_higher_role_deletes_message_and_warns():
	guild, bot, cog = make()
	author = member(roles=[FakeRole(555, "High", position=60)])
	msg = trap_message(guild, author)
	await cog.honeypot_trap(msg)
	assert msg.deleted
	assert guild.banned == [] and author.sent == []
	embed = log_embeds(guild)[0]
	assert embed.colour.value == hp.WARN_COLOUR
	assert "hierarchy" in field(embed, "Action")
	assert "not below" in field(embed, "Warning")


async def test_race_guard_deduplicates_burst():
	guild, bot, cog = make()
	author = member()
	gate = asyncio.Event()
	original = guild.ban

	async def slow_ban(*a, **k):
		await gate.wait()
		await original(*a, **k)

	guild.ban = slow_ban
	messages = [trap_message(guild, author, content=f"spam {i}") for i in range(5)]
	tasks = [asyncio.create_task(cog.honeypot_trap(m)) for m in messages]
	await asyncio.sleep(0.01)
	gate.set()
	await asyncio.gather(*tasks)
	assert len(guild.banned) == 1
	assert len(guild.unbanned) == 1
	assert len(log_embeds(guild)) == 1
	assert len(author.sent) == 1
	assert all(m.deleted for m in messages)
	assert cog._in_progress == set()

	# After enforcement finishes the user could trigger again (e.g. rejoined).
	guild.ban = original
	await cog.honeypot_trap(trap_message(guild, author))
	assert len(guild.banned) == 2


# -------------------------------------------------------------- commands

def ctx_for(guild, bot, author):
	return make_ctx(bot, guild, author, guild.trap)


async def invoke(cog, ctx, sub=None, *args):
	if sub is None:
		await hp.Plugin.honeypot.callback(cog, ctx)
	elif sub == "status":
		await hp.Plugin.honeypot_status.callback(cog, ctx)
	elif sub == "setup":
		await hp.Plugin.honeypot_setup.callback(cog, ctx, *args)


def test_group_and_alias():
	group = hp.Plugin.honeypot
	assert isinstance(group, commands.Group)
	assert group.aliases == ["hp"]
	assert {c.name for c in group.commands} == {"status", "setup"}


@pytest.mark.parametrize("sub", [None, "status"])
async def test_status_embed(sub):
	guild, bot, cog = make(base_config(ignored_roles=[IGNORED_ROLE]))
	ctx = ctx_for(guild, bot, member(10, administrator=True))
	await invoke(cog, ctx, sub)
	assert len(ctx.sent) == 1
	embed = ctx.sent[0][1]["embed"]
	assert embed.colour.value == constants.EMBED_COLOUR
	assert field(embed, "Enabled") == "Yes"
	assert field(embed, "Trap channel") == f"<#{TRAP}>"
	assert "Softban" in field(embed, "Action")
	assert "3600" in field(embed, "Delete message seconds")
	assert field(embed, "DM user") == "Yes"
	assert f"<@&{IGNORED_ROLE}>" in field(embed, "Exempt roles")
	perms = field(embed, "Bot permissions")
	assert "Manage Messages" in perms and "Ban Members" in perms


async def test_status_disabled_and_missing_permission():
	guild, bot, cog = make({"honeypot": {}})
	ctx = ctx_for(guild, bot, member(10, manage_guild=True))
	await invoke(cog, ctx)
	embed = ctx.sent[0][1]["embed"]
	assert field(embed, "Enabled").startswith("No")


async def test_status_reports_missing_manage_messages():
	guild, bot, cog = make()
	guild.trap.bot_perms.manage_messages = False
	ctx = ctx_for(guild, bot, member(1))
	await invoke(cog, ctx, "status")
	assert "\u274c Manage Messages" in field(ctx.sent[0][1]["embed"], "Bot permissions")


@pytest.mark.parametrize("who", ["member", "moderator"])
async def test_commands_denied_for_non_admins(who):
	guild, bot, cog = make()
	author = member(20)
	if who == "moderator":
		author.roles = [FakeRole(MOD_ROLE, "Mod", position=5)]
	for sub in (None, "status", "setup"):
		ctx = ctx_for(guild, bot, author)
		await invoke(cog, ctx, sub)
		assert ctx.sent[0][0].startswith("ERROR"), sub
	assert guild.trap.sent == []


@pytest.mark.parametrize("who", ["administrator", "manage_guild", "admin_level", "server_owner", "bot_owner"])
async def test_commands_allowed_for_admins(who):
	guild, bot, cog = make()
	author = member(30)
	if who == "administrator":
		author.guild_permissions.administrator = True
	elif who == "manage_guild":
		author.guild_permissions.manage_guild = True
	elif who == "admin_level":
		author.roles = [FakeRole(ADMIN_ROLE, "Admin", position=5)]
	elif who == "server_owner":
		author.id = guild.owner_id
	elif who == "bot_owner":
		bot.is_owner = AsyncMock(return_value=True)
	ctx = ctx_for(guild, bot, author)
	await invoke(cog, ctx, "status")
	assert "embed" in ctx.sent[0][1]


async def test_setup_posts_warning_in_trap_channel():
	guild, bot, cog = make()
	ctx = ctx_for(guild, bot, member(10, administrator=True))
	await invoke(cog, ctx, "setup")
	assert len(guild.trap.sent) == 1
	embed = guild.trap.sent[0][1]["embed"]
	assert embed.title == "\u26A0\uFE0F Do Not Post Here \u2014 Anti-Spam Honeypot"
	assert "softban" in embed.description
	assert "automated trap" in embed.description
	assert ctx.sent[0][0].startswith("SUCCESS")
	assert "Note" not in ctx.sent[0][0]


async def test_setup_other_channel_reminds_to_configure():
	guild, bot, cog = make()
	other = guild.add_channel(321)
	other.bot_perms = SimpleNamespace(send_messages=True, embed_links=True)
	ctx = ctx_for(guild, bot, member(10, administrator=True))
	await invoke(cog, ctx, "setup", other)
	assert len(other.sent) == 1 and guild.trap.sent == []
	assert "honeypot.channel" in ctx.sent[0][0]


async def test_setup_without_channel_configured_errors():
	guild, bot, cog = make({})
	ctx = ctx_for(guild, bot, member(10, administrator=True))
	await invoke(cog, ctx, "setup")
	assert ctx.sent[0][0].startswith("ERROR")


async def test_setup_action_wording_matches_config():
	guild, bot, cog = make(base_config(action="kick"))
	ctx = ctx_for(guild, bot, member(10, administrator=True))
	await invoke(cog, ctx, "setup")
	assert "kick" in guild.trap.sent[0][1]["embed"].description


# ------------------------------------------------------- docs & collisions

def test_example_configs_valid_yaml_with_honeypot():
	for folder in (ROOT / "docs" / "examples", ROOT / "web" / "docs" / "examples"):
		assert "honeypot" not in yaml.safe_load((folder / "basic.yml").read_text())
		for name in ("advanced.yml", "technical.yml"):
			data = yaml.safe_load((folder / name).read_text())
			assert data["honeypot"]["channel"] == TRAP
			assert data["honeypot"]["action"] == "softban"
	assert "Honeypot" in (ROOT / "web" / "templates" / "docs.html").read_text()
	assert "-honeypot" in (ROOT / "docs" / "README.md").read_text()


async def test_no_command_or_alias_collisions():
	bot = Core(loaded_config={"token": "t", "owner_ids": [1], "emojis": {}, "actions": {}})
	await bot.setup_hook()
	try:
		assert bot.get_cog("Honeypot") is not None
		names = []
		for command in bot.walk_commands():
			if command.parent is None:
				names.append(command.name)
				names.extend(command.aliases)
		dupes = [name for name, count in Counter(names).items() if count > 1]
		assert dupes == []
		assert bot.get_command("hp").name == "honeypot"
		from plugins import help as help_plugin
		categories = help_plugin.build_categories(bot, owner=True)
		mod = next(c for c in categories if c.key == "moderation")
		assert any(cmd.name == "honeypot" for cmd in mod.commands)
	finally:
		await bot.close()
