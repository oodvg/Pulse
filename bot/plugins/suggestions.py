"""Suggestions board.

Members post suggestions with -suggest. Each suggestion is a blurple embed with
persistent Upvote / Downvote buttons and staff-only Approve / Consider / Deny
buttons (which ask for an optional reason in a modal). Buttons use
discord.ui.DynamicItem with the suggestion id in the custom_id, so every
existing suggestion keeps working after a restart.
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

import core.constants as constants
from ext.state import access_control
from ext.utils import utcnow

log = logging.getLogger("pulse:bot")

# Same advisory lock key as plugins/postgres.py and web/ext/schema.py.
SCHEMA_LOCK_KEY = 7_265_873_001

MAX_CONTENT = 1500
MAX_REASON = 500
STAFF_LEVEL = 90

STATUS_OPEN = "open"
STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_CONSIDERING = "considering"
STATUSES = (STATUS_OPEN, STATUS_APPROVED, STATUS_DENIED, STATUS_CONSIDERING)

STATUS_ALIASES = {
	"approve": STATUS_APPROVED,
	"approved": STATUS_APPROVED,
	"accept": STATUS_APPROVED,
	"deny": STATUS_DENIED,
	"denied": STATUS_DENIED,
	"reject": STATUS_DENIED,
	"rejected": STATUS_DENIED,
	"consider": STATUS_CONSIDERING,
	"considering": STATUS_CONSIDERING,
	"considered": STATUS_CONSIDERING,
	"open": STATUS_OPEN,
	"reopen": STATUS_OPEN,
	"pending": STATUS_OPEN,
}

STATUS_LABELS = {
	STATUS_OPEN: "Open",
	STATUS_APPROVED: "Approved",
	STATUS_DENIED: "Denied",
	STATUS_CONSIDERING: "Considering",
}

STATUS_BADGES = {
	STATUS_OPEN: "\U0001f535 Open",
	STATUS_APPROVED: "\u2705 Approved",
	STATUS_DENIED: "\u274c Denied",
	STATUS_CONSIDERING: "\U0001f7e1 Considering",
}

STATUS_COLOURS = {
	STATUS_OPEN: discord.Colour(constants.EMBED_COLOUR),
	STATUS_APPROVED: discord.Colour.green(),
	STATUS_DENIED: discord.Colour.red(),
	STATUS_CONSIDERING: discord.Colour.gold(),
}

UP_ID = "pulse:suggest:up"
DOWN_ID = "pulse:suggest:down"
APPROVE_ID = "pulse:suggest:approve"
CONSIDER_ID = "pulse:suggest:consider"
DENY_ID = "pulse:suggest:deny"

SCHEMA_STATEMENTS = (
	"""CREATE TABLE IF NOT EXISTS suggestions (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT,
		channel_id BIGINT,
		message_id BIGINT,
		author_id BIGINT,
		content TEXT,
		status TEXT DEFAULT 'open',
		staff_id BIGINT,
		staff_reason TEXT,
		created_at TIMESTAMPTZ DEFAULT NOW(),
		updated_at TIMESTAMPTZ DEFAULT NOW()
	);""",
	"""CREATE INDEX IF NOT EXISTS suggestions_guild_message
		ON suggestions (guild_id, message_id);""",
	"""CREATE INDEX IF NOT EXISTS suggestions_guild_author
		ON suggestions (guild_id, author_id);""",
	"""CREATE TABLE IF NOT EXISTS suggestion_votes (
		suggestion_id INTEGER NOT NULL REFERENCES suggestions (id) ON DELETE CASCADE,
		user_id BIGINT NOT NULL,
		vote SMALLINT NOT NULL,
		PRIMARY KEY (suggestion_id, user_id)
	);""",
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


class SuggestionSettings:
	def __init__(self, config):
		raw = (config or {}).get("suggestions") or {}
		if not isinstance(raw, dict):
			raw = {}
		self.channel = _as_int(raw.get("channel"))
		self.staff_roles = _id_list(raw.get("staff_roles"))
		self.allow_threads = _as_bool(raw.get("allow_threads"), False)
		self.dm_author = _as_bool(raw.get("dm_author"), True)
		self.enabled = _as_bool(raw.get("enabled"), True) and self.channel is not None

	@classmethod
	async def new(cls, bot, guild):
		return cls(await bot.get_config(guild))


def normalize_status(value) -> str | None:
	return STATUS_ALIASES.get((value or "").strip().lower())


def next_vote(current, clicked: int):
	"""Toggle off when clicking the same vote again, otherwise switch to it."""

	if current == clicked:
		return None
	return clicked


def tally(votes) -> tuple[int, int]:
	up = sum(1 for vote in votes if vote == 1)
	down = sum(1 for vote in votes if vote == -1)
	return up, down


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


def can_manage_suggestions(member, settings: SuggestionSettings, config, *, guild=None, bot_owner=False) -> bool:
	if bot_owner:
		return True
	if guild is not None and getattr(guild, "owner_id", None) == getattr(member, "id", None):
		return True
	perms = getattr(member, "guild_permissions", None)
	if perms is not None and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)):
		return True
	if access_level(member, config) >= STAFF_LEVEL:
		return True
	staff = set(settings.staff_roles or [])
	return any(getattr(role, "id", role) in staff for role in getattr(member, "roles", []) or [])


def build_suggestion_embed(suggestion_id, author, content, *, status=STATUS_OPEN, up=0, down=0,
	staff=None, staff_id=None, reason=None, author_id=None, created_at=None):
	status = status if status in STATUSES else STATUS_OPEN
	title = f"Suggestion #{suggestion_id}"
	if status != STATUS_OPEN:
		title += f" - {STATUS_LABELS[status]}"
	embed = discord.Embed(title=title, description=content, colour=STATUS_COLOURS[status])
	if author is not None:
		embed.set_author(name=str(author), icon_url=getattr(getattr(author, "display_avatar", None), "url", None))
		embed.set_footer(text=f"Suggested by {author} ({getattr(author, 'id', author_id)})")
	elif author_id is not None:
		embed.set_author(name=f"User {author_id}")
		embed.set_footer(text=f"Suggested by user {author_id}")
	embed.add_field(name="Status", value=STATUS_BADGES[status], inline=True)
	embed.add_field(name="Votes", value=f"\U0001f44d {up} \u00b7 \U0001f44e {down}", inline=True)
	if status != STATUS_OPEN and (staff is not None or staff_id is not None):
		who = staff.mention if staff is not None else f"<@{staff_id}>"
		embed.add_field(name=f"{STATUS_LABELS[status]} by", value=who, inline=True)
	if reason:
		embed.add_field(name="Staff note", value=reason[:1024], inline=False)
	if created_at is not None:
		try:
			embed.timestamp = created_at
		except (TypeError, ValueError):
			pass
	return embed


def _button(cls, suggestion_id, label, style, emoji, prefix):
	return cls(
		discord.ui.Button(label=label, style=style, emoji=emoji, custom_id=f"{prefix}:{suggestion_id}"),
		suggestion_id,
	)


class _SuggestionItem:
	def __init__(self, button, suggestion_id: int):
		super().__init__(button)
		self.suggestion_id = int(suggestion_id)

	@classmethod
	async def from_custom_id(cls, interaction, item, match, /):
		return cls(item, int(match["sid"]))

	async def cog(self, interaction):
		cog = interaction.client.get_cog("Suggestions")
		if cog is None:
			await interaction.response.send_message("Suggestions are unavailable right now.", ephemeral=True)
		return cog


class UpvoteButton(_SuggestionItem, discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:suggest:up:(?P<sid>[0-9]+)"):
	async def callback(self, interaction: discord.Interaction):
		cog = await self.cog(interaction)
		if cog is not None:
			await cog.handle_vote(interaction, self.suggestion_id, 1)


class DownvoteButton(_SuggestionItem, discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:suggest:down:(?P<sid>[0-9]+)"):
	async def callback(self, interaction: discord.Interaction):
		cog = await self.cog(interaction)
		if cog is not None:
			await cog.handle_vote(interaction, self.suggestion_id, -1)


class ApproveButton(_SuggestionItem, discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:suggest:approve:(?P<sid>[0-9]+)"):
	async def callback(self, interaction: discord.Interaction):
		cog = await self.cog(interaction)
		if cog is not None:
			await cog.handle_staff_button(interaction, self.suggestion_id, STATUS_APPROVED)


class ConsiderButton(_SuggestionItem, discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:suggest:consider:(?P<sid>[0-9]+)"):
	async def callback(self, interaction: discord.Interaction):
		cog = await self.cog(interaction)
		if cog is not None:
			await cog.handle_staff_button(interaction, self.suggestion_id, STATUS_CONSIDERING)


class DenyButton(_SuggestionItem, discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:suggest:deny:(?P<sid>[0-9]+)"):
	async def callback(self, interaction: discord.Interaction):
		cog = await self.cog(interaction)
		if cog is not None:
			await cog.handle_staff_button(interaction, self.suggestion_id, STATUS_DENIED)


DYNAMIC_ITEMS = (UpvoteButton, DownvoteButton, ApproveButton, ConsiderButton, DenyButton)


def suggestion_view(suggestion_id: int, up: int = 0, down: int = 0) -> discord.ui.View:
	view = discord.ui.View(timeout=None)
	view.add_item(_button(UpvoteButton, suggestion_id, str(up), discord.ButtonStyle.success, "\U0001f44d", UP_ID))
	view.add_item(_button(DownvoteButton, suggestion_id, str(down), discord.ButtonStyle.danger, "\U0001f44e", DOWN_ID))
	view.add_item(_button(ApproveButton, suggestion_id, "Approve", discord.ButtonStyle.primary, "\u2705", APPROVE_ID))
	view.add_item(_button(ConsiderButton, suggestion_id, "Consider", discord.ButtonStyle.secondary, "\U0001f914", CONSIDER_ID))
	view.add_item(_button(DenyButton, suggestion_id, "Deny", discord.ButtonStyle.secondary, "\u274c", DENY_ID))
	return view


class StaffReasonModal(discord.ui.Modal):
	def __init__(self, cog, suggestion_id: int, status: str):
		super().__init__(title=f"{STATUS_LABELS[status]} suggestion #{suggestion_id}"[:45], timeout=300)
		self.cog = cog
		self.suggestion_id = suggestion_id
		self.status = status
		self.reason = discord.ui.TextInput(
			label="Reason / staff note (optional)",
			style=discord.TextStyle.paragraph,
			required=False,
			max_length=MAX_REASON,
			placeholder="Shown on the suggestion and sent to the author.",
		)
		self.add_item(self.reason)

	async def on_submit(self, interaction: discord.Interaction):
		reason = (self.reason.value or "").strip() or None
		await self.cog.apply_status(interaction, self.suggestion_id, self.status, reason)


class Plugin(commands.Cog, name="Suggestions"):
	"""Post suggestions that members vote on and staff approve, consider or deny."""

	def __init__(self, bot):
		self.bot = bot
		self._schema_ready = False

	async def cog_load(self):
		self.bot.add_dynamic_items(*DYNAMIC_ITEMS)
		if getattr(self.bot, "postgres", None) is not None:
			try:
				await self.ensure_schema()
			except Exception:
				log.warning("Could not create the suggestions tables at startup; will retry on first use.", exc_info=True)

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

	async def settings_for(self, guild) -> SuggestionSettings:
		return await SuggestionSettings.new(self.bot, guild)

	async def _is_staff(self, member, guild) -> bool:
		config = await self.bot.get_config(guild) or {}
		settings = SuggestionSettings(config)
		bot_owner = False
		try:
			bot_owner = await self.bot.is_global_admin(member)
		except Exception:
			bot_owner = False
		return can_manage_suggestions(member, settings, config, guild=guild, bot_owner=bot_owner)

	async def _votes(self, con, suggestion_id) -> tuple[int, int]:
		row = await con.fetchrow(
			"""SELECT COUNT(*) FILTER (WHERE vote = 1) AS up,
			          COUNT(*) FILTER (WHERE vote = -1) AS down
			   FROM suggestion_votes WHERE suggestion_id = $1;""",
			suggestion_id,
		)
		if row is None:
			return 0, 0
		return int(row["up"] or 0), int(row["down"] or 0)

	def _resolve_user(self, guild, user_id):
		if user_id is None:
			return None
		member = guild.get_member(int(user_id)) if guild is not None else None
		return member or self.bot.get_user(int(user_id))

	async def _embed_for(self, row, guild, up, down):
		author = self._resolve_user(guild, row["author_id"])
		staff = self._resolve_user(guild, row["staff_id"]) if row["staff_id"] else None
		return build_suggestion_embed(
			row["id"], author, row["content"], status=row["status"], up=up, down=down,
			staff=staff, staff_id=row["staff_id"], reason=row["staff_reason"],
			author_id=row["author_id"], created_at=row["created_at"],
		)

	# ------------------------------------------------------------ interactions

	async def handle_vote(self, interaction: discord.Interaction, suggestion_id: int, vote: int):
		if interaction.guild is None:
			return await interaction.response.send_message("Suggestions only work inside a server.", ephemeral=True)
		if getattr(self.bot, "postgres", None) is None:
			return await interaction.response.send_message("Suggestions are unavailable because the database is not connected.", ephemeral=True)
		if getattr(interaction.user, "bot", False):
			return await interaction.response.send_message("Bots can't vote on suggestions.", ephemeral=True)

		await interaction.response.defer()
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			async with con.transaction():
				row = await con.fetchrow(
					"SELECT * FROM suggestions WHERE id = $1 AND guild_id = $2 FOR UPDATE;",
					suggestion_id, interaction.guild.id,
				)
				if row is None:
					return await interaction.followup.send("That suggestion no longer exists.", ephemeral=True)
				current = await con.fetchval(
					"SELECT vote FROM suggestion_votes WHERE suggestion_id = $1 AND user_id = $2;",
					suggestion_id, interaction.user.id,
				)
				new = next_vote(current, vote)
				if new is None:
					await con.execute(
						"DELETE FROM suggestion_votes WHERE suggestion_id = $1 AND user_id = $2;",
						suggestion_id, interaction.user.id,
					)
				else:
					await con.execute(
						"""INSERT INTO suggestion_votes (suggestion_id, user_id, vote) VALUES ($1, $2, $3)
						   ON CONFLICT (suggestion_id, user_id) DO UPDATE SET vote = EXCLUDED.vote;""",
						suggestion_id, interaction.user.id, new,
					)
				up, down = await self._votes(con, suggestion_id)

		embed = await self._embed_for(row, interaction.guild, up, down)
		try:
			if interaction.message is not None:
				await interaction.message.edit(embed=embed, view=suggestion_view(suggestion_id, up, down))
		except discord.HTTPException:
			log.warning("Could not update suggestion #%s after a vote.", suggestion_id, exc_info=True)

		if new is None:
			text = "Your vote was removed."
		elif new == 1:
			text = "You upvoted this suggestion."
		else:
			text = "You downvoted this suggestion."
		await interaction.followup.send(f"{text} (\U0001f44d {up} \u00b7 \U0001f44e {down})", ephemeral=True)

	async def handle_staff_button(self, interaction: discord.Interaction, suggestion_id: int, status: str):
		if interaction.guild is None:
			return await interaction.response.send_message("Suggestions only work inside a server.", ephemeral=True)
		if not await self._is_staff(interaction.user, interaction.guild):
			return await interaction.response.send_message("Only suggestion staff can approve, consider or deny suggestions.", ephemeral=True)
		if getattr(self.bot, "postgres", None) is None:
			return await interaction.response.send_message("Suggestions are unavailable because the database is not connected.", ephemeral=True)
		await interaction.response.send_modal(StaffReasonModal(self, suggestion_id, status))

	async def apply_status(self, interaction: discord.Interaction, suggestion_id: int, status: str, reason):
		"""Called when staff submit the reason modal."""

		guild = interaction.guild
		respond = interaction.response.send_message if not interaction.response.is_done() else interaction.followup.send
		if guild is None:
			return await respond("Suggestions only work inside a server.", ephemeral=True)
		if not await self._is_staff(interaction.user, guild):
			return await respond("Only suggestion staff can change a suggestion's status.", ephemeral=True)
		if getattr(self.bot, "postgres", None) is None:
			return await respond("Suggestions are unavailable because the database is not connected.", ephemeral=True)
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow(
				"""UPDATE suggestions SET status = $3, staff_id = $4, staff_reason = $5, updated_at = NOW()
				   WHERE id = $1 AND guild_id = $2 RETURNING *;""",
				suggestion_id, guild.id, status,
				None if status == STATUS_OPEN else interaction.user.id,
				None if status == STATUS_OPEN else reason,
			)
			if row is None:
				return await respond(f"Suggestion #{suggestion_id} was not found in this server.", ephemeral=True)
			up, down = await self._votes(con, suggestion_id)

		updated = await self._refresh_message(guild, row, up, down)
		settings = await self.settings_for(guild)
		dm_note = ""
		if settings.dm_author and int(row["author_id"]) != int(interaction.user.id):
			if not await self._dm_author(guild, row, interaction.user):
				dm_note = " (couldn't DM the author)"
		where = "" if updated else " (couldn't update the suggestion message)"
		await respond(
			f"Suggestion #{suggestion_id} is now **{STATUS_LABELS[status]}**.{where}{dm_note}",
			ephemeral=True,
		)

	async def _refresh_message(self, guild, row, up, down) -> bool:
		if not row["channel_id"] or not row["message_id"]:
			return False
		channel = guild.get_channel(int(row["channel_id"]))
		if channel is None and hasattr(guild, "get_thread"):
			channel = guild.get_thread(int(row["channel_id"]))
		if channel is None:
			return False
		try:
			message = await channel.fetch_message(int(row["message_id"]))
			embed = await self._embed_for(row, guild, up, down)
			await message.edit(embed=embed, view=suggestion_view(int(row["id"]), up, down))
			return True
		except discord.HTTPException:
			log.debug("Could not refresh suggestion #%s message.", row["id"], exc_info=True)
			return False

	async def _dm_author(self, guild, row, staff) -> bool:
		author_id = int(row["author_id"])
		target = self._resolve_user(guild, author_id)
		if target is None:
			try:
				target = await self.bot.fetch_user(author_id)
			except discord.HTTPException:
				return False
		status = row["status"]
		embed = discord.Embed(
			title=f"Suggestion #{row['id']} - {STATUS_LABELS.get(status, status)}",
			description=row["content"],
			colour=STATUS_COLOURS.get(status, STATUS_COLOURS[STATUS_OPEN]),
		)
		embed.add_field(name="Server", value=guild.name, inline=True)
		embed.add_field(name="Updated by", value=str(staff), inline=True)
		if row["staff_reason"]:
			embed.add_field(name="Staff note", value=row["staff_reason"][:1024], inline=False)
		if row["channel_id"] and row["message_id"]:
			embed.add_field(
				name="Link",
				value=f"[Jump to suggestion](https://discord.com/channels/{guild.id}/{row['channel_id']}/{row['message_id']})",
				inline=False,
			)
		try:
			await target.send(embed=embed)
			return True
		except discord.HTTPException:
			return False

	# ---------------------------------------------------------------- commands

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command("suggest", usage="suggest <suggestion>", aliases=["suggestion"])
	async def suggest(self, ctx, *, content: str = ""):
		"""Post a suggestion for the server to vote on."""

		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Suggestions are unavailable because the database is not connected.")
		settings = await self.settings_for(ctx.guild)
		if not settings.enabled:
			return await ctx.error("Suggestions are not set up in this server: no suggestions channel is configured.")

		content = (content or "").strip()
		if not content:
			return await ctx.error("Please write your suggestion after the command, e.g. " + chr(96) + "-suggest Add a movie night channel" + chr(96) + ".")
		if len(content) > MAX_CONTENT:
			return await ctx.error(f"That suggestion is too long ({len(content)}/{MAX_CONTENT} characters).")

		channel = ctx.guild.get_channel(settings.channel)
		if channel is None and hasattr(ctx.guild, "get_thread"):
			channel = ctx.guild.get_thread(settings.channel)
		if channel is None or not hasattr(channel, "send"):
			return await ctx.error("The configured suggestions channel could not be found. Please tell a staff member.")
		me = ctx.guild.me
		if me is not None:
			perms = channel.permissions_for(me)
			if not (perms.send_messages and perms.embed_links):
				return await ctx.error("I can't post embeds in the suggestions channel. Please tell a staff member.")

		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			suggestion_id = await con.fetchval(
				"""INSERT INTO suggestions (guild_id, channel_id, author_id, content, status, created_at, updated_at)
				   VALUES ($1, $2, $3, $4, 'open', NOW(), NOW()) RETURNING id;""",
				ctx.guild.id, channel.id, ctx.author.id, content,
			)

		embed = build_suggestion_embed(suggestion_id, ctx.author, content, created_at=utcnow())
		try:
			message = await channel.send(embed=embed, view=suggestion_view(suggestion_id, 0, 0))
		except discord.HTTPException:
			async with self.bot.postgres.acquire() as con:
				await con.execute("DELETE FROM suggestions WHERE id = $1;", suggestion_id)
			return await ctx.error("I couldn't post your suggestion in the suggestions channel. Please tell a staff member.")

		async with self.bot.postgres.acquire() as con:
			await con.execute("UPDATE suggestions SET message_id = $2 WHERE id = $1;", suggestion_id, message.id)

		if settings.allow_threads:
			try:
				await message.create_thread(name=f"Suggestion #{suggestion_id}"[:100], auto_archive_duration=1440)
			except (discord.HTTPException, AttributeError):
				log.debug("Could not create a discussion thread for suggestion #%s.", suggestion_id, exc_info=True)

		await ctx.success(f"Your suggestion was posted as **Suggestion #{suggestion_id}** in {channel.mention}.")

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command(
		"suggeststatus",
		usage="suggeststatus <id> <approve|deny|consider|open> [reason]",
		aliases=["suggestionstatus", "sstatus"],
	)
	async def suggeststatus(self, ctx, suggestion_id: str = "", status: str = "", *, reason: str = ""):
		"""Staff: set a suggestion's status to approved, denied, considering or open."""

		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Suggestions are unavailable because the database is not connected.")
		if not await self._is_staff(ctx.author, ctx.guild):
			return await ctx.error("Only suggestion staff can change a suggestion's status.")
		parsed_id = _as_int((suggestion_id or "").lstrip("#"))
		new_status = normalize_status(status)
		if parsed_id is None or new_status is None:
			return await ctx.error("Usage: " + chr(96) + "-suggeststatus <id> <approve|deny|consider|open> [reason]" + chr(96))

		reason = (reason or "").strip()[:MAX_REASON] or None
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow(
				"""UPDATE suggestions SET status = $3, staff_id = $4, staff_reason = $5, updated_at = NOW()
				   WHERE id = $1 AND guild_id = $2 RETURNING *;""",
				parsed_id, ctx.guild.id, new_status,
				None if new_status == STATUS_OPEN else ctx.author.id,
				None if new_status == STATUS_OPEN else reason,
			)
			if row is None:
				return await ctx.error(f"Suggestion #{parsed_id} was not found in this server.")
			up, down = await self._votes(con, parsed_id)

		updated = await self._refresh_message(ctx.guild, row, up, down)
		settings = await self.settings_for(ctx.guild)
		note = "" if updated else " I couldn't update the suggestion message."
		if settings.dm_author and int(row["author_id"]) != int(ctx.author.id):
			if not await self._dm_author(ctx.guild, row, ctx.author):
				note += " I couldn't DM the author."
		await ctx.success(f"Suggestion #{parsed_id} is now **{STATUS_LABELS[new_status]}**.{note}")


async def setup(bot):
	await bot.add_cog(Plugin(bot))
