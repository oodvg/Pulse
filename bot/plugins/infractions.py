import asyncio
import inspect

import discord

import ext.state as state

from ast import literal_eval
from datetime import datetime, timedelta, timezone
from ext.utils import utcnow
from discord.ext import commands
from typing import Union

from ext.converters import BanCandidateConverter, DurationConverter
from ext.exceptions import AccessDenied, CustomException, LookupFailed, MissingSubcommand, NotConfigured
from ext.admins import is_bot_owner
from ext.state import access_control
from ext.utils import time_since

import core.constants as constants
from plugins.logging import Handler as LoggingHandler

CASE_PAGE_SIZE = 6


async def maybe_await(value):
	"""Await coroutine results, but accept plain values (e.g. patched checks)."""

	if inspect.isawaitable(value):
		return await value
	return value
CASE_VIEW_TIMEOUT = 180
MAX_REASON_LENGTH = 1000

CASE_TYPE_NAMES = {0: "Ban", 1: "Kick", 2: "Mute", 3: "Warn"}
CASE_TYPE_EMOJI = {0: "🔨", 1: "👢", 2: "🔇", 3: "⚠️"}
CASE_TYPE_COLOURS = {0: 0xED4245, 1: 0xE67E22, 2: 0xFEE75C, 3: 0x5865F2}
CASE_SELECT = "SELECT id, guild_id, target_id, actor_id, type_id, reason, created_at FROM infractions"


def case_unix(created):
	"""Unix timestamp for an infractions.created_at value (naive UTC)."""

	if created is None:
		return None
	if created.tzinfo is None:
		created = created.replace(tzinfo=timezone.utc)
	return int(created.timestamp())


def case_type_name(type_id):
	return CASE_TYPE_NAMES.get(type_id, f"Type {type_id}")


def _user_ref(guild, user_id):
	if user_id is None:
		return "*unknown*"
	member = guild.get_member(user_id) if guild is not None else None
	if member is not None:
		return f"{member.mention} (`{user_id}`)"
	return f"<@{user_id}> (`{user_id}`)"


def _short(text, limit):
	text = (text or "No reason given.").replace("\n", " ")
	return text if len(text) <= limit else text[:limit - 3] + "..."


def build_case_embed(guild, row, status=None) -> discord.Embed:
	type_id = row["type_id"]
	embed = discord.Embed(
		title=f"{CASE_TYPE_EMOJI.get(type_id, '📄')} Case #{row['id']} • {case_type_name(type_id)}",
		colour=CASE_TYPE_COLOURS.get(type_id, constants.EMBED_COLOUR),
	)
	embed.add_field(name="Target", value=_user_ref(guild, row["target_id"]), inline=True)
	embed.add_field(name="Moderator", value=_user_ref(guild, row["actor_id"]), inline=True)
	unix = case_unix(row["created_at"])
	embed.add_field(name="When", value=f"<t:{unix}:F> (<t:{unix}:R>)" if unix is not None else "*unknown*", inline=False)
	reason = row["reason"] or "No reason given."
	embed.add_field(name="Reason", value=reason[:1024], inline=False)
	if status:
		embed.add_field(name="Status", value=status, inline=False)
	embed.set_footer(text=f"Case #{row['id']} • Use -reason {row['id']} <new reason> to edit the reason")
	return embed


