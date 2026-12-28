from discord.ext import commands

import ext.state
from ext.admins import BOT_OWNER_LEVEL, is_bot_owner
from ext.utils import first


class Level:
	def __init__(self, guild, role_id, **options):
		self.role = guild.get_role(role_id) if role_id not in ("@everyone", "everyone") else guild.default_role
		self.level = options.get("level", 0)
		self.overwrites = options.get("overwrites", {})


class Config:
	def __init__(self, guild, config):
		# An unconfigured server has no guild config; treat it as empty instead of crashing.
		if not isinstance(config, dict):
			config = {}
		levels = config.get("access_control", {})
		if not isinstance(levels, dict):
			levels = {}
		self.levels = [Level(guild, role_id, **options) for role_id, options in levels.items() if isinstance(options, dict)]

	@classmethod
	async def new(cls, bot, guild):
		config = await bot.get_config(guild)
		return cls(guild, config)

	def member_level(self, member):
		"""Highest access_control level granted by the member's roles (administrators = 100)."""

		perms = getattr(member, "guild_permissions", None)
		if perms is not None and getattr(perms, "administrator", False):
			return 100

		all_levels = [level for level in self.levels if level.role is not None and level.role in getattr(member, "roles", [])]
		if not all_levels:
			return 0
		return max(level.level for level in all_levels)

	async def level_for(self, bot, member):
		"""Like member_level, but configured bot owners always get BOT_OWNER_LEVEL."""

		if await is_bot_owner(bot, member):
			return BOT_OWNER_LEVEL
		return self.member_level(member)

	async def allows(self, bot, member, command, needed_level):
		"""Bot-owner aware version of can_use: owners pass every level and overwrite."""

		if await is_bot_owner(bot, member):
			return True
		return self.can_use(member, command, needed_level)

	def can_use(self, member, command, needed_level):
		perms = getattr(member, "guild_permissions", None)
		if perms is not None and getattr(perms, "administrator", False):
			return True

		all_levels = [level for level in self.levels if level.role is not None and level.role in getattr(member, "roles", [])]
		if not all_levels:
			return needed_level <= 0

		top_level = sorted(all_levels, key=lambda item: item.level)[-1]
		overwrites = [(level.overwrites.get(command.qualified_name), level.level) for level in all_levels]

		if overwrites:
			overwritten = list(filter(None.__ne__, [item[0] for item in sorted(overwrites, key=lambda item: item[1])]))
		else:
			overwritten = None

		if overwritten:
			return overwritten[0]

		return top_level.level >= needed_level


class Plugin(commands.Cog, name="Access Control"):
	class Level:
		DEFAULT = 0
		TRUSTED = 10
		MOD = 90
		ADMIN = 100

	def __init__(self, bot):
		self.bot = bot

	def require(self, level):
		async def predicate(ctx):
			# Configured bot owners have full access in every server, regardless of
			# their Discord roles, server permissions or per-command overwrites.
			if await is_bot_owner(self.bot, ctx.author):
				return True
			if ctx.guild is None:
				return False
			config = await Config.new(self.bot, ctx.guild)
			return config.can_use(ctx.author, ctx.command, level)

		return commands.check(predicate)


async def setup(bot):
	cog = Plugin(bot)
	await bot.add_cog(cog)
