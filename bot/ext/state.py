from discord.ext import commands

timer_handler = None
guild_gate = None


class AccessControlProxy:
	"""Lazy access-control facade so plugins can import this module safely."""

	class Level:
		DEFAULT = 0
		TRUSTED = 10
		MOD = 90
		ADMIN = 100

	def require(self, level):
		async def predicate(ctx):
			from ext.admins import is_bot_owner
			from plugins.access_control import Config

			# Configured bot owners have full access in every server, regardless of
			# their Discord roles, server permissions or per-command overwrites.
			if await is_bot_owner(ctx.bot, ctx.author):
				return True
			if ctx.guild is None:
				return False
			config = await Config.new(ctx.bot, ctx.guild)
			return config.can_use(ctx.author, ctx.command, level)

		return commands.check(predicate)


access_control = AccessControlProxy()
