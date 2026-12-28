"""Unit tests for the owner-only -setupsupport command."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import yaml
from discord.ext import commands

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core import Core  # noqa: E402
from ext import support_setup as ss  # noqa: E402

OWNER_ID = 1
MEMBER_ID = 2
BOT_ID = 999


# ---------------------------------------------------------------- fakes


class FakeRole:
	def __init__(self, id, name, **options):
		self.id = id
		self.name = name
		self.options = options

	@property
	def mention(self):
		return f"<@&{self.id}>"

	def __hash__(self):
		return hash(self.id)

	def __eq__(self, other):
		return isinstance(other, FakeRole) and other.id == self.id


class FakeChannel:
	def __init__(self, id, name, kind, category=None, overwrites=None, topic=None):
		self.id = id
		self.name = name
		self.kind = kind
		self.category = category
		self.category_id = category.id if category is not None else None
		self.overwrites = dict(overwrites or {})
		self.topic = topic
		self.sent = []
		self.history_messages = []
		self.permission_updates = []

	@property
	def mention(self):
		return f"<#{self.id}>"

	async def send(self, content=None, **kwargs):
		self.sent.append({"content": content, **kwargs})
		return SimpleNamespace(id=1)

	def history(self, limit=25):
		messages = list(self.history_messages)

		class _Iter:
			def __aiter__(self_inner):
				self_inner._it = iter(messages)
				return self_inner

			async def __anext__(self_inner):
				try:
					return next(self_inner._it)
				except StopIteration:
					raise StopAsyncIteration

		return _Iter()

	def overwrites_for(self, target):
		return self.overwrites.get(target, discord.PermissionOverwrite())

	async def set_permissions(self, target, overwrite=None, reason=None):
		self.overwrites[target] = overwrite
		self.permission_updates.append(target)


class FakeGuild:
	def __init__(self, administrator=True):
		self.id = 555
		self.name = "Pulse Support"
		self._next = 1000
		self.default_role = FakeRole(self.id, "@everyone")
		self.me = FakeRole(BOT_ID, "Pulse")
		self.me.guild_permissions = SimpleNamespace(administrator=administrator)
		self.roles = [self.default_role, self.me]
		self.categories = []
		self.text_channels = []
		self.created_roles = []
		self.created_categories = []
		self.created_channels = []

	def _id(self):
		self._next += 1
		return self._next

	async def create_role(self, name, reason=None, **options):
		role = FakeRole(self._id(), name, **options)
		self.roles.append(role)
		self.created_roles.append(role)
		return role

	async def create_category(self, name, overwrites=None, reason=None):
		category = FakeChannel(self._id(), name, "category", overwrites=overwrites)
		self.categories.append(category)
		self.created_categories.append(category)
		return category

	async def create_text_channel(self, name, category=None, overwrites=None, reason=None, topic=None):
		channel = FakeChannel(self._id(), name, "text", category=category, overwrites=overwrites, topic=topic)
		self.text_channels.append(channel)
		self.created_channels.append(channel)
		return channel


# ---------------------------------------------------------------- fixtures


@pytest.fixture
async def bot():
	os.environ["CAPTAIN_SKIP_CONNECT"] = "1"
	instance = Core(loaded_config={"token": "t", "owner_ids": [OWNER_ID], "emojis": {}, "actions": {}})
	await instance.setup_hook()
	yield instance
	await instance.close()


def make_ctx(bot, user_id=OWNER_ID, guild=None):
	ctx = MagicMock()
	ctx.bot = bot
	ctx.author = SimpleNamespace(id=user_id)
	ctx.guild = guild if guild is not None else FakeGuild()
	ctx.prefix = "-"
	ctx.command = bot.get_command("setupsupport")
	ctx.send = AsyncMock(return_value=MagicMock())
	ctx.error = AsyncMock()
	ctx.success = AsyncMock()
	return ctx


async def run_command(bot, ctx, flags=""):
	command = bot.get_command("setupsupport")
	await command.callback(command.cog, ctx, flags=flags)


def make_interaction(user_id):
	interaction = MagicMock()
	interaction.user = SimpleNamespace(id=user_id)
	interaction.response.send_message = AsyncMock()
	interaction.response.edit_message = AsyncMock()
	interaction.followup.send = AsyncMock()
	return interaction


def button(view, label):
	return next(item for item in view.children if isinstance(item, discord.ui.Button) and item.label == label)


async def prompt(bot, guild=None, flags=""):
	ctx = make_ctx(bot, OWNER_ID, guild)
	await run_command(bot, ctx, flags)
	assert ctx.send.await_count == 1
	return ctx, ctx.send.await_args.kwargs["view"]


def by_name(items, name):
	return next(item for item in items if item.name == name)


# ---------------------------------------------------------------- tests


async def test_command_lives_in_owner_cog_and_is_guild_only(bot):
	command = bot.get_command("setupsupport")
	assert command is not None
	assert command.cog.qualified_name == "Owner"
	from plugins import help as help_plugin
	assert help_plugin.is_owner_command(command) is True

	guild_only_command = bot.get_command("setupsupport")
	ctx = make_ctx(bot)
	ctx.guild = None
	with pytest.raises(commands.NoPrivateMessage):
		for check in guild_only_command.checks:
			await check(ctx)


async def test_non_owner_is_rejected(bot):
	cog = bot.get_cog("Owner")
	for user_id in (MEMBER_ID, 4242):
		ctx = make_ctx(bot, user_id)
		assert await cog.cog_check(ctx) is False
		await run_command(bot, ctx)
		ctx.error.assert_awaited_once()
		ctx.send.assert_not_awaited()
		assert ctx.guild.created_roles == []
	assert await cog.cog_check(make_ctx(bot, OWNER_ID)) is True


async def test_requires_administrator(bot):
	guild = FakeGuild(administrator=False)
	ctx = make_ctx(bot, OWNER_ID, guild)
	await run_command(bot, ctx)
	ctx.error.assert_awaited_once()
	assert "Administrator" in ctx.error.await_args.args[0]
	ctx.send.assert_not_awaited()


async def test_double_run_is_blocked_unless_forced(bot):
	guild = FakeGuild()
	await guild.create_category("🎫 SUPPORT")
	ctx = make_ctx(bot, OWNER_ID, guild)
	await run_command(bot, ctx)
	ctx.error.assert_awaited_once()
	assert "--force" in ctx.error.await_args.args[0]
	ctx.send.assert_not_awaited()

	marker_guild = FakeGuild()
	await marker_guild.create_text_channel("open-a-ticket")
	await marker_guild.create_text_channel("mod-logs")
	ctx = make_ctx(bot, OWNER_ID, marker_guild)
	await run_command(bot, ctx)
	ctx.error.assert_awaited_once()

	ctx, view = await prompt(bot, guild, "--force")
	assert isinstance(view, ss.SetupConfirmView)
	assert view.force is True
	assert "--force" in ctx.send.await_args.kwargs["embed"].description


async def test_confirmation_prompt_lists_layout(bot):
	ctx, view = await prompt(bot)
	embed = ctx.send.await_args.kwargs["embed"]
	assert embed.colour.value == 0x5865F2
	for text in ("Support Staff", "Member", "Muted", "welcome", "open-a-ticket", "nick-requests", "TICKETS", ss.CONFIG_FILENAME):
		assert text in embed.description
	labels = {item.label: item.style for item in view.children}
	assert labels["Confirm Setup"] == discord.ButtonStyle.success
	assert labels["Cancel"] == discord.ButtonStyle.danger
	assert view.timeout == 60
	assert ctx.guild.created_roles == []


async def test_only_owner_can_click_buttons(bot):
	_, view = await prompt(bot)
	stranger = make_interaction(MEMBER_ID)
	assert await view.interaction_check(stranger) is False
	stranger.response.send_message.assert_awaited_once()
	assert stranger.response.send_message.await_args.kwargs.get("ephemeral") is True

	owner = make_interaction(OWNER_ID)
	assert await view.interaction_check(owner) is True


async def test_cancel_aborts_without_creating_anything(bot):
	ctx, view = await prompt(bot)
	interaction = make_interaction(OWNER_ID)
	await button(view, "Cancel").callback(interaction)
	interaction.response.edit_message.assert_awaited_once()
	embed = interaction.response.edit_message.await_args.kwargs["embed"]
	assert "cancelled" in embed.title.lower()
	assert view.confirmed is False
	assert all(item.disabled for item in view.children)
	guild = ctx.guild
	assert guild.created_roles == []
	assert guild.created_categories == []
	assert guild.created_channels == []
	interaction.followup.send.assert_not_awaited()


async def test_full_setup_creates_layout_embeds_and_config(bot):
	ctx, view = await prompt(bot)
	guild = ctx.guild
	interaction = make_interaction(OWNER_ID)
	await button(view, "Confirm Setup").callback(interaction)

	# Roles
	assert [role.name for role in guild.created_roles] == ["Support Staff", "Member", "Muted"]
	staff = by_name(guild.roles, "Support Staff")
	muted = by_name(guild.roles, "Muted")
	member = by_name(guild.roles, "Member")
	assert staff.options["colour"].value == 0x5865F2
	assert staff.options["hoist"] is True

	# Categories and channels
	assert len(guild.created_categories) == ss.CATEGORY_COUNT == 5
	assert len(guild.created_channels) == ss.CHANNEL_COUNT == 15
	expected = {
		ss.CAT_INFO: ["welcome", "announcements", "rules", "faq"],
		ss.CAT_COMMUNITY: ["general", "bot-commands", "suggestions"],
		ss.CAT_SUPPORT: ["open-a-ticket", "help", "bug-reports"],
		ss.CAT_TICKETS: [],
		ss.CAT_STAFF: ["staff-chat", "mod-logs", "server-logs", "ticket-logs", "nick-requests"],
	}
	for category_name, channel_names in expected.items():
		category = by_name(guild.categories, category_name)
		actual = [c.name for c in guild.text_channels if c.category_id == category.id]
		assert actual == channel_names

	# Permissions
	everyone = guild.default_role
	for name in ("welcome", "rules", "faq", "announcements", "open-a-ticket"):
		ow = by_name(guild.text_channels, name).overwrites
		assert ow[everyone].send_messages is False
		assert ow[staff].send_messages is True
	for name in ("staff-chat", "mod-logs", "server-logs", "ticket-logs", "nick-requests"):
		ow = by_name(guild.text_channels, name).overwrites
		assert ow[everyone].view_channel is False
		assert ow[staff].view_channel is True
	tickets_cat = by_name(guild.categories, ss.CAT_TICKETS)
	assert tickets_cat.overwrites[everyone].view_channel is False
	assert tickets_cat.overwrites[staff].view_channel is True
	assert by_name(guild.categories, ss.CAT_STAFF).overwrites[everyone].view_channel is False
	for channel in guild.created_channels + guild.created_categories:
		mute = channel.overwrites[muted]
		assert mute.send_messages is False and mute.add_reactions is False and mute.speak is False

	# Info embeds
	for name, title_part in (("welcome", "Welcome"), ("rules", "Rules"), ("faq", "FAQ")):
		channel = by_name(guild.text_channels, name)
		assert len(channel.sent) == 1
		embed = channel.sent[0]["embed"]
		assert title_part in embed.title
		assert embed.colour.value == 0x5865F2
	faq_text = " ".join(f.value for f in by_name(guild.text_channels, "faq").sent[0]["embed"].fields)
	for text in ("`-`", "-help", "https://pulse.oodvg.xyz", "#open-a-ticket"):
		assert text in faq_text

	# Summary + YAML attachment
	interaction.followup.send.assert_awaited_once()
	kwargs = interaction.followup.send.await_args.kwargs
	assert "ready" in kwargs["embed"].title.lower()
	file = kwargs["file"]
	assert isinstance(file, discord.File)
	assert file.filename == "pulse-support-config.yml"
	text = file.fp.getvalue().decode("utf-8") if hasattr(file.fp, "getvalue") else file.fp.read().decode("utf-8")
	config = yaml.safe_load(text)

	assert config["infractions"]["mute_role"] == muted.id
	assert config["auto_roles"] == {member.id: ["HUMAN"]}
	assert config["persistent_roles"]["whitelist"] == [muted.id]
	assert config["access_control"][staff.id]["level"] == 50
	assert config["ping_mute"]["protected_roles"] == [staff.id]
	assert config["strikes"]["thresholds"][3]["action"] == "mute"
	assert set(config["logs"]) == {by_name(guild.text_channels, "mod-logs").id, by_name(guild.text_channels, "server-logs").id}
	assert "MEMBER_BAN" in config["logs"][by_name(guild.text_channels, "mod-logs").id]
	assert "MESSAGE_DELETE" in config["logs"][by_name(guild.text_channels, "server-logs").id]
	assert config["tickets"]["category"] == tickets_cat.id
	assert config["tickets"]["staff_roles"] == [staff.id]
	assert config["tickets"]["log_channel"] == by_name(guild.text_channels, "ticket-logs").id
	assert config["tickets"]["panel_channel"] == by_name(guild.text_channels, "open-a-ticket").id
	assert config["nickname_requests"]["review_channel"] == by_name(guild.text_channels, "nick-requests").id
	assert config["nickname_requests"]["staff_roles"] == [staff.id]
	assert config["leveling"]["enabled"] is True
	assert config["web"] == {OWNER_ID: 0}


async def test_force_rerun_is_idempotent(bot):
	guild = FakeGuild()
	first = await ss.run_setup(guild, SimpleNamespace(id=BOT_ID))
	counts = (len(guild.roles), len(guild.categories), len(guild.text_channels))
	assert first.reused == []

	# Bot already posted its embeds, so a rerun should not repost them.
	for name in ("welcome", "rules", "faq"):
		channel = by_name(guild.text_channels, name)
		channel.history_messages = [SimpleNamespace(author=SimpleNamespace(id=BOT_ID), embeds=[channel.sent[0]["embed"]])]

	ctx, view = await prompt(bot, guild, "--force")
	interaction = make_interaction(OWNER_ID)
	await button(view, "Confirm Setup").callback(interaction)

	assert (len(guild.roles), len(guild.categories), len(guild.text_channels)) == counts
	for name in ("welcome", "rules", "faq"):
		assert len(by_name(guild.text_channels, name).sent) == 1

	file = interaction.followup.send.await_args.kwargs["file"]
	config = yaml.safe_load(file.fp.getvalue().decode("utf-8"))
	assert config["infractions"]["mute_role"] == by_name(guild.roles, "Muted").id


async def test_force_fills_in_missing_pieces_only(bot):
	guild = FakeGuild()
	existing_staff = await guild.create_role(name="support staff")
	existing_general = await guild.create_text_channel("general")
	await guild.create_category("STAFF")

	result = await ss.run_setup(guild, SimpleNamespace(id=BOT_ID))

	assert result.roles[ss.ROLE_SUPPORT_STAFF] is existing_staff
	assert result.channels["general"] is existing_general
	assert [r.name for r in guild.roles].count("support staff") == 1
	assert len([c for c in guild.text_channels if c.name == "general"]) == 1
	assert len(guild.categories) == ss.CATEGORY_COUNT
	assert len(guild.text_channels) == ss.CHANNEL_COUNT
	assert len(guild.roles) == 2 + ss.ROLE_COUNT
	# Reused channel gets the Muted overwrite applied.
	muted = result.roles[ss.ROLE_MUTED]
	assert existing_general.overwrites[muted].send_messages is False

	config = yaml.safe_load(ss.render_config_yaml(result, OWNER_ID))
	assert config["access_control"][existing_staff.id]["level"] == 50
