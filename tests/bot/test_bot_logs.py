"""Tests for owner-only guild join/leave logs and bot error logs (-botlogs)."""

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

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core import Core  # noqa: E402
from core.constants import PLUGINS  # noqa: E402
from plugins import bot_logs  # noqa: E402
from plugins import help as help_plugin  # noqa: E402

OWNER_ID = 1
GLOBAL_ADMIN_ID = 4242
SERVER_ADMIN_ID = 777
MEMBER_ID = 99
FAKE_TOKEN = "FakeBotToken.abcdef.0123456789SECRET"
PG_DSN = os.environ.get("PULSE_TEST_PG") or os.environ.get("TEST_POSTGRES_DSN")

GUILD_LOG = 111000111
ERROR_LOG = 222000222


def make_ctx(bot, user_id, *, administrator=False):
	ctx = MagicMock()
	ctx.bot = bot
	ctx.author = SimpleNamespace(
		id=user_id,
		mention=f"<@{user_id}>",
		guild_permissions=SimpleNamespace(administrator=administrator),
	)
	ctx.guild = SimpleNamespace(id=5, owner_id=SERVER_ADMIN_ID, name="Guild")
	ctx.channel = MagicMock()
	ctx.channel.id = 6
	ctx.channel.name = "general"
	ctx.message = MagicMock()
	ctx.prefix = "-"
	ctx.send = AsyncMock(return_value=MagicMock())
	return ctx


def sent_text(ctx):
	parts = []
	for call in ctx.send.await_args_list:
		if call.args:
			parts.append(str(call.args[0]))
		embed = call.kwargs.get("embed")
		if embed is not None:
			parts.append(embed_text(embed))
	return "\n".join(parts)


def embed_text(embed):
	parts = [embed.title or "", embed.description or "", embed.footer.text or ""]
	for field in embed.fields:
		parts += [field.name, str(field.value)]
	return "\n".join(parts)


def field(embed, name):
	for f in embed.fields:
		if f.name == name:
			return f.value
	return None


async def invoke(bot, ctx, content):
	"""Run a command line through discord.py's parser so checks and converters run."""
	ctx.command = None
	view = commands.view.StringView(content)
	ctx.view = view
	ctx.invoked_with = view.get_word()
	ctx.invoked_subcommand = None
	await bot.process_commands_view(ctx) if hasattr(bot, "process_commands_view") else None


class FakeChannel:
	def __init__(self, cid, name="logs"):
		self.id = cid
		self.name = name
		self.send = AsyncMock(return_value=MagicMock())
		self.mention = f"<#{cid}>"


def make_guild(
	*,
	gid=900,
	name="Test Server",
	vanity=None,
	manage_guild=False,
	invites=None,
	invites_error=None,
	can_invite=False,
	created_code="created123",
	owner=True,
	members=1234,
):
	owner_obj = SimpleNamespace(id=555, name="serverowner", mention="<@555>") if owner else None
	me = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=manage_guild))
	channel = MagicMock()
	channel.id = 321
	channel.permissions_for = MagicMock(return_value=SimpleNamespace(create_instant_invite=can_invite))
	channel.create_invite = AsyncMock(return_value=SimpleNamespace(code=created_code, url=f"https://discord.gg/{created_code}"))
	guild = SimpleNamespace(
		id=gid,
		name=name,
		owner_id=555,
		owner=owner_obj,
		member_count=members,
		vanity_url_code=vanity,
		me=me,
		system_channel=channel,
		text_channels=[channel],
		icon=SimpleNamespace(url="https://cdn.example/icon.png"),
	)
	if invites_error is not None:
		guild.invites = AsyncMock(side_effect=invites_error)
	else:
		guild.invites = AsyncMock(return_value=list(invites or []))
	guild._channel = channel
	return guild


async def make_pool():
	asyncpg = pytest.importorskip("asyncpg")
	if not PG_DSN:
		pytest.skip("No test Postgres DSN configured")
	try:
		return await asyncpg.create_pool(PG_DSN)
	except Exception as exc:
		pytest.skip(f"Postgres is not available: {exc}")


