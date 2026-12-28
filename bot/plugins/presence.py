import discord

import core.constants as constants

from discord.ext import commands, tasks

status: discord.Status  = constants.PRESENCE_STATUS
name: str = constants.PRESENCE_NAME
type: discord.ActivityType = constants.PRESENCE_TYPE
enabled: bool = constants.PRESENCE_ENABLED
url: str = constants.PRESENCE_URL


class Plugin(commands.Cog, name="Presence"):
	def __init__(self, bot):
		self.bot = bot

	async def cog_load(self):
		if enabled:
			self.presence_maintainer.start()

	async def cog_unload(self):
		if self.presence_maintainer.is_running():
			self.presence_maintainer.cancel()

	async def apply_activity(self, kind: str, text: str | None):
		global type, name, enabled

		if kind == "clear":
			enabled = False
			await self.bot.change_presence(activity=None, status=status)
			return

		mapping = {
			"watching": discord.ActivityType.watching,
			"playing": discord.ActivityType.playing,
			"listening": discord.ActivityType.listening,
			"competing": discord.ActivityType.competing,
		}
		type = mapping[kind]
		name = text or ""
		enabled = True
		if not self.presence_maintainer.is_running():
			self.presence_maintainer.start()
		await self.bot.change_presence(
			activity=discord.Activity(type=type, name=name),
			status=status,
		)

	@tasks.loop(seconds=3600)
	async def presence_maintainer(self):
		if not enabled:
			return

		activity_kwargs = {
			"type": type,
			"name": name.format(
				guilds=len(self.bot.guilds),
				users=len(self.bot.users)
			) if "{" in str(name) else name,
		}
		if type == discord.ActivityType.streaming and url:
			activity_kwargs["url"] = url

		await self.bot.change_presence(
			activity=discord.Activity(**activity_kwargs),
			status=status
		)
		self.bot.log.debug("Re-sent presence information.")

	@presence_maintainer.before_loop
	async def presence_maintainer_wait(self):
		await self.bot.wait_until_ready()


async def setup(bot):
	await bot.add_cog(Plugin(bot))