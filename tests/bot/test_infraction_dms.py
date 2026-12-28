"""Tests for moderation action DMs (warn, mute, tempmute, kick, ban, tempban, strike escalations)."""

from __future__ import annotations

import os
import sys
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

import ext.state as state  # noqa: E402
from ext.exceptions import AccessDenied  # noqa: E402
from plugins import infractions as inf  # noqa: E402
from plugins.infractions import Handler, Plugin  # noqa: E402


GUILD_ID = 1000
MUTE_ROLE_ID = 555


def forbidden():
	response = SimpleNamespace(status=403, reason="Forbidden")
	return discord.Forbidden(response, "Cannot send messages to this user")


def http_error():
	response = SimpleNamespace(status=500, reason="Server Error")
	return discord.HTTPException(response, "boom")


class Role:
	def __init__(self, rid, position):
		self.id = rid
		self.position = position

	def __ge__(self, other):
		return self.position >= other.position

	def __str__(self):
		return f"role{self.id}"


class Target:
	"""Member-like target that records DMs and actions in a shared event log."""

	def __init__(self, uid=42, *, bot=False, events=None, dm_error=None, position=1):
		self.id = uid
		self.bot = bot
		self.name = f"user{uid}"
		self.roles = []
		self.top_role = Role(uid, position)
		self.events = events if events is not None else []
		self.dms = []
		self.dm_error = dm_error

	def __str__(self):
		return self.name

	async def send(self, content=None, *, embed=None, **kwargs):
		if self.dm_error is not None:
			self.events.append(("dm_failed", self.id))
			raise self.dm_error
		self.dms.append(embed)
		self.events.append(("dm", self.id))

	async def add_roles(self, role, reason=None):
		self.roles.append(role)
		self.events.append(("add_roles", self.id))


class FakeUser(Target):
	"""Hackban target: a user who is not a member of the guild."""


FakeUser.__module__ = discord.User.__module__


class Conn:
	def __init__(self):
		self.rows = []
		self.next_id = 100

	def add_warn(self, target):
		self.rows.append({"id": self.next_id, "guild_id": GUILD_ID, "target_id": target, "type_id": 3, "reason": "old", "created_at": inf.utcnow()})
		self.next_id += 1

	async def fetchval(self, query, *args):
		if "INSERT INTO infractions" in query:
			guild_id, actor, target, type_id, reason, created = args
			self.rows.append({"id": self.next_id, "guild_id": guild_id, "target_id": target, "type_id": type_id, "reason": reason, "created_at": created})
			self.next_id += 1
			return self.next_id - 1
		if "FROM strike_resets" in query:
			return None
		raise AssertionError(query)

	async def fetch(self, query, *args):
		guild_id, target, type_id = args[:3]
		rows = [r for r in self.rows if r["guild_id"] == guild_id and r["target_id"] == target and r["type_id"] == type_id]
		if "created_at > $4" in query:
			rows = [r for r in rows if r["created_at"] > args[3]]
		return rows


class Acquire:
	def __init__(self, conn):
		self.conn = conn

	async def __aenter__(self):
		return self.conn

	async def __aexit__(self, *a):
		return False


