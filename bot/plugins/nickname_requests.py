"""Nickname request handler.

When members are not allowed to change their own nickname, they can ask staff
for one with -nickrequest. Staff approve or deny the request with persistent
buttons posted in a review channel.
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from ext.state import access_control
from ext.utils import utcnow

log = logging.getLogger("pulse:bot")

APPROVE_ID = "pulse:nickreq:approve"
DENY_ID = "pulse:nickreq:deny"

# Same advisory lock key as plugins/postgres.py and web/ext/schema.py.
SCHEMA_LOCK_KEY = 7_265_873_001

DISCORD_NICK_LIMIT = 32

SCHEMA_STATEMENTS = (
	"""CREATE TABLE IF NOT EXISTS nickname_requests (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT,
		user_id BIGINT,
		requested_nick TEXT,
		status TEXT DEFAULT 'pending',
		reviewer_id BIGINT,
		message_id BIGINT,
		channel_id BIGINT,
		created_at TIMESTAMP,
		resolved_at TIMESTAMP
	);""",
	"""CREATE INDEX IF NOT EXISTS nickname_requests_guild_user_status
		ON nickname_requests (guild_id, user_id, status);""",
)

PENDING_COLOUR = discord.Colour.blurple()
APPROVED_COLOUR = discord.Colour.green()
DENIED_COLOUR = discord.Colour.red()
CANCELLED_COLOUR = discord.Colour.light_grey()


def _as_bool(value, default):
	if value is None:
		return default
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)


def _as_int(value, default):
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
		parsed = _as_int(value, None)
		if parsed is not None and parsed not in result:
			result.append(parsed)
	return result


class NicknameRequestSettings:
	def __init__(self, config):
		raw = (config or {}).get("nickname_requests") or {}
		if not isinstance(raw, dict):
			raw = {}

		self.enabled = _as_bool(raw.get("enabled"), False)
		self.review_channel = _as_int(raw.get("review_channel"), None)
		self.staff_roles = _id_list(raw.get("staff_roles"))
		self.allowed_roles = _id_list(raw.get("allowed_roles"))
		self.only_when_disallowed = _as_bool(raw.get("only_when_disallowed"), True)
		self.cooldown = max(0, _as_int(raw.get("cooldown"), 300))

		min_length = _as_int(raw.get("min_length"), 2)
		max_length = _as_int(raw.get("max_length"), DISCORD_NICK_LIMIT)
		self.max_length = max(1, min(max_length, DISCORD_NICK_LIMIT))
		self.min_length = max(1, min(min_length, self.max_length))

	@classmethod
	async def new(cls, bot, guild):
		return cls(await bot.get_config(guild))


def normalize_nick(nick: str) -> str:
	"""Trim surrounding whitespace and collapse internal whitespace runs."""

	return " ".join((nick or "").split())


def validate_nick(nick: str, settings: NicknameRequestSettings) -> str | None:
	"""Return an error message if the nickname is invalid, otherwise None."""

	if not nick:
		return "Please provide the nickname you'd like to request."
	if len(nick) < settings.min_length:
		return f"That nickname is too short. It must be at least {settings.min_length} characters."
	if len(nick) > settings.max_length:
		return f"That nickname is too long. It must be at most {settings.max_length} characters."
	return None


def role_allowed(member_role_ids, allowed_roles) -> bool:
	if not allowed_roles:
		return True
	allowed = set(allowed_roles)
	return any(role_id in allowed for role_id in member_role_ids)


def can_review(member, staff_roles, *, bot_owner: bool = False) -> bool:
	if bot_owner:
		return True
	perms = getattr(member, "guild_permissions", None)
	if perms is not None and (perms.administrator or perms.manage_nicknames):
		return True
	staff = set(staff_roles or [])
	return any(getattr(role, "id", role) in staff for role in getattr(member, "roles", []) or [])


def cooldown_remaining(last_created, cooldown: int, now) -> int:
	"""Seconds left on the per-user cooldown (0 when no cooldown applies)."""

	if last_created is None or cooldown <= 0:
		return 0
	elapsed = (now - last_created).total_seconds()
	if elapsed >= cooldown:
		return 0
	return max(1, int(cooldown - elapsed + 0.999))


def format_seconds(seconds: int) -> str:
	seconds = int(seconds)
	if seconds < 60:
		return f"{seconds} second{'s' if seconds != 1 else ''}"
	minutes, secs = divmod(seconds, 60)
	if minutes < 60:
		text = f"{minutes} minute{'s' if minutes != 1 else ''}"
		if secs:
			text += f" {secs} second{'s' if secs != 1 else ''}"
		return text
	hours, minutes = divmod(minutes, 60)
	text = f"{hours} hour{'s' if hours != 1 else ''}"
	if minutes:
		text += f" {minutes} minute{'s' if minutes != 1 else ''}"
	return text


def build_request_embed(request_id, member, requested_nick, *, status="pending", reviewer=None, note=None, user_id=None):
	titles = {
		"pending": f"Nickname Request #{request_id}",
		"approved": f"Nickname Request #{request_id} - Approved",
		"denied": f"Nickname Request #{request_id} - Denied",
		"cancelled": f"Nickname Request #{request_id} - Cancelled",
	}
	colours = {
		"pending": PENDING_COLOUR,
		"approved": APPROVED_COLOUR,
		"denied": DENIED_COLOUR,
		"cancelled": CANCELLED_COLOUR,
	}
	embed = discord.Embed(title=titles.get(status, titles["pending"]), colour=colours.get(status, PENDING_COLOUR))
	if member is not None:
		embed.add_field(name="Member", value=f"{member.mention}\n`{member.id}`", inline=True)
		embed.add_field(name="Current display name", value=discord.utils.escape_markdown(member.display_name), inline=True)
		if getattr(member, "display_avatar", None) is not None:
			embed.set_thumbnail(url=member.display_avatar.url)
	elif user_id is not None:
		embed.add_field(name="Member", value=f"<@{user_id}>\n`{user_id}` (left the server)", inline=True)
	embed.add_field(name="Requested nickname", value=discord.utils.escape_markdown(requested_nick), inline=False)
	embed.add_field(name="Request ID", value=str(request_id), inline=True)
	embed.add_field(name="Status", value=status.capitalize(), inline=True)
	if reviewer is not None:
		label = {"approved": "Approved by", "denied": "Denied by"}.get(status, "Reviewed by")
		embed.add_field(name=label, value=f"{reviewer.mention} (`{reviewer.id}`)", inline=True)
	if note:
		embed.add_field(name="Note", value=note, inline=False)
	if status == "pending":
		embed.set_footer(text="Staff: use the buttons below to approve or deny this request.")
	return embed


class NicknameReviewView(discord.ui.View):
	def __init__(self):
		super().__init__(timeout=None)

	@discord.ui.button(label="Approve", style=discord.ButtonStyle.success, custom_id=APPROVE_ID)
	async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
		cog = interaction.client.get_cog("Nickname Requests")
		if cog is None:
			return await interaction.response.send_message("Nickname requests are unavailable right now.", ephemeral=True)
		await cog.handle_review(interaction, approve=True)

	@discord.ui.button(label="Deny", style=discord.ButtonStyle.danger, custom_id=DENY_ID)
	async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
		cog = interaction.client.get_cog("Nickname Requests")
		if cog is None:
			return await interaction.response.send_message("Nickname requests are unavailable right now.", ephemeral=True)
		await cog.handle_review(interaction, approve=False)


def disabled_review_view() -> discord.ui.View:
	view = NicknameReviewView()
	for item in view.children:
		item.disabled = True
	return view


class Plugin(commands.Cog, name="Nickname Requests"):
	"""Let members request a nickname that staff approve or deny with buttons."""

	def __init__(self, bot):
		self.bot = bot
		self._schema_ready = False

	async def cog_load(self):
		self.bot.add_view(NicknameReviewView())
		if getattr(self.bot, "postgres", None) is not None:
			try:
				await self.ensure_schema()
			except Exception:
				log.warning("Could not create the nickname_requests table at startup; will retry on first use.", exc_info=True)

	async def ensure_schema(self):
		if self._schema_ready or getattr(self.bot, "postgres", None) is None:
			return
		async with self.bot.postgres.acquire() as con:
			await con.execute("SELECT pg_advisory_lock($1);", SCHEMA_LOCK_KEY)
			try:
				for statement in SCHEMA_STATEMENTS:
					await con.execute(statement)
			except Exception:
				await con.execute("SELECT pg_advisory_unlock($1);", SCHEMA_LOCK_KEY)
				raise
			await con.execute("SELECT pg_advisory_unlock($1);", SCHEMA_LOCK_KEY)
		self._schema_ready = True

	async def settings_for(self, guild) -> NicknameRequestSettings:
		return await NicknameRequestSettings.new(self.bot, guild)

	# ---------------------------------------------------------------- commands

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command(
		"nickrequest",
		usage="nickrequest <new nickname>",
		aliases=["reqnick", "requestnick", "nickreq"],
	)
	async def nickrequest(self, ctx, *, nickname: str = ""):
		"""Request a new nickname for staff to approve."""

		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Nickname requests are unavailable because the database is not connected.")

		settings = await self.settings_for(ctx.guild)
		if not settings.enabled:
			return await ctx.error("Nickname requests are disabled in this server.")
		if not settings.review_channel:
			return await ctx.error("Nickname requests are not set up yet: no review channel is configured.")

		member = ctx.author
		if not role_allowed([role.id for role in member.roles], settings.allowed_roles):
			return await ctx.error("You don't have a role that is allowed to request nicknames.")

		if settings.only_when_disallowed and member.guild_permissions.change_nickname:
			return await ctx.error(
				"You already have permission to change your own nickname, so you can change it directly "
				"(right-click your name, then Edit Server Profile)."
			)

		nick = normalize_nick(nickname)
		problem = validate_nick(nick, settings)
		if problem:
			return await ctx.error(problem)

		if nick == member.display_name:
			return await ctx.error("That is already your display name.")

		review_channel = ctx.guild.get_channel(settings.review_channel)
		if review_channel is None or not hasattr(review_channel, "send"):
			return await ctx.error("The configured nickname review channel could not be found. Please tell a staff member.")

		me = ctx.guild.me
		if me is not None:
			perms = review_channel.permissions_for(me)
			if not (perms.send_messages and perms.embed_links):
				return await ctx.error("I can't post in the nickname review channel. Please tell a staff member.")

		await self.ensure_schema()
		now = utcnow()

		async with self.bot.postgres.acquire() as con:
			async with con.transaction():
				# Serialize requests per member so double-sends can't create two pending rows.
				await con.execute(
					"SELECT pg_advisory_xact_lock($1, $2);",
					int(ctx.guild.id % 2_147_483_647),
					int(member.id % 2_147_483_647),
				)
				pending = await con.fetchrow(
					"""SELECT id, requested_nick FROM nickname_requests
					   WHERE guild_id = $1 AND user_id = $2 AND status = 'pending'
					   ORDER BY id DESC LIMIT 1;""",
					ctx.guild.id,
					member.id,
				)
				if pending is not None:
					return await ctx.error(
						f"You already have a pending nickname request (#{pending['id']} for "
						f"`{pending['requested_nick']}`). Use `-cancelnick` to cancel it first."
					)

				last_created = await con.fetchval(
					"""SELECT MAX(created_at) FROM nickname_requests
					   WHERE guild_id = $1 AND user_id = $2;""",
					ctx.guild.id,
					member.id,
				)
				remaining = cooldown_remaining(last_created, settings.cooldown, now)
				if remaining:
					return await ctx.error(f"You're requesting nicknames too quickly. Try again in {format_seconds(remaining)}.")

				request_id = await con.fetchval(
					"""INSERT INTO nickname_requests (guild_id, user_id, requested_nick, status, created_at)
					   VALUES ($1, $2, $3, 'pending', $4) RETURNING id;""",
					ctx.guild.id,
					member.id,
					nick,
					now,
				)

		embed = build_request_embed(request_id, member, nick)
		try:
			message = await review_channel.send(embed=embed, view=NicknameReviewView())
		except discord.HTTPException:
			async with self.bot.postgres.acquire() as con:
				await con.execute(
					"""UPDATE nickname_requests SET status = 'failed', resolved_at = $2
					   WHERE id = $1 AND status = 'pending';""",
					request_id,
					utcnow(),
				)
			return await ctx.error("I couldn't post your request in the review channel. Please tell a staff member.")

		async with self.bot.postgres.acquire() as con:
			await con.execute(
				"UPDATE nickname_requests SET message_id = $2, channel_id = $3 WHERE id = $1;",
				request_id,
				message.id,
				review_channel.id,
			)

		await ctx.success(
			f"Your nickname request #{request_id} for `{nick}` was sent to staff for review. "
			f"Use `-cancelnick` if you want to cancel it."
		)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.guild_only()
	@commands.command("cancelnick", usage="cancelnick", aliases=["cancelrequest"])
	async def cancelnick(self, ctx):
		"""Cancel your pending nickname request."""

		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Nickname requests are unavailable because the database is not connected.")

		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow(
				"""UPDATE nickname_requests
				   SET status = 'cancelled', resolved_at = $3
				   WHERE id = (
				       SELECT id FROM nickname_requests
				       WHERE guild_id = $1 AND user_id = $2 AND status = 'pending'
				       ORDER BY id DESC LIMIT 1
				   ) AND status = 'pending'
				   RETURNING id, requested_nick, message_id, channel_id;""",
				ctx.guild.id,
				ctx.author.id,
				utcnow(),
			)

		if row is None:
			return await ctx.error("You don't have a pending nickname request.")

		await self._close_review_message(ctx.guild, row, ctx.author, status="cancelled")
		await ctx.success(f"Your nickname request #{row['id']} for `{row['requested_nick']}` has been cancelled.")

	# ----------------------------------------------------------------- buttons

	async def _fetch_request_for_message(self, guild_id, message):
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow(
				"SELECT * FROM nickname_requests WHERE guild_id = $1 AND message_id = $2;",
				int(guild_id),
				int(message.id),
			)
			if row is not None:
				return row

			# Fallback: the message id may not have been saved (e.g. a crash right after posting).
			request_id = None
			for embed in getattr(message, "embeds", []) or []:
				for field in embed.fields:
					if field.name == "Request ID":
						try:
							request_id = int(str(field.value).strip())
						except (TypeError, ValueError):
							request_id = None
			if request_id is None:
				return None
			row = await con.fetchrow(
				"SELECT * FROM nickname_requests WHERE guild_id = $1 AND id = $2;",
				int(guild_id),
				request_id,
			)
			if row is not None and row["message_id"] is None:
				await con.execute(
					"UPDATE nickname_requests SET message_id = $2, channel_id = $3 WHERE id = $1;",
					row["id"],
					message.id,
					message.channel.id,
				)
			return row

	async def handle_review(self, interaction: discord.Interaction, *, approve: bool):
		if interaction.guild is None or not isinstance(interaction.user, discord.Member):
			return await interaction.response.send_message("This button only works inside a server.", ephemeral=True)
		if getattr(self.bot, "postgres", None) is None:
			return await interaction.response.send_message("Nickname requests are unavailable because the database is not connected.", ephemeral=True)

		settings = await self.settings_for(interaction.guild)
		reviewer = interaction.user
		from ext.admins import is_bot_owner

		if not can_review(reviewer, settings.staff_roles, bot_owner=await is_bot_owner(self.bot, reviewer)):
			return await interaction.response.send_message("You don't have permission to review nickname requests.", ephemeral=True)

		await interaction.response.defer(ephemeral=True)
		await self.ensure_schema()

		row = await self._fetch_request_for_message(interaction.guild.id, interaction.message)
		if row is None:
			return await interaction.followup.send("I couldn't find this nickname request.", ephemeral=True)
		if row["status"] != "pending":
			await self._disable_buttons(interaction.message)
			return await interaction.followup.send(
				f"Nickname request #{row['id']} was already {row['status']}.", ephemeral=True
			)

		guild = interaction.guild
		request_id = int(row["id"])
		requested_nick = row["requested_nick"]
		member = guild.get_member(int(row["user_id"]))
		if member is None:
			try:
				member = await guild.fetch_member(int(row["user_id"]))
			except discord.NotFound:
				member = None
			except discord.HTTPException:
				return await interaction.followup.send("I couldn't look up that member right now. Try again in a moment.", ephemeral=True)

		if approve:
			if member is None:
				return await interaction.followup.send(
					f"That member is no longer in the server. Deny request #{request_id} instead.", ephemeral=True
				)
			me = guild.me
			if me is not None and not me.guild_permissions.manage_nicknames:
				return await interaction.followup.send(
					"I can't change nicknames because I'm missing the **Manage Nicknames** permission.", ephemeral=True
				)
			try:
				await member.edit(nick=requested_nick, reason=f"Nickname request #{request_id} approved by {reviewer}")
			except discord.Forbidden:
				return await interaction.followup.send(
					f"I couldn't change {member.mention}'s nickname. My highest role needs to be above theirs, "
					"and I need the **Manage Nicknames** permission. The request is still pending.",
					ephemeral=True,
				)
			except discord.HTTPException as exc:
				return await interaction.followup.send(
					f"Discord rejected the nickname change ({exc.status}). The request is still pending.", ephemeral=True
				)

		new_status = "approved" if approve else "denied"

		async with self.bot.postgres.acquire() as con:
			updated = await con.fetchval(
				"""UPDATE nickname_requests SET status = $2, reviewer_id = $3, resolved_at = $4
				   WHERE id = $1 AND status = 'pending' RETURNING id;""",
				request_id,
				new_status,
				reviewer.id,
				utcnow(),
			)
		if updated is None:
			return await interaction.followup.send(f"Nickname request #{request_id} was already handled.", ephemeral=True)

		embed = build_request_embed(
			request_id, member, requested_nick, status=new_status, reviewer=reviewer, user_id=int(row["user_id"])
		)
		try:
			await interaction.message.edit(embed=embed, view=disabled_review_view())
		except discord.HTTPException:
			log.warning("Could not update nickname request #%s review message.", request_id, exc_info=True)

		dm_sent = await self._dm_requester(guild, int(row["user_id"]), member, request_id, requested_nick, new_status)
		verb = "Approved" if approve else "Denied"
		suffix = "" if dm_sent else " (couldn't DM the requester)"
		await interaction.followup.send(f"{verb} nickname request #{request_id}.{suffix}", ephemeral=True)

	async def _dm_requester(self, guild, user_id, member, request_id, requested_nick, status) -> bool:
		target = member or self.bot.get_user(user_id)
		if target is None:
			try:
				target = await self.bot.fetch_user(user_id)
			except discord.HTTPException:
				return False
		if status == "approved":
			text = f"Your nickname request #{request_id} in **{guild.name}** was approved. Your nickname is now `{requested_nick}`."
		else:
			text = f"Your nickname request #{request_id} in **{guild.name}** for `{requested_nick}` was denied."
		try:
			await target.send(text)
			return True
		except discord.HTTPException:
			return False

	async def _disable_buttons(self, message):
		try:
			await message.edit(view=disabled_review_view())
		except discord.HTTPException:
			pass

	async def _close_review_message(self, guild, row, requester, *, status):
		if not row["message_id"] or not row["channel_id"]:
			return
		channel = guild.get_channel(int(row["channel_id"]))
		if channel is None:
			return
		try:
			message = await channel.fetch_message(int(row["message_id"]))
			embed = build_request_embed(
				row["id"], requester, row["requested_nick"], status=status, note="Cancelled by the requester."
			)
			await message.edit(embed=embed, view=disabled_review_view())
		except discord.HTTPException:
			log.debug("Could not update cancelled nickname request #%s message.", row["id"], exc_info=True)


async def setup(bot):
	await bot.add_cog(Plugin(bot))
