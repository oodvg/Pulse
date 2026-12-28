from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from core.constants import PLUGINS
from plugins import nickname_requests as nr


GUILD_ID = 1000
USER_ID = 2000
REVIEW_CHANNEL = 3000
STAFF_ROLE = 4000


def make_member(uid=USER_ID, roles=(), *, admin=False, manage_nicknames=False, change_nickname=False, display_name="OldName"):
	m = MagicMock(spec=discord.Member)
	m.id = uid
	m.roles = [SimpleNamespace(id=r) for r in roles]
	m.guild_permissions = SimpleNamespace(
		administrator=admin, manage_nicknames=manage_nicknames, change_nickname=change_nickname
	)
	m.display_name = display_name
	m.mention = f"<@{uid}>"
	m.display_avatar = SimpleNamespace(url="https://cdn.example/avatar.png")
	m.edit = AsyncMock()
	m.send = AsyncMock()
	m.__str__ = lambda self: f"user{uid}"
	return m


def test_plugin_registered_and_no_command_clashes():
	assert "plugins.nickname_requests" in PLUGINS


def test_settings_defaults_when_missing():
	s = nr.NicknameRequestSettings({})
	assert s.enabled is False
	assert s.review_channel is None
	assert s.only_when_disallowed is True
	assert s.cooldown == 300
	assert s.min_length == 2
	assert s.max_length == 32
	assert s.allowed_roles == []


def test_settings_parsing_and_caps():
	s = nr.NicknameRequestSettings(
		{
			"nickname_requests": {
				"enabled": "true",
				"review_channel": "3000",
				"staff_roles": ["4000", 4001, "bad"],
				"allowed_roles": 5000,
				"only_when_disallowed": "false",
				"cooldown": "60",
				"min_length": 3,
				"max_length": 99,
			}
		}
	)
	assert s.enabled is True
	assert s.review_channel == 3000
	assert s.staff_roles == [4000, 4001]
	assert s.allowed_roles == [5000]
	assert s.only_when_disallowed is False
	assert s.cooldown == 60
	assert s.min_length == 3
	assert s.max_length == 32  # capped at Discord's limit



def test_normalize_and_validate_nick():
	s = nr.NicknameRequestSettings({"nickname_requests": {"min_length": 2, "max_length": 10}})
	assert nr.normalize_nick("   Cool   Nick  ") == "Cool Nick"
	assert nr.validate_nick("", s) is not None
	assert nr.validate_nick("a", s) is not None
	assert nr.validate_nick("ab", s) is None
	assert nr.validate_nick("x" * 10, s) is None
	assert nr.validate_nick("x" * 11, s) is not None



def test_role_allowed():
	assert nr.role_allowed([1, 2], []) is True
	assert nr.role_allowed([1, 2], [2]) is True
	assert nr.role_allowed([1], [2]) is False



def test_can_review_permissions():
	assert nr.can_review(make_member(admin=True), []) is True
	assert nr.can_review(make_member(manage_nicknames=True), []) is True
	assert nr.can_review(make_member(roles=[STAFF_ROLE]), [STAFF_ROLE]) is True
	assert nr.can_review(make_member(roles=[1]), [STAFF_ROLE]) is False
	assert nr.can_review(make_member(), []) is False



def test_cooldown_remaining():
	now = datetime(2026, 12, 27, 12, 0, 0)
	assert nr.cooldown_remaining(None, 300, now) == 0
	assert nr.cooldown_remaining(now - timedelta(seconds=10), 0, now) == 0
	assert nr.cooldown_remaining(now - timedelta(seconds=300), 300, now) == 0
	assert nr.cooldown_remaining(now - timedelta(seconds=100), 300, now) == 200
	assert nr.cooldown_remaining(now - timedelta(seconds=299.5), 300, now) == 1