def build_history_pages(guild, cases, title, description=None, page_size=CASE_PAGE_SIZE) -> list[discord.Embed]:
	total = len(cases)
	page_count = max(1, (total + page_size - 1) // page_size)
	pages = []
	for index in range(page_count):
		chunk = cases[index * page_size:(index + 1) * page_size]
		embed = discord.Embed(title=title, description=description, colour=constants.EMBED_COLOUR)
		for row in chunk:
			type_id = row["type_id"]
			unix = case_unix(row["created_at"])
			when = f"<t:{unix}:R>" if unix is not None else "unknown time"
			lines = [
				f"{CASE_TYPE_EMOJI.get(type_id, '📄')} **{case_type_name(type_id)}** • {when}",
				f"Target: {_user_ref(guild, row['target_id'])} • Moderator: {_user_ref(guild, row['actor_id'])}",
				f"Reason: {_short(row['reason'], 150)}",
			]
			embed.add_field(name=f"Case #{row['id']}", value="\n".join(lines), inline=False)
		if not chunk:
			embed.description = (description + "\n\n" if description else "") + "No infractions found."
		embed.set_footer(text=f"Page {index + 1} of {page_count} • {total} infraction{'s' if total != 1 else ''} • -case <id> for details")
		pages.append(embed)
	return pages


class CaseHistoryView(discord.ui.View):
	"""Author-only Previous / Page X of Y / Next buttons for infraction history."""

	def __init__(self, pages: list[discord.Embed], *, author_id: int, timeout: float = CASE_VIEW_TIMEOUT):
		super().__init__(timeout=timeout)
		self.pages = pages
		self.author_id = author_id
		self.index = 0
		self.message = None
		self._sync()

	def _sync(self):
		self.previous_button.disabled = self.index <= 0
		self.next_button.disabled = self.index >= len(self.pages) - 1
		self.page_button.label = f"Page {self.index + 1} of {len(self.pages)}"

	async def interaction_check(self, interaction: discord.Interaction) -> bool:
		if interaction.user.id != self.author_id:
			await interaction.response.send_message("Only the moderator who ran this command can change pages.", ephemeral=True)
			return False
		return True

	async def on_timeout(self) -> None:
		for item in self.children:
			item.disabled = True
		if self.message is not None:
			try:
				await self.message.edit(view=self)
			except discord.HTTPException:
				pass

	@discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
	async def previous_button(self, interaction: discord.Interaction, button: discord.ui.Button):
		self.index = max(0, self.index - 1)
		self._sync()
		await interaction.response.edit_message(embed=self.pages[self.index], view=self)

	@discord.ui.button(label="Page 1 of 1", style=discord.ButtonStyle.secondary, disabled=True)
	async def page_button(self, interaction: discord.Interaction, button: discord.ui.Button):
		pass

	@discord.ui.button(label="Next", style=discord.ButtonStyle.primary)
	async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
		self.index = min(len(self.pages) - 1, self.index + 1)
		self._sync()
		await interaction.response.edit_message(embed=self.pages[self.index], view=self)


async def send_history(ctx, pages):
	if len(pages) <= 1:
		return await ctx.send(embed=pages[0], allowed_mentions=discord.AllowedMentions.none())
	view = CaseHistoryView(pages, author_id=ctx.author.id)
	view.message = await ctx.send(embed=pages[0], view=view, allowed_mentions=discord.AllowedMentions.none())
	return view.message


# --- Moderation action DMs -------------------------------------------------


DM_TIMEOUT_SECONDS = 10
DM_NO_REASON = "No reason provided"
DM_TITLES = {
	"warn": "You were warned in {server}",
	"mute": "You were muted in {server}",
	"kick": "You were kicked from {server}",
	"ban": "You were banned from {server}",
}
DM_COLOURS = {
	"warn": 0xFEE75C,  # yellow / amber
	"mute": 0xE67E22,  # orange
	"kick": 0xD35400,  # red-orange
	"ban": 0xED4245,   # red
}


def dm_reason(reason):
	text = "" if reason is None else str(reason).strip()
	if not text or text == "No reason given.":
		return DM_NO_REASON
	return text[:1024]


def build_action_dm_embed(guild, action, reason, *, moderator=None, duration=None, show_moderator=True, expires_at=None) -> discord.Embed:
	"""Embed DMed to a user when they are warned, muted, kicked or banned."""

	server = str(getattr(guild, "name", None) or "this server")
	embed = discord.Embed(
		title=DM_TITLES[action].format(server=server)[:256],
		colour=DM_COLOURS[action],
	)

	icon = getattr(guild, "icon", None)
	if icon is not None:
		try:
			embed.set_thumbnail(url=str(icon.url))
		except Exception:
			pass

	embed.add_field(name="Server", value=server[:1024], inline=True)
	embed.add_field(name="Reason", value=dm_reason(reason), inline=False)

	if action in ("mute", "ban"):
		if duration:
			if expires_at is None:
				expires_at = datetime.now(timezone.utc) + timedelta(seconds=duration)
			if expires_at.tzinfo is None:
				expires_at = expires_at.replace(tzinfo=timezone.utc)
			unix = int(expires_at.timestamp())
			value = f"{time_since(seconds=duration)}\nExpires <t:{unix}:F> (<t:{unix}:R>)"
		else:
			value = "Permanent"
		embed.add_field(name="Duration", value=value, inline=False)

	if show_moderator and moderator is not None:
		mid = getattr(moderator, "id", None)
		label = str(moderator)
		embed.add_field(name="Moderator", value=(f"{label} ({mid})" if mid is not None else label)[:1024], inline=True)

	return embed


class AlreadyMuted(CustomException):
	pass

class NotMuted(CustomException):
	pass

class CannotPunish(CustomException):
	def __init__(self, reason):
		self.reason = reason

WARN_TYPE_ID = 3


def _truthy(value, default=False):
	if value is None:
		return default
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)


def parse_strike_thresholds(raw):
	"""Normalize strikes.thresholds into {count: (action, duration)}.

	Accepts int or str keys (YAML) and either a mapping ({action, duration})
	or a bare action string as the value.
	"""

	result = {}
	if not isinstance(raw, dict):
		return result

	for key, value in raw.items():
		try:
			count = int(key)
		except (TypeError, ValueError):
			continue
		if count <= 0:
			continue

		if isinstance(value, str):
			value = {"action": value}
		if not isinstance(value, dict):
			continue

		action = str(value.get("action", "")).strip().lower()
		if action not in ("mute", "kick", "ban"):
			continue

		duration = value.get("duration")
		if duration is not None:
			try:
				duration = int(duration)
			except (TypeError, ValueError):
				duration = None
			if duration is not None and duration <= 0:
				duration = None

		result[count] = (action, duration)

	return result


class StrikeConfig:
	def __init__(self, config):
		raw = (config or {}).get("strikes") or {}
		if not isinstance(raw, dict):
			raw = {}

		self.enabled = _truthy(raw.get("enabled"), False)

		window = raw.get("window_days", 30)
		try:
			window = int(window) if window is not None else None
		except (TypeError, ValueError):
			window = 30
		self.window_days = window if window and window > 0 else None

		self.thresholds = parse_strike_thresholds(raw.get("thresholds"))

	@classmethod
	async def new(cls, bot, guild):
		return cls(await bot.get_config(guild))

	def next_threshold(self, count):
		later = sorted(t for t in self.thresholds if t > count)
		return later[0] if later else None