def make_env(infractions_cfg=None, strikes=None):
	events = []
	conn = Conn()
	cfg = {"infractions": {"mute_role": MUTE_ROLE_ID, **(infractions_cfg or {})}}
	if strikes is not None:
		cfg["strikes"] = strikes

	bot = MagicMock()
	bot.postgres = SimpleNamespace(acquire=lambda: Acquire(conn))
	bot.get_config = AsyncMock(return_value=cfg)
	bot.log = MagicMock()

	mute_role = Role(MUTE_ROLE_ID, 5)
	guild = MagicMock()
	guild.id = GUILD_ID
	guild.name = "Great Lakes Server"
	guild.icon = SimpleNamespace(url="https://cdn.example/icon.png")
	guild.owner = None
	guild.me = SimpleNamespace(id=999, top_role=Role(999, 50), guild_permissions=SimpleNamespace(ban_members=True, kick_members=True, manage_roles=True))
	guild.get_role = lambda rid: mute_role if rid == MUTE_ROLE_ID else None

	async def guild_ban(target, **kwargs):
		events.append(("ban", target.id))

	async def guild_kick(target, **kwargs):
		events.append(("kick", target.id))

	guild.ban = AsyncMock(side_effect=guild_ban)
	guild.kick = AsyncMock(side_effect=guild_kick)

	h = Handler(bot, guild, cfg)

	mod = SimpleNamespace(id=7, top_role=Role(7, 40))
	mod.__str__ = lambda: "ModMary"
	mod = MagicMock(id=7, top_role=Role(7, 40))
	mod.__str__.return_value = "ModMary"
	return SimpleNamespace(bot=bot, guild=guild, handler=h, conn=conn, events=events, mod=mod, cfg=cfg)


def fields(embed):
	return {f.name: f.value for f in embed.fields}


MOD = None


def moderator():
	m = MagicMock(id=7, top_role=Role(7, 40))
	m.__str__.return_value = "ModMary"
	return m


@pytest.fixture(autouse=True)
def patched(monkeypatch):
	log = MagicMock()
	log.dispatch = AsyncMock()

	async def new(bot, guild):
		return log

	monkeypatch.setattr(inf.LoggingHandler, "new", new)
	monkeypatch.setattr(state, "timer_handler", SimpleNamespace(new=AsyncMock()), raising=False)
	# Treat Target as a discord.Member for isinstance checks in the handler.
	monkeypatch.setattr(inf.discord, "Member", Target)


# --- embed content -----------------------------------------------------------


def test_embed_titles_colours_and_permanent_duration():
	guild = SimpleNamespace(name="Cool Server", icon=None)
	mod = moderator()
	warn = inf.build_action_dm_embed(guild, "warn", "spam", moderator=mod)
	assert warn.title == "You were warned in Cool Server" and warn.colour.value == 0xFEE75C
	assert "Duration" not in fields(warn)
	mute = inf.build_action_dm_embed(guild, "mute", "spam", moderator=mod)
	assert mute.title == "You were muted in Cool Server" and mute.colour.value == 0xE67E22
	assert fields(mute)["Duration"] == "Permanent"
	kick = inf.build_action_dm_embed(guild, "kick", "spam", moderator=mod)
	assert kick.title == "You were kicked from Cool Server" and kick.colour.value == 0xD35400
	assert "Duration" not in fields(kick)
	ban = inf.build_action_dm_embed(guild, "ban", "spam", moderator=mod)
	assert ban.title == "You were banned from Cool Server" and ban.colour.value == 0xED4245
	assert fields(ban)["Duration"] == "Permanent"
	for e in (warn, mute, kick, ban):
		f = fields(e)
		assert f["Server"] == "Cool Server"
		assert f["Reason"] == "spam"
		assert f["Moderator"] == "ModMary (7)"


def test_embed_temporary_duration_and_expiry_and_reason_fallback():
	guild = SimpleNamespace(name="Cool Server", icon=SimpleNamespace(url="https://cdn.example/i.png"))
	before = int(time.time())
	embed = inf.build_action_dm_embed(guild, "ban", "No reason given.", moderator=moderator(), duration=7 * 86400)
	f = fields(embed)
	assert f["Reason"] == "No reason provided"
	assert f["Duration"].startswith("1 week\nExpires <t:")
	assert ":F>" in f["Duration"] and ":R>" in f["Duration"]
	unix = int(f["Duration"].split("<t:")[1].split(":")[0])
	assert before + 7 * 86400 - 5 <= unix <= before + 7 * 86400 + 5
	assert embed.thumbnail.url == "https://cdn.example/i.png"
	assert fields(inf.build_action_dm_embed(guild, "warn", ""))["Reason"] == "No reason provided"
	assert fields(inf.build_action_dm_embed(guild, "mute", None, duration=600))["Duration"].startswith("10 minutes")


