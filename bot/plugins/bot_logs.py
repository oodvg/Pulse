"""Owner-only guild join/leave logs and bot error logs (-botlogs).

Only configured bot owners (OWNER_IDS / owner_ids) can configure these logs.
Global admins and server admins are blocked, and the command group is hidden
from everyone else in -help.

Settings live in Postgres (``bot_owner_log_settings``) and resolved guild
invite links are cached in ``bot_guild_invite_cache`` so a leave log can still
show the invite after Pulse has left the server.

Every piece of error text is passed through :func:`ext.owner_eval.redact`
before it is sent, so tokens, DSNs and other secrets never reach Discord.
"""

from __future__ import annotations

import io
import logging
import re
import sys
import time
import traceback
from datetime import datetime, timezone

import discord
from discord.ext import commands

import core.constants as constants
from ext import owner_eval
from ext.admins import is_bot_owner
from ext.exceptions import AccessDenied, LookupFailed, MissingSubcommand, NotConfigured, NotEnabled

try:  # pragma: no cover - defensive import
	from plugins.checks import NotConfigured as GuildNotConfigured
except Exception:  # pragma: no cover
	GuildNotConfigured = None


log = logging.getLogger("pulse:bot")

COG_NAME = "Bot Logs"
SETTING_GUILDS = "guild_log_channel"
SETTING_ERRORS = "error_log_channel"
SETTING_KEYS = (SETTING_GUILDS, SETTING_ERRORS)

JOIN_COLOUR = 0x57F287
LEAVE_COLOUR = 0xED4245
ERROR_COLOUR = 0xED4245
TEST_COLOUR = 0x5865F2

UNAVAILABLE_JOIN = "Unavailable (missing permissions)"
UNAVAILABLE_LEAVE = "Unavailable"

SCHEMA_LOCK_KEY = 7_265_873_001
SCHEMA_STATEMENTS = (
	"""CREATE TABLE IF NOT EXISTS bot_owner_log_settings (
		key TEXT PRIMARY KEY,
		channel_id BIGINT,
		updated_by BIGINT,
		updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
	);""",
	"""CREATE TABLE IF NOT EXISTS bot_guild_invite_cache (
		guild_id BIGINT PRIMARY KEY,
		invite_url TEXT,
		guild_name TEXT,
		updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
	);""",
)

CLEAR_WORDS = {"off", "clear", "disable", "disabled", "none", "remove", "unset"}
CHANNEL_MENTION_RE = re.compile(r"^<#(\d+)>$")

# Routine, user-caused command errors that must never reach the error channel.
ROUTINE_COMMAND_ERRORS: tuple[type[BaseException], ...] = (
	commands.CommandNotFound,
	commands.UserInputError,  # MissingRequiredArgument, BadArgument, BadUnionArgument, ...
	commands.CheckFailure,  # MissingPermissions, NotOwner, CheckAnyFailure, ...
	commands.CommandOnCooldown,
	commands.DisabledCommand,
	commands.NoPrivateMessage,
	commands.PrivateMessageOnly,
	MissingSubcommand,
	LookupFailed,
	NotConfigured,
	NotEnabled,
	AccessDenied,
) + ((GuildNotConfigured,) if GuildNotConfigured is not None else ())

# Loop / flood protection for the error logger.
DEDUPE_WINDOW_SECONDS = 60.0
MAX_LOGS_PER_WINDOW = 10
RATE_WINDOW_SECONDS = 60.0
INLINE_TRACEBACK_LIMIT = 1000
FIELD_LIMIT = 1024


def parse_channel_argument(value: str):
	"""Return ``"clear"``, a channel ID, or ``None`` when the value is invalid."""

	text = (value or "").strip()
	if text.lower() in CLEAR_WORDS:
		return "clear"
	match = CHANNEL_MENTION_RE.match(text)
	if match:
		return int(match.group(1))
	if text.isdigit():
		return int(text)
	return None