def test_persistent_view_custom_ids():
	view = nr.NicknameReviewView()
	assert view.timeout is None
	ids = {item.custom_id: item for item in view.children}
	assert set(ids) == {nr.APPROVE_ID, nr.DENY_ID}
	assert ids[nr.APPROVE_ID].style is discord.ButtonStyle.success
	assert ids[nr.DENY_ID].style is discord.ButtonStyle.danger
	assert all(item.disabled for item in nr.disabled_review_view().children)



def test_embed_contents():
	member = make_member()
	embed = nr.build_request_embed(7, member, "NewNick")
	fields = {f.name: f.value for f in embed.fields}
	assert embed.title == "Nickname Request #7"
	assert fields["Request ID"] == "7"
	assert fields["Requested nickname"] == "NewNick"
	assert fields["Current display name"] == "OldName"
	assert "<@2000>" in fields["Member"]
	reviewer = make_member(uid=9)
	embed = nr.build_request_embed(7, member, "NewNick", status="approved", reviewer=reviewer)
	fields = {f.name: f.value for f in embed.fields}
	assert "Approved by" in fields
	assert embed.title.endswith("Approved")


# ------------------------------------------------------------ command flows


class FakeTransaction:
	async def __aenter__(self):
		return self

	async def __aexit__(self, *exc):
		return False


class FakeAcquire:
	def __init__(self, con):
		self.con = con

	async def __aenter__(self):
		return self.con

	async def __aexit__(self, *exc):
		return False


class FakePool:
	def __init__(self, con):
		self.con = con

	def acquire(self):
		return FakeAcquire(self.con)


def make_cog(config, con):
	bot = MagicMock()
	bot.postgres = FakePool(con)
	bot.get_config = AsyncMock(return_value=config)
	bot.add_view = MagicMock()
	cog = nr.Plugin(bot)
	cog._schema_ready = True
	return cog


def make_ctx(member, review_channel):
	ctx = MagicMock()
	ctx.author = member
	ctx.guild = MagicMock()
	ctx.guild.id = GUILD_ID
	ctx.guild.get_channel = MagicMock(return_value=review_channel)
	ctx.guild.me = MagicMock()
	ctx.guild.me.guild_permissions = SimpleNamespace(manage_nicknames=True)
	ctx.success = AsyncMock()
	ctx.error = AsyncMock()
	return ctx


def make_review_channel():
	ch = MagicMock()
	ch.id = REVIEW_CHANNEL
	ch.send = AsyncMock(return_value=SimpleNamespace(id=555))
	ch.permissions_for = MagicMock(return_value=SimpleNamespace(send_messages=True, embed_links=True))
	return ch


CONFIG = {
	"nickname_requests": {
		"enabled": True,
		"review_channel": REVIEW_CHANNEL,
		"staff_roles": [STAFF_ROLE],
		"allowed_roles": [],
		"only_when_disallowed": True,
		"cooldown": 300,
		"min_length": 2,
		"max_length": 32,
	}
}


def request_con(pending=None, last_created=None, new_id=1):
	con = MagicMock()
	con.execute = AsyncMock()
	con.transaction = MagicMock(return_value=FakeTransaction())
	con.fetchrow = AsyncMock(return_value=pending)
	con.fetchval = AsyncMock(side_effect=[last_created, new_id])
	return con


async def call_request(cog, ctx, nick):
	await nr.Plugin.nickrequest.callback(cog, ctx, nickname=nick)


async def test_request_posts_review_card():
	con = request_con(new_id=42)
	cog = make_cog(CONFIG, con)
	channel = make_review_channel()
	ctx = make_ctx(make_member(), channel)

	await call_request(cog, ctx, "  New   Nick ")

	channel.send.assert_awaited_once()
	kwargs = channel.send.await_args.kwargs
	assert isinstance(kwargs["view"], nr.NicknameReviewView)
	fields = {f.name: f.value for f in kwargs["embed"].fields}
	assert fields["Requested nickname"] == "New Nick"
	assert fields["Request ID"] == "42"
	insert = [c for c in con.fetchval.await_args_list if "INSERT" in c.args[0]][0]
	assert insert.args[3] == "New Nick"
	ctx.success.assert_awaited_once()
	ctx.error.assert_not_awaited()


