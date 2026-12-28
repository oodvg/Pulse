"""Member report system.

Members report a user or a message with -report (or by replying to a message
with -report <reason>). Pulse posts a report embed in the staff queue channel
(reports.channel) with persistent Claim / Resolve / Dismiss buttons. Buttons
use discord.ui.DynamicItem with the report id in the custom_id, so every
existing report keeps working after a restart. Staff review the queue with
-reports and -reportinfo.
"""

from __future__ import annotations

import logging
import re
import time

import discord
from discord.ext import commands

import core.constants as constants
from ext.state import access_control

log = logging.getLogger("pulse:bot")

# Same advisory lock key as plugins/postgres.py and web/ext/schema.py.
SCHEMA_LOCK_KEY = 7_265_873_001

MAX_REASON = 1000
MAX_NOTE = 500
MAX_EXCERPT = 400
LIST_LIMIT = 15
STAFF_LEVEL = 90
DEFAULT_COOLDOWN = 60
NOTICE_DELETE_AFTER = 10

STATUS_OPEN = "open"
STATUS_CLAIMED = "claimed"
STATUS_RESOLVED = "resolved"
STATUS_DISMISSED = "dismissed"
STATUSES = (STATUS_OPEN, STATUS_CLAIMED, STATUS_RESOLVED, STATUS_DISMISSED)
CLOSED_STATUSES = (STATUS_RESOLVED, STATUS_DISMISSED)

STATUS_LABELS = {
	STATUS_OPEN: "Open",
	STATUS_CLAIMED: "Claimed",
	STATUS_RESOLVED: "Resolved",
	STATUS_DISMISSED: "Dismissed",
}

STATUS_BADGES = {
	STATUS_OPEN: "\U0001f7e0 Open",
	STATUS_CLAIMED: "\U0001f535 Claimed",
	STATUS_RESOLVED: "\u2705 Resolved",
	STATUS_DISMISSED: "\u26aa Dismissed",
}

STATUS_COLOURS = {
	STATUS_OPEN: discord.Colour.orange(),
	STATUS_CLAIMED: discord.Colour(constants.EMBED_COLOUR),
	STATUS_RESOLVED: discord.Colour.green(),
	STATUS_DISMISSED: discord.Colour.light_grey(),
}

CLAIM_ID = "pulse:report:claim"
RESOLVE_ID = "pulse:report:resolve"
DISMISS_ID = "pulse:report:dismiss"

MESSAGE_LINK_RE = re.compile(
	r"^<?https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(\d+|@me)/(\d+)/(\d+)/?>?$"
)
USER_MENTION_RE = re.compile(r"^<@!?(\d+)>$")
USER_ID_RE = re.compile(r"^\d{15,22}$")

SCHEMA_STATEMENTS = (
	"""CREATE TABLE IF NOT EXISTS reports (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT,
		channel_id BIGINT,
		queue_channel_id BIGINT,
		queue_message_id BIGINT,
		reporter_id BIGINT,
		target_id BIGINT,
		target_message_id BIGINT,
		target_message_url TEXT,
		target_message_excerpt TEXT,
		reason TEXT,
		status TEXT DEFAULT 'open',
		claimed_by BIGINT,
		resolved_by BIGINT,
		staff_note TEXT,
		created_at TIMESTAMPTZ DEFAULT NOW(),
		updated_at TIMESTAMPTZ DEFAULT NOW()
	);""",
	"""CREATE INDEX IF NOT EXISTS reports_guild_status
		ON reports (guild_id, status, id);""",
	"""CREATE INDEX IF NOT EXISTS reports_guild_reporter
		ON reports (guild_id, reporter_id);""",
)


def _as_bool(value, default):
	if value is None:
		return default
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)


def _as_int(value, default=None):
	if value is None or isinstance(value, bool):
		return default
	try:
		return int(value)
	except (TypeError, ValueError):
		return default


def _id_list(values):
	result = []
	if values is None:
		return result
	if isinstance(values, (int, str)):
		values = [values]
	try:
		iterator = list(values)
	except TypeError:
		return result
	for value in iterator:
		parsed = _as_int(value)
		if parsed is not None and parsed not in result:
			result.append(parsed)
	return result


