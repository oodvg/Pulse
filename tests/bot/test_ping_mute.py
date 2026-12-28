from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from ext.exceptions import NotConfigured
from plugins import ping_mute
from plugins.infractions import AlreadyMuted


PROTECTED = 500
GUILD_ID = 1


def make_member(uid, roles=(), bot=False, admin=False):
	m = MagicMock(spec=discord.Member)
	m.id = uid
	m.bot = bot
	m.roles = [SimpleNamespace(id=r) for r in roles]
	m.guild_permissions = SimpleNamespace(administrator=admin)
	m.__str__ = lambda self: f"user{uid}"
	return m


def make_message(author, mentions, content="", reference=None, channel_id=10):
	msg = MagicMock()
	msg.guild = SimpleNamespace(id=GUILD_ID, me=SimpleNamespace(id=999))
	msg.author = author
	msg.mentions = mentions
	msg.content = content
	msg.reference = reference
	msg.channel = SimpleNamespace(id=channel_id, parent_id=None, fetch_message=AsyncMock())
	msg.add_reaction = AsyncMock()
	return msg


CONFIG = {
	"ping_mute": {
		"enabled": True,
		"protected_roles": [PROTECTED],
		"duration": 600,
		"ignore_replies": True,
		"ignored_roles": [600],
		"ignored_channels": [77],
		"reason": "Pinged a protected role",
	}
}


@pytest.fixture
def handler(monkeypatch):
	h = MagicMock()
	h.mute = AsyncMock(return_value=1)

	async def new(bot, guild):
		return h

	monkeypatch.setattr(ping_mute.InfractionHandler, "new", new)
	return h


def make_plugin(config=CONFIG):
	bot = MagicMock()
	bot.get_config = AsyncMock(return_value=config)
	return ping_mute.Plugin(bot)


def reactions(msg):
	return [c.args[0] for c in msg.add_reaction.await_args_list]


async def test_protected_mention_mutes_and_reacts_muted(handler):
	plugin = make_plugin()
	author = make_member(2)
	owner = make_member(3, roles=[PROTECTED])
	msg = make_message(author, [owner], content="<@3> hi")

	await plugin.ping_mute(msg)

	handler.mute.assert_awaited_once_with(msg.guild.me, author, "Pinged a protected role", 600)
	assert reactions(msg) == ["🇲", "🇺", "🇹", "🇪", "🇩"]


async def test_non_protected_mention_does_nothing(handler):
	plugin = make_plugin()
	msg = make_message(make_member(2), [make_member(3, roles=[123])], content="<@3>")
	await plugin.ping_mute(msg)
	handler.mute.assert_not_awaited()
	assert reactions(msg) == []


async def test_disabled_does_nothing(handler):
	plugin = make_plugin({"ping_mute": {"enabled": False, "protected_roles": [PROTECTED]}})
	msg = make_message(make_member(2), [make_member(3, roles=[PROTECTED])], content="<@3>")
	await plugin.ping_mute(msg)
	handler.mute.assert_not_awaited()


@pytest.mark.parametrize(
	"author,channel_id",
	[
		(make_member(2, admin=True), 10),
		(make_member(2, roles=[600]), 10),
		(make_member(2, bot=True), 10),
		(make_member(2), 77),
	],
)
async def test_exempt_authors_and_channels(handler, author, channel_id):
	plugin = make_plugin()
	msg = make_message(author, [make_member(3, roles=[PROTECTED])], content="<@3>", channel_id=channel_id)
	await plugin.ping_mute(msg)
	handler.mute.assert_not_awaited()
	assert reactions(msg) == []


async def test_self_mention_ignored(handler):
	plugin = make_plugin()
	author = make_member(2, roles=[PROTECTED])
	msg = make_message(author, [author], content="<@2>")
	await plugin.ping_mute(msg)
	handler.mute.assert_not_awaited()


async def test_dm_ignored(handler):
	plugin = make_plugin()
	msg = make_message(make_member(2), [make_member(3, roles=[PROTECTED])])
	msg.guild = None
	await plugin.ping_mute(msg)
	handler.mute.assert_not_awaited()


async def test_reply_ping_ignored_when_not_explicit(handler):
	plugin = make_plugin()
	owner = make_member(3, roles=[PROTECTED])
	replied = MagicMock(spec=discord.Message)
	replied.author = owner
	ref = SimpleNamespace(resolved=replied, message_id=55)
	msg = make_message(make_member(2), [owner], content="thanks!", reference=ref)
	await plugin.ping_mute(msg)
	handler.mute.assert_not_awaited()


async def test_reply_with_explicit_mention_still_triggers(handler):
	plugin = make_plugin()
	owner = make_member(3, roles=[PROTECTED])
	replied = MagicMock(spec=discord.Message)
	replied.author = owner
	ref = SimpleNamespace(resolved=replied, message_id=55)
	msg = make_message(make_member(2), [owner], content="<@!3> thanks!", reference=ref)
	await plugin.ping_mute(msg)
	handler.mute.assert_awaited_once()
	assert reactions(msg) == ["🇲", "🇺", "🇹", "🇪", "🇩"]


async def test_reply_author_fetched_when_unresolved(handler):
	plugin = make_plugin()
	owner = make_member(3, roles=[PROTECTED])
	ref = SimpleNamespace(resolved=None, message_id=55)
	msg = make_message(make_member(2), [owner], content="ok", reference=ref)
	msg.channel.fetch_message = AsyncMock(return_value=SimpleNamespace(author=owner))
	await plugin.ping_mute(msg)
	msg.channel.fetch_message.assert_awaited_once_with(55)
	handler.mute.assert_not_awaited()


async def test_reply_ping_counts_when_ignore_replies_false(handler):
	cfg = {"ping_mute": dict(CONFIG["ping_mute"], ignore_replies=False)}
	plugin = make_plugin(cfg)
	owner = make_member(3, roles=[PROTECTED])
	replied = MagicMock(spec=discord.Message)
	replied.author = owner
	msg = make_message(make_member(2), [owner], content="ok", reference=SimpleNamespace(resolved=replied, message_id=55))
	await plugin.ping_mute(msg)
	handler.mute.assert_awaited_once()


@pytest.mark.parametrize("exc", [AlreadyMuted(), NotConfigured("infractions.mute_role"), discord.Forbidden(MagicMock(status=403), "no")])
async def test_mute_failures_do_not_crash_and_still_react(handler, exc):
	handler.mute.side_effect = exc
	plugin = make_plugin()
	msg = make_message(make_member(2), [make_member(3, roles=[PROTECTED])], content="<@3>")
	await plugin.ping_mute(msg)
	assert reactions(msg) == ["🇲", "🇺", "🇹", "🇪", "🇩"]


async def test_reaction_failure_does_not_stop_remaining(handler):
	plugin = make_plugin()
	msg = make_message(make_member(2), [make_member(3, roles=[PROTECTED])], content="<@3>")
	msg.add_reaction = AsyncMock(side_effect=[discord.Forbidden(MagicMock(status=403), "no"), None, None, None, None])
	await plugin.ping_mute(msg)
	handler.mute.assert_awaited_once()
	assert msg.add_reaction.await_count == 5


def test_config_defaults_and_string_ids():
	cfg = ping_mute.PingMuteConfig({"ping_mute": {"enabled": "true", "protected_roles": ["500"]}})
	assert cfg.enabled is True
	assert cfg.protected_roles == {500}
	assert cfg.duration == 600
	assert cfg.ignore_replies is True
	assert ping_mute.PingMuteConfig({}).enabled is False
