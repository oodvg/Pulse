from __future__ import annotations

import asyncio
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

import discord
from discord.ext import commands

import core.config as config
import core.constants as constants
import core.logger as logger
import core.prefix as prefix
from ext.admins import union_admin_ids


version_info = namedtuple("version_info", "name, major, minor, patch, release")
VERSION = version_info(
	name="pycore",
	major=2,
	minor=0,
	patch=0,
	release="stable",
)


def build_intents() -> discord.Intents:
	"""Enable the privileged intents this moderation bot needs."""

	intents = discord.Intents.default()
	intents.members = True
	intents.message_content = True
	intents.guilds = True
	intents.bans = True
	intents.reactions = True
	intents.emojis_and_stickers = True
	return intents


class Core(commands.Bot):
	def __init__(self, loaded_config: dict | None = None):
		self.log = logger.logger
		self.config = loaded_config if loaded_config is not None else config.config
		self.prefix = prefix
		self.actions = self.config.get("actions", {})
		self.custom_emojis = self.config.get("emojis", {})
		self.postgres = None
		self.redis = None
		self.started_at = datetime.now(timezone.utc).replace(tzinfo=None)

		owner_ids = set(constants.OWNER_IDS)
		owner_ids.update(int(value) for value in self.config.get("owner_ids") or [])
		self.configured_owner_ids = owner_ids

		super().__init__(
			command_prefix=prefix.processor,
			owner_ids=owner_ids or None,
			intents=build_intents(),
			max_messages=constants.MESSAGE_CACHE_SIZE,
			help_command=None,
		)

	async def global_admin_ids(self) -> set[int]:
		table_ids: list[int] = []
		if self.postgres is not None:
			try:
				async with self.postgres.acquire() as con:
					rows = await con.fetch("SELECT user_id FROM global_admins;")
					table_ids = [int(row["user_id"]) for row in rows]
			except Exception:
				self.log.debug("Could not load global admins from Postgres.", exc_info=True)
		return union_admin_ids(self.configured_owner_ids, table_ids)

	async def is_owner(self, user: discord.abc.User) -> bool:
		"""Return True only for configured OWNER_IDS / owner_ids.

		Database global admins are intentionally excluded from owner checks.
		"""

		if await super().is_owner(user):
			return True
		return int(user.id) in self.configured_owner_ids

	async def is_global_admin(self, user: discord.abc.User) -> bool:
		"""Return True for OWNER_IDS users and rows in global_admins."""

		if await self.is_owner(user):
			return True
		return int(user.id) in await self.global_admin_ids()

	async def setup_hook(self) -> None:
		"""Load plugins asynchronously before connecting to the gateway."""

		self.log.debug("Attempting to load %s plugins.", len(constants.PLUGINS))
		for index, plugin in enumerate(constants.PLUGINS, start=1):
			try:
				await self.load_extension(plugin)
				self.log.debug("Successfully loaded plugin %s (%s/%s)", plugin, index, len(constants.PLUGINS))
			except Exception:
				self.log.fatal("Couldn't load plugin %s.", plugin, exc_info=True)
				raise

		self.log.info("All %s plugins have been loaded.", len(constants.PLUGINS))
		self.log.info("Running %s v%s.%s.%s-%s", VERSION.name, VERSION.major, VERSION.minor, VERSION.patch, VERSION.release)

	async def on_ready(self) -> None:
		ready_path = Path(constants.READY_FILE)
		try:
			ready_path.write_text("ready", encoding="utf-8")
		except OSError:
			self.log.debug("Could not write ready file %s", ready_path)

	async def shutdown(self) -> None:
		"""Close the gateway connection and cancel outstanding tasks."""

		try:
			for task in asyncio.all_tasks():
				if task is not asyncio.current_task():
					task.cancel()
		except RuntimeError:
			pass

		await self.close()

	def boot(self) -> None:
		token = self.config.get("token") or constants.TOKEN
		if not token:
			raise RuntimeError("No Discord token configured. Set DISCORD_TOKEN or token in config.yml.")

		try:
			self.run(token)
		except KeyboardInterrupt:
			self.log.info("Shutting down, reason: manually stopped.")
		except Exception:
			self.log.critical("Shutting down, reason: unknown error.", exc_info=True)
			raise
