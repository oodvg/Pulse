from discord.ext import commands

from ext.exceptions import CustomException


class NotConfigured(CustomException):
	pass


class Plugin(commands.Cog, name="Checks"):
	def __init__(self, bot):
		self.bot = bot
		self.bot.add_check(self.is_configured)
		self.bot.add_check(self.can_speak)
		self.bot.add_check(self.response_injector)

	async def is_configured(self, ctx):
		if ctx.guild is None:
			raise commands.NoPrivateMessage()

		# Bot owners (and global admins) may use Pulse even in servers that have
		# no guild config yet, so emergency moderation still works there.
		from ext.admins import is_bot_owner

		if await is_bot_owner(self.bot, ctx.author):
			return True

		if await self.bot.is_global_admin(ctx.author):
			return True

		# The -setup wizard exists to create a guild config, so it must run
		# in servers that don't have one yet.
		command = ctx.command
		if command is not None and (command.root_parent or command).name == "setup":
			return True

		if not await self.bot.get_config(ctx.guild):
			raise NotConfigured()

		return True

	async def can_speak(self, ctx):
		if ctx.guild is None:
			return True

		if not ctx.channel.permissions_for(ctx.guild.me).send_messages:
			return False

		return True

	async def response_injector(self, ctx):
		fmt = "{emoji} | {ctx.author.mention}: {content}"

		async def success(content, *args, **kwargs):
			return await ctx.send(
				fmt.format(
					emoji=self.bot.custom_emojis.get("tick", "✅"),
					ctx=ctx,
					content=content,
				),
				*args,
				**kwargs,
			)

		async def error(content, *args, **kwargs):
			return await ctx.send(
				fmt.format(
					emoji=self.bot.custom_emojis.get("cross", "🚫"),
					ctx=ctx,
					content=content,
				),
				*args,
				**kwargs,
			)

		ctx.success = success
		ctx.error = error
		return True


async def setup(bot):
	await bot.add_cog(Plugin(bot))