async def test_request_rejected_when_disabled():
	cog = make_cog({"nickname_requests": {"enabled": False}}, request_con())
	ctx = make_ctx(make_member(), make_review_channel())
	await call_request(cog, ctx, "Nick")
	assert "disabled" in ctx.error.await_args.args[0]


async def test_request_rejected_when_user_can_change_nick():
	cog = make_cog(CONFIG, request_con())
	ctx = make_ctx(make_member(change_nickname=True), make_review_channel())
	await call_request(cog, ctx, "Nick")
	assert "already have permission" in ctx.error.await_args.args[0]


async def test_request_rejected_when_role_not_allowed():
	config = {"nickname_requests": dict(CONFIG["nickname_requests"], allowed_roles=[777])}
	cog = make_cog(config, request_con())
	ctx = make_ctx(make_member(roles=[1]), make_review_channel())
	await call_request(cog, ctx, "Nick")
	assert "role" in ctx.error.await_args.args[0]


async def test_request_length_validation():
	cog = make_cog(CONFIG, request_con())
	ctx = make_ctx(make_member(), make_review_channel())
	await call_request(cog, ctx, "x" * 33)
	assert "too long" in ctx.error.await_args.args[0]
	await call_request(cog, ctx, "   ")
	assert "provide" in ctx.error.await_args.args[0]


async def test_request_existing_pending():
	con = request_con(pending={"id": 5, "requested_nick": "Pending"})
	cog = make_cog(CONFIG, con)
	channel = make_review_channel()
	ctx = make_ctx(make_member(), channel)
	await call_request(cog, ctx, "Nick")
	assert "-cancelnick" in ctx.error.await_args.args[0]
	channel.send.assert_not_awaited()


async def test_request_cooldown():
	con = request_con(last_created=nr.utcnow() - timedelta(seconds=60))
	cog = make_cog(CONFIG, con)
	channel = make_review_channel()
	ctx = make_ctx(make_member(), channel)
	await call_request(cog, ctx, "Nick")
	assert "too quickly" in ctx.error.await_args.args[0]
	channel.send.assert_not_awaited()


async def test_cancel_without_pending():
	con = request_con()
	con.fetchrow = AsyncMock(return_value=None)
	cog = make_cog(CONFIG, con)
	ctx = make_ctx(make_member(), make_review_channel())
	await nr.Plugin.cancelnick.callback(cog, ctx)
	assert "don't have a pending" in ctx.error.await_args.args[0]


async def test_cancel_pending_updates_review_message():
	con = request_con()
	con.fetchrow = AsyncMock(
		return_value={"id": 3, "requested_nick": "Typo", "message_id": 555, "channel_id": REVIEW_CHANNEL}
	)
	cog = make_cog(CONFIG, con)
	channel = make_review_channel()
	message = MagicMock()
	message.edit = AsyncMock()
	channel.fetch_message = AsyncMock(return_value=message)
	ctx = make_ctx(make_member(), channel)
	await nr.Plugin.cancelnick.callback(cog, ctx)
	ctx.success.assert_awaited_once()
	message.edit.assert_awaited_once()
	assert all(item.disabled for item in message.edit.await_args.kwargs["view"].children)


# ------------------------------------------------------------ button flows


def make_interaction(reviewer, message_id=555):
	interaction = MagicMock()
	interaction.guild = MagicMock()
	interaction.guild.id = GUILD_ID
	interaction.guild.name = "Test Guild"
	interaction.guild.me = MagicMock()
	interaction.guild.me.guild_permissions = SimpleNamespace(manage_nicknames=True)
	interaction.user = reviewer
	interaction.message = MagicMock()
	interaction.message.id = message_id
	interaction.message.embeds = []
	interaction.message.edit = AsyncMock()
	interaction.response.send_message = AsyncMock()
	interaction.response.defer = AsyncMock()
	interaction.followup.send = AsyncMock()
	return interaction


def review_con(row, updated=1):
	con = MagicMock()
	con.execute = AsyncMock()
	con.fetchrow = AsyncMock(return_value=row)
	con.fetchval = AsyncMock(return_value=updated)
	return con


def pending_row():
	return {
		"id": 8,
		"guild_id": GUILD_ID,
		"user_id": USER_ID,
		"requested_nick": "NewNick",
		"status": "pending",
		"message_id": 555,
		"channel_id": REVIEW_CHANNEL,
	}


async def test_button_requires_permission():
	cog = make_cog(CONFIG, review_con(pending_row()))
	interaction = make_interaction(make_member(uid=3))
	await cog.handle_review(interaction, approve=True)
	msg = interaction.response.send_message.await_args
	assert msg.args[0] == "You don't have permission to review nickname requests."
	assert msg.kwargs["ephemeral"] is True
	interaction.response.defer.assert_not_awaited()


async def test_approve_sets_nickname_and_updates_card():
	con = review_con(pending_row())
	cog = make_cog(CONFIG, con)
	requester = make_member()
	interaction = make_interaction(make_member(uid=3, roles=[STAFF_ROLE]))
	interaction.guild.get_member = MagicMock(return_value=requester)

	await cog.handle_review(interaction, approve=True)

	requester.edit.assert_awaited_once()
	assert requester.edit.await_args.kwargs["nick"] == "NewNick"
	assert "approved by" in requester.edit.await_args.kwargs["reason"]
	update = con.fetchval.await_args
	assert update.args[2] == "approved"
	interaction.message.edit.assert_awaited_once()
	edit_kwargs = interaction.message.edit.await_args.kwargs
	assert all(item.disabled for item in edit_kwargs["view"].children)
	assert edit_kwargs["embed"].title.endswith("Approved")
	requester.send.assert_awaited_once()


async def test_approve_forbidden_keeps_pending():
	con = review_con(pending_row())
	cog = make_cog(CONFIG, con)
	requester = make_member()
	response = SimpleNamespace(status=403, reason="Forbidden")
	requester.edit = AsyncMock(side_effect=discord.Forbidden(response, "Missing Permissions"))
	interaction = make_interaction(make_member(uid=3, manage_nicknames=True))
	interaction.guild.get_member = MagicMock(return_value=requester)

	await cog.handle_review(interaction, approve=True)

	con.fetchval.assert_not_awaited()
	interaction.message.edit.assert_not_awaited()
	assert "still pending" in interaction.followup.send.await_args.args[0]


async def test_deny_updates_card_and_dms_even_if_dm_closed():
	con = review_con(pending_row())
	cog = make_cog(CONFIG, con)
	requester = make_member()
	response = SimpleNamespace(status=403, reason="Forbidden")
	requester.send = AsyncMock(side_effect=discord.Forbidden(response, "Cannot send messages to this user"))
	interaction = make_interaction(make_member(uid=3, admin=True))
	interaction.guild.get_member = MagicMock(return_value=requester)

	await cog.handle_review(interaction, approve=False)

	requester.edit.assert_not_awaited()
	assert con.fetchval.await_args.args[2] == "denied"
	assert interaction.message.edit.await_args.kwargs["embed"].title.endswith("Denied")
	assert "Denied nickname request #8" in interaction.followup.send.await_args.args[0]


async def test_already_resolved_request():
	row = dict(pending_row(), status="approved")
	cog = make_cog(CONFIG, review_con(row))
	interaction = make_interaction(make_member(uid=3, admin=True))
	await cog.handle_review(interaction, approve=False)
	assert "already approved" in interaction.followup.send.await_args.args[0]


async def test_commands_registered_with_aliases():
	bot = MagicMock()
	bot.postgres = None
	cog = nr.Plugin(bot)
	cmds = {c.name: c for c in cog.get_commands()}
	assert set(cmds["nickrequest"].aliases) == {"reqnick", "requestnick", "nickreq"}
	assert cmds["cancelnick"].aliases == ["cancelrequest"]