def test_embed_hides_moderator_when_disabled():
	embed = inf.build_action_dm_embed(SimpleNamespace(name="S", icon=None), "kick", "x", moderator=moderator(), show_moderator=False)
	assert "Moderator" not in fields(embed)


def test_config_defaults_and_parsing():
	env = make_env()
	assert env.handler.dm_on_action is True and env.handler.dm_show_moderator is True
	env = make_env({"dm_on_action": False, "dm_show_moderator": "false"})
	assert env.handler.dm_on_action is False and env.handler.dm_show_moderator is False
	env = make_env({"dm_on_action": "yes"})
	assert env.handler.dm_on_action is True


# --- actions -----------------------------------------------------------------


async def test_warn_dm_contents():
	env = make_env()
	t = Target(events=env.events)
	await env.handler.warn(moderator(), t, "be nice", notify=True)
	assert len(t.dms) == 1
	e = t.dms[0]
	assert e.title == "You were warned in Great Lakes Server"
	f = fields(e)
	assert f["Server"] == "Great Lakes Server" and f["Reason"] == "be nice" and f["Moderator"] == "ModMary (7)"
	assert len(env.conn.rows) == 1


async def test_permanent_mute_dm():
	env = make_env()
	t = Target(events=env.events)
	await env.handler.mute(moderator(), t, "caps", notify=True)
	f = fields(t.dms[0])
	assert t.dms[0].title == "You were muted in Great Lakes Server"
	assert f["Duration"] == "Permanent" and f["Reason"] == "caps" and f["Moderator"] == "ModMary (7)"
	assert env.events.index(("add_roles", 42)) < env.events.index(("dm", 42))


async def test_temp_mute_dm_has_duration_and_expiry():
	env = make_env()
	t = Target(events=env.events)
	await env.handler.mute(moderator(), t, "flood", 600, notify=True)
	d = fields(t.dms[0])["Duration"]
	assert d.startswith("10 minutes") and "Expires <t:" in d and ":F>" in d and ":R>" in d


async def test_failed_mute_sends_no_dm():
	env = make_env()
	t = Target(events=env.events)
	t.roles.append(env.handler.mute_role)
	with pytest.raises(inf.AlreadyMuted):
		await env.handler.mute(moderator(), t, "again", notify=True)
	assert t.dms == []


async def test_kick_dm_sent_before_kick():
	env = make_env()
	t = Target(events=env.events)
	await env.handler.kick(moderator(), t, "bye", notify=True)
	assert env.events == [("dm", 42), ("kick", 42)]
	e = t.dms[0]
	assert e.title == "You were kicked from Great Lakes Server"
	f = fields(e)
	assert f["Server"] == "Great Lakes Server" and f["Reason"] == "bye" and f["Moderator"] == "ModMary (7)"
	assert "Duration" not in f


async def test_permanent_ban_dm_sent_before_ban():
	env = make_env()
	t = Target(events=env.events)
	await env.handler.ban(moderator(), t, "raiding", notify=True)
	assert env.events == [("dm", 42), ("ban", 42)]
	e = t.dms[0]
	assert e.title == "You were banned from Great Lakes Server"
	f = fields(e)
	assert f["Duration"] == "Permanent" and f["Reason"] == "raiding" and f["Moderator"] == "ModMary (7)"


async def test_temp_ban_dm_before_ban_with_duration():
	env = make_env()
	t = Target(events=env.events)
	await env.handler.ban(moderator(), t, "cool off", 86400, notify=True)
	assert env.events == [("dm", 42), ("ban", 42)]
	d = fields(t.dms[0])["Duration"]
	assert d.startswith("1 day") and "Expires <t:" in d


async def test_hackban_user_outside_guild_is_dmed():
	env = make_env()
	u = FakeUser(77, events=env.events)
	await env.handler.ban(moderator(), u, "pre-ban", notify=True)
	assert len(u.dms) == 1 and env.events == [("dm", 77), ("ban", 77)]


