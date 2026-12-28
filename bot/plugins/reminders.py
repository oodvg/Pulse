"""Persistent personal reminders stored in Postgres.

-remindme <duration> <message> saves a reminder; a background loop checks for
due reminders every 15 seconds and delivers them by DM (or in the original
channel if DMs are closed). Because reminders live in Postgres they survive
restarts.

Reminders created by the old timer-based `-reminder create` command are still
delivered through the legacy on_reminder_expire listener.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks

import core.constants as constants
from ext.state import access_control

log = logging.getLogger("pulse:bot")

# Same advisory lock key as plugins/postgres.py and web/ext/schema.py.
SCHEMA_LOCK_KEY = 7_265_873_001

MIN_SECONDS = 10
MAX_SECONDS = 365 * 86400
MAX_ACTIVE_PER_USER = 25
MAX_MESSAGE = 1500
DELIVERY_BATCH = 50
LIST_LIMIT = 25

UNIT_SECONDS = {
	"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
	"m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
	"h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
	"d": 86400, "day": 86400, "days": 86400,
	"w": 604800, "wk": 604800, "wks": 604800, "week": 604800, "weeks": 604800,
}
_UNITS = "|".join(sorted(UNIT_SECONDS, key=len, reverse=True))
DURATION_PIECE = re.compile(rf"(\d+)\s*({_UNITS})(?![a-z])", re.IGNORECASE)
DURATION_TOKEN = re.compile(rf"^(?:\d+\s*(?:{_UNITS})(?![a-z]))+$", re.IGNORECASE)

SCHEMA_STATEMENTS = (
	"""CREATE TABLE IF NOT EXISTS reminders (
		id SERIAL PRIMARY KEY,
		user_id BIGINT NOT NULL,
		guild_id BIGINT,
		channel_id BIGINT,
		message TEXT NOT NULL,
		remind_at TIMESTAMPTZ NOT NULL,
		created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
		delivered BOOLEAN NOT NULL DEFAULT FALSE
	);""",
	"""CREATE INDEX IF NOT EXISTS reminders_due
		ON reminders (delivered, remind_at);""",
	"""CREATE INDEX IF NOT EXISTS reminders_user
		ON reminders (user_id, delivered);""",
)


def parse_duration(text: str) -> int | None:
	"""Seconds for a duration made only of pieces like 10m, 2h30m, 1d12h, 1w.

	Returns None when the text isn't a duration.
	"""

	compact = "".join((text or "").split()).lower()
	if not compact or not DURATION_TOKEN.match(compact):
		return None
	total = 0
	for value, unit in DURATION_PIECE.findall(compact):
		total += int(value) * UNIT_SECONDS[unit.lower()]
	return total


def split_duration(text: str) -> tuple[int | None, str]:
	"""Consume leading duration tokens (so `2h 30m message` works too)."""

	tokens = (text or "").split()
	seconds = 0
	index = 0
	while index < len(tokens):
		parsed = parse_duration(tokens[index])
		if parsed is not None:
			seconds += parsed
			index += 1
			continue
		# "15 minutes": a bare number followed by a unit word.
		if tokens[index].isdigit() and index + 1 < len(tokens):
			unit = UNIT_SECONDS.get(tokens[index + 1].lower().strip(",."))
			if unit is not None:
				seconds += int(tokens[index]) * unit
				index += 2
				continue
		break
	if index == 0:
		return None, (text or "").strip()
	return seconds, " ".join(tokens[index:]).strip()


def duration_error(seconds: int | None) -> str | None:
	if seconds is None:
		return "I couldn't read that duration. Try something like `10m`, `2h30m`, `1d`, `1w` or `45s`."
	if seconds < MIN_SECONDS:
		return f"Reminders must be at least {MIN_SECONDS} seconds from now."
	if seconds > MAX_SECONDS:
		return "Reminders can be at most 365 days from now."
	return None


def format_duration(seconds: int) -> str:
	seconds = int(seconds)
	parts = []
	for unit, size in (("week", 604800), ("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
		value, seconds = divmod(seconds, size)
		if value:
			parts.append(f"{value} {unit}{'s' if value != 1 else ''}")
	return ", ".join(parts) or "0 seconds"


def unix(value: datetime) -> int:
	if value.tzinfo is None:
		value = value.replace(tzinfo=timezone.utc)
	return int(value.timestamp())


_MARKDOWN = re.compile(r"([\\`*_~|>])")


def preview(text: str, limit: int = 80) -> str:
	text = " ".join((text or "").split())
	if len(text) > limit:
		text = text[: limit - 1] + "\u2026"
	return _MARKDOWN.sub(lambda m: "\\" + m.group(1), text)


def build_reminder_embed(row, *, fallback: bool = False) -> discord.Embed:
	embed = discord.Embed(
		title="\u23f0 Reminder",
		description=row["message"],
		colour=discord.Colour(constants.EMBED_COLOUR),
	)
	created = unix(row["created_at"])
	embed.add_field(name="Set", value=f"<t:{created}:R> (<t:{created}:f>)", inline=False)
	if row["guild_id"] and row["channel_id"]:
		embed.add_field(name="Created in", value=f"<#{row['channel_id']}>", inline=True)
	embed.set_footer(text=f"Reminder #{row['id']}" + (" \u00b7 sent here because I couldn't DM you" if fallback else ""))
	return embed


class Plugin(commands.Cog, name="Reminders"):
	"""Personal reminders that survive restarts."""

	def __init__(self, bot):
		self.bot = bot
		self._schema_ready = False

	async def cog_load(self):
		if constants.SKIP_EXTERNAL_SERVICES or getattr(self.bot, "postgres", None) is None:
			return
		try:
			await self.ensure_schema()
		except Exception:
			log.warning("Could not create the reminders table at startup; will retry later.", exc_info=True)
		self.delivery_loop.start()

	async def cog_unload(self):
		self.delivery_loop.cancel()

	async def ensure_schema(self):
		if self._schema_ready or getattr(self.bot, "postgres", None) is None:
			return
		async with self.bot.postgres.acquire() as con:
			await con.execute("SELECT pg_advisory_lock($1);", SCHEMA_LOCK_KEY)
			try:
				for statement in SCHEMA_STATEMENTS:
					await con.execute(statement)
			finally:
				await con.execute("SELECT pg_advisory_unlock($1);", SCHEMA_LOCK_KEY)
		self._schema_ready = True

	def _db_missing(self):
		return getattr(self.bot, "postgres", None) is None

	# ------------------------------------------------------------ delivery

	@tasks.loop(seconds=15)
	async def delivery_loop(self):
		try:
			await self.deliver_due()
		except Exception:
			log.warning("Reminder delivery check failed.", exc_info=True)

	@delivery_loop.before_loop
	async def _before_delivery(self):
		await self.bot.wait_until_ready()

	async def claim_due(self):
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			return await con.fetch(
				"""UPDATE reminders SET delivered = TRUE
				   WHERE id IN (
				       SELECT id FROM reminders
				       WHERE delivered = FALSE AND remind_at <= NOW()
				       ORDER BY remind_at
				       LIMIT $1
				       FOR UPDATE SKIP LOCKED
				   )
				   RETURNING *;""",
				DELIVERY_BATCH,
			)

	async def deliver_due(self) -> int:
		if self._db_missing():
			return 0
		rows = await self.claim_due()
		for row in rows:
			try:
				await self.deliver(row)
			except Exception:
				log.warning("Could not deliver reminder #%s.", row["id"], exc_info=True)
		return len(rows)

	async def _user(self, user_id):
		user = self.bot.get_user(int(user_id))
		if user is None:
			try:
				user = await self.bot.fetch_user(int(user_id))
			except discord.HTTPException:
				return None
		return user

	async def deliver(self, row) -> str:
		"""DM the user; fall back to the original channel. Returns where it went."""

		user = await self._user(row["user_id"])
		if user is not None:
			try:
				await user.send(embed=build_reminder_embed(row))
				return "dm"
			except discord.Forbidden:
				pass
			except discord.HTTPException:
				log.debug("DM failed for reminder #%s; trying the channel.", row["id"], exc_info=True)

		channel = self.bot.get_channel(int(row["channel_id"])) if row["channel_id"] else None
		if channel is None and row["channel_id"]:
			try:
				channel = await self.bot.fetch_channel(int(row["channel_id"]))
			except discord.HTTPException:
				channel = None
		if channel is not None and hasattr(channel, "send"):
			try:
				await channel.send(
					content=f"<@{row['user_id']}>",
					embed=build_reminder_embed(row, fallback=True),
					allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=int(row["user_id"]))]),
				)
				return "channel"
			except discord.HTTPException:
				log.debug("Channel fallback failed for reminder #%s.", row["id"], exc_info=True)
		log.info("Reminder #%s could not be delivered to user %s.", row["id"], row["user_id"])
		return "failed"

	# ---------------------------------------------------------------- commands

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command("remindme", usage="remindme <duration> <message>", aliases=["remind", "reminder", "rm"])
	async def remindme(self, ctx, *, args: str = ""):
		"""Set a reminder, e.g. -remindme 2h30m check the oven."""

		if self._db_missing():
			return await ctx.error("Reminders are unavailable because the database is not connected.")
		seconds, message = split_duration(args)
		problem = duration_error(seconds)
		if problem:
			return await ctx.error(problem + " Usage: `-remindme <duration> <message>`")
		if not message:
			return await ctx.error("What should I remind you about? Usage: `-remindme <duration> <message>`")
		if len(message) > MAX_MESSAGE:
			return await ctx.error(f"That reminder is too long ({len(message)}/{MAX_MESSAGE} characters).")

		await self.ensure_schema()
		now = datetime.now(timezone.utc)
		remind_at = now + timedelta(seconds=seconds)
		async with self.bot.postgres.acquire() as con:
			async with con.transaction():
				await con.execute("SELECT pg_advisory_xact_lock($1, $2);", 7265873002 % 2_147_483_647, int(ctx.author.id % 2_147_483_647))
				active = await con.fetchval(
					"SELECT COUNT(*) FROM reminders WHERE user_id = $1 AND delivered = FALSE;",
					ctx.author.id,
				)
				if int(active or 0) >= MAX_ACTIVE_PER_USER:
					return await ctx.error(
						f"You already have {MAX_ACTIVE_PER_USER} pending reminders. "
						"Cancel one with `-delreminder <id>` first."
					)
				reminder_id = await con.fetchval(
					"""INSERT INTO reminders (user_id, guild_id, channel_id, message, remind_at, created_at, delivered)
					   VALUES ($1, $2, $3, $4, $5, $6, FALSE) RETURNING id;""",
					ctx.author.id, ctx.guild.id, ctx.channel.id, message, remind_at, now,
				)

		ts = unix(remind_at)
		embed = discord.Embed(
			title=f"\u23f0 Reminder #{reminder_id} set",
			description=message,
			colour=discord.Colour(constants.EMBED_COLOUR),
		)
		embed.add_field(name="When", value=f"<t:{ts}:R> (<t:{ts}:F>)", inline=False)
		embed.set_footer(text="I'll DM you when it's time. Use -reminders to see your reminders.")
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command("reminders", usage="reminders", aliases=["myreminders"])
	async def reminders(self, ctx):
		"""List your pending reminders."""

		if self._db_missing():
			return await ctx.error("Reminders are unavailable because the database is not connected.")
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			rows = await con.fetch(
				"""SELECT id, message, remind_at FROM reminders
				   WHERE user_id = $1 AND delivered = FALSE
				   ORDER BY remind_at LIMIT $2;""",
				ctx.author.id, LIST_LIMIT + 1,
			)
		if not rows:
			return await ctx.error("You have no pending reminders. Set one with `-remindme <duration> <message>`.")
		extra = len(rows) > LIST_LIMIT
		lines = [f"**#{row['id']}** \u00b7 <t:{unix(row['remind_at'])}:R> \u00b7 {preview(row['message'])}" for row in rows[:LIST_LIMIT]]
		if extra:
			lines.append("\u2026and more.")
		embed = discord.Embed(
			title="Your reminders",
			description="\n".join(lines)[:4096],
			colour=discord.Colour(constants.EMBED_COLOUR),
		)
		embed.set_footer(text="Cancel one with -delreminder <id>")
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command("delreminder", usage="delreminder <id>", aliases=["cancelreminder", "rmdel"])
	async def delreminder(self, ctx, reminder_id: str = ""):
		"""Cancel one of your pending reminders (admins can cancel any in this server)."""

		if self._db_missing():
			return await ctx.error("Reminders are unavailable because the database is not connected.")
		try:
			parsed = int((reminder_id or "").lstrip("#"))
		except ValueError:
			return await ctx.error("Usage: `-delreminder <id>` (see `-reminders`).")
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow("SELECT * FROM reminders WHERE id = $1 AND delivered = FALSE;", parsed)
			if row is None:
				return await ctx.error(f"Reminder #{parsed} was not found or was already delivered.")
			own = int(row["user_id"]) == int(ctx.author.id)
			if not own:
				perms = ctx.author.guild_permissions
				is_admin = perms.administrator or ctx.guild.owner_id == ctx.author.id
				if not is_admin:
					try:
						is_admin = await self.bot.is_global_admin(ctx.author)
					except Exception:
						is_admin = False
				if not (is_admin and row["guild_id"] == ctx.guild.id):
					return await ctx.error(f"Reminder #{parsed} was not found or was already delivered.")
			deleted = await con.fetchrow(
				"DELETE FROM reminders WHERE id = $1 AND delivered = FALSE RETURNING id;", parsed
			)
		if deleted is None:
			return await ctx.error(f"Reminder #{parsed} was already delivered.")
		who = "" if own else f" (set by <@{row['user_id']}>)"
		await ctx.success(f"Cancelled reminder #{parsed}{who}.")

	# ------------------------------------------------- legacy timer reminders

	@commands.Cog.listener()
	async def on_reminder_expire(self, user_id, channel_id, content):
		"""Deliver reminders created by the old `-reminder create` timer command."""

		channel = self.bot.get_channel(channel_id)
		user = self.bot.get_user(user_id)

		async def send_dm():
			if user is None:
				return
			try:
				await user.send(f"Hey there, {user}, here's your reminder for:\n\n{content}")
			except discord.HTTPException:
				return

		if channel is None:
			await send_dm()
		else:
			try:
				mention = user.mention if user is not None else f"<@{user_id}>"
				await channel.send(f"Hey there, {mention}, here's your reminder for:\n\n{content}")
			except discord.HTTPException:
				await send_dm()


async def setup(bot):
	await bot.add_cog(Plugin(bot))