def is_routine_command_error(error: BaseException) -> bool:
	"""True for errors caused by the user (bad input, no permission, cooldown...)."""

	if isinstance(error, ROUTINE_COMMAND_ERRORS):
		return True
	if isinstance(error, commands.CommandInvokeError):
		original = getattr(error, "original", None)
		if original is not None and isinstance(original, ROUTINE_COMMAND_ERRORS):
			return True
	return False


def _clip(text, limit: int = FIELD_LIMIT) -> str:
	text = "" if text is None else str(text)
	if len(text) <= limit:
		return text or "\u200b"
	return text[: limit - 1] + "\u2026"


def _channel_label(channel) -> str:
	if channel is None:
		return "Unknown"
	name = getattr(channel, "name", None)
	cid = getattr(channel, "id", None)
	if name:
		return f"#{name} (`{cid}`)"
	return f"`{cid}`" if cid is not None else "Unknown"


def label_title(label: str) -> str:
	return "Guild join/leave log" if label == "guilds" else "Bot error log"


class Plugin(commands.Cog, name=COG_NAME):
	def __init__(self, bot):
		self.bot = bot
		self.settings: dict[str, int | None] = {SETTING_GUILDS: None, SETTING_ERRORS: None}
		self.invite_cache: dict[int, str] = {}
		self._schema_ready = False
		self._loaded_settings = False
		self._recent_errors: dict[str, float] = {}
		self._sent_times: list[float] = []
		self._sending_error_log = False
		self._previous_on_error = None
		self._installed_on_error = None

	# ------------------------------------------------------------------
	# Lifecycle
	# ------------------------------------------------------------------

	async def cog_load(self):
		self._install_on_error_hook()
		await self.ensure_ready()

	async def cog_unload(self):
		if self._installed_on_error is not None and getattr(self.bot, "on_error", None) == self._installed_on_error:
			if self._previous_on_error is None:
				try:
					del self.bot.on_error
				except AttributeError:
					pass
			else:
				self.bot.on_error = self._previous_on_error
		self._installed_on_error = None

	def _install_on_error_hook(self):
		"""Wrap ``bot.on_error`` so unhandled event errors are logged too.

		The previous handler (discord.py's default, which writes the traceback
		to the console log) is always called first and left unchanged.
		"""

		if self._installed_on_error is not None:
			return
		previous = getattr(self.bot, "on_error", None)
		self._previous_on_error = previous
		cog = self

		async def on_error(event_method, *args, **kwargs):
			try:
				if previous is not None:
					await previous(event_method, *args, **kwargs)
				else:
					await commands.Bot.on_error(cog.bot, event_method, *args, **kwargs)
			finally:
				try:
					exc = sys.exc_info()[1]
					if exc is not None:
						await cog.log_event_error(event_method, exc, args, kwargs)
				except Exception:
					pass

		self._installed_on_error = on_error
		self.bot.on_error = on_error

	@property
	def pool(self):
		return getattr(self.bot, "postgres", None)

	async def ensure_ready(self) -> bool:
		pool = self.pool
		if pool is None:
			return False
		try:
			if not self._schema_ready:
				async with pool.acquire() as con:
					await con.execute("SELECT pg_advisory_lock($1);", SCHEMA_LOCK_KEY)
					try:
						for statement in SCHEMA_STATEMENTS:
							await con.execute(statement)
					finally:
						await con.execute("SELECT pg_advisory_unlock($1);", SCHEMA_LOCK_KEY)
				self._schema_ready = True
			if not self._loaded_settings:
				await self.load_settings()
			return True
		except Exception:
			log.debug("Bot logs: could not prepare Postgres tables.", exc_info=True)
			return False

	async def load_settings(self):
		pool = self.pool
		if pool is None:
			return
		async with pool.acquire() as con:
			rows = await con.fetch("SELECT key, channel_id FROM bot_owner_log_settings;")
		for row in rows:
			if row["key"] in SETTING_KEYS:
				self.settings[row["key"]] = int(row["channel_id"]) if row["channel_id"] is not None else None
		self._loaded_settings = True

	@commands.Cog.listener()
	async def on_postgres_connect(self):
		await self.ensure_ready()

	# ------------------------------------------------------------------
	# Settings storage
	# ------------------------------------------------------------------

	async def get_setting(self, key: str) -> int | None:
		await self.ensure_ready()
		return self.settings.get(key)

	async def set_setting(self, key: str, channel_id: int | None, updated_by: int | None = None) -> bool:
		self.settings[key] = int(channel_id) if channel_id is not None else None
		if not await self.ensure_ready():
			return False
		async with self.pool.acquire() as con:
			await con.execute(
				"""INSERT INTO bot_owner_log_settings (key, channel_id, updated_by, updated_at)
				   VALUES ($1, $2, $3, NOW())
				   ON CONFLICT (key) DO UPDATE
				   SET channel_id = EXCLUDED.channel_id, updated_by = EXCLUDED.updated_by, updated_at = NOW();""",
				key,
				self.settings[key],
				int(updated_by) if updated_by is not None else None,
			)
		return True

	async def cache_invite(self, guild_id: int, invite_url: str, guild_name: str | None = None):
		self.invite_cache[int(guild_id)] = invite_url
		if not await self.ensure_ready():
			return
		try:
			async with self.pool.acquire() as con:
				await con.execute(
					"""INSERT INTO bot_guild_invite_cache (guild_id, invite_url, guild_name, updated_at)
					   VALUES ($1, $2, $3, NOW())
					   ON CONFLICT (guild_id) DO UPDATE
					   SET invite_url = EXCLUDED.invite_url, guild_name = EXCLUDED.guild_name, updated_at = NOW();""",
					int(guild_id),
					invite_url,
					guild_name,
				)
		except Exception:
			log.debug("Bot logs: could not persist invite cache.", exc_info=True)

	async def cached_invite(self, guild_id: int) -> str | None:
		cached = self.invite_cache.get(int(guild_id))
		if cached:
			return cached
		if not await self.ensure_ready():
			return None
		try:
			async with self.pool.acquire() as con:
				value = await con.fetchval(
					"SELECT invite_url FROM bot_guild_invite_cache WHERE guild_id = $1;", int(guild_id)
				)
			if value:
				self.invite_cache[int(guild_id)] = value
			return value
		except Exception:
			log.debug("Bot logs: could not read invite cache.", exc_info=True)
			return None

	# ------------------------------------------------------------------
	# Channel helpers
	# ------------------------------------------------------------------

	async def resolve_channel(self, channel_id: int | None):
		if not channel_id:
			return None
		channel = self.bot.get_channel(int(channel_id))
		if channel is None:
			try:
				channel = await self.bot.fetch_channel(int(channel_id))
			except Exception:
				return None
		if not hasattr(channel, "send"):
			return None
		return channel

	async def describe_setting(self, key: str) -> str:
		channel_id = await self.get_setting(key)
		if not channel_id:
			return "Not set"
		return f"<#{channel_id}> (`{channel_id}`)"

	# ------------------------------------------------------------------
	# Commands
	# ------------------------------------------------------------------

	async def cog_check(self, ctx):
		return await is_bot_owner(self.bot, ctx.author)

	async def _owner_only(self, ctx) -> bool:
		if await is_bot_owner(self.bot, ctx.author):
			return True
		await ctx.send("Only configured Pulse owners can use this command.")
		return False

	@commands.group("botlogs", usage="botlogs [status]", aliases=["blog", "ownerlogs"], invoke_without_command=True)
	async def botlogs(self, ctx):
		"""Owner only: configure guild join/leave logs and bot error logs."""

		await self.show_status(ctx)

	@botlogs.command("status", usage="botlogs status")
	async def botlogs_status(self, ctx):
		"""Show the configured guild log and error log channels."""

		await self.show_status(ctx)

	async def show_status(self, ctx):
		if not await self._owner_only(ctx):
			return
		embed = discord.Embed(colour=constants.EMBED_COLOUR, title="Pulse owner logs")
		embed.add_field(name="Guild join/leave log", value=await self.describe_setting(SETTING_GUILDS), inline=False)
		embed.add_field(name="Bot error log", value=await self.describe_setting(SETTING_ERRORS), inline=False)
		if self.pool is None:
			embed.set_footer(text="Postgres is unavailable; settings are kept in memory only.")
		else:
			embed.set_footer(
				text=f"{ctx.prefix}botlogs guilds|errors <#channel|id|off> \u00b7 {ctx.prefix}botlogs test [guilds|errors|all]"
			)
		await ctx.send(embed=embed)

	async def _configure(self, ctx, key: str, label: str, target: str | None):
		if not await self._owner_only(ctx):
			return
		if target is None:
			return await ctx.send(f"Usage: `{ctx.prefix}botlogs {label} <#channel|channel_id|off|clear>`")
		parsed = parse_channel_argument(target)
		if parsed is None:
			return await ctx.send("Provide a channel mention, a channel ID, or `off`/`clear`.")
		if parsed == "clear":
			await self.set_setting(key, None, ctx.author.id)
			return await ctx.send(f"{label_title(label)} disabled.")

		channel = await self.resolve_channel(parsed)
		if channel is None:
			return await ctx.send(f"I can't find a text channel with ID `{parsed}` that I can see.")
		await self.set_setting(key, channel.id, ctx.author.id)
		note = "" if self.pool is not None else " (Postgres unavailable: not saved across restarts)"
		await ctx.send(f"{label_title(label)} set to <#{channel.id}> (`{channel.id}`){note}.")

	@botlogs.command("guilds", usage="botlogs guilds <#channel|channel_id|off|clear>")
	async def botlogs_guilds(self, ctx, target: str | None = None):
		"""Set or disable the guild join/leave log channel."""

		await self._configure(ctx, SETTING_GUILDS, "guilds", target)

	@botlogs.command("errors", usage="botlogs errors <#channel|channel_id|off|clear>")
	async def botlogs_errors(self, ctx, target: str | None = None):
		"""Set or disable the bot error log channel."""

		await self._configure(ctx, SETTING_ERRORS, "errors", target)

	@botlogs.command("test", usage="botlogs test [guilds|errors|all]")
	async def botlogs_test(self, ctx, which: str = "all"):
		"""Send a test embed to the configured log channel(s)."""

		if not await self._owner_only(ctx):
			return
		which = (which or "all").lower()
		if which not in {"guilds", "errors", "all"}:
			return await ctx.send(f"Usage: `{ctx.prefix}botlogs test [guilds|errors|all]`")

		targets = []
		if which in {"guilds", "all"}:
			targets.append((SETTING_GUILDS, "Guild join/leave log"))
		if which in {"errors", "all"}:
			targets.append((SETTING_ERRORS, "Bot error log"))

		lines = []
		for key, label in targets:
			channel_id = await self.get_setting(key)
			if not channel_id:
				lines.append(f"**{label}:** Not set.")
				continue
			channel = await self.resolve_channel(channel_id)
			if channel is None:
				lines.append(f"**{label}:** <#{channel_id}> (`{channel_id}`) could not be found.")
				continue
			embed = discord.Embed(
				colour=TEST_COLOUR,
				title=f"Pulse test: {label}",
				description=f"Test message requested by {ctx.author.mention}. Delivery works.",
				timestamp=datetime.now(timezone.utc),
			)
			try:
				await channel.send(embed=embed)
				lines.append(f"**{label}:** Sent to <#{channel_id}> (`{channel_id}`).")
			except Exception as exc:
				reason = self._scrub(f"{type(exc).__name__}: {exc}")
				lines.append(f"**{label}:** Failed to send to <#{channel_id}> (`{channel_id}`): {_clip(reason, 300)}")
		await ctx.send(
			embed=discord.Embed(colour=constants.EMBED_COLOUR, title="Bot logs test", description="\n".join(lines))
		)

	# ------------------------------------------------------------------
	# Guild join / leave logs
	# ------------------------------------------------------------------

	async def describe_owner(self, guild) -> str:
		owner_id = getattr(guild, "owner_id", None)
		owner = getattr(guild, "owner", None)
		if owner is None and owner_id:
			try:
				owner = self.bot.get_user(int(owner_id))
			except Exception:
				owner = None
		if owner is None and owner_id:
			try:
				owner = await self.bot.fetch_user(int(owner_id))
			except Exception:
				owner = None
		if owner is not None:
			name = getattr(owner, "name", None) or str(owner)
			return f"{name} ({owner.mention}) (`{owner.id}`)"
		if owner_id:
			return f"ID `{owner_id}`"
		return "Unknown"

	@staticmethod
	def _me_permissions(guild, channel=None):
		me = getattr(guild, "me", None)
		if me is None:
			return None
		try:
			if channel is not None:
				return channel.permissions_for(me)
			return me.guild_permissions
		except Exception:
			return None

	async def resolve_join_invite(self, guild) -> str:
		# (a) vanity URL
		try:
			vanity = getattr(guild, "vanity_url_code", None)
			if vanity:
				return f"https://discord.gg/{vanity}"
		except Exception:
			pass

		# (b) existing invites (needs Manage Server)
		perms = self._me_permissions(guild)
		if perms is not None and getattr(perms, "manage_guild", False):
			try:
				invites = await guild.invites()
				usable = [inv for inv in invites or [] if getattr(inv, "url", None) or getattr(inv, "code", None)]
				permanent = [
					inv for inv in usable if not getattr(inv, "max_age", 0) and not getattr(inv, "max_uses", 0)
				]
				chosen = (permanent or usable or [None])[0]
				if chosen is not None:
					return getattr(chosen, "url", None) or f"https://discord.gg/{chosen.code}"
			except Exception:
				pass

		# (c) create a permanent invite
		candidates = []
		system_channel = getattr(guild, "system_channel", None)
		if system_channel is not None:
			candidates.append(system_channel)
		candidates.extend(list(getattr(guild, "text_channels", None) or []))
		seen = set()
		for channel in candidates:
			cid = getattr(channel, "id", None)
			if cid in seen:
				continue
			seen.add(cid)
			cperms = self._me_permissions(guild, channel)
			if cperms is None or not getattr(cperms, "create_instant_invite", False):
				continue
			try:
				invite = await channel.create_invite(max_age=0, max_uses=0, reason="Pulse guild join log")
				url = getattr(invite, "url", None) or (
					f"https://discord.gg/{invite.code}" if getattr(invite, "code", None) else None
				)
				if url:
					return url
			except Exception:
				continue

		# (d) fallback
		return UNAVAILABLE_JOIN

	async def build_guild_embed(self, guild, *, joined: bool, invite: str) -> discord.Embed:
		embed = discord.Embed(
			colour=JOIN_COLOUR if joined else LEAVE_COLOUR,
			title="Joined a server" if joined else "Left a server",
			timestamp=datetime.now(timezone.utc),
		)
		embed.add_field(name="Server Name", value=_clip(getattr(guild, "name", None) or "Unknown"), inline=True)
		embed.add_field(name="Server ID", value=str(getattr(guild, "id", "Unknown")), inline=True)
		try:
			owner = await self.describe_owner(guild)
		except Exception:
			owner = "Unknown"
		embed.add_field(name="Server Owner", value=_clip(owner), inline=False)
		embed.add_field(name="Server Invite Link", value=_clip(invite), inline=False)
		count = getattr(guild, "member_count", None)
		embed.add_field(name="Members", value=f"{count:,}" if isinstance(count, int) else "Unknown", inline=True)
		icon = getattr(guild, "icon", None)
		if icon is not None:
			try:
				embed.set_thumbnail(url=icon.url)
			except Exception:
				pass
		if joined:
			total = len(getattr(self.bot, "guilds", None) or [])
			embed.set_footer(text=f"Pulse is now in {total} server{'s' if total != 1 else ''}")
		return embed

	async def _send_guild_log(self, embed) -> bool:
		channel_id = await self.get_setting(SETTING_GUILDS)
		if not channel_id:
			return False
		channel = await self.resolve_channel(channel_id)
		if channel is None:
			log.warning("Bot logs: guild log channel %s is not available.", channel_id)
			return False
		await channel.send(embed=embed)
		return True

	@commands.Cog.listener()
	async def on_guild_join(self, guild):
		invite = UNAVAILABLE_JOIN
		try:
			invite = await self.resolve_join_invite(guild)
		except Exception:
			log.debug("Bot logs: invite lookup failed.", exc_info=True)
		try:
			await self.cache_invite(guild.id, invite, getattr(guild, "name", None))
		except Exception:
			log.debug("Bot logs: invite cache failed.", exc_info=True)
		try:
			if await self.get_setting(SETTING_GUILDS):
				await self._send_guild_log(await self.build_guild_embed(guild, joined=True, invite=invite))
		except Exception:
			log.warning("Bot logs: could not send guild join log.", exc_info=True)

	@commands.Cog.listener()
	async def on_guild_remove(self, guild):
		try:
			invite = None
			try:
				vanity = getattr(guild, "vanity_url_code", None)
				if vanity:
					invite = f"https://discord.gg/{vanity}"
			except Exception:
				invite = None
			if not invite:
				invite = await self.cached_invite(guild.id)
			if not invite:
				invite = UNAVAILABLE_LEAVE
			if await self.get_setting(SETTING_GUILDS):
				await self._send_guild_log(await self.build_guild_embed(guild, joined=False, invite=invite))
		except Exception:
			log.warning("Bot logs: could not send guild leave log.", exc_info=True)

	# ------------------------------------------------------------------
	# Error logs
	# ------------------------------------------------------------------

	def _secrets(self):
		try:
			return owner_eval.collect_secrets(self.bot)
		except Exception:
			return []

	def _scrub(self, text) -> str:
		return owner_eval.redact(text, self._secrets())

	def _allow_error_log(self, signature: str) -> bool:
		now = time.monotonic()
		self._recent_errors = {k: t for k, t in self._recent_errors.items() if now - t < DEDUPE_WINDOW_SECONDS}
		self._sent_times = [t for t in self._sent_times if now - t < RATE_WINDOW_SECONDS]
		if signature in self._recent_errors:
			return False
		if len(self._sent_times) >= MAX_LOGS_PER_WINDOW:
			return False
		self._recent_errors[signature] = now
		self._sent_times.append(now)
		return True

	async def _deliver_error_log(self, embed, file_body: str | None, signature: str) -> bool:
		if self._sending_error_log:
			return False
		channel_id = await self.get_setting(SETTING_ERRORS)
		if not channel_id:
			return False
		if not self._allow_error_log(signature):
			return False
		self._sending_error_log = True
		try:
			channel = await self.resolve_channel(channel_id)
			if channel is None:
				return False
			if file_body is not None:
				file = discord.File(io.BytesIO(file_body.encode("utf-8")), filename="traceback.txt")
				await channel.send(embed=embed, file=file)
			else:
				await channel.send(embed=embed)
			return True
		except Exception as exc:
			log.warning("Bot logs: could not deliver error log (%s).", type(exc).__name__)
			return False
		finally:
			self._sending_error_log = False

	def build_error_embed(self, *, source_label: str, source_value: str, guild, user, channel, exc: BaseException):
		tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
		tb = self._scrub(tb).rstrip()
		summary = self._scrub(f"{type(exc).__name__}: {exc}")

		if guild is not None:
			guild_text = f"{getattr(guild, 'name', 'Unknown')} (`{getattr(guild, 'id', '?')}`)"
		else:
			guild_text = "DM"
		if user is not None:
			user_text = f"{getattr(user, 'name', None) or user} ({getattr(user, 'mention', '')}) (`{getattr(user, 'id', '?')}`)"
		else:
			user_text = "Unknown"

		embed = discord.Embed(colour=ERROR_COLOUR, title="Pulse error", timestamp=datetime.now(timezone.utc))
		embed.add_field(name=source_label, value=_clip(self._scrub(source_value)), inline=True)
		embed.add_field(name="Guild", value=_clip(self._scrub(guild_text)), inline=True)
		embed.add_field(name="User", value=_clip(self._scrub(user_text)), inline=True)
		embed.add_field(name="Channel", value=_clip(_channel_label(channel)), inline=True)
		embed.add_field(
			name="Error", value=_clip(f"```\n{owner_eval.escape_code_block(summary)}\n```"), inline=False
		)

		file_body = None
		if len(tb) <= INLINE_TRACEBACK_LIMIT:
			embed.add_field(
				name="Traceback", value=f"```py\n{owner_eval.escape_code_block(tb)}\n```"[:FIELD_LIMIT], inline=False
			)
		else:
			file_body = tb
			tail = tb[-600:]
			embed.add_field(
				name="Traceback",
				value=(
					f"Traceback is {len(tb):,} characters; full text attached as `traceback.txt`.\n"
					f"```py\n{owner_eval.escape_code_block(tail)}\n```"
				)[:FIELD_LIMIT],
				inline=False,
			)
		signature = f"{source_value}|{type(exc).__name__}|{summary}|{tb[-300:]}"
		return embed, file_body, signature

	@commands.Cog.listener()
	async def on_command_error(self, ctx, error):
		try:
			if is_routine_command_error(error):
				return
			if not await self.get_setting(SETTING_ERRORS):
				return
			exc = error
			if isinstance(error, commands.CommandInvokeError) and getattr(error, "original", None) is not None:
				exc = error.original
			command = getattr(ctx, "command", None)
			command_text = (
				f"{getattr(ctx, 'prefix', '') or ''}{command.qualified_name}" if command is not None else "Unknown"
			)
			embed, file_body, signature = self.build_error_embed(
				source_label="Command",
				source_value=command_text,
				guild=getattr(ctx, "guild", None),
				user=getattr(ctx, "author", None),
				channel=getattr(ctx, "channel", None),
				exc=exc,
			)
			await self._deliver_error_log(embed, file_body, signature)
		except Exception:
			# Never let error logging raise (it would be reported as another error).
			pass

	async def log_event_error(self, event_method, exc, args=(), kwargs=None):
		try:
			if not await self.get_setting(SETTING_ERRORS):
				return
			guild = user = channel = None
			for item in list(args or ()) + list((kwargs or {}).values()):
				if isinstance(item, discord.Message):
					user = user or item.author
					channel = item.channel
					guild = guild or item.guild
					continue
				if guild is None and isinstance(item, discord.Guild):
					guild = item
				if user is None and isinstance(item, (discord.Member, discord.User)):
					user = item
				if (
					channel is None
					and isinstance(item, discord.abc.GuildChannel)
				):
					channel = item
				inner_guild = getattr(item, "guild", None)
				if guild is None and isinstance(inner_guild, discord.Guild):
					guild = inner_guild
			embed, file_body, signature = self.build_error_embed(
				source_label="Event",
				source_value=str(event_method),
				guild=guild,
				user=user,
				channel=channel,
				exc=exc,
			)
			await self._deliver_error_log(embed, file_body, signature)
		except Exception:
			pass


async def setup(bot):
	await bot.add_cog(Plugin(bot))