async def test_hierarchy_failure_sends_no_dm():
	env = make_env()
	t = Target(events=env.events, position=45)
	for call in (
		lambda: env.handler.ban(moderator(), t, "x", notify=True),
		lambda: env.handler.kick(moderator(), t, "x", notify=True),
	):
		with pytest.raises(AccessDenied):
			await call()
	assert t.dms == [] and env.events == []


# --- strike escalations ------------------------------------------------------

STRIKES = {
	"enabled": True,
	"window_days": 30,
	"thresholds": {2: {"action": "mute", "duration": 3600}, 3: {"action": "kick"}, 4: {"action": "ban", "duration": 86400}},
}


async def _warn_to(env, t, total):
	while len([r for r in env.conn.rows if r["target_id"] == t.id and r["type_id"] == 3]) < total - 1:
		env.conn.add_warn(t.id)
	await env.handler.warn(moderator(), t, "strike", notify=True)


async def test_strike_mute_escalation_dms_warn_then_mute():
	env = make_env(strikes=STRIKES)
	t = Target(events=env.events)
	await _warn_to(env, t, 2)
	assert [e.title for e in t.dms] == ["You were warned in Great Lakes Server", "You were muted in Great Lakes Server"]
	f = fields(t.dms[1])
	assert f["Duration"].startswith("1 hour") and "strikes" in f["Reason"]
	assert f["Moderator"].endswith("(999)")


async def test_strike_kick_escalation_dm_before_kick():
	env = make_env(strikes=STRIKES)
	t = Target(events=env.events)
	await _warn_to(env, t, 3)
	assert [e.title for e in t.dms] == ["You were warned in Great Lakes Server", "You were kicked from Great Lakes Server"]
	assert env.events.index(("dm", 42), 1) < env.events.index(("kick", 42))


async def test_strike_ban_escalation_dm_before_ban_with_duration():
	env = make_env(strikes=STRIKES)
	t = Target(events=env.events)
	await _warn_to(env, t, 4)
	assert t.dms[1].title == "You were banned from Great Lakes Server"
	assert fields(t.dms[1])["Duration"].startswith("1 day")
	assert env.events.index(("dm", 42), 1) < env.events.index(("ban", 42))


# --- error handling, toggles, bots, automated callers ------------------------


@pytest.mark.parametrize("error_factory", [forbidden, http_error, lambda: RuntimeError("weird")])
async def test_dm_failure_never_blocks_actions(error_factory):
	for action in ("warn", "mute", "kick", "ban"):
		env = make_env()
		t = Target(events=env.events, dm_error=error_factory())
		if action == "warn":
			await env.handler.warn(moderator(), t, "r", notify=True)
		elif action == "mute":
			await env.handler.mute(moderator(), t, "r", notify=True)
		elif action == "kick":
			await env.handler.kick(moderator(), t, "r", notify=True)
		else:
			await env.handler.ban(moderator(), t, "r", notify=True)
		assert ("dm_failed", 42) in env.events
		assert len(env.conn.rows) == 1, action
		if action in ("kick", "ban"):
			assert (action, 42) in env.events
		if action == "mute":
			assert ("add_roles", 42) in env.events


async def test_slow_dm_times_out_without_blocking(monkeypatch):
	import asyncio
	monkeypatch.setattr(inf, "DM_TIMEOUT_SECONDS", 0.05)
	env = make_env()
	t = Target(events=env.events)

	async def slow(*a, **k):
		await asyncio.sleep(5)

	t.send = slow
	await asyncio.wait_for(env.handler.kick(moderator(), t, "r", notify=True), timeout=2)
	assert ("kick", 42) in env.events


async def test_dm_on_action_false_suppresses_all_dms():
	env = make_env({"dm_on_action": False}, strikes=STRIKES)
	for action in ("warn", "mute", "kick", "ban"):
		t = Target(events=env.events)
		if action == "warn":
			await env.handler.warn(moderator(), t, "r", notify=True)
		elif action == "mute":
			await env.handler.mute(moderator(), t, "r", 60, notify=True)
		elif action == "kick":
			await env.handler.kick(moderator(), t, "r", notify=True)
		else:
			await env.handler.ban(moderator(), t, "r", notify=True)
		assert t.dms == []
	t = Target(events=env.events)
	await _warn_to(env, t, 3)
	assert t.dms == [] and ("kick", 42) in env.events


