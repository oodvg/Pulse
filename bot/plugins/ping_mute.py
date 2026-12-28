import re

import discord
from discord.ext import commands

from ext.exceptions import AccessDenied, NotConfigured
from plugins.infractions import AlreadyMuted, Handler as InfractionHandler


MUTED_REACTIONS = ("\U0001F1F2", "\U0001F1FA", "\U0001F1F9", "\U0001F1EA", "\U0001F1E9")  # M U T E D

DEFAULT_DURATION = 600
DEFAULT_REASON = "Pinged a protected role"


def _id_set(values):
	result = set()
	if values is None:
		return result
	if isinstance(values, (int, str)):
		values = [values]
	for value in values:
		try:
			result.add(int(value))
		except (TypeError, ValueError):
			continue
	return result


def _as_bool(value, default):
	if value is None:
		return default
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)


class PingMuteConfig:
	def __init__(self, config):
		raw = (config or {}).get("ping_mute") or {}
		if not isinstance(raw, dict):
			raw = {}

		self.enabled = _as_bool(raw.get("enabled"), False)
		self.protected_roles = _id_set(raw.get("protected_roles"))
		self.ignored_roles = _id_set(raw.get("ignored_roles"))
		self.ignored_channels = _id_set(raw.get("ignored_channels"))
		self.ignore_replies = _as_bool(raw.get("ignore_replies"), True)
		self.reason = str(raw.get("reason") or DEFAULT_REASON)

		duration = raw.get("duration", DEFAULT_DURATION)
		if duration is None:
			self.duration = None
		else:
			try:
				self.duration = int(duration)
			except (TypeError, ValueError):
				self.duration = DEFAULT_DURATION
			if self.duration is not None and self.duration <= 0:
				self.duration = None

	@classmethod
	async def new(cls, bot, guild):
		return cls(await bot.get_config(guild))


def explicit_mention_ids(content):
	"""User IDs written out as <@id> / <@!id> in the message text."""

	return {int(m) for m in re.findall(r"<@!?(\d+)>", content or "")}


UNKNOWN_REPLY_AUTHOR = object()


def find_protected_mention(message, config, replied_author_id=None):
	"""Return the first mentioned member holding a protected role, or None.

	replied_author_id: author of the message being replied to (used when
	ignore_replies is on, to skip mentions that only exist because of the reply).
	Pass UNKNOWN_REPLY_AUTHOR when the message is a reply but its author could
	not be resolved; then every mention that isn't written out explicitly is
	treated as a possible reply ping.
	"""

	author = message.author
	explicit = explicit_mention_ids(getattr(message, "content", ""))

	for member in getattr(message, "mentions", None) or []:
		if not isinstance(member, discord.Member):
			continue
		if member.id == author.id:
			continue

		if config.ignore_replies and replied_author_id is not None and member.id not in explicit:
			if replied_author_id is UNKNOWN_REPLY_AUTHOR or member.id == replied_author_id:
				continue
			continue

		if any(role.id in config.protected_roles for role in getattr(member, "roles", []) or []):
			return member

	return None


def is_exempt(message, config):
	author = message.author

	if getattr(author, "bot", False):
		return True

	perms = getattr(author, "guild_permissions", None)
	if perms is not None and perms.administrator:
		return True

	channel = message.channel
	channel_ids = {getattr(channel, "id", None), getattr(channel, "parent_id", None)}
	if channel_ids & config.ignored_channels:
		return True

	if {role.id for role in getattr(author, "roles", []) or []} & config.ignored_roles:
		return True

	return False


class Plugin(commands.Cog, name="Ping Mute"):
	"""Mutes members who ping users holding a protected role and reacts M U T E D."""

	def __init__(self, bot):
		self.bot = bot

	async def _replied_author_id(self, message):
		reference = getattr(message, "reference", None)
		if reference is None:
			return None

		resolved = getattr(reference, "resolved", None)
		if isinstance(resolved, discord.Message):
			return resolved.author.id

		message_id = getattr(reference, "message_id", None)
		if message_id is None:
			return None

		try:
			fetched = await message.channel.fetch_message(message_id)
		except (discord.HTTPException, AttributeError):
			return None

		return fetched.author.id

	async def _react_muted(self, message):
		for emoji in MUTED_REACTIONS:
			try:
				await message.add_reaction(emoji)
			except (discord.HTTPException, discord.Forbidden):
				continue

	@commands.Cog.listener("on_message")
	async def ping_mute(self, message):
		if message.guild is None:
			return

		if getattr(message.author, "bot", False):
			return

		if not getattr(message, "mentions", None):
			return

		try:
			config = await PingMuteConfig.new(self.bot, message.guild)
		except Exception:
			self.bot.log.error("ping_mute: could not load guild config.", exc_info=True)
			return

		if not config.enabled or not config.protected_roles:
			return

		if is_exempt(message, config):
			return

		replied_author_id = None
		if config.ignore_replies and getattr(message, "reference", None) is not None:
			replied_author_id = await self._replied_author_id(message)
			if replied_author_id is None:
				replied_author_id = UNKNOWN_REPLY_AUTHOR

		target = find_protected_mention(message, config, replied_author_id)
		if target is None:
			return

		author = message.author
		guild = message.guild

		try:
			handler = await InfractionHandler.new(self.bot, guild)
			await handler.mute(guild.me, author, config.reason, config.duration)
		except AlreadyMuted:
			self.bot.log.debug("ping_mute: %s is already muted.", author)
		except NotConfigured:
			self.bot.log.warn("ping_mute: no mute role configured (infractions.mute_role) in %s.", guild.id)
		except AccessDenied:
			self.bot.log.debug("ping_mute: cannot mute %s (role hierarchy or server owner).", author)
		except commands.BotMissingPermissions:
			self.bot.log.warn("ping_mute: missing Manage Roles permission in %s.", guild.id)
		except discord.Forbidden:
			self.bot.log.warn("ping_mute: Discord refused to mute %s in %s.", author, guild.id)
		except Exception:
			self.bot.log.error("ping_mute: failed to mute %s in %s.", author, guild.id, exc_info=True)

		await self._react_muted(message)


async def setup(bot):
	await bot.add_cog(Plugin(bot))