@pytest.fixture
async def bot():
	instance = Core(loaded_config={"token": FAKE_TOKEN, "owner_ids": [OWNER_ID], "emojis": {}, "actions": {}})
	await instance.setup_hook()
	instance.http.token = FAKE_TOKEN
	yield instance
	await instance.close()


@pytest.fixture
async def pool():
	p = await make_pool()
	from plugins.postgres import SCHEMA_STATEMENTS

	async with p.acquire() as con:
		for statement in SCHEMA_STATEMENTS:
			await con.execute(statement)
		await con.execute("DELETE FROM bot_owner_log_settings;")
		await con.execute("DELETE FROM bot_guild_invite_cache;")
		await con.execute(
			"INSERT INTO global_admins (user_id, added_by) VALUES ($1, 1) ON CONFLICT (user_id) DO NOTHING;",
			GLOBAL_ADMIN_ID,
		)
	yield p
	async with p.acquire() as con:
		await con.execute("DELETE FROM global_admins WHERE user_id = $1;", GLOBAL_ADMIN_ID)
	await p.close()


@pytest.fixture
async def env(bot, pool):
	bot.postgres = pool
	cog = bot.get_cog("Bot Logs")
	cog._schema_ready = False
	cog._loaded_settings = False
	cog.settings = {bot_logs.SETTING_GUILDS: None, bot_logs.SETTING_ERRORS: None}
	cog.invite_cache = {}
	await cog.ensure_ready()
	channels = {GUILD_LOG: FakeChannel(GUILD_LOG, "guild-logs"), ERROR_LOG: FakeChannel(ERROR_LOG, "error-logs")}
	bot.get_channel = lambda cid: channels.get(int(cid))
	yield SimpleNamespace(bot=bot, cog=cog, pool=pool, channels=channels)
	bot.postgres = None


async def run_line(bot, user_id, line, *, administrator=False):
	"""Invoke through Command.invoke so cog checks apply."""
	ctx = make_ctx(bot, user_id, administrator=administrator)
	parts = line.split()
	command = bot.get_command(parts[0])
	args = parts[1:]
	if isinstance(command, commands.Group) and args:
		sub = command.get_command(args[0])
		if sub is not None:
			command = sub
			args = args[1:]
	ctx.command = command
	# Apply the cog check (and the group's cog check) the way dispatch does.
	cog = command.cog
	if cog is not None and not await cog.cog_check(ctx):
		return ctx, False
	await command.callback(command.cog, ctx, *args)
	return ctx, True


# ---------------------------------------------------------------- loading


def test_plugin_registered_and_loaded(bot):
	assert "plugins.bot_logs" in PLUGINS
	assert len(PLUGINS) == 39
	assert "plugins.bot_logs" in bot.extensions
	cog = bot.get_cog("Bot Logs")
	assert cog is not None
	for name in ("botlogs", "blog", "ownerlogs"):
		command = bot.get_command(name)
		assert command is not None and command.cog is cog, name
	group = bot.get_command("botlogs")
	assert {c.name for c in group.commands} == {"status", "guilds", "errors", "test"}


# ---------------------------------------------------------------- permissions


async def test_owner_only_access(env):
	bot = env.bot
	assert await bot.is_global_admin(SimpleNamespace(id=GLOBAL_ADMIN_ID)) is True
	for line in ("botlogs", "blog", "ownerlogs", "botlogs status", "botlogs guilds off", "botlogs errors off", "botlogs test"):
		ctx, ran = await run_line(bot, OWNER_ID, line)
		assert ran, line
		for user_id, admin in ((MEMBER_ID, False), (SERVER_ADMIN_ID, True), (GLOBAL_ADMIN_ID, True)):
			ctx, ran = await run_line(bot, user_id, line, administrator=admin)
			assert not ran, (line, user_id)
			assert ctx.send.await_count == 0