async def test_dm_show_moderator_false_omits_field():
	env = make_env({"dm_show_moderator": False})
	for action in ("warn", "mute", "kick", "ban"):
		t = Target(events=env.events)
		if action == "warn":
			await env.handler.warn(moderator(), t, "r", notify=True)
		elif action == "mute":
			await env.handler.mute(moderator(), t, "r", notify=True)
		elif action == "kick":
			await env.handler.kick(moderator(), t, "r", notify=True)
		else:
			await env.handler.ban(moderator(), t, "r", notify=True)
		f = fields(t.dms[0])
		assert "Moderator" not in f and f["Server"] == "Great Lakes Server"


async def test_bots_are_not_dmed():
	env = make_env()
	for action in ("warn", "mute", "kick", "ban"):
		t = Target(events=env.events, bot=True)
		if action == "warn":
			await env.handler.warn(moderator(), t, "r", notify=True)
		elif action == "mute":
			await env.handler.mute(moderator(), t, "r", notify=True)
		elif action == "kick":
			await env.handler.kick(moderator(), t, "r", notify=True)
		else:
			await env.handler.ban(moderator(), t, "r", notify=True)
		assert t.dms == []
	assert ("kick", 42) in env.events and ("ban", 42) in env.events


async def test_automated_callers_do_not_dm_by_default():
	"""auto-mod, ping_mute and bot_filter call the handler without notify."""
	env = make_env(strikes=STRIKES)
	for action in ("warn", "mute", "kick", "ban"):
		t = Target(events=env.events)
		if action == "warn":
			await env.handler.warn(env.guild.me, t, "auto")
		elif action == "mute":
			await env.handler.mute(env.guild.me, t, "ping", 600)
		elif action == "kick":
			await env.handler.kick(env.guild.me, t, "auto")
		else:
			await env.handler.ban(env.guild.me, t, "auto")
		assert t.dms == [], action


# --- commands pass notify ----------------------------------------------------


def _ctx(env, author):
	ctx = SimpleNamespace(author=author, guild=env.guild, success=AsyncMock(), error=AsyncMock())
	return ctx


async def test_moderation_commands_request_dms(monkeypatch):
	env = make_env()
	cog = Plugin(env.bot)
	cog.check_perms = lambda actor, target: None
	calls = {}

	async def fake_new(bot, guild):
		return env.handler

	monkeypatch.setattr(Handler, "new", fake_new)
	for name in ("ban", "kick", "mute", "warn"):
		setattr(env.handler, name, AsyncMock(return_value=1))

	author = moderator()
	t = Target(events=env.events)
	await Plugin.ban.callback(cog, _ctx(env, author), t, reason="r")
	await Plugin.tempban.callback(cog, _ctx(env, author), t, 3600, reason="r")
	await Plugin.kick.callback(cog, _ctx(env, author), t, reason="r")
	await Plugin.mute.callback(cog, _ctx(env, author), t, reason="r")
	await Plugin.tempmute.callback(cog, _ctx(env, author), t, 3600, reason="r")
	await Plugin.warn.callback(cog, _ctx(env, author), t, reason="r")

	assert env.handler.ban.await_count == 2 and all(c.kwargs.get("notify") is True for c in env.handler.ban.await_args_list)
	assert env.handler.ban.await_args_list[1].args[3] == 3600
	assert env.handler.kick.await_args.kwargs.get("notify") is True
	assert env.handler.mute.await_count == 2 and all(c.kwargs.get("notify") is True for c in env.handler.mute.await_args_list)
	assert env.handler.warn.await_args.kwargs.get("notify") is True
	assert "addstrike" in Plugin.warn.aliases
