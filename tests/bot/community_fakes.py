"""Shared fakes for the suggestions, self-roles and reminders tests.

Set PULSE_TEST_PG to a Postgres DSN (or unix socket directory) to run the
database-backed tests against a real Postgres; otherwise they are skipped.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

PG_DSN = os.environ.get("PULSE_TEST_PG")
needs_pg = pytest.mark.skipif(not PG_DSN, reason="PULSE_TEST_PG not set")

TABLES = ("suggestion_votes", "suggestions", "self_role_panels", "reminders")


async def make_pool():
	import asyncpg

	if PG_DSN.startswith("/"):
		pool = await asyncpg.create_pool(host=PG_DSN, port=55439, user="pulse", database="postgres")
	else:
		pool = await asyncpg.create_pool(PG_DSN)
	async with pool.acquire() as con:
		for table in TABLES:
			await con.execute(f"DROP TABLE IF EXISTS {table} CASCADE;")
	return pool


def perms(**kwargs):
	base = dict(administrator=False, manage_guild=False, manage_roles=False, send_messages=True, embed_links=True)
	base.update(kwargs)
	return SimpleNamespace(**base)


class FakeRole:
	def __init__(self, role_id, name=None, position=1, managed=False, administrator=False, default=False):
		self.id = role_id
		self.name = name or f"role{role_id}"
		self.position = position
		self.managed = managed
		self.permissions = SimpleNamespace(administrator=administrator)
		self._default = default
		self.mention = f"<@&{role_id}>"

	def is_default(self):
		return self._default

	def __ge__(self, other):
		return self.position >= other.position

	def __lt__(self, other):
		return self.position < other.position

	def __repr__(self):
		return f"FakeRole({self.id})"


class FakeMember:
	def __init__(self, user_id, roles=(), **perm_kwargs):
		self.id = user_id
		self.roles = list(roles)
		self.guild_permissions = perms(**perm_kwargs)
		self.mention = f"<@{user_id}>"
		self.bot = False
		self.display_avatar = SimpleNamespace(url=f"https://cdn.example/{user_id}.png")
		self.sent = []
		self.dm_forbidden = False
		self.added = []
		self.removed = []

	def __str__(self):
		return f"user{self.id}"

	async def send(self, content=None, **kwargs):
		if self.dm_forbidden:
			raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Cannot send messages to this user")
		self.sent.append((content, kwargs))

	async def add_roles(self, *roles, reason=None):
		self.added.append(roles)
		for role in roles:
			if role not in self.roles:
				self.roles.append(role)

	async def remove_roles(self, *roles, reason=None):
		self.removed.append(roles)
		for role in roles:
			if role in self.roles:
				self.roles.remove(role)


class FakeMessage:
	_next = 5000

	def __init__(self, channel=None, **kwargs):
		FakeMessage._next += 1
		self.id = FakeMessage._next
		self.channel = channel
		self.kwargs = kwargs
		self.embed = kwargs.get("embed")
		self.view = kwargs.get("view")
		self.edits = []
		self.deleted = False
		self.threads = []

	async def edit(self, **kwargs):
		self.edits.append(kwargs)
		self.embed = kwargs.get("embed", self.embed)
		self.view = kwargs.get("view", self.view)

	async def delete(self):
		self.deleted = True

	async def create_thread(self, **kwargs):
		self.threads.append(kwargs)
		return SimpleNamespace(id=1)


class FakeChannel:
	def __init__(self, channel_id, guild=None):
		self.id = channel_id
		self.guild = guild
		self.mention = f"<#{channel_id}>"
		self.messages = []
		self.sent = []
		self.bot_perms = perms(manage_roles=True)

	def permissions_for(self, member):
		return self.bot_perms

	async def send(self, content=None, **kwargs):
		message = FakeMessage(self, content=content, **kwargs)
		self.messages.append(message)
		self.sent.append((content, kwargs))
		return message

	async def fetch_message(self, message_id):
		for message in self.messages:
			if message.id == message_id and not message.deleted:
				return message
		raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")


class FakeGuild:
	def __init__(self, guild_id=1000, owner_id=1):
		self.id = guild_id
		self.owner_id = owner_id
		self.name = "Test Guild"
		self.channels = {}
		self.roles_by_id = {}
		self.members = {}
		self.me = SimpleNamespace(top_role=FakeRole(999, "Pulse", position=50), guild_permissions=perms(manage_roles=True))

	def add_channel(self, channel_id):
		channel = FakeChannel(channel_id, self)
		self.channels[channel_id] = channel
		return channel

	def get_channel(self, channel_id):
		return self.channels.get(channel_id)

	def get_thread(self, channel_id):
		return None

	def get_role(self, role_id):
		return self.roles_by_id.get(role_id)

	def get_member(self, user_id):
		return self.members.get(user_id)


def make_bot(config=None, pool=None):
	bot = MagicMock()
	bot.postgres = pool
	bot.get_config = AsyncMock(return_value=config or {})
	bot.is_global_admin = AsyncMock(return_value=False)
	bot.get_user = MagicMock(return_value=None)
	bot.fetch_user = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason="nf"), "unknown"))
	bot.get_channel = MagicMock(return_value=None)
	bot.cogs_by_name = {}
	bot.get_cog = lambda name: bot.cogs_by_name.get(name)
	bot.add_dynamic_items = MagicMock()
	bot.remove_dynamic_items = MagicMock()
	return bot


def make_ctx(bot, guild, author, channel):
	ctx = SimpleNamespace()
	ctx.bot = bot
	ctx.guild = guild
	ctx.author = author
	ctx.channel = channel
	ctx.sent = []

	async def send(content=None, *args, **kwargs):
		ctx.sent.append((content, kwargs))
		return FakeMessage()

	async def success(content, *args, **kwargs):
		ctx.sent.append(("SUCCESS " + content, kwargs))

	async def error(content, *args, **kwargs):
		ctx.sent.append(("ERROR " + content, kwargs))

	ctx.send = send
	ctx.success = success
	ctx.error = error
	return ctx


def make_interaction(bot, guild, user, message=None):
	interaction = MagicMock()
	interaction.client = bot
	interaction.guild = guild
	interaction.user = user
	interaction.message = message
	state = {"done": False}
	interaction.responses = []
	interaction.followups = []
	interaction.modals = []

	async def send_message(*args, **kwargs):
		state["done"] = True
		interaction.responses.append((args, kwargs))

	async def defer(*args, **kwargs):
		state["done"] = True

	async def send_modal(modal):
		state["done"] = True
		interaction.modals.append(modal)

	async def followup_send(*args, **kwargs):
		interaction.followups.append((args, kwargs))

	interaction.response = SimpleNamespace(
		send_message=send_message,
		defer=defer,
		send_modal=send_modal,
		is_done=lambda: state["done"],
	)
	interaction.followup = SimpleNamespace(send=followup_send)
	return interaction


def reply_texts(interaction):
	texts = []
	for args, kwargs in interaction.responses + interaction.followups:
		if args:
			texts.append(args[0])
		elif "content" in kwargs:
			texts.append(kwargs["content"])
	return texts


def utcnow():
	return datetime.now(timezone.utc)