class ReportSettings:
	def __init__(self, config):
		raw = (config or {}).get("reports") or {}
		if not isinstance(raw, dict):
			raw = {}
		self.channel = _as_int(raw.get("channel"))
		self.staff_roles = _id_list(raw.get("staff_roles"))
		self.ping_staff = _as_bool(raw.get("ping_staff"), False)
		self.dm_reporter = _as_bool(raw.get("dm_reporter"), True)
		self.delete_command = _as_bool(raw.get("delete_command"), True)
		cooldown = _as_int(raw.get("cooldown_seconds"), DEFAULT_COOLDOWN)
		self.cooldown_seconds = max(0, DEFAULT_COOLDOWN if cooldown is None else cooldown)
		self.enabled = _as_bool(raw.get("enabled"), True) and self.channel is not None

	@classmethod
	async def new(cls, bot, guild):
		return cls(await bot.get_config(guild))


def parse_message_link(token):
	"""Return (guild_id, channel_id, message_id) for a Discord message link."""

	match = MESSAGE_LINK_RE.match((token or "").strip())
	if not match or match.group(1) == "@me":
		return None
	return int(match.group(1)), int(match.group(2)), int(match.group(3))


def parse_user_token(token):
	token = (token or "").strip()
	match = USER_MENTION_RE.match(token)
	if match:
		return int(match.group(1))
	if USER_ID_RE.match(token):
		return int(token)
	return None


def looks_like_link(token):
	return "discord" in (token or "").lower() and "/channels/" in (token or "")


def build_excerpt(message) -> str:
	"""Short, safe quote of a reported message, noting attachments."""

	text = (getattr(message, "content", "") or "").strip()
	text = text.replace("\u200b", "")
	attachments = list(getattr(message, "attachments", None) or [])
	if len(text) > MAX_EXCERPT:
		text = text[: MAX_EXCERPT - 1].rstrip() + "\u2026"
	parts = []
	if text:
		parts.append(text)
	if attachments:
		count = len(attachments)
		parts.append(f"[{count} attachment{'s' if count != 1 else ''}]")
	if not parts:
		embeds = list(getattr(message, "embeds", None) or [])
		parts.append("[embed]" if embeds else "[no text content]")
	return " ".join(parts)


def quote(text) -> str:
	lines = (text or "").splitlines() or [""]
	return "\n".join("> " + line for line in lines)[:1024]


def access_level(member, config) -> int:
	"""Highest access_control level of the member's roles (administrators = 100)."""

	perms = getattr(member, "guild_permissions", None)
	if perms is not None and getattr(perms, "administrator", False):
		return 100
	levels = (config or {}).get("access_control") or {}
	if not isinstance(levels, dict):
		return 0
	role_ids = {getattr(role, "id", role) for role in getattr(member, "roles", []) or []}
	best = 0
	for key, options in levels.items():
		if not isinstance(options, dict):
			continue
		level = _as_int(options.get("level"), 0) or 0
		if isinstance(key, str) and key.lower() in ("everyone", "@everyone"):
			best = max(best, level)
			continue
		parsed = _as_int(key)
		if parsed is not None and parsed in role_ids:
			best = max(best, level)
	return best


def can_manage_reports(member, settings: ReportSettings, config, *, guild=None, bot_owner=False) -> bool:
	if bot_owner:
		return True
	if guild is not None and getattr(guild, "owner_id", None) == getattr(member, "id", None):
		return True
	perms = getattr(member, "guild_permissions", None)
	if perms is not None and (
		getattr(perms, "administrator", False)
		or getattr(perms, "manage_guild", False)
		or getattr(perms, "manage_messages", False)
	):
		return True
	if access_level(member, config) >= STAFF_LEVEL:
		return True
	staff = set(settings.staff_roles or [])
	return any(getattr(role, "id", role) in staff for role in getattr(member, "roles", []) or [])


def _user_text(user, user_id) -> str:
	if user is not None:
		return f"{user.mention} ({getattr(user, 'id', user_id)})"
	return f"<@{user_id}> ({user_id})"