async def test_direct_invocation_still_owner_only(env):
	cog = env.cog
	for method, args in ((cog.botlogs, ()), (cog.botlogs_guilds, (str(GUILD_LOG),)), (cog.botlogs_errors, ("off",)), (cog.botlogs_test, ())):
		ctx = make_ctx(env.bot, GLOBAL_ADMIN_ID, administrator=True)
		await method.callback(cog, ctx, *args)
		assert "Only configured Pulse owners" in sent_text(ctx)
	assert await cog.get_setting(bot_logs.SETTING_GUILDS) is None


async def test_help_hides_botlogs_from_non_owners(bot):
	owners = help_plugin.build_categories(bot, owner=True)
	members = help_plugin.build_categories(bot, owner=False)
	owner_names = {c.name for cat in owners for c in cat.commands}
	member_names = {c.name for cat in members for c in cat.commands}
	assert "botlogs" in owner_names
	assert "botlogs" not in member_names
	assert help_plugin.is_owner_command(bot.get_command("botlogs"))
	owner_cat = next(cat for cat in owners if cat.key == "owner")
	assert "botlogs" in {c.name for c in owner_cat.commands}
	fallback_names = {c.name for cat in members if cat.key != "owner" for c in cat.commands}
	assert "botlogs" not in fallback_names


# ---------------------------------------------------------------- settings


async def test_status_defaults_to_not_set(env):
	ctx, ran = await run_line(env.bot, OWNER_ID, "botlogs")
	assert ran
	text = sent_text(ctx)
	assert text.count("Not set") == 2


async def test_set_view_clear_channels_persist(env):
	bot, cog, pool = env.bot, env.cog, env.pool

	ctx, _ = await run_line(bot, OWNER_ID, f"botlogs guilds <#{GUILD_LOG}>")
	assert f"<#{GUILD_LOG}>" in sent_text(ctx)
	ctx, _ = await run_line(bot, OWNER_ID, f"botlogs errors {ERROR_LOG}")
	assert f"<#{ERROR_LOG}>" in sent_text(ctx)

	async with pool.acquire() as con:
		rows = {r["key"]: r["channel_id"] for r in await con.fetch("SELECT key, channel_id FROM bot_owner_log_settings;")}
	assert rows == {bot_logs.SETTING_GUILDS: GUILD_LOG, bot_logs.SETTING_ERRORS: ERROR_LOG}

	ctx, _ = await run_line(bot, OWNER_ID, "botlogs status")
	text = sent_text(ctx)
	assert f"<#{GUILD_LOG}> (`{GUILD_LOG}`)" in text
	assert f"<#{ERROR_LOG}> (`{ERROR_LOG}`)" in text

	# Settings survive a reload: a fresh cog reads them back from Postgres.
	fresh = bot_logs.Plugin(bot)
	await fresh.ensure_ready()
	assert fresh.settings[bot_logs.SETTING_GUILDS] == GUILD_LOG
	assert fresh.settings[bot_logs.SETTING_ERRORS] == ERROR_LOG

	await run_line(bot, OWNER_ID, "botlogs guilds off")
	await run_line(bot, OWNER_ID, "botlogs errors clear")
	async with pool.acquire() as con:
		rows = {r["key"]: r["channel_id"] for r in await con.fetch("SELECT key, channel_id FROM bot_owner_log_settings;")}
	assert rows == {bot_logs.SETTING_GUILDS: None, bot_logs.SETTING_ERRORS: None}
	ctx, _ = await run_line(bot, OWNER_ID, "blog")
	assert sent_text(ctx).count("Not set") == 2


async def test_invalid_channel_arguments(env):
	bot = env.bot
	ctx, _ = await run_line(bot, OWNER_ID, "botlogs guilds nonsense")
	assert "channel mention" in sent_text(ctx)
	ctx, _ = await run_line(bot, OWNER_ID, "botlogs errors 424242")
	assert "can't find" in sent_text(ctx)
	ctx, _ = await run_line(bot, OWNER_ID, "botlogs guilds")
	assert "Usage" in sent_text(ctx)
	assert await env.cog.get_setting(bot_logs.SETTING_GUILDS) is None
	assert await env.cog.get_setting(bot_logs.SETTING_ERRORS) is None