class Handler:
	def __init__(self, bot, guild, config):
		self.bot = bot
		self.guild = guild

		raw = config.get("infractions", {})

		if not isinstance(raw, dict):
			raw = {}

		self.mute_role = self.guild.get_role(raw.get("mute_role"))
		self.ban_purge_days = raw.get("ban_purge_days", 7)
		self.dm_on_action = _truthy(raw.get("dm_on_action"), True)
		self.dm_show_moderator = _truthy(raw.get("dm_show_moderator"), True)

	@classmethod
	async def new(cls, bot, guild):
		config = await bot.get_config(guild)
		return cls(bot, guild, config or {})

	async def insert(self, actor, target, event, reason):
		if not isinstance(actor, int):
			actor = actor.id

		if not isinstance(target, int):
			target = target.id

		type_id = {
			"ban": 0,
			"kick": 1,
			"mute": 2,
			"warn": 3
		}.get(event, 0)

		async with self.bot.postgres.acquire() as con:
			query = """INSERT INTO infractions (guild_id, actor_id, target_id, type_id, reason, created_at) 
					   VALUES ($1, $2, $3, $4, $5, $6)
					   
					   RETURNING id;"""

			return await con.fetchval(query, self.guild.id, actor, target, type_id, reason, utcnow())

	async def notify_action(self, target, action, reason, *, actor=None, duration=None) -> bool:
		"""DM the target about a moderation action. Never raises.

		Only moderator commands and strike escalations pass ``notify=True``;
		automated callers (auto-mod, ping_mute, bot_filter) leave it off and the
		honeypot sends its own notice, so nobody is DMed twice.
		"""

		if not getattr(self, "dm_on_action", True):
			return False
		if target is None or getattr(target, "bot", False):
			return False
		send = getattr(target, "send", None)
		if send is None:
			return False

		try:
			embed = build_action_dm_embed(
				self.guild, action, reason,
				moderator=actor,
				duration=duration,
				show_moderator=getattr(self, "dm_show_moderator", True),
			)
			await asyncio.wait_for(
				send(embed=embed, allowed_mentions=discord.AllowedMentions.none()),
				timeout=DM_TIMEOUT_SECONDS,
			)
			return True
		except (discord.Forbidden, discord.HTTPException, asyncio.TimeoutError):
			return False
		except Exception:
			try:
				self.bot.log.warn("infractions: could not DM %s about a %s in guild %s.", getattr(target, "id", target), action, self.guild.id, exc_info=True)
			except Exception:
				pass
			return False

	async def timer(self, event, target, case, duration):
		if not isinstance(target, int):
			target = target.id

		await state.timer_handler.new(
			event="temp_" + event,
			expire_at=utcnow() + timedelta(seconds=duration),
			extras={
				"target_id": target,
				"guild_id": self.guild.id,
				"case_id": case
			}
		)

	async def hierarchy_denied(self, actor, target):
		"""Pulse's author-vs-target hierarchy check for moderation actions.

		Configured bot owners skip the author-vs-target role comparison (so the
		owner can act in an emergency without any server roles), but the server
		owner still can't be punished. Non-owners can't punish a bot owner.
		Discord's own bot-vs-target limits are enforced separately.
		"""

		actor_is_owner = await is_bot_owner(self.bot, actor)

		if not actor_is_owner and actor is not self.guild.me and await is_bot_owner(self.bot, target):
			return True

		if (target.top_role.position >= actor.top_role.position or self.guild.owner == target) and actor != self.guild.owner:
			if actor_is_owner and self.guild.owner != target:
				return False
			return True

		return False

	async def ban(self, actor, target, reason, duration=None, *, notify=False):
		if not self.guild.me.guild_permissions.ban_members:
			raise commands.BotMissingPermissions(["ban_members"])

		if isinstance(target, discord.Member):
			if await self.hierarchy_denied(actor, target):
				raise AccessDenied()

		if notify:
			# DM before the ban so Discord still allows it while we share a server.
			await self.notify_action(target, "ban", reason, actor=actor, duration=duration)

		await self.guild.ban(target,
			reason=f"{actor}: {reason}",
			delete_message_seconds=max(0, min(int(self.ban_purge_days), 7)) * 86400
		)

		case = await self.insert(actor, target, "ban", reason)
		log = await LoggingHandler.new(self.bot, self.guild)

		if duration is not None:
			await self.timer("ban", target, case, duration)
			await log.dispatch("MEMBER_TEMPBAN", target,
				target=target,
				actor=actor,
				duration=time_since(seconds=duration),
				reason=reason,
				case=case	
			)

		else:
			await log.dispatch("MEMBER_BAN", target,
				target=target,
				actor=actor,
				reason=reason,
				case=case
			)

		return case

	async def unban(self, actor, target, case=None):
		if not self.guild.me.guild_permissions.ban_members:
			raise commands.BotMissingPermissions(["ban_members"])

		await self.guild.unban(target,
			reason=str(actor),
		)

		if case is not None:
			log = await LoggingHandler.new(self.bot, self.guild)
			await log.dispatch("MEMBER_BAN_EXPIRE", target,
				target=target,
				actor=actor,
				case=case
			)

		else:
			log = await LoggingHandler.new(self.bot, self.guild)
			await log.dispatch("MEMBER_UNBAN", target,
				target=target,
				actor=actor
			)

	async def kick(self, actor, target, reason, *, notify=False):
		if not self.guild.me.guild_permissions.kick_members:
			raise commands.BotMissingPermissions(["kick_members"])

		if await self.hierarchy_denied(actor, target):
			raise AccessDenied()

		if notify:
			# DM before the kick so Discord still allows it while we share a server.
			await self.notify_action(target, "kick", reason, actor=actor)

		await self.guild.kick(target,
			reason=f"{actor}: {reason}"
		)

		case = await self.insert(actor, target, "kick", reason)
		log = await LoggingHandler.new(self.bot, self.guild)
		await log.dispatch("MEMBER_KICK", target,
			target=target,
			actor=actor,
			reason=reason,
			case=case
		)

		return case

	async def mute(self, actor, target, reason, duration=None, *, notify=False):
		if not self.guild.me.guild_permissions.manage_roles:
			raise commands.BotMissingPermissions(["manage_roles"])

		if self.mute_role is None:
			raise NotConfigured("infractions.mute_role")

		if self.mute_role in target.roles:
			raise AlreadyMuted()

		if await self.hierarchy_denied(actor, target):
			raise AccessDenied()

		await target.add_roles(self.mute_role,
			reason=f"{actor}: {reason}"			
		)

		case = await self.insert(actor, target, "mute", reason)
		log = await LoggingHandler.new(self.bot, self.guild)

		if duration is not None:
			await self.timer("mute", target, case, duration)
			await log.dispatch("MEMBER_TEMPMUTE", target,
				target=target,
				actor=actor,
				duration=time_since(seconds=duration),
				reason=reason,
				case=case	
			)

		else:
			await log.dispatch("MEMBER_MUTE", target,
				target=target,
				actor=actor,
				reason=reason,
				case=case
			)

		if notify:
			await self.notify_action(target, "mute", reason, actor=actor, duration=duration)

		return case

	async def unmute(self, actor, target, case=None):
		if not self.guild.me.guild_permissions.manage_roles:
			raise commands.BotMissingPermissions(["manage_roles"])

		if self.mute_role is None:
			raise NotConfigured("infractions.mute_role")

		if await self.hierarchy_denied(actor, target):
			raise AccessDenied()

		await target.remove_roles(self.mute_role,
			reason=str(actor)			
		)

		if case is not None:
			log = await LoggingHandler.new(self.bot, self.guild)
			await log.dispatch("MEMBER_MUTE_EXPIRE", target,
				target=target,
				actor=actor,
				case=case
			)

		else:
			log = await LoggingHandler.new(self.bot, self.guild)
			await log.dispatch("MEMBER_UNMUTE", target,
				target=target,
				actor=actor
			)

	async def warn(self, actor, target, reason, *, notify=False):
		if await self.hierarchy_denied(actor, target):
			raise AccessDenied()

		case = await self.insert(actor, target, "warn", reason)
		log = await LoggingHandler.new(self.bot, self.guild)
		await log.dispatch("MEMBER_WARN", target,
			target=target,
			actor=actor,
			reason=reason,
			case=case
		)

		if notify:
			await self.notify_action(target, "warn", reason, actor=actor)

		self.last_strike_escalation = None
		try:
			self.last_strike_escalation = await self.apply_strikes(target)
		except Exception:
			self.bot.log.error("strikes: escalation check failed in guild %s.", self.guild.id, exc_info=True)

		return case

	async def strike_reset_at(self, target):
		target_id = target if isinstance(target, int) else target.id

		async with self.bot.postgres.acquire() as con:
			return await con.fetchval(
				"SELECT reset_at FROM strike_resets WHERE guild_id = $1 AND user_id = $2;",
				self.guild.id, target_id
			)

	async def active_strikes(self, target, config):
		"""Warnings that currently count as strikes (within window, after last reset)."""

		target_id = target if isinstance(target, int) else target.id
		reset_at = await self.strike_reset_at(target_id)

		since = None
		if config.window_days:
			since = utcnow() - timedelta(days=config.window_days)
		if reset_at is not None and (since is None or reset_at > since):
			since = reset_at

		async with self.bot.postgres.acquire() as con:
			if since is None:
				rows = await con.fetch(
					"""SELECT id, reason, created_at FROM infractions
					   WHERE guild_id = $1 AND target_id = $2 AND type_id = $3
					   ORDER BY id DESC;""",
					self.guild.id, target_id, WARN_TYPE_ID
				)
			else:
				rows = await con.fetch(
					"""SELECT id, reason, created_at FROM infractions
					   WHERE guild_id = $1 AND target_id = $2 AND type_id = $3 AND created_at > $4
					   ORDER BY id DESC;""",
					self.guild.id, target_id, WARN_TYPE_ID, since
				)

		return rows

	async def reset_strikes(self, target):
		target_id = target if isinstance(target, int) else target.id

		async with self.bot.postgres.acquire() as con:
			await con.execute(
				"""INSERT INTO strike_resets (guild_id, user_id, reset_at)
				   VALUES ($1, $2, $3)
				   ON CONFLICT (guild_id, user_id) DO UPDATE SET reset_at = EXCLUDED.reset_at;""",
				self.guild.id, target_id, utcnow()
			)

	async def apply_strikes(self, target):
		"""Escalate if the target's active strike count exactly matches a threshold.

		Returns a short human-readable note when an escalation was applied, else None.
		Never raises for punishment failures so the warning itself still succeeds.
		"""

		if self.bot.postgres is None or not isinstance(target, discord.Member):
			return None

		config = StrikeConfig(await self.bot.get_config(self.guild))
		if not config.enabled or not config.thresholds:
			return None

		count = len(await self.active_strikes(target, config))
		threshold = config.thresholds.get(count)
		if threshold is None:
			return None

		action, duration = threshold
		reason = f"Reached {count} strikes (auto-escalation)"
		actor = self.guild.me

		try:
			if action == "mute":
				await self.mute(actor, target, reason, duration, notify=True)
				label = f"muted for {time_since(seconds=duration)}" if duration else "muted"
			elif action == "kick":
				await self.kick(actor, target, reason, notify=True)
				label = "kicked"
			elif action == "ban":
				await self.ban(actor, target, reason, duration, notify=True)
				label = f"banned for {time_since(seconds=duration)}" if duration else "banned"
			else:
				return None
		except AlreadyMuted:
			return f"{target} reached {count} strikes, but is already muted."
		except (AccessDenied, NotConfigured, commands.BotMissingPermissions, discord.Forbidden, discord.HTTPException) as error:
			self.bot.log.warn("strikes: could not %s %s at %s strikes in %s: %r", action, target, count, self.guild.id, error)
			return f"{target} reached {count} strikes, but the automatic {action} could not be applied."
		except Exception:
			self.bot.log.error("strikes: escalation %s failed for %s in %s.", action, target, self.guild.id, exc_info=True)
			return f"{target} reached {count} strikes, but the automatic {action} could not be applied."

		return f"{target} reached {count} strikes and was automatically {label}."


