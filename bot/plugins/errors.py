from traceback import format_tb

import discord
from discord.ext import commands

import core.constants as constants
import core.prefix as prefix
from ext.exceptions import AccessDenied, LookupFailed, MissingSubcommand, NotConfigured, NotEnabled
from ext.utils import time_since
from plugins.checks import NotConfigured as GuildNotConfigured


class Plugin(commands.Cog, name="Errors"):
	def __init__(self, bot):
		self.bot = bot
		self._handlers = [self.basic_handler]

	async def make_embed(self, ctx):
		details = f"```{prefix.default}{ctx.command.usage}```\n"

		if ctx.command.aliases:
			details += (
				"**Can also use:** "
				+ ", ".join(
					f"`{alias}`" if not ctx.command.full_parent_name else f"`{ctx.command.full_parent_name} {alias}`"
					for alias in ctx.command.aliases
				)
				+ "\n"
			)

		if not await ctx.command.can_run(ctx):
			details += "***You cannot run this command.***\n"

		details += f"*{ctx.command.short_doc or 'No description available.'}*\n"

		if isinstance(ctx.command, commands.Group) and len(ctx.command.commands) > 0:
			details += "\n**Subcommands:**\n\n" + "\n".join(
				f"**`{command.usage}`**\n*{command.short_doc or 'No description available.'}*"
				for command in ctx.command.commands
			)

		embed = discord.Embed(description=details, colour=constants.EMBED_COLOUR)
		embed.set_author(name="Command Help")
		return embed

	async def basic_handler(self, ctx, error, res):
		ignored = (
			commands.CommandNotFound,
			commands.NoPrivateMessage,
			commands.DisabledCommand,
		)

		if isinstance(error, ignored):
			return True

		if isinstance(error, commands.MissingRequiredArgument):
			await res(f"You're missing a required argument: `{error.param.name}`", True)
			return True

		if isinstance(error, (commands.BadArgument, commands.BadUnionArgument)):
			await res("You provided an incorrect argument.", True)
			return True

		if isinstance(error, commands.CommandOnCooldown):
			await res(f"This command is on cooldown, try again after **{time_since(seconds=error.retry_after)}**.")
			return True

		if isinstance(error, commands.BotMissingPermissions):
			await res(f"I'm missing some permissions required to perform this action: `{', '.join(error.missing_permissions)}`.")
			return True

		if isinstance(error, GuildNotConfigured):
			await res("This server has not been configured yet. Add a guild config in the dashboard.")
			return True

		if isinstance(error, (commands.CheckFailure, commands.CheckAnyFailure)):
			await res("You're not allowed to use that command.")
			return True

		original = getattr(error, "original", error)
		if isinstance(error, commands.CommandInvokeError) or isinstance(original, (MissingSubcommand, LookupFailed, NotConfigured, NotEnabled, AccessDenied)):
			if isinstance(original, MissingSubcommand):
				await res("You're missing a subcommand.", True)
				return True

			if isinstance(original, LookupFailed):
				await res(f"No {original.item} were found with your query.")
				return True

			if isinstance(original, NotConfigured):
				await res(f"A required setting is missing from the server config: `{original.missing_config}`.")
				return True

			if isinstance(original, NotEnabled):
				await res(f"A required feature is disabled: `{original.disabled_feature}`.")
				return True

			if isinstance(original, AccessDenied):
				await res("You're not allowed to use that command.")
				return True

		return False

	def cog_error_handlers(self):
		"""Collect the error_handler methods exposed by the loaded cogs.

		discord.py used to dispatch an on_cog_load event for every cog, which this
		cog relied on to register cog error handlers. Newer releases (2.6+) no
		longer dispatch it, so look the handlers up when an error happens instead.
		This also covers cogs that are loaded or reloaded at any time.
		"""

		handlers = []
		for cog in self.bot.cogs.values():
			if cog is self:
				continue
			handler = getattr(cog, "error_handler", None)
			if callable(handler) and handler not in self._handlers:
				handlers.append(handler)
		return handlers

	@commands.Cog.listener()
	async def on_cog_load(self, cog):
		# Kept for older discord.py versions that still dispatch this event.
		if cog is self or not hasattr(cog, "error_handler"):
			return
		if cog.error_handler not in self._handlers:
			self._handlers.append(cog.error_handler)

	@commands.Cog.listener()
	async def on_command_error(self, ctx, error):
		async def response(content, help_embed=False, **kwargs):
			fmt = "{emoji} | {ctx.author.mention}: {content}"
			embed = await self.make_embed(ctx) if help_embed else None

			try:
				return await ctx.send(
					fmt.format(
						emoji=self.bot.custom_emojis.get("cross", "🚫"),
						ctx=ctx,
						content=content,
					),
					embed=embed,
					**kwargs,
				)
			except discord.HTTPException:
				pass

		for handler in [*self._handlers, *self.cog_error_handlers()]:
			if await handler(ctx, error, response):
				return

		await response("Unknown error, check the logs.")
		original = getattr(error, "original", error)
		traceback = "\n".join(format_tb(original.__traceback__)) if getattr(original, "__traceback__", None) else ""
		self.bot.log.error("Untracked error occured in %s:\n%s\n%s", ctx.command, traceback, error)


async def setup(bot):
	await bot.add_cog(Plugin(bot))