async def test_test_subcommand_sends_embeds(env):
	bot, cog = env.bot, env.cog
	await cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	ctx, _ = await run_line(bot, OWNER_ID, "botlogs test all")
	env.channels[GUILD_LOG].send.assert_awaited_once()
	env.channels[ERROR_LOG].send.assert_not_awaited()
	text = sent_text(ctx)
	assert "Sent to" in text and "Not set" in text

	await cog.set_setting(bot_logs.SETTING_ERRORS, ERROR_LOG)
	env.channels[ERROR_LOG].send.side_effect = RuntimeError(f"boom {FAKE_TOKEN}")
	ctx, _ = await run_line(bot, OWNER_ID, "botlogs test errors")
	text = sent_text(ctx)
	assert "Failed to send" in text
	assert FAKE_TOKEN not in text


# ---------------------------------------------------------------- guild join


def last_embed(channel):
	return channel.send.await_args.kwargs["embed"]


def assert_five_fields(embed, guild):
	assert field(embed, "Server Name") == guild.name
	assert field(embed, "Server ID") == str(guild.id)
	assert "serverowner" in field(embed, "Server Owner") and "555" in field(embed, "Server Owner")
	assert field(embed, "Server Invite Link")
	assert field(embed, "Members") == f"{guild.member_count:,}"
	assert embed.timestamp is not None
	assert embed.thumbnail.url == "https://cdn.example/icon.png"


async def test_join_embed_vanity_url(env):
	await env.cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	guild = make_guild(vanity="coolserver", manage_guild=True)
	await env.cog.on_guild_join(guild)
	embed = last_embed(env.channels[GUILD_LOG])
	assert_five_fields(embed, guild)
	assert field(embed, "Server Invite Link") == "https://discord.gg/coolserver"
	assert embed.colour.value == bot_logs.JOIN_COLOUR
	guild.invites.assert_not_awaited()


async def test_join_embed_existing_invite(env):
	await env.cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	invites = [
		SimpleNamespace(code="temp", url="https://discord.gg/temp", max_age=3600, max_uses=1),
		SimpleNamespace(code="perm", url="https://discord.gg/perm", max_age=0, max_uses=0),
	]
	guild = make_guild(manage_guild=True, invites=invites)
	await env.cog.on_guild_join(guild)
	embed = last_embed(env.channels[GUILD_LOG])
	assert_five_fields(embed, guild)
	assert field(embed, "Server Invite Link") == "https://discord.gg/perm"
	guild._channel.create_invite.assert_not_awaited()


async def test_join_embed_created_invite(env):
	await env.cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	guild = make_guild(manage_guild=False, can_invite=True, created_code="made456")
	await env.cog.on_guild_join(guild)
	embed = last_embed(env.channels[GUILD_LOG])
	assert_five_fields(embed, guild)
	assert field(embed, "Server Invite Link") == "https://discord.gg/made456"
	guild._channel.create_invite.assert_awaited_once()
	assert guild._channel.create_invite.await_args.kwargs["max_age"] == 0
	assert guild._channel.create_invite.await_args.kwargs["max_uses"] == 0


async def test_join_embed_missing_permissions_fallback(env):
	await env.cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	guild = make_guild(manage_guild=True, invites_error=RuntimeError("forbidden"), can_invite=False, owner=False)
	env.bot.get_user = lambda uid: None
	env.bot.fetch_user = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404, reason="nf"), "nf"))
	await env.cog.on_guild_join(guild)
	embed = last_embed(env.channels[GUILD_LOG])
	assert field(embed, "Server Invite Link") == "Unavailable (missing permissions)"
	assert field(embed, "Server Owner") == "ID `555`"
	assert field(embed, "Server Name") == guild.name