class Plugin(commands.Cog, name="User Infractions"):
	"""The commands displayed below allow people with Moderator permissions to issue punishments to users in a way that's as verbose or as vague as they want it to be.

	Each punishment command takes an optional reason (this does not include commands that undo a punishment i.e. unban/unmute) and has a sister that allows Moderators to issue the punishment for a set amount of time.
	Temporary punishments will be automatically expired after the length of it is complete, even across reboots.

	Should a temporary punishment expire whilst the bot is offline, the expiration will be automatically performed upon the next startup."""

	def __init__(self, bot):
		self.bot = bot

	async def error_handler(self, ctx, error, res):
		if isinstance(error, commands.CommandInvokeError):
			if isinstance(error.original, AlreadyMuted):
				await res("The user is already muted.")
				return True

			if isinstance(error.original, NotMuted):
				await res("The user hasn't been muted yet.")
				return True

			if isinstance(error.original, CannotPunish):
				await res(error.original.reason)
				return True

		return False

	async def check_perms(self, actor, target):
		if isinstance(target, discord.User):
			return

		if actor == target:
			raise CannotPunish("You can't use that command on yourself")

		actor_is_owner = await is_bot_owner(self.bot, actor)

		if not actor_is_owner and await is_bot_owner(self.bot, target):
			raise CannotPunish("You can't use that command on the bot owner")

		if target == actor.guild.owner:
			raise CannotPunish("The command doesn't work on the server owner")

		# Bot owners bypass Pulse's author-vs-target role hierarchy check.
		if not actor_is_owner and target.top_role >= actor.top_role and actor != actor.guild.owner:
			raise CannotPunish(f"Your highest role ({actor.top_role}) must be above {target}'s highest role ({target.top_role})")

		# Discord itself won't let the bot act on members at or above its top role.
		if target.top_role >= actor.guild.me.top_role:
			raise CannotPunish(f"My highest role ({actor.guild.me.top_role.mention}) needs to be above {target}'s highest role ({target.top_role.mention})")

	@access_control.require(access_control.Level.TRUSTED)
	@commands.command("bean",
		usage="bean <target:user> [reason:text]",
		hidden=True
	)
	@commands.bot_has_permissions(ban_members=True)
	async def bean(self, ctx, 
		target: discord.Member, 
		*, reason: str = "No reason given."
	):
		"""A little easter egg that allows you to pretend to ban a user."""

		await maybe_await(self.check_perms(ctx.author, target))
		await ctx.success(f"{target} (`{target.id}`) has been beaned for:\n{reason}")

	@access_control.require(access_control.Level.TRUSTED)
	@commands.command("moot",
		usage="moot <target:user> [reason:text]",
		hidden=True
	)
	@commands.bot_has_permissions(ban_members=True)
	async def moot(self, ctx, 
		target: discord.Member, 
		*, reason: str = "No reason given."
	):
		"""Like bean but for mutes ;)"""

		await maybe_await(self.check_perms(ctx.author, target))
		await ctx.success(f"{target} (`{target.id}`) has been mooted for:\n{reason}")

	@access_control.require(access_control.Level.MOD)
	@commands.command("ban",
		usage="ban <target:user> [reason:text]"
	)
	@commands.bot_has_permissions(ban_members=True)
	async def ban(self, ctx, 
		target: BanCandidateConverter, 
		*, reason: str = "No reason given."
	):
		"""Banishes a user from the server. Providing an ID allows for a hackban instead."""

		await maybe_await(self.check_perms(ctx.author, target))
		
		handler = await Handler.new(self.bot, ctx.guild)
		await handler.ban(ctx.author, target, reason, notify=True)

		await ctx.success(f"{target} (`{target.id}`) has been banned for:\n{reason}")

	@access_control.require(access_control.Level.MOD)
	@commands.command("tempban",
		usage="tempban <target:user> <duration:text> [reason:text]"
	)
	@commands.bot_has_permissions(ban_members=True)
	async def tempban(self, ctx, 
		target: BanCandidateConverter, 
		duration: DurationConverter, 
		*, reason: str = "No reason given."
	):
		"""Bans a user for a certain amount of time then unbans them afterwards."""

		await maybe_await(self.check_perms(ctx.author, target))
		
		handler = await Handler.new(self.bot, ctx.guild)
		await handler.ban(ctx.author, target, reason, duration, notify=True)

		await ctx.success(f"{target} (`{target.id}`) has been banned for {time_since(seconds=duration)} for:\n{reason}")

	@access_control.require(access_control.Level.MOD)
	@commands.command("unban",
		usage="unban <target:user>"
	)
	@commands.bot_has_permissions(ban_members=True)
	async def unban(self, ctx,
		target: BanCandidateConverter
	):
		"""Removes a ban placed on a provided user."""

		handler = await Handler.new(self.bot, ctx.guild)
		await handler.unban(ctx.author, target)
		
		await ctx.success(f"{target} (`{target.id}`) has been unbanned.")

	@access_control.require(access_control.Level.MOD)
	@commands.command("kick",
		usage="kick <target:user> [reason:text]"
	)
	@commands.bot_has_permissions(kick_members=True)
	async def kick(self, ctx,
		target: discord.Member,
		*, reason: str = "No reason given."
	):
		"""Kicks a user from the server."""

		await maybe_await(self.check_perms(ctx.author, target))
		
		handler = await Handler.new(self.bot, ctx.guild)
		await handler.kick(ctx.author, target, reason, notify=True)
		
		await ctx.success(f"{target} (`{target.id}`) has been kicked for:\n{reason}")

	@access_control.require(access_control.Level.MOD)
	@commands.command("mute",
		usage="mute <target:user> [reason:text]"
	)
	@commands.bot_has_permissions(manage_roles=True)
	async def mute(self, ctx,
		target: discord.Member,
		*, reason: str = "No reason given."
	):
		"""Gives the provided user the configured mute role."""

		await maybe_await(self.check_perms(ctx.author, target))
		
		handler = await Handler.new(self.bot, ctx.guild)
		await handler.mute(ctx.author, target, reason, notify=True)
		
		await ctx.success(f"{target} (`{target.id}`) has been muted for:\n{reason}")

	@access_control.require(access_control.Level.MOD)
	@commands.command("tempmute",
		usage="tempmute <target:user> <duration:text> [reason:text]"
	)
	@commands.bot_has_permissions(manage_roles=True)
	async def tempmute(self, ctx,
		target: discord.Member,
		duration: DurationConverter,
		*, reason: str = "No reason given."
	):
		"""Temporarily adds the mute role to a user then removes it after."""

		await maybe_await(self.check_perms(ctx.author, target))

		handler = await Handler.new(self.bot, ctx.guild)
		await handler.mute(ctx.author, target, reason, duration, notify=True)

		await ctx.success(f"{target} (`{target.id}`) has been muted for {time_since(seconds=duration)} for:\n{reason}")

	@access_control.require(access_control.Level.MOD)
	@commands.command("unmute",
		usage="unmute <target:user>"
	)
	@commands.bot_has_permissions(manage_roles=True)
	async def unmute(self, ctx,
		target: discord.Member
	):
		"""Removes the configured mute role from the user."""

		await maybe_await(self.check_perms(ctx.author, target))

		handler = await Handler.new(self.bot, ctx.guild)
		await handler.unmute(ctx.author, target)

		await ctx.success(f"{target} (`{target.id}`) has been unmuted.")

	@access_control.require(access_control.Level.MOD)
	@commands.command("warn",
		usage="warn <target:user> <reason:text>",
		aliases=["addstrike", "strikeadd"]
	)
	async def warn(self, ctx,
		target: discord.Member,
		*, reason: str
	):
		"""Issues a logged warning to the provided user."""

		await maybe_await(self.check_perms(ctx.author, target))
		
		handler = await Handler.new(self.bot, ctx.guild)
		await handler.warn(ctx.author, target, reason, notify=True)

		message = f"{target} (`{target.id}`) has been warned for:\n{reason}"
		escalation = getattr(handler, "last_strike_escalation", None)
		if escalation:
			message += f"\n{escalation}"

		await ctx.success(message)

	async def _is_mod(self, ctx):
		from plugins.access_control import Config as AccessConfig, Plugin as AccessPlugin

		if await is_bot_owner(self.bot, ctx.author):
			return True
		config = await AccessConfig.new(self.bot, ctx.guild)
		return config.can_use(ctx.author, ctx.command, AccessPlugin.Level.MOD)

	@commands.command("strikes",
		usage="strikes [target:user]",
		aliases=["strike"]
	)
	async def strikes(self, ctx,
		target: discord.Member = None
	):
		"""Shows active strikes (warnings), recent reasons and the next escalation. Anyone can check themselves; moderators can check anyone."""

		if target is None:
			target = ctx.author

		if target != ctx.author and not await self._is_mod(ctx):
			await ctx.error("Only moderators can check someone else's strikes.")
			return

		handler = await Handler.new(self.bot, ctx.guild)
		config = await StrikeConfig.new(self.bot, ctx.guild)
		rows = await handler.active_strikes(target, config)
		count = len(rows)

		lines = [f"**{target}** (`{target.id}`) has **{count}** active strike{'s' if count != 1 else ''}."]
		if not config.enabled:
			lines.append("Strike escalation is currently disabled in this server.")
		else:
			window = f"in the last {config.window_days} days" if config.window_days else "all-time"
			lines.append(f"Counting warnings {window}.")

			nxt = config.next_threshold(count)
			if nxt is not None:
				action, duration = config.thresholds[nxt]
				detail = action
				if duration and action in ("mute", "ban"):
					detail += f" for {time_since(seconds=duration)}"
				lines.append(f"Next escalation: {detail} at {nxt} strikes ({nxt - count} more).")
			elif config.thresholds:
				lines.append("No further escalation thresholds are configured above this count.")

		if rows:
			lines.append("")
			lines.append("Recent warnings:")
			for row in rows[:5]:
				created = row["created_at"]
				stamp = created.strftime("%d/%m/%y %H:%M") if created else "unknown time"
				reason = (row["reason"] or "No reason given.").replace("\n", " ")
				if len(reason) > 150:
					reason = reason[:147] + "..."
				lines.append(f"• #{row['id']} ({stamp}): {reason}")

		await ctx.send("\n".join(lines))

	@access_control.require(access_control.Level.MOD)
	@commands.command("clearstrikes",
		usage="clearstrikes <target:user>",
		aliases=["resetstrikes"]
	)
	async def clearstrikes(self, ctx,
		target: discord.Member
	):
		"""Resets a member's active strike count without deleting their infraction history."""

		handler = await Handler.new(self.bot, ctx.guild)
		await handler.reset_strikes(target)

		await ctx.success(f"{target} (`{target.id}`)'s active strikes have been reset. Their infraction history is unchanged.")

	@commands.group("inf",
		usage="inf",
		aliases=["infractions"],
		invoke_without_command=True
	)
	async def inf(self, ctx):
		"""This allows you to see and delete infractions."""

		raise MissingSubcommand()

	@access_control.require(access_control.Level.ADMIN)
	@inf.command("clear",
		usage="inf clear <target:user|num>"
	)
	async def inf_clear(self, ctx,
		target: Union[BanCandidateConverter, int]
	):
		"""Admins can wipe a user's infractions or delete a specific one with this command."""

		async with self.bot.postgres.acquire() as con:
			if isinstance(target, (discord.Member, discord.User)):
				search_id = target.id
				query = """DELETE FROM infractions WHERE target_id = $1 AND guild_id = $2 RETURNING *;"""

			else:
				search_id = target
				query = """DELETE FROM infractions WHERE id = $1 AND guild_id = $2 RETURNING *;"""

			cases = await con.fetch(query, search_id, ctx.guild.id)

			if not cases:
				raise LookupFailed("infractions")

			await ctx.success(f"{len(cases)} infractions have been cleared.")

	async def _fetch_case(self, guild_id, case_id):
		async with self.bot.postgres.acquire() as con:
			return await con.fetchrow(CASE_SELECT + " WHERE id = $1 AND guild_id = $2;", case_id, guild_id)

	async def _case_status(self, guild_id, case_id):
		"""Describe whether a temporary punishment for this case is still scheduled."""

		try:
			async with self.bot.postgres.acquire() as con:
				rows = await con.fetch(
					"""SELECT event, expire_at FROM timers
					   WHERE event IN ('temp_ban', 'temp_mute')
					     AND (extras->>'case_id') = $1
					     AND (extras->>'guild_id') = $2;""",
					str(case_id), str(guild_id),
				)
		except Exception:
			return None
		if not rows:
			return "Recorded"
		row = rows[0]
		kind = "ban" if row["event"] == "temp_ban" else "mute"
		unix = case_unix(row["expire_at"])
		if unix is None:
			return f"Temporary {kind} still scheduled"
		return f"Temporary {kind} active • expires <t:{unix}:F> (<t:{unix}:R>)"

	async def _send_case(self, ctx, case_id):
		row = await self._fetch_case(ctx.guild.id, case_id)
		if row is None:
			return await ctx.error(f"No case **#{case_id}** was found in this server.")
		status = await self._case_status(ctx.guild.id, case_id)
		await ctx.send(embed=build_case_embed(ctx.guild, row, status), allowed_mentions=discord.AllowedMentions.none())

	@access_control.require(access_control.Level.MOD)
	@commands.command("case",
		usage="case <id:num>",
		aliases=["infinfo", "caseinfo"]
	)
	@commands.guild_only()
	async def case(self, ctx, case_id: int):
		"""Shows the details of one infraction case: action, target, moderator, reason and time."""

		await self._send_case(ctx, case_id)

	@access_control.require(access_control.Level.MOD)
	@commands.command("reason",
		usage="reason <id:num> <new reason:text>",
		aliases=["editreason", "casereason"]
	)
	@commands.guild_only()
	async def reason(self, ctx, case_id: int, *, new_reason: str = ""):
		"""Changes the reason stored on an infraction case."""

		new_reason = (new_reason or "").strip()
		if not new_reason:
			return await ctx.error("Please provide the new reason: `-reason <id> <new reason>`.")
		if len(new_reason) > MAX_REASON_LENGTH:
			return await ctx.error(f"The reason is too long ({len(new_reason)} characters). Keep it to {MAX_REASON_LENGTH} characters or fewer.")

		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow(CASE_SELECT + " WHERE id = $1 AND guild_id = $2;", case_id, ctx.guild.id)
			if row is None:
				return await ctx.error(f"No case **#{case_id}** was found in this server.")
			await con.execute(
				"UPDATE infractions SET reason = $1 WHERE id = $2 AND guild_id = $3;",
				new_reason, case_id, ctx.guild.id,
			)

		old_reason = row["reason"] or "No reason given."
		embed = discord.Embed(
			title=f"✏️ Case #{case_id} • Reason updated",
			description=f"{CASE_TYPE_EMOJI.get(row['type_id'], '📄')} {case_type_name(row['type_id'])} • Target: {_user_ref(ctx.guild, row['target_id'])}",
			colour=constants.EMBED_COLOUR,
		)
		embed.add_field(name="Old reason", value=old_reason[:1024], inline=False)
		embed.add_field(name="New reason", value=new_reason[:1024], inline=False)
		embed.set_footer(text=f"Updated by {ctx.author} ({ctx.author.id})")
		await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

	async def _member_history(self, ctx, target):
		async with self.bot.postgres.acquire() as con:
			cases = await con.fetch(
				CASE_SELECT + """ WHERE (target_id = $1 OR actor_id = $1) AND guild_id = $2
					   ORDER BY id DESC;""",
				target.id, ctx.guild.id,
			)
		if not cases:
			raise LookupFailed("infractions")
		received = sum(1 for c in cases if c["target_id"] == target.id)
		issued = len(cases) - received
		description = f"Infractions involving {target.mention} (`{target.id}`): **{received}** received, **{issued}** issued as moderator."
		pages = build_history_pages(ctx.guild, cases, f"📋 Infraction history • {target}", description)
		await send_history(ctx, pages)

	@access_control.require(access_control.Level.MOD)
	@commands.command("history",
		usage="history [target:user]",
		aliases=["modhistory", "casehistory"]
	)
	@commands.guild_only()
	async def history(self, ctx, target: BanCandidateConverter = None):
		"""Shows a member's infraction history (received and issued) with page buttons."""

		if target is None:
			target = ctx.author
		await self._member_history(ctx, target)

	@access_control.require(access_control.Level.MOD)
	@inf.command("search",
		usage="inf search <target:user|num>"
	)
	async def inf_search(self, ctx,
		target: Union[BanCandidateConverter, int]
	):
		"""Fetches a specific infraction with the provided ID or lists a user's infractions."""

		if isinstance(target, int):
			return await self._send_case(ctx, target)
		await self._member_history(ctx, target)

	@access_control.require(access_control.Level.MOD)
	@inf.command("recent",
		usage="inf recent"
	)
	async def inf_recent(self, ctx):
		"""Shows the most recent infractions for the server."""

		async with self.bot.postgres.acquire() as con:
			cases = await con.fetch(
				CASE_SELECT + """ WHERE guild_id = $1
					   ORDER BY id DESC;""",
				ctx.guild.id,
			)
		if not cases:
			raise LookupFailed("infractions")

		pages = build_history_pages(ctx.guild, cases, f"📋 Recent infractions • {ctx.guild.name}")
		await send_history(ctx, pages)

	@commands.Cog.listener()
	async def on_temp_mute_expire(self, target_id, guild_id, case_id):
		guild = self.bot.get_guild(guild_id)
		target = guild.get_member(target_id)
		config = await Handler.new(self.bot, guild)

		if not guild.me.guild_permissions.manage_roles or config.mute_role is None:
			return

		if target is not None:
			if config.mute_role not in target.roles:
				return

			await config.unmute(guild.me, target, case_id)

		else:
			async with self.bot.postgres.acquire() as con:
				query = """SELECT role_ids FROM persistent_roles
						   WHERE user_id = $1 AND guild_id = $2;"""

				persistent_roles = await con.fetchval(query, target_id, guild.id)

				if persistent_roles:
					roles_as_list = literal_eval(persistent_roles)
					if config.mute_role.id in roles_as_list:
						roles_as_list.remove(config.mute_role.id)

					query = """UPDATE persistent_roles SET role_ids = $1
							   WHERE user_id = $2 AND guild_id = $3;"""

					await con.execute(query, str(roles_as_list), target_id, guild.id)

	@commands.Cog.listener()
	async def on_temp_ban_expire(self, target_id, guild_id, case_id):
		guild = self.bot.get_guild(guild_id)

		if not guild.me.guild_permissions.ban_members:
			return

		target = await self.bot.fetch_user(target_id)
		if target is None:
			return

		try:
			handler = await Handler.new(self.bot, guild)
			await handler.unban(guild.me, target, case_id)

		except:
			pass

	@commands.Cog.listener()
	async def on_member_unban(self, guild, user):
		expiring_timer = state.timer_handler.get("temp_ban", {
				"target_id": user.id,
				"guild_id": guild.id
			}
		)

		if expiring_timer is not None:
			await expiring_timer.cancel()

	@commands.Cog.listener("on_member_update")
	async def on_premature_unmute(self, before, after):
		config = await Handler.new(self.bot, after.guild)

		if before.roles == after.roles or config.mute_role is None:
			return

		if config.mute_role not in after.roles and config.mute_role in before.roles:
			expiring_timer = state.timer_handler.get("temp_mute", {
					"target": after.id,
					"guild": after.guild.id
				}
			)

			if expiring_timer is not None:
				await expiring_timer.cancel()


async def setup(bot):
	cog = Plugin(bot)
	await bot.add_cog(cog)