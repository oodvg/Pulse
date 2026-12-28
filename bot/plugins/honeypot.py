"""Honeypot anti-spam / compromised-account trap channel.

Any non-exempt member who posts in the configured `honeypot.channel` has their
message deleted and is softbanned (default), banned, kicked or muted through
Pulse's infractions system. Admins can inspect the configuration with
`-honeypot status` and post the warning embed with `-honeypot setup`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import discord
from discord.ext import commands

import core.constants as constants
import ext.state as state

from ext.exceptions import AccessDenied, NotConfigured
from plugins.infractions import AlreadyMuted, Handler as InfractionHandler

log = logging.getLogger("pulse:bot")

MOD_LEVEL = 90
ADMIN_LEVEL = 100

ACTIONS = ("softban", "ban", "kick", "mute")
DEFAULT_ACTION = "softban"
DEFAULT_MUTE_DURATION = 3600
DEFAULT_DELETE_MESSAGE_SECONDS = 3600
MAX_DELETE_MESSAGE_SECONDS = 604800
DEFAULT_REASON = "Triggered anti-spam honeypot channel"
SOFTBAN_UNBAN_REASON = "Honeypot softban cleanup"

ALERT_COLOUR = 0xED4245
WARN_COLOUR = 0xE67E22
WARNING_TITLE = "\u26A0\uFE0F Do Not Post Here \u2014 Anti-Spam Honeypot"

MOD_LOG_EVENTS = {
	"MEMBER_BAN", "MEMBER_TEMPBAN", "MEMBER_KICK", "MEMBER_MUTE", "MEMBER_TEMPMUTE", "MEMBER_WARN",
}

ACTION_LABELS = {
	"softban": "Softban (ban + unban, recent messages deleted)",
	"ban": "Ban",
	"kick": "Kick",
	"mute": "Mute",
}

ACTION_PAST = {
	"softban": "softbanned",
	"ban": "banned",
	"kick": "kicked",
	"mute": "muted",
}

DEFAULT_DM_MESSAGE = (
	"You posted in the automated anti-spam honeypot channel in **{guild}**, so you were {action}.\n\n"
	"That channel is a trap for compromised accounts and spam bots; regular members never need to post there.\n\n"
	"If your account may have been compromised: change your Discord password, enable two-factor "
	"authentication, and scan your computer for malware or token-stealing apps.\n\n"
	"If this was a mistake, contact the server staff to appeal."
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


def _id_set(values):
	result = set()
	if values is None:
		return result
	if isinstance(values, (int, str)):
		values = [values]
	if not isinstance(values, (list, tuple, set)):
		return result
	for value in values:
		parsed = _as_int(value)
		if parsed is not None:
			result.add(parsed)
	return result


def normalize_action(value) -> str:
	text = str(value or "").strip().lower().replace("-", "").replace("_", "")
	if text in ("softban", "soft"):
		return "softban"
	if text in ACTIONS:
		return text
	return DEFAULT_ACTION


class HoneypotConfig:
	def __init__(self, config):
		config = config if isinstance(config, dict) else {}
		raw = config.get("honeypot") or {}
		if not isinstance(raw, dict):
			raw = {}
		self.raw_config = config

		self.channel = _as_int(raw.get("channel"))
		self.action = normalize_action(raw.get("action"))

		duration = _as_int(raw.get("mute_duration"), DEFAULT_MUTE_DURATION)
		self.mute_duration = duration if duration and duration > 0 else None

		seconds = _as_int(raw.get("delete_message_seconds"), DEFAULT_DELETE_MESSAGE_SECONDS)
		if seconds is None:
			seconds = DEFAULT_DELETE_MESSAGE_SECONDS
		self.delete_message_seconds = max(0, min(seconds, MAX_DELETE_MESSAGE_SECONDS))

		self.log_channel = _as_int(raw.get("log_channel"))
		self.ignored_roles = _id_set(raw.get("ignored_roles"))
		self.ignored_users = _id_set(raw.get("ignored_users"))
		self.dm_user = _as_bool(raw.get("dm_user"), True)
		dm_message = raw.get("dm_message")
		self.dm_message = str(dm_message) if dm_message else DEFAULT_DM_MESSAGE
		reason = raw.get("reason")
		self.reason = str(reason).strip() if reason and str(reason).strip() else DEFAULT_REASON

	@property
	def enabled(self) -> bool:
		return self.channel is not None

	@classmethod
	async def new(cls, bot, guild):
		try:
			config = await bot.get_config(guild)
		except Exception:
			config = {}
		return cls(config or {})

	def fallback_log_channel(self):
		"""First configured logs channel that receives moderation events."""

		logs = self.raw_config.get("logs") or {}
		if not isinstance(logs, dict):
			return None
		for channel_id, events in logs.items():
			if isinstance(events, str):
				events = [events]
			if not isinstance(events, (list, tuple, set)):
				continue
			if {str(e).strip().upper() for e in events} & MOD_LOG_EVENTS:
				return _as_int(channel_id)
		return None


def access_level(member, config) -> int:
	"""Highest access_control level granted by the member's roles."""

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


