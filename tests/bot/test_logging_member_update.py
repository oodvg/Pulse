"""Regression tests for guild logging format keys (KeyError: 'target' in on_member_update)."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
import yaml

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from plugins import logging as logging_plugin  # noqa: E402

ACTIONS = yaml.safe_load((BOT_DIR / "config.example.yml").read_text(encoding="utf-8"))["actions"]

LOG_CHANNEL_ID = 555
EVENTS = [
	"MESSAGE_EDIT", "MESSAGE_DELETE", "MESSAGE_BULK_DELETE", "MEMBER_JOIN", "MEMBER_LEAVE",
	"ROLE_CREATE", "ROLE_DELETE", "CHANNEL_CREATE", "CHANNEL_DELETE",
	"NICKNAME_ADD", "NICKNAME_CHANGE", "NICKNAME_REMOVE",
]


class FakeChannel:
	def __init__(self, cid=LOG_CHANNEL_ID, name="logs"):
		self.id = cid
		self.name = name
		self.sent = []

	def __str__(self):
		return self.name

	async def send(self, content, **kwargs):
		self.sent.append(content)


class FakeGuild:
	def __init__(self, log_channel):
		self.id = 1234
		self.member_count = 42
		self._channels = {log_channel.id: log_channel, 999: FakeChannel(999, "general")}

	def get_channel(self, cid):
		return self._channels.get(cid)

	def get_channel_or_thread(self, cid):
		return self._channels.get(cid)

	def __str__(self):
		return "Test Guild"


class FakeMember:
	def __init__(self, guild, nick):
		self.id = 777
		self.nick = nick
		self.guild = guild
		self.joined_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
		self.bot = False

	def __str__(self):
		return "alice"


def member(guild, nick):
	return FakeMember(guild, nick)


class Named:
	def __init__(self, name):
		self.name = name

	def __str__(self):
		return self.name


@pytest.fixture
def env():
	log_channel = FakeChannel()
	guild = FakeGuild(log_channel)
	config = {"logs": {LOG_CHANNEL_ID: EVENTS}}
	bot = SimpleNamespace(
		actions=ACTIONS,
		get_config=AsyncMock(return_value=config),
		get_channel=guild.get_channel,
		get_guild=lambda gid: guild if gid == guild.id else None,
	)
	plugin = logging_plugin.Plugin(bot)
	return SimpleNamespace(bot=bot, guild=guild, log=log_channel, plugin=plugin)


async def test_nickname_add_uses_target(env):
	await env.plugin.on_member_update(member(env.guild, None), member(env.guild, "Ally"))
	assert len(env.log.sent) == 1
	assert "alice (`777`) set their nickname to `Ally`." in env.log.sent[0]


async def test_nickname_change_uses_target(env):
	await env.plugin.on_member_update(member(env.guild, "Ally"), member(env.guild, "Al"))
	assert len(env.log.sent) == 1
	assert "alice (`777`) changed their nickname from `Ally` to `Al`." in env.log.sent[0]


async def test_nickname_remove_uses_target(env):
	await env.plugin.on_member_update(member(env.guild, "Ally"), member(env.guild, None))
	assert len(env.log.sent) == 1
	assert "alice (`777`) removed their nickname `Ally`." in env.log.sent[0]


async def test_nickname_unchanged_logs_nothing(env):
	await env.plugin.on_member_update(member(env.guild, "Ally"), member(env.guild, "Ally"))
	assert env.log.sent == []


async def test_nickname_templates_accept_user_placeholder(env):
	"""Custom templates written with {user} keep working."""
	env.bot.actions = dict(ACTIONS)
	env.bot.actions["NICKNAME_ADD"] = {"emoji": "x", "text": "{user} is now `{nick}`"}
	await env.plugin.on_member_update(member(env.guild, None), member(env.guild, "Ally"))
	assert "alice is now `Ally`" in env.log.sent[0]


async def test_other_logging_events_format(env):
	guild = env.guild
	author = member(guild, None)
	channel = FakeChannel(999, "general")
	msg_before = SimpleNamespace(id=1, content="old", clean_content="old", author=author, channel=channel, guild=guild, jump_url="https://discord.com/x")
	msg_after = SimpleNamespace(id=1, content="new", clean_content="new", author=author, channel=channel, guild=guild, jump_url="https://discord.com/x")
	await env.plugin.on_message_edit(msg_before, msg_after)
	await env.plugin.on_message_delete(msg_before)
	await env.plugin.on_raw_bulk_message_delete(SimpleNamespace(guild_id=guild.id, message_ids=[1, 2, 3], channel_id=999))
	await env.plugin.on_member_join(member(guild, None))
	await env.plugin.on_member_remove(member(guild, None))

	role = discord.Role.__new__(discord.Role)
	object.__setattr__(role, "guild", guild)
	object.__setattr__(role, "id", 5)
	object.__setattr__(role, "name", "Mods")
	await env.plugin.channel_or_role_create(role)
	await env.plugin.channel_or_role_delete(role)

	text_channel = FakeChannel(6, "general")
	text_channel.guild = guild
	text_channel.type = "text"
	await env.plugin.channel_or_role_create(text_channel)
	await env.plugin.channel_or_role_delete(text_channel)

	assert len(env.log.sent) == 9
	assert any("42nd member to join" in s for s in env.log.sent)
	assert any("3 messages have been purged" in s for s in env.log.sent)


async def test_bulk_delete_resolves_guild_from_id(env):
	await env.plugin.on_raw_bulk_message_delete(SimpleNamespace(guild_id=env.guild.id, message_ids=[1, 2, 3], channel_id=999))
	assert len(env.log.sent) == 1
	assert "3 messages have been purged in **#general** (`999`)." in env.log.sent[0]
	env.bot.get_config.assert_awaited_with(env.guild)


async def test_bulk_delete_in_thread_resolves_channel(env):
	thread = FakeChannel(4242, "thread")
	env.guild._channels[4242] = thread
	env.bot.get_channel = lambda cid: None  # bot cache misses threads
	await env.plugin.on_raw_bulk_message_delete(SimpleNamespace(guild_id=env.guild.id, message_ids=[1], channel_id=4242))
	assert len(env.log.sent) == 1
	assert "1 messages have been purged in **#thread** (`4242`)." in env.log.sent[0]


async def test_bulk_delete_dm_is_ignored(env):
	await env.plugin.on_raw_bulk_message_delete(SimpleNamespace(guild_id=None, message_ids=[1, 2], channel_id=999))
	assert env.log.sent == []
	env.bot.get_config.assert_not_awaited()


async def test_bulk_delete_unknown_guild_is_ignored(env):
	await env.plugin.on_raw_bulk_message_delete(SimpleNamespace(guild_id=987654, message_ids=[1, 2], channel_id=999))
	assert env.log.sent == []
	env.bot.get_config.assert_not_awaited()


async def test_bulk_delete_unknown_channel_is_ignored(env):
	await env.plugin.on_raw_bulk_message_delete(SimpleNamespace(guild_id=env.guild.id, message_ids=[1, 2], channel_id=31337))
	assert env.log.sent == []