async def test_join_owner_fetched_when_not_cached(env):
	await env.cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	guild = make_guild(vanity="v", owner=False)
	env.bot.get_user = lambda uid: None
	env.bot.fetch_user = AsyncMock(return_value=SimpleNamespace(id=555, name="fetchedowner", mention="<@555>"))
	await env.cog.on_guild_join(guild)
	assert "fetchedowner" in field(last_embed(env.channels[GUILD_LOG]), "Server Owner")


async def test_join_without_channel_still_caches_and_never_raises(env):
	guild = make_guild(vanity="cachedvanity")
	await env.cog.on_guild_join(guild)
	env.channels[GUILD_LOG].send.assert_not_awaited()
	async with env.pool.acquire() as con:
		assert await con.fetchval("SELECT invite_url FROM bot_guild_invite_cache WHERE guild_id = $1;", guild.id) == "https://discord.gg/cachedvanity"

	await env.cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	env.channels[GUILD_LOG].send.side_effect = RuntimeError("cannot send")
	await env.cog.on_guild_join(make_guild(gid=901, vanity="x"))
	broken = make_guild(gid=902)
	broken.vanity_url_code = None
	broken.me = None
	await env.cog.on_guild_join(broken)


# ---------------------------------------------------------------- guild leave


async def test_leave_embed_uses_cached_invite_from_postgres(env):
	bot, cog = env.bot, env.cog
	await cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	guild = make_guild(manage_guild=False, can_invite=True, created_code="persisted")
	await cog.on_guild_join(guild)

	# Simulate a restart: new cog with empty memory cache.
	fresh = bot_logs.Plugin(bot)
	fresh.settings = dict(cog.settings)
	await fresh.on_guild_remove(guild)
	embed = last_embed(env.channels[GUILD_LOG])
	assert embed.title == "Left a server"
	assert embed.colour.value == bot_logs.LEAVE_COLOUR
	assert_five_fields(embed, guild)
	assert field(embed, "Server Invite Link") == "https://discord.gg/persisted"


async def test_leave_embed_without_cache(env):
	await env.cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	guild = make_guild(gid=950)
	await env.cog.on_guild_remove(guild)
	embed = last_embed(env.channels[GUILD_LOG])
	assert field(embed, "Server Invite Link") == "Unavailable"
	assert field(embed, "Server ID") == "950"


async def test_leave_send_failure_never_raises(env):
	await env.cog.set_setting(bot_logs.SETTING_GUILDS, GUILD_LOG)
	env.channels[GUILD_LOG].send.side_effect = RuntimeError("nope")
	await env.cog.on_guild_remove(make_guild())


# ---------------------------------------------------------------- error logs


def make_error_ctx(bot, guild=True):
	ctx = make_ctx(bot, MEMBER_ID)
	ctx.command = SimpleNamespace(qualified_name="ban")
	if not guild:
		ctx.guild = None
	ctx.author.name = "member"
	return ctx


def invoke_error(original):
	try:
		raise original
	except Exception as exc:
		return commands.CommandInvokeError(exc)


async def test_error_log_logs_unexpected_invoke_error_with_scrubbing(env, monkeypatch):
	bot, cog = env.bot, env.cog
	monkeypatch.setenv("SOME_API_KEY", "apikey-secret-value")
	await cog.set_setting(bot_logs.SETTING_ERRORS, ERROR_LOG)
	err = invoke_error(RuntimeError(f"db failed {FAKE_TOKEN} apikey-secret-value postgres://svc:pgpass123@db/pulse"))
	await cog.on_command_error(make_error_ctx(bot), err)
	channel = env.channels[ERROR_LOG]
	channel.send.assert_awaited_once()
	embed = last_embed(channel)
	text = embed_text(embed)
	assert field(embed, "Command") == "-ban"
	assert "Guild (`5`)" in field(embed, "Guild")
	assert "member" in field(embed, "User") and "99" in field(embed, "User")
	assert "general" in field(embed, "Channel")
	assert "RuntimeError" in field(embed, "Error")
	assert "Traceback" in text
	assert FAKE_TOKEN not in text
	assert "apikey-secret-value" not in text
	assert "pgpass123" not in text
	assert "[REDACTED]" in text


async def test_error_log_dm_and_long_traceback_attachment(env):
	bot, cog = env.bot, env.cog
	await cog.set_setting(bot_logs.SETTING_ERRORS, ERROR_LOG)

	def deep(n):
		if n:
			return deep(n - 1)
		raise ValueError("deep failure " + "x" * 1500)

	try:
		deep(40)
	except ValueError as exc:
		err = commands.CommandInvokeError(exc)
	await cog.on_command_error(make_error_ctx(bot, guild=False), err)
	call = env.channels[ERROR_LOG].send.await_args
	embed = call.kwargs["embed"]
	assert field(embed, "Guild") == "DM"
	file = call.kwargs.get("file")
	assert file is not None and file.filename == "traceback.txt"


async def test_error_log_skips_routine_errors(env):
	bot, cog = env.bot, env.cog
	await cog.set_setting(bot_logs.SETTING_ERRORS, ERROR_LOG)
	param = SimpleNamespace(name="member", displayed_name="member")
	routine = [
		commands.CommandNotFound("nope"),
		commands.CheckFailure("no"),
		commands.MissingPermissions(["ban_members"]),
		commands.NotOwner("owner only"),
		commands.MissingRequiredArgument(param),
		commands.BadArgument("bad"),
		commands.DisabledCommand("off"),
		commands.CommandOnCooldown(commands.Cooldown(1, 5), 3.0, commands.BucketType.user),
		invoke_error(commands.MissingSubcommand()) if False else None,
	]
	for err in [e for e in routine if e is not None]:
		await cog.on_command_error(make_error_ctx(bot), err)
	from ext.exceptions import MissingSubcommand

	await cog.on_command_error(make_error_ctx(bot), invoke_error(MissingSubcommand()))
	env.channels[ERROR_LOG].send.assert_not_awaited()


async def test_error_log_not_sent_when_unset(env):
	await env.cog.on_command_error(make_error_ctx(env.bot), invoke_error(RuntimeError("x")))
	env.channels[ERROR_LOG].send.assert_not_awaited()


async def test_error_log_send_failure_never_loops(env):
	bot, cog = env.bot, env.cog
	await cog.set_setting(bot_logs.SETTING_ERRORS, ERROR_LOG)
	channel = env.channels[ERROR_LOG]

	async def failing_send(*args, **kwargs):
		# A failure while sending must not recurse into the logger.
		await cog.on_command_error(make_error_ctx(bot), invoke_error(RuntimeError("nested")))
		raise discord.HTTPException(MagicMock(status=500, reason="err"), "send failed")

	channel.send = AsyncMock(side_effect=failing_send)
	await cog.on_command_error(make_error_ctx(bot), invoke_error(RuntimeError("first")))
	assert channel.send.await_count == 1


async def test_error_log_dedupes_repeats(env):
	bot, cog = env.bot, env.cog
	await cog.set_setting(bot_logs.SETTING_ERRORS, ERROR_LOG)
	for _ in range(3):
		await cog.on_command_error(make_error_ctx(bot), invoke_error(KeyError("same")))
	assert env.channels[ERROR_LOG].send.await_count == 1


async def test_event_errors_are_logged_and_default_handler_kept(env):
	bot, cog = env.bot, env.cog
	await cog.set_setting(bot_logs.SETTING_ERRORS, ERROR_LOG)
	assert bot.on_error == cog._installed_on_error
	try:
		raise RuntimeError(f"event blew up {FAKE_TOKEN}")
	except RuntimeError:
		await bot.on_error("on_message")
	channel = env.channels[ERROR_LOG]
	channel.send.assert_awaited_once()
	embed = last_embed(channel)
	assert field(embed, "Event") == "on_message"
	assert FAKE_TOKEN not in embed_text(embed)