def is_trap_channel(channel, trap_id) -> bool:
	if trap_id is None or channel is None:
		return False
	if getattr(channel, "id", None) == trap_id:
		return True
	# Threads created inside the trap channel count as the trap too.
	return isinstance(channel, discord.Thread) and getattr(channel, "parent_id", None) == trap_id


def exemption_reason(message, config, *, bot_owner=False):
	"""Return why the author is exempt from the trap, or None."""

	author = message.author
	guild = message.guild

	if getattr(author, "bot", False):
		return "bot"
	# Guild messages normally carry a Member; accept duck-typed members in tests.
	if not isinstance(author, discord.Member) and not hasattr(author, "guild_permissions"):
		return "non-member"
	if getattr(message, "webhook_id", None) is not None:
		return "webhook"
	if getattr(guild, "owner_id", None) == author.id:
		return "server owner"
	if bot_owner:
		return "bot owner"
	perms = getattr(author, "guild_permissions", None)
	if perms is not None and getattr(perms, "administrator", False):
		return "administrator"
	if access_level(author, config.raw_config) >= MOD_LEVEL:
		return "moderator"
	if author.id in config.ignored_users:
		return "ignored user"
	if {getattr(role, "id", role) for role in getattr(author, "roles", []) or []} & config.ignored_roles:
		return "ignored role"
	return None


def hierarchy_problem(guild, member) -> str | None:
	me = getattr(guild, "me", None)
	if me is None:
		return None
	top = getattr(member, "top_role", None)
	my_top = getattr(me, "top_role", None)
	if top is None or my_top is None:
		return None
	try:
		if top >= my_top:
			return f"{member}'s highest role ({top}) is not below my highest role ({my_top})"
	except TypeError:
		return None
	return None


def can_manage_honeypot(member, guild, config, *, bot_owner=False) -> bool:
	if bot_owner:
		return True
	if guild is not None and getattr(guild, "owner_id", None) == getattr(member, "id", None):
		return True
	perms = getattr(member, "guild_permissions", None)
	if perms is not None and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)):
		return True
	return access_level(member, config) >= ADMIN_LEVEL


def _utcnow():
	return datetime.now(timezone.utc)


def format_age(when, now=None) -> str:
	if when is None:
		return "unknown"
	now = now or _utcnow()
	if when.tzinfo is None:
		when = when.replace(tzinfo=timezone.utc)
	seconds = max(0, int((now - when).total_seconds()))
	days = seconds // 86400
	if days >= 365:
		years, rest = divmod(days, 365)
		return f"{years}y {rest}d"
	if days >= 1:
		return f"{days}d {(seconds % 86400) // 3600}h"
	if seconds >= 3600:
		return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
	return f"{seconds // 60}m"


def format_when(when) -> str:
	if when is None:
		return "unknown"
	stamp = int(when.timestamp())
	return f"<t:{stamp}:f> (<t:{stamp}:R>, {format_age(when)} old)"


def snippet(message, limit=900) -> str:
	content = (getattr(message, "content", "") or "").strip()
	attachments = len(getattr(message, "attachments", None) or [])
	stickers = len(getattr(message, "stickers", None) or [])
	if content:
		text = discord.utils.escape_markdown(content)
		if len(text) > limit:
			text = text[: limit - 1] + "\u2026"
	else:
		text = "*(no text)*"
	extras = []
	if attachments:
		extras.append(f"{attachments} attachment{'s' if attachments != 1 else ''}")
	if stickers:
		extras.append(f"{stickers} sticker{'s' if stickers != 1 else ''}")
	if extras:
		text += "\n*" + ", ".join(extras) + "*"
	return text