def build_report_embed(row, *, reporter=None, target=None, claimed_by=None, resolved_by=None):
	status = row["status"] if row["status"] in STATUSES else STATUS_OPEN
	embed = discord.Embed(
		title=f"Report #{row['id']} \u2014 {STATUS_LABELS[status]}",
		colour=STATUS_COLOURS[status],
	)
	embed.add_field(name="Reporter", value=_user_text(reporter, row["reporter_id"]), inline=True)
	embed.add_field(name="Reported User", value=_user_text(target, row["target_id"]), inline=True)
	channel_id = row["channel_id"]
	embed.add_field(name="Channel", value=f"<#{channel_id}>" if channel_id else "Unknown", inline=True)
	embed.add_field(name="Reason", value=(row["reason"] or "No reason given")[:1024], inline=False)
	if row["target_message_url"]:
		excerpt = row["target_message_excerpt"] or "[no text content]"
		value = quote(excerpt) + f"\n[Jump to Message]({row['target_message_url']})"
		embed.add_field(name="Quoted Message", value=value[:1024], inline=False)
	if row["claimed_by"] and status != STATUS_OPEN:
		who = claimed_by.mention if claimed_by is not None else f"<@{row['claimed_by']}>"
		embed.add_field(name="Claimed by", value=who, inline=True)
	if status in CLOSED_STATUSES and row["resolved_by"]:
		who = resolved_by.mention if resolved_by is not None else f"<@{row['resolved_by']}>"
		embed.add_field(name=f"{STATUS_LABELS[status]} by", value=who, inline=True)
	if row["staff_note"]:
		embed.add_field(name="Staff note", value=row["staff_note"][:1024], inline=False)
	created = row["created_at"] if "created_at" in row.keys() else None
	if created is not None:
		try:
			embed.timestamp = created
		except (TypeError, ValueError):
			pass
	embed.set_footer(text=f"Report #{row['id']} \u2022 {STATUS_BADGES[status]}")
	return embed


def _button(cls, report_id, label, style, emoji, prefix, *, disabled=False):
	return cls(
		discord.ui.Button(label=label, style=style, emoji=emoji, custom_id=f"{prefix}:{report_id}", disabled=disabled),
		report_id,
	)


class _ReportItem:
	def __init__(self, button, report_id: int):
		super().__init__(button)
		self.report_id = int(report_id)

	@classmethod
	async def from_custom_id(cls, interaction, item, match, /):
		return cls(item, int(match["rid"]))

	async def cog(self, interaction):
		cog = interaction.client.get_cog("Reports")
		if cog is None:
			await interaction.response.send_message("Reports are unavailable right now.", ephemeral=True)
		return cog