def build_dm_text(config: HoneypotConfig, guild) -> str:
	action_word = {
		"softban": "removed from the server (softbanned)",
		"ban": "banned",
		"kick": "kicked",
		"mute": "muted",
	}[config.action]
	template = config.dm_message
	try:
		return template.format(guild=getattr(guild, "name", guild), action=action_word, server=getattr(guild, "name", guild))[:2000]
	except (KeyError, IndexError, ValueError):
		return template[:2000]


def warning_embed(config: HoneypotConfig, guild) -> discord.Embed:
	action_text = {
		"softban": "an automatic **softban**: you are removed from the server and your recent messages are deleted. "
			"If your account was compromised, secure it and you can rejoin with a new invite.",
		"ban": "an automatic **ban** from this server.",
		"kick": "an automatic **kick** from this server.",
		"mute": "an automatic **mute**.",
	}[config.action]
	embed = discord.Embed(
		title=WARNING_TITLE,
		colour=discord.Colour(ALERT_COLOUR),
		description=(
			"This channel is an **automated trap** for compromised accounts and spam bots.\n\n"
			f"Posting, uploading or sending anything here triggers {action_text}\n\n"
			"**Do not type here.** Regular members never need to use this channel."
		),
	)
	embed.set_footer(text=f"{getattr(guild, 'name', 'This server')} \u2022 Protected by Pulse")
	return embed


class Plugin(commands.Cog, name="Honeypot"):
	"""Anti-spam honeypot trap channel."""

	def __init__(self, bot):
		self.bot = bot
		self._in_progress: set[tuple[int, int]] = set()

	# ---------------------------------------------------------------- trap

	async def _delete_message(self, message) -> bool:
		try:
			await message.delete()
			return True
		except (discord.NotFound, discord.Forbidden, discord.HTTPException):
			return False
		except Exception:
			log.debug("honeypot: could not delete trap message.", exc_info=True)
			return False

	def _resolve_channel(self, guild, channel_id):
		if channel_id is None:
			return None
		channel = guild.get_channel(channel_id) if hasattr(guild, "get_channel") else None
		if channel is None and hasattr(guild, "get_thread"):
			channel = guild.get_thread(channel_id)
		if channel is None:
			channel = self.bot.get_channel(channel_id)
		return channel

	async def _log_channel(self, guild, config):
		channel = self._resolve_channel(guild, config.log_channel) if config.log_channel else None
		if channel is None:
			channel = self._resolve_channel(guild, config.fallback_log_channel())
		return channel

	async def _send_log(self, guild, config, embed):
		channel = await self._log_channel(guild, config)
		if channel is None:
			return False
		try:
			await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
			return True
		except Exception:
			log.warning("honeypot: could not send alert to log channel in %s.", guild.id, exc_info=True)
			return False

	async def _dm(self, member, config, guild) -> bool | None:
		if not config.dm_user:
			return None
		try:
			await member.send(build_dm_text(config, guild))
			return True
		except discord.HTTPException:
			return False
		except Exception:
			return False

	async def _record(self, guild, member, event, reason):
		if getattr(self.bot, "postgres", None) is None:
			return None
		try:
			handler = await InfractionHandler.new(self.bot, guild)
			return await handler.insert(guild.me, member, event, reason)
		except Exception:
			log.warning("honeypot: could not record %s infraction in %s.", event, guild.id, exc_info=True)
			return None

	async def _schedule_unmute(self, guild, member, case, duration):
		handler_timers = getattr(state, "timer_handler", None)
		if duration is None or handler_timers is None:
			return
		try:
			from datetime import timedelta
			from ext.utils import utcnow

			await handler_timers.new(
				event="temp_mute",
				expire_at=utcnow() + timedelta(seconds=duration),
				extras={"target_id": member.id, "guild_id": guild.id, "case_id": case},
			)
		except Exception:
			log.warning("honeypot: could not schedule unmute in %s.", guild.id, exc_info=True)

	async def _enforce(self, guild, member, config) -> tuple[bool, str]:
		"""Run the configured action. Returns (success, detail)."""

		me = guild.me
		perms = getattr(me, "guild_permissions", None)
		reason = config.reason
		audit = f"{me}: {reason}"
		action = config.action

		try:
			if action in ("ban", "softban"):
				if perms is not None and not getattr(perms, "ban_members", True):
					return False, "I am missing the Ban Members permission."
				await guild.ban(member, reason=audit, delete_message_seconds=config.delete_message_seconds)
				if action == "softban":
					try:
						await guild.unban(member, reason=SOFTBAN_UNBAN_REASON)
					except Exception:
						await self._record(guild, member, "ban", reason)
						return False, "Banned, but the softban unban failed, so the user is still banned."
					await self._record(guild, member, "kick", f"Softban: {reason}")
					return True, ""
				await self._record(guild, member, "ban", reason)
				return True, ""

			if action == "kick":
				if perms is not None and not getattr(perms, "kick_members", True):
					return False, "I am missing the Kick Members permission."
				await guild.kick(member, reason=audit)
				await self._record(guild, member, "kick", reason)
				return True, ""

			# mute
			if perms is not None and not getattr(perms, "manage_roles", True):
				return False, "I am missing the Manage Roles permission."
			handler = await InfractionHandler.new(self.bot, guild)
			mute_role = handler.mute_role
			if mute_role is None:
				return False, "No mute role is configured (infractions.mute_role)."
			if mute_role not in member.roles:
				await member.add_roles(mute_role, reason=audit)
			case = await self._record(guild, member, "mute", reason)
			await self._schedule_unmute(guild, member, case, config.mute_duration)
			return True, ""
		except discord.Forbidden:
			return False, "Discord refused the action (missing permissions or role hierarchy)."
		except discord.HTTPException as error:
			return False, f"Discord error: {error}"
		except (AccessDenied, NotConfigured, AlreadyMuted, commands.BotMissingPermissions) as error:
			return False, f"Could not apply the action: {error!r}"

	def build_alert(self, message, config, *, action_taken, dm_result, warning=None, case=None):
		author = message.author
		guild = message.guild
		embed = discord.Embed(
			title="\U0001F36F Honeypot triggered" if warning is None else "\u26A0\uFE0F Honeypot triggered \u2014 no action taken",
			colour=discord.Colour(ALERT_COLOUR if warning is None else WARN_COLOUR),
			timestamp=_utcnow(),
		)
		embed.add_field(name="User", value=f"{author.mention} ({author})\nID: `{author.id}`", inline=True)
		embed.add_field(name="Action", value=action_taken, inline=True)
		embed.add_field(
			name="Account created",
			value=format_when(getattr(author, "created_at", None)),
			inline=False,
		)
		joined = getattr(author, "joined_at", None)
		embed.add_field(
			name="Joined server",
			value=(f"<t:{int(joined.timestamp())}:f> (<t:{int(joined.timestamp())}:R>)" if joined else "unknown"),
			inline=False,
		)
		channel = message.channel
		embed.add_field(name="Trap channel", value=getattr(channel, "mention", str(channel)), inline=True)
		if dm_result is None:
			dm_text = "Not sent (disabled)"
		else:
			dm_text = "Delivered" if dm_result else "Failed (DMs closed)"
		embed.add_field(name="DM notice", value=dm_text, inline=True)
		if case is not None:
			embed.add_field(name="Case", value=f"#{case}", inline=True)
		embed.add_field(name="Message", value=snippet(message)[:1024], inline=False)
		if warning:
			embed.add_field(name="Warning", value=warning[:1024], inline=False)
		embed.set_footer(text=f"User ID: {author.id} \u2022 Guild ID: {guild.id}")
		avatar = getattr(getattr(author, "display_avatar", None), "url", None)
		if avatar:
			embed.set_thumbnail(url=avatar)
		return embed

	@commands.Cog.listener("on_message")
	async def honeypot_trap(self, message):
		guild = message.guild
		if guild is None:
			return
		if getattr(message.author, "bot", False) or getattr(message, "webhook_id", None) is not None:
			return

		config = await HoneypotConfig.new(self.bot, guild)
		if not config.enabled or not is_trap_channel(message.channel, config.channel):
			return

		bot_owner = False
		try:
			bot_owner = bool(await self.bot.is_owner(message.author)) or bool(await self.bot.is_global_admin(message.author))
		except Exception:
			bot_owner = False

		if exemption_reason(message, config, bot_owner=bot_owner) is not None:
			return

		author = message.author
		key = (guild.id, author.id)
		if key in self._in_progress:
			# Spam burst: clean up the extra message without repeating the punishment.
			await self._delete_message(message)
			return
		self._in_progress.add(key)
		try:
			await self._handle_trigger(message, config)
		except Exception:
			log.error("honeypot: unexpected error handling %s in %s.", author.id, guild.id, exc_info=True)
		finally:
			self._in_progress.discard(key)

	async def _handle_trigger(self, message, config):
		guild = message.guild
		author = message.author

		await self._delete_message(message)

		problem = hierarchy_problem(guild, author)
		if problem is not None:
			alert = self.build_alert(
				message, config,
				action_taken="None (role hierarchy)",
				dm_result=None,
				warning=f"I can't punish this member: {problem}. Their trap message was deleted if possible.",
			)
			await self._send_log(guild, config, alert)
			return

		dm_result = await self._dm(author, config, guild)
		ok, detail = await self._enforce(guild, author, config)

		if ok:
			label = ACTION_LABELS[config.action]
			if config.action == "mute" and config.mute_duration:
				label += f" for {format_age_duration(config.mute_duration)}"
			elif config.action in ("ban", "softban"):
				label += f" \u2022 deleted messages from the last {format_age_duration(config.delete_message_seconds)}"
			alert = self.build_alert(message, config, action_taken=label, dm_result=dm_result)
		else:
			alert = self.build_alert(
				message, config,
				action_taken=f"Failed ({ACTION_PAST[config.action]} not applied)",
				dm_result=dm_result,
				warning=detail,
			)
		await self._send_log(guild, config, alert)

	# ------------------------------------------------------------ commands

	async def _is_admin(self, ctx) -> bool:
		config = await self.bot.get_config(ctx.guild) or {}
		bot_owner = False
		for check in ("is_owner", "is_global_admin"):
			func = getattr(self.bot, check, None)
			if func is None:
				continue
			try:
				if await func(ctx.author):
					bot_owner = True
					break
			except Exception:
				continue
		return can_manage_honeypot(ctx.author, ctx.guild, config, bot_owner=bot_owner)

	async def _deny(self, ctx):
		return await ctx.error(
			"Only admins (Administrator, Manage Server, access level 100, or the server owner) can manage the honeypot."
		)

	def _permission_report(self, guild, config) -> list[str]:
		lines = []
		me = getattr(guild, "me", None)
		trap = self._resolve_channel(guild, config.channel) if config.channel else None
		if config.channel and trap is None:
			lines.append(f"\u274C Trap channel `{config.channel}` was not found.")
			return lines
		if trap is not None and me is not None:
			perms = trap.permissions_for(me)
			for attr, label in (("view_channel", "View Channel"), ("manage_messages", "Manage Messages")):
				ok = getattr(perms, attr, False)
				lines.append(f"{'\u2705' if ok else '\u274C'} {label} in {trap.mention}")
		if me is not None:
			gp = me.guild_permissions
			needed = {
				"softban": ("ban_members", "Ban Members"),
				"ban": ("ban_members", "Ban Members"),
				"kick": ("kick_members", "Kick Members"),
				"mute": ("manage_roles", "Manage Roles"),
			}[config.action]
			ok = getattr(gp, needed[0], False)
			lines.append(f"{'\u2705' if ok else '\u274C'} {needed[1]}")
			if config.action == "mute":
				mute_role_id = _as_int(((config.raw_config.get("infractions") or {}) if isinstance(config.raw_config.get("infractions"), dict) else {}).get("mute_role"))
				lines.append(f"{'\u2705' if mute_role_id else '\u274C'} Mute role configured (infractions.mute_role)")
		return lines

	@commands.guild_only()
	@commands.group("honeypot", usage="honeypot [status|setup] [#channel]", aliases=["hp"], invoke_without_command=True)
	async def honeypot(self, ctx):
		"""Show the honeypot trap configuration (admin)."""

		if not await self._is_admin(ctx):
			return await self._deny(ctx)
		await self._send_status(ctx)

	@honeypot.command("status", usage="honeypot status")
	async def honeypot_status(self, ctx):
		"""Show the honeypot trap configuration (admin)."""

		if not await self._is_admin(ctx):
			return await self._deny(ctx)
		await self._send_status(ctx)

	async def _send_status(self, ctx):
		config = await HoneypotConfig.new(self.bot, ctx.guild)
		guild = ctx.guild
		embed = discord.Embed(
			title="\U0001F36F Honeypot status",
			colour=discord.Colour(constants.EMBED_COLOUR),
		)
		embed.add_field(name="Enabled", value="Yes" if config.enabled else "No (set `honeypot.channel`)", inline=True)
		embed.add_field(
			name="Trap channel",
			value=f"<#{config.channel}>" if config.channel else "Not set",
			inline=True,
		)
		embed.add_field(name="Action", value=ACTION_LABELS[config.action], inline=False)
		if config.action == "mute":
			embed.add_field(
				name="Mute duration",
				value=format_age_duration(config.mute_duration) if config.mute_duration else "Permanent",
				inline=True,
			)
		embed.add_field(
			name="Delete message seconds",
			value=f"{config.delete_message_seconds} ({format_age_duration(config.delete_message_seconds)})",
			inline=True,
		)
		embed.add_field(name="DM user", value="Yes" if config.dm_user else "No", inline=True)
		if config.log_channel:
			log_text = f"<#{config.log_channel}>"
		else:
			fallback = config.fallback_log_channel()
			log_text = f"<#{fallback}> (mod log fallback)" if fallback else "None"
		embed.add_field(name="Log channel", value=log_text, inline=True)
		embed.add_field(
			name="Exempt roles",
			value=", ".join(f"<@&{r}>" for r in sorted(config.ignored_roles)) or "None",
			inline=False,
		)
		embed.add_field(
			name="Exempt users",
			value=", ".join(f"<@{u}>" for u in sorted(config.ignored_users)) or "None",
			inline=False,
		)
		embed.add_field(name="Reason", value=config.reason[:1024], inline=False)
		report = self._permission_report(guild, config)
		if report:
			embed.add_field(name="Bot permissions", value="\n".join(report)[:1024], inline=False)
		embed.set_footer(text="Always exempt: bots, server owner, bot owners, administrators, moderators (level 90+)")
		await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

	@honeypot.command("setup", usage="honeypot setup [#channel]")
	async def honeypot_setup(self, ctx, channel: discord.TextChannel = None):
		"""Post the honeypot warning embed in the trap channel (admin)."""

		if not await self._is_admin(ctx):
			return await self._deny(ctx)
		config = await HoneypotConfig.new(self.bot, ctx.guild)
		target = channel
		if target is None:
			if not config.channel:
				return await ctx.error(
					"No trap channel is configured. Set `honeypot.channel` in the server config, "
					"or run `-honeypot setup #channel`."
				)
			target = self._resolve_channel(ctx.guild, config.channel)
			if target is None:
				return await ctx.error(f"The configured trap channel `{config.channel}` was not found.")

		me = ctx.guild.me
		if me is not None and hasattr(target, "permissions_for"):
			perms = target.permissions_for(me)
			if not (getattr(perms, "send_messages", True) and getattr(perms, "embed_links", True)):
				return await ctx.error(f"I need permission to send messages and embed links in {target.mention}.")

		try:
			await target.send(embed=warning_embed(config, ctx.guild), allowed_mentions=discord.AllowedMentions.none())
		except discord.HTTPException:
			return await ctx.error(f"I couldn't post the warning in {target.mention}.")

		note = f"Posted the honeypot warning in {target.mention}."
		if config.channel != target.id:
			note += (
				f" Note: `honeypot.channel` is "
				+ (f"currently <#{config.channel}>" if config.channel else "not set")
				+ f", so set it to `{target.id}` in the server config for the trap to watch this channel."
			)
		await ctx.success(note)


def format_age_duration(seconds) -> str:
	if seconds is None:
		return "permanent"
	seconds = int(seconds)
	if seconds <= 0:
		return "0s"
	parts = []
	for unit, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
		value, seconds = divmod(seconds, size)
		if value:
			parts.append(f"{value}{unit}")
	return " ".join(parts)


async def setup(bot):
	await bot.add_cog(Plugin(bot))