class ClaimButton(_ReportItem, discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:report:claim:(?P<rid>[0-9]+)"):
	async def callback(self, interaction: discord.Interaction):
		cog = await self.cog(interaction)
		if cog is not None:
			await cog.handle_claim(interaction, self.report_id)


class ResolveButton(_ReportItem, discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:report:resolve:(?P<rid>[0-9]+)"):
	async def callback(self, interaction: discord.Interaction):
		cog = await self.cog(interaction)
		if cog is not None:
			await cog.handle_close_button(interaction, self.report_id, STATUS_RESOLVED)


class DismissButton(_ReportItem, discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:report:dismiss:(?P<rid>[0-9]+)"):
	async def callback(self, interaction: discord.Interaction):
		cog = await self.cog(interaction)
		if cog is not None:
			await cog.handle_close_button(interaction, self.report_id, STATUS_DISMISSED)


DYNAMIC_ITEMS = (ClaimButton, ResolveButton, DismissButton)


def report_view(report_id: int, status: str = STATUS_OPEN) -> discord.ui.View:
	view = discord.ui.View(timeout=None)
	closed = status in CLOSED_STATUSES
	claimed = status == STATUS_CLAIMED
	view.add_item(_button(
		ClaimButton, report_id, "Unclaim" if claimed else "Claim",
		discord.ButtonStyle.secondary if claimed else discord.ButtonStyle.primary,
		"\U0001f64b", CLAIM_ID, disabled=closed,
	))
	view.add_item(_button(ResolveButton, report_id, "Resolve", discord.ButtonStyle.success, "\u2705", RESOLVE_ID, disabled=closed))
	view.add_item(_button(DismissButton, report_id, "Dismiss", discord.ButtonStyle.secondary, "\U0001f5d1\ufe0f", DISMISS_ID, disabled=closed))
	return view


class StaffNoteModal(discord.ui.Modal):
	def __init__(self, cog, report_id: int, status: str):
		super().__init__(title=f"{STATUS_LABELS[status]} report #{report_id}"[:45], timeout=300)
		self.cog = cog
		self.report_id = report_id
		self.status = status
		self.note = discord.ui.TextInput(
			label="Staff note (optional)",
			style=discord.TextStyle.paragraph,
			required=False,
			max_length=MAX_NOTE,
			placeholder="Shown on the report and included in the reporter's DM.",
		)
		self.add_item(self.note)

	async def on_submit(self, interaction: discord.Interaction):
		note = (self.note.value or "").strip() or None
		await self.cog.apply_close(interaction, self.report_id, self.status, note)


class Plugin(commands.Cog, name="Reports"):
	"""Report members or messages to staff, and let staff claim, resolve or dismiss reports."""

	def __init__(self, bot):
		self.bot = bot
		self._schema_ready = False
		self._cooldowns: dict[tuple[int, int], float] = {}

	async def cog_load(self):
		self.bot.add_dynamic_items(*DYNAMIC_ITEMS)
		if getattr(self.bot, "postgres", None) is not None:
			try:
				await self.ensure_schema()
			except Exception:
				log.warning("Could not create the reports table at startup; will retry on first use.", exc_info=True)

	async def cog_unload(self):
		self.bot.remove_dynamic_items(*DYNAMIC_ITEMS)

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

	async def settings_for(self, guild) -> ReportSettings:
		return await ReportSettings.new(self.bot, guild)

	async def _is_staff(self, member, guild) -> bool:
		config = await self.bot.get_config(guild) or {}
		settings = ReportSettings(config)
		bot_owner = False
		try:
			bot_owner = await self.bot.is_global_admin(member)
		except Exception:
			bot_owner = False
		return can_manage_reports(member, settings, config, guild=guild, bot_owner=bot_owner)

	def _resolve_user(self, guild, user_id):
		if user_id is None:
			return None
		member = guild.get_member(int(user_id)) if guild is not None else None
		return member or self.bot.get_user(int(user_id))

	async def _embed_for(self, row, guild):
		return build_report_embed(
			row,
			reporter=self._resolve_user(guild, row["reporter_id"]),
			target=self._resolve_user(guild, row["target_id"]),
			claimed_by=self._resolve_user(guild, row["claimed_by"]) if row["claimed_by"] else None,
			resolved_by=self._resolve_user(guild, row["resolved_by"]) if row["resolved_by"] else None,
		)

	def _get_channel(self, guild, channel_id):
		if channel_id is None:
			return None
		channel = guild.get_channel(int(channel_id)) if guild is not None else None
		if channel is None and guild is not None and hasattr(guild, "get_thread"):
			channel = guild.get_thread(int(channel_id))
		if channel is None:
			channel = self.bot.get_channel(int(channel_id))
		return channel

	# ------------------------------------------------------------- cooldowns

	def cooldown_remaining(self, guild_id, user_id, seconds, now=None) -> float:
		if seconds <= 0:
			return 0.0
		now = time.monotonic() if now is None else now
		last = self._cooldowns.get((int(guild_id), int(user_id)))
		if last is None:
			return 0.0
		return max(0.0, seconds - (now - last))

	def mark_cooldown(self, guild_id, user_id, now=None):
		self._cooldowns[(int(guild_id), int(user_id))] = time.monotonic() if now is None else now

	# ------------------------------------------------------------ interactions

	async def handle_claim(self, interaction: discord.Interaction, report_id: int):
		guild = interaction.guild
		if guild is None:
			return await interaction.response.send_message("Reports only work inside a server.", ephemeral=True)
		if not await self._is_staff(interaction.user, guild):
			return await interaction.response.send_message("Only report staff can claim reports.", ephemeral=True)
		if getattr(self.bot, "postgres", None) is None:
			return await interaction.response.send_message("Reports are unavailable because the database is not connected.", ephemeral=True)
		await interaction.response.defer()
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			async with con.transaction():
				row = await con.fetchrow(
					"SELECT * FROM reports WHERE id = $1 AND guild_id = $2 FOR UPDATE;", report_id, guild.id,
				)
				if row is None:
					return await interaction.followup.send("That report no longer exists.", ephemeral=True)
				if row["status"] in CLOSED_STATUSES:
					return await interaction.followup.send(
						f"Report #{report_id} is already {STATUS_LABELS[row['status']].lower()}.", ephemeral=True,
					)
				if row["status"] == STATUS_CLAIMED:
					if row["claimed_by"] and int(row["claimed_by"]) != int(interaction.user.id):
						return await interaction.followup.send(
							f"Report #{report_id} is already claimed by <@{row['claimed_by']}>.", ephemeral=True,
						)
					row = await con.fetchrow(
						"""UPDATE reports SET status = 'open', claimed_by = NULL, updated_at = NOW()
						   WHERE id = $1 RETURNING *;""",
						report_id,
					)
					text = f"You unclaimed report #{report_id}."
				else:
					row = await con.fetchrow(
						"""UPDATE reports SET status = 'claimed', claimed_by = $2, updated_at = NOW()
						   WHERE id = $1 RETURNING *;""",
						report_id, interaction.user.id,
					)
					text = f"You claimed report #{report_id}."

		await self._refresh_message(guild, row, interaction.message)
		await interaction.followup.send(text, ephemeral=True)

	async def handle_close_button(self, interaction: discord.Interaction, report_id: int, status: str):
		guild = interaction.guild
		if guild is None:
			return await interaction.response.send_message("Reports only work inside a server.", ephemeral=True)
		if not await self._is_staff(interaction.user, guild):
			return await interaction.response.send_message("Only report staff can resolve or dismiss reports.", ephemeral=True)
		if getattr(self.bot, "postgres", None) is None:
			return await interaction.response.send_message("Reports are unavailable because the database is not connected.", ephemeral=True)
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow("SELECT status FROM reports WHERE id = $1 AND guild_id = $2;", report_id, guild.id)
		if row is None:
			return await interaction.response.send_message("That report no longer exists.", ephemeral=True)
		if row["status"] in CLOSED_STATUSES:
			return await interaction.response.send_message(
				f"Report #{report_id} is already {STATUS_LABELS[row['status']].lower()}.", ephemeral=True,
			)
		await interaction.response.send_modal(StaffNoteModal(self, report_id, status))

	async def apply_close(self, interaction: discord.Interaction, report_id: int, status: str, note):
		"""Called when staff submit the note modal for Resolve / Dismiss."""

		guild = interaction.guild
		respond = interaction.response.send_message if not interaction.response.is_done() else interaction.followup.send
		if guild is None:
			return await respond("Reports only work inside a server.", ephemeral=True)
		if not await self._is_staff(interaction.user, guild):
			return await respond("Only report staff can resolve or dismiss reports.", ephemeral=True)
		if getattr(self.bot, "postgres", None) is None:
			return await respond("Reports are unavailable because the database is not connected.", ephemeral=True)
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			async with con.transaction():
				current = await con.fetchrow(
					"SELECT * FROM reports WHERE id = $1 AND guild_id = $2 FOR UPDATE;", report_id, guild.id,
				)
				if current is None:
					return await respond(f"Report #{report_id} was not found in this server.", ephemeral=True)
				if current["status"] in CLOSED_STATUSES:
					return await respond(
						f"Report #{report_id} is already {STATUS_LABELS[current['status']].lower()}.", ephemeral=True,
					)
				row = await con.fetchrow(
					"""UPDATE reports SET status = $2, resolved_by = $3, staff_note = $4,
					       claimed_by = COALESCE(claimed_by, $3), updated_at = NOW()
					   WHERE id = $1 RETURNING *;""",
					report_id, status, interaction.user.id, note,
				)

		updated = await self._refresh_message(guild, row)
		settings = await self.settings_for(guild)
		notes = [] if updated else ["I couldn't update the report message."]
		if settings.dm_reporter and int(row["reporter_id"]) != int(interaction.user.id):
			if not await self._dm_reporter(guild, row):
				notes.append("I couldn't DM the reporter.")
		suffix = (" " + " ".join(notes)) if notes else ""
		await respond(f"Report #{report_id} is now **{STATUS_LABELS[status]}**.{suffix}", ephemeral=True)

	async def _refresh_message(self, guild, row, message=None) -> bool:
		embed = await self._embed_for(row, guild)
		view = report_view(int(row["id"]), row["status"])
		if message is not None and (not row["queue_message_id"] or int(getattr(message, "id", 0)) == int(row["queue_message_id"])):
			try:
				await message.edit(embed=embed, view=view)
				return True
			except discord.HTTPException:
				log.debug("Could not edit report #%s from the interaction.", row["id"], exc_info=True)
		if not row["queue_channel_id"] or not row["queue_message_id"]:
			return False
		channel = self._get_channel(guild, row["queue_channel_id"])
		if channel is None or not hasattr(channel, "fetch_message"):
			return False
		try:
			fetched = await channel.fetch_message(int(row["queue_message_id"]))
			await fetched.edit(embed=embed, view=view)
			return True
		except discord.HTTPException:
			log.debug("Could not refresh report #%s message.", row["id"], exc_info=True)
			return False

	async def _dm_reporter(self, guild, row) -> bool:
		reporter_id = int(row["reporter_id"])
		target = self._resolve_user(guild, reporter_id)
		if target is None:
			try:
				target = await self.bot.fetch_user(reporter_id)
			except discord.HTTPException:
				return False
		status = row["status"]
		embed = discord.Embed(
			title=f"Report #{row['id']} \u2014 {STATUS_LABELS.get(status, status)}",
			description=(
				f"Your report in **{guild.name}** was marked **{STATUS_LABELS.get(status, status).lower()}** by staff."
			),
			colour=STATUS_COLOURS.get(status, STATUS_COLOURS[STATUS_OPEN]),
		)
		embed.add_field(name="Reported user", value=f"<@{row['target_id']}>", inline=True)
		embed.add_field(name="Your reason", value=(row["reason"] or "No reason given")[:1024], inline=False)
		if row["staff_note"]:
			embed.add_field(name="Staff note", value=row["staff_note"][:1024], inline=False)
		try:
			await target.send(embed=embed)
			return True
		except discord.HTTPException:
			return False

	# ---------------------------------------------------------------- helpers

	async def _replied_message(self, message, guild):
		reference = getattr(message, "reference", None)
		if reference is None:
			return None, False
		ref_guild = getattr(reference, "guild_id", None)
		if ref_guild is not None and int(ref_guild) != int(guild.id):
			return None, True
		resolved = getattr(reference, "resolved", None)
		if isinstance(resolved, discord.Message) or (
			resolved is not None and hasattr(resolved, "author") and hasattr(resolved, "channel")
		):
			return resolved, True
		message_id = getattr(reference, "message_id", None)
		if message_id is None:
			return None, False
		channel = self._get_channel(guild, getattr(reference, "channel_id", None) or getattr(message.channel, "id", None))
		if channel is None or not hasattr(channel, "fetch_message"):
			return None, True
		try:
			return await channel.fetch_message(int(message_id)), True
		except discord.HTTPException:
			return None, True

	async def _fetch_linked_message(self, guild, channel_id, message_id):
		channel = self._get_channel(guild, channel_id)
		if channel is None or not hasattr(channel, "fetch_message"):
			return None
		try:
			return await channel.fetch_message(int(message_id))
		except discord.HTTPException:
			return None

	async def _delete_command_message(self, ctx) -> bool:
		message = getattr(ctx, "message", None)
		if message is None:
			return False
		me = getattr(ctx.guild, "me", None)
		try:
			perms = ctx.channel.permissions_for(me) if me is not None else None
		except Exception:
			perms = None
		if perms is not None and not getattr(perms, "manage_messages", False):
			return False
		try:
			await message.delete()
			return True
		except (discord.Forbidden, discord.NotFound, discord.HTTPException):
			return False

	async def _confirm(self, ctx, text, *, private: bool):
		"""Confirm a report. Private confirmations go by DM, or a short auto-deleting notice."""

		if private:
			try:
				await ctx.author.send(text)
				return
			except discord.HTTPException:
				pass
			try:
				await ctx.send(f"{ctx.author.mention} {text}", delete_after=NOTICE_DELETE_AFTER)
			except discord.HTTPException:
				pass
			return
		await ctx.success(text)

	# ---------------------------------------------------------------- commands

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command("report", usage="report <@member|user_id|message_link> <reason>", aliases=["rep"])
	async def report(self, ctx, target: str = "", *, reason: str = ""):
		"""Report a member or a message to the staff. You can also reply to a message with -report <reason>."""

		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Reports are unavailable because the database is not connected.")
		settings = await self.settings_for(ctx.guild)
		if not settings.enabled:
			return await ctx.error("Reports are not set up in this server: no staff report channel is configured.")

		usage = "Usage: " + chr(96) + "-report <@member|user_id|message_link> <reason>" + chr(96) + ", or reply to a message with " + chr(96) + "-report <reason>" + chr(96) + "."
		target = (target or "").strip()
		reason = (reason or "").strip()

		reported_message = None
		target_id = None
		link = parse_message_link(target) if target else None
		if link is not None:
			link_guild, link_channel, link_message = link
			if link_guild != int(ctx.guild.id):
				return await ctx.error("That message link is from another server.")
			reported_message = await self._fetch_linked_message(ctx.guild, link_channel, link_message)
			if reported_message is None:
				return await ctx.error("I couldn't find that message. Make sure the link is correct and I can read that channel.")
		elif target and looks_like_link(target):
			return await ctx.error("That doesn't look like a valid message link. " + usage)
		elif target and parse_user_token(target) is not None:
			target_id = parse_user_token(target)
		else:
			replied, was_reply = await self._replied_message(ctx.message, ctx.guild)
			full_reason = " ".join(part for part in (target, reason) if part).strip()
			if replied is not None:
				reported_message = replied
				reason = full_reason
			elif was_reply:
				return await ctx.error("I couldn't read the message you replied to.")
			elif not target:
				return await ctx.error(usage)
			else:
				return await ctx.error("I couldn't tell who you're reporting. " + usage)

		if reported_message is not None:
			author = reported_message.author
			target_id = int(author.id)

		if not reason:
			return await ctx.error("Please include a reason for the report. " + usage)
		if len(reason) > MAX_REASON:
			return await ctx.error(f"That reason is too long ({len(reason)}/{MAX_REASON} characters).")

		bot_id = getattr(getattr(self.bot, "user", None), "id", None)
		if int(target_id) == int(ctx.author.id):
			return await ctx.error("You can't report yourself.")
		if bot_id is not None and int(target_id) == int(bot_id):
			return await ctx.error("You can't report me.")

		remaining = self.cooldown_remaining(ctx.guild.id, ctx.author.id, settings.cooldown_seconds)
		if remaining > 0:
			return await ctx.error(f"Please wait {int(remaining) + 1}s before sending another report.")

		queue = self._get_channel(ctx.guild, settings.channel)
		if queue is None or not hasattr(queue, "send"):
			return await ctx.error("The configured staff report channel could not be found. Please tell a staff member.")
		me = ctx.guild.me
		if me is not None:
			perms = queue.permissions_for(me)
			if not (perms.send_messages and perms.embed_links):
				return await ctx.error("I can't post embeds in the staff report channel. Please tell a staff member.")

		message_id = message_url = excerpt = None
		report_channel_id = ctx.channel.id
		if reported_message is not None:
			message_id = int(reported_message.id)
			msg_channel_id = int(getattr(reported_message.channel, "id", ctx.channel.id))
			report_channel_id = msg_channel_id
			message_url = f"https://discord.com/channels/{ctx.guild.id}/{msg_channel_id}/{message_id}"
			excerpt = build_excerpt(reported_message)

		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			report_id = await con.fetchval(
				"""INSERT INTO reports (guild_id, channel_id, queue_channel_id, reporter_id, target_id,
				       target_message_id, target_message_url, target_message_excerpt, reason, status, created_at, updated_at)
				   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'open', NOW(), NOW()) RETURNING id;""",
				ctx.guild.id, report_channel_id, queue.id, ctx.author.id, int(target_id),
				message_id, message_url, excerpt, reason,
			)
			row = await con.fetchrow("SELECT * FROM reports WHERE id = $1;", report_id)

		embed = await self._embed_for(row, ctx.guild)
		content = None
		mentions = discord.AllowedMentions.none()
		if settings.ping_staff and settings.staff_roles:
			content = " ".join(f"<@&{rid}>" for rid in settings.staff_roles)
			mentions = discord.AllowedMentions(everyone=False, users=False, roles=True)
		try:
			posted = await queue.send(content=content, embed=embed, view=report_view(report_id), allowed_mentions=mentions)
		except discord.HTTPException:
			async with self.bot.postgres.acquire() as con:
				await con.execute("DELETE FROM reports WHERE id = $1;", report_id)
			return await ctx.error("I couldn't post your report in the staff report channel. Please tell a staff member.")

		async with self.bot.postgres.acquire() as con:
			await con.execute("UPDATE reports SET queue_message_id = $2 WHERE id = $1;", report_id, posted.id)
		self.mark_cooldown(ctx.guild.id, ctx.author.id)

		deleted = False
		if settings.delete_command:
			deleted = await self._delete_command_message(ctx)
		await self._confirm(
			ctx,
			f"Thanks, your report was sent to the staff as **Report #{report_id}**.",
			private=deleted,
		)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command("reports", usage="reports [open|claimed|resolved|dismissed|all]", aliases=["reportqueue"])
	async def reports(self, ctx, status: str = ""):
		"""Staff: list recent reports in this server."""

		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Reports are unavailable because the database is not connected.")
		if not await self._is_staff(ctx.author, ctx.guild):
			return await ctx.error("Only report staff can view the report queue.")
		status = (status or "").strip().lower()
		aliases = {"pending": "active", "active": "active", "": "active"}
		wanted = aliases.get(status, status)
		if wanted not in STATUSES + ("all", "active"):
			return await ctx.error("Usage: " + chr(96) + "-reports [open|claimed|resolved|dismissed|all]" + chr(96))

		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			if wanted == "all":
				rows = await con.fetch(
					"SELECT * FROM reports WHERE guild_id = $1 ORDER BY id DESC LIMIT $2;", ctx.guild.id, LIST_LIMIT,
				)
				total = await con.fetchval("SELECT COUNT(*) FROM reports WHERE guild_id = $1;", ctx.guild.id)
			elif wanted == "active":
				rows = await con.fetch(
					"SELECT * FROM reports WHERE guild_id = $1 AND status IN ('open', 'claimed') ORDER BY id DESC LIMIT $2;",
					ctx.guild.id, LIST_LIMIT,
				)
				total = await con.fetchval(
					"SELECT COUNT(*) FROM reports WHERE guild_id = $1 AND status IN ('open', 'claimed');", ctx.guild.id,
				)
			else:
				rows = await con.fetch(
					"SELECT * FROM reports WHERE guild_id = $1 AND status = $2 ORDER BY id DESC LIMIT $3;",
					ctx.guild.id, wanted, LIST_LIMIT,
				)
				total = await con.fetchval(
					"SELECT COUNT(*) FROM reports WHERE guild_id = $1 AND status = $2;", ctx.guild.id, wanted,
				)

		label = {"active": "Open & claimed", "all": "All"}.get(wanted, STATUS_LABELS.get(wanted, wanted))
		embed = discord.Embed(title=f"Reports \u2014 {label}", colour=constants.EMBED_COLOUR)
		if not rows:
			embed.description = "No reports found."
		else:
			lines = []
			for row in rows:
				badge = STATUS_BADGES.get(row["status"], row["status"])
				line = f"**#{row['id']}** {badge} \u2022 <@{row['target_id']}> \u2022 by <@{row['reporter_id']}>"
				if row["queue_channel_id"] and row["queue_message_id"]:
					line += f" \u2022 [Jump](https://discord.com/channels/{ctx.guild.id}/{row['queue_channel_id']}/{row['queue_message_id']})"
				lines.append(line)
			embed.description = "\n".join(lines)[:4096]
		embed.set_footer(text=f"Showing {len(rows)} of {int(total or 0)} \u2022 -reportinfo <id> for details")
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command("reportinfo", usage="reportinfo <id>", aliases=["repinfo"])
	async def reportinfo(self, ctx, report_id: str = ""):
		"""Staff: show the full details of one report."""

		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Reports are unavailable because the database is not connected.")
		if not await self._is_staff(ctx.author, ctx.guild):
			return await ctx.error("Only report staff can view report details.")
		parsed = _as_int((report_id or "").lstrip("#"))
		if parsed is None:
			return await ctx.error("Usage: " + chr(96) + "-reportinfo <id>" + chr(96))
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow("SELECT * FROM reports WHERE id = $1 AND guild_id = $2;", parsed, ctx.guild.id)
		if row is None:
			return await ctx.error(f"Report #{parsed} was not found in this server.")
		embed = await self._embed_for(row, ctx.guild)
		if row["queue_channel_id"] and row["queue_message_id"]:
			embed.add_field(
				name="Queue message",
				value=f"[Jump to report](https://discord.com/channels/{ctx.guild.id}/{row['queue_channel_id']}/{row['queue_message_id']})",
				inline=False,
			)
		await ctx.send(embed=embed)


async def setup(bot):
	await bot.add_cog(Plugin(bot))
