"""Guild gate with whitelist, member-count, and open modes."""

from __future__ import annotations

import discord
from discord.ext import commands

import ext.state
from ext.gate import GATE_MODES, GateSettings, evaluate_guild_gate, normalize_gate_mode
from ext.utils import utcnow

ALLOWLIST_REDIS_KEY = "captain:guild_gate:allowlist"
MODE_REDIS_KEY = "captain:guild_gate:mode"


class Plugin(commands.Cog, name="Guild Gate"):
	def __init__(self, bot):
		self.bot = bot
		self.runtime_allowlist: set[int] = set()
		self.runtime_mode: str | None = None

	def config_mapping(self) -> dict:
		return dict((self.bot.config or {}).get("semi_public") or {})

	def settings(self) -> GateSettings:
		raw = self.config_mapping()
		if self.runtime_mode:
			raw["gate_mode"] = self.runtime_mode
		return GateSettings.from_mapping(raw, extra_allowlist=self.runtime_allowlist)

	def config_allowlist(self) -> set[int]:
		return {int(value) for value in self.config_mapping().get("guild_allowlist") or []}

	async def load_runtime_state(self) -> None:
		loaded: set[int] = set()
		mode = None

		if self.bot.postgres is not None:
			async with self.bot.postgres.acquire() as con:
				rows = await con.fetch("SELECT guild_id FROM guild_gate_allowlist;")
				loaded.update(int(row["guild_id"]) for row in rows)
				stored_mode = await con.fetchval(
					"SELECT value FROM guild_gate_settings WHERE key = 'gate_mode';"
				)
				if stored_mode:
					mode = normalize_gate_mode(stored_mode)
			if self.bot.redis is not None:
				try:
					self.bot.redis.delete(ALLOWLIST_REDIS_KEY)
					if loaded:
						self.bot.redis.sadd(ALLOWLIST_REDIS_KEY, *[str(guild_id) for guild_id in loaded])
					if mode:
						self.bot.redis.set(MODE_REDIS_KEY, mode)
				except Exception:
					self.bot.log.debug("Could not refresh guild gate cache in Redis.", exc_info=True)
		elif self.bot.redis is not None:
			try:
				cached = self.bot.redis.smembers(ALLOWLIST_REDIS_KEY) or set()
				loaded.update(int(value) for value in cached)
				cached_mode = self.bot.redis.get(MODE_REDIS_KEY)
				if cached_mode:
					mode = normalize_gate_mode(cached_mode)
			except Exception:
				self.bot.log.debug("Could not read guild gate state from Redis.", exc_info=True)

		self.runtime_allowlist = loaded
		self.runtime_mode = mode

	async def persist_allow(self, guild_id: int, actor_id: int | None = None) -> None:
		self.runtime_allowlist.add(int(guild_id))
		if self.bot.postgres is not None:
			async with self.bot.postgres.acquire() as con:
				await con.execute(
					"""INSERT INTO guild_gate_allowlist (guild_id, added_by, added_at)
					   VALUES ($1, $2, $3)
					   ON CONFLICT (guild_id) DO NOTHING;""",
					int(guild_id),
					actor_id,
					utcnow(),
				)
		if self.bot.redis is not None:
			try:
				self.bot.redis.sadd(ALLOWLIST_REDIS_KEY, str(guild_id))
			except Exception:
				self.bot.log.debug("Could not persist allowlist entry to Redis.", exc_info=True)

	async def persist_unallow(self, guild_id: int) -> None:
		self.runtime_allowlist.discard(int(guild_id))
		if self.bot.postgres is not None:
			async with self.bot.postgres.acquire() as con:
				await con.execute("DELETE FROM guild_gate_allowlist WHERE guild_id = $1;", int(guild_id))
		if self.bot.redis is not None:
			try:
				self.bot.redis.srem(ALLOWLIST_REDIS_KEY, str(guild_id))
			except Exception:
				self.bot.log.debug("Could not remove allowlist entry from Redis.", exc_info=True)

	async def persist_mode(self, mode: str) -> str:
		raw = str(mode).strip().lower().replace("-", "_")
		if raw not in {*GATE_MODES, "members", "membercount"}:
			raise ValueError("Gate mode must be whitelist, member_count, or open.")
		normalized = normalize_gate_mode(raw)
		self.runtime_mode = normalized
		if self.bot.postgres is not None:
			async with self.bot.postgres.acquire() as con:
				await con.execute(
					"""INSERT INTO guild_gate_settings (key, value)
					   VALUES ('gate_mode', $1)
					   ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;""",
					normalized,
				)
		if self.bot.redis is not None:
			try:
				self.bot.redis.set(MODE_REDIS_KEY, normalized)
			except Exception:
				self.bot.log.debug("Could not persist gate mode to Redis.", exc_info=True)
		return normalized

	async def notify_and_leave(self, guild: discord.Guild, decision) -> None:
		message = decision.message
		notified = False

		channel = guild.system_channel
		if channel is not None:
			try:
				await channel.send(message)
				notified = True
			except (discord.Forbidden, discord.HTTPException):
				notified = False

		if not notified:
			owner = guild.owner
			if owner is None and guild.owner_id:
				try:
					owner = await self.bot.fetch_user(guild.owner_id)
				except discord.HTTPException:
					owner = None
			if owner is not None:
				try:
					await owner.send(f"{message}\nServer: {guild.name} (`{guild.id}`)")
				except (discord.Forbidden, discord.HTTPException):
					self.bot.log.info("Could not notify owner of guild %s about gate rejection.", guild.id)

		try:
			await guild.leave()
			self.bot.log.info("Left guild %s (%s) because of gate reason %s.", guild.name, guild.id, decision.reason)
		except discord.HTTPException:
			self.bot.log.warning("Failed to leave guild %s after gate rejection.", guild.id, exc_info=True)

	async def enforce(self, guild: discord.Guild):
		await self.load_runtime_state()
		decision = evaluate_guild_gate(guild.id, guild.member_count or 0, self.settings())
		if not decision.allowed:
			await self.notify_and_leave(guild, decision)
		return decision

	async def audit_guilds(self) -> None:
		await self.load_runtime_state()
		for guild in list(self.bot.guilds):
			await self.enforce(guild)

	@commands.Cog.listener()
	async def on_ready(self):
		await self.load_runtime_state()
		settings = self.settings()
		if not settings.check_on_startup:
			return
		await self.audit_guilds()

	@commands.Cog.listener()
	async def on_guild_join(self, guild: discord.Guild):
		await self.enforce(guild)

	async def cog_check(self, ctx):
		return await self.bot.is_owner(ctx.author)

	@commands.group("gate", usage="gate", invoke_without_command=True)
	async def gate(self, ctx):
		"""Owner-only controls for the guild gate."""

		await self.gate_status(ctx)

	@gate.command("status", usage="gate status [guild_id]")
	async def gate_status(self, ctx, guild_id: int | None = None):
		"""Show gate settings and, optionally, a guild decision."""

		await self.load_runtime_state()
		settings = self.settings()
		effective = sorted(set(settings.guild_allowlist))
		lines = [
			f"Mode: `{settings.gate_mode}`",
			f"Minimum members: `{settings.min_members}`",
			f"Config allowlist: `{', '.join(str(v) for v in sorted(self.config_allowlist())) or 'none'}`",
			f"Database allowlist: `{', '.join(str(v) for v in sorted(self.runtime_allowlist)) or 'none'}`",
			f"Effective allowlist: `{', '.join(str(v) for v in effective) or 'none'}`",
			f"Denylist: `{', '.join(str(v) for v in settings.guild_denylist) or 'none'}`",
		]

		target_id = guild_id or (ctx.guild.id if ctx.guild else None)
		if target_id is not None:
			guild = self.bot.get_guild(int(target_id))
			member_count = guild.member_count if guild is not None else 0
			decision = evaluate_guild_gate(int(target_id), member_count, settings)
			lines.append(
				f"Guild `{target_id}`: {'allowed' if decision.allowed else 'rejected'} ({decision.reason}, members={member_count})"
			)

		await ctx.send("\n".join(lines))

	@gate.command("allow", usage="gate allow <guild_id>", aliases=["whitelist"])
	async def gate_allow(self, ctx, guild_id: int):
		"""Whitelist a guild. Survives restarts."""

		await self.persist_allow(guild_id, ctx.author.id)
		await ctx.success(f"Guild `{guild_id}` is now allowlisted.")

	@gate.command("unallow", usage="gate unallow <guild_id>", aliases=["deny-allow", "remove", "unwhitelist"])
	async def gate_unallow(self, ctx, guild_id: int):
		"""Remove a database allowlist entry and re-check the guild if present."""

		await self.persist_unallow(guild_id)
		message = f"Guild `{guild_id}` was removed from the database allowlist."
		if int(guild_id) in self.config_allowlist():
			message += " It is still allowed by `GUILD_ALLOWLIST` / config."
		await ctx.success(message)
		guild = self.bot.get_guild(int(guild_id))
		if guild is not None:
			await self.enforce(guild)

	@gate.command("list", usage="gate list")
	async def gate_list(self, ctx):
		"""List the effective guild allowlist."""

		await self.load_runtime_state()
		effective = sorted(set(self.settings().guild_allowlist))
		if not effective:
			return await ctx.send("The guild allowlist is empty.")
		await ctx.send("Allowlist: " + ", ".join(f"`{guild_id}`" for guild_id in effective))

	@gate.command("mode", usage="gate mode <whitelist|member_count|open>")
	async def gate_mode(self, ctx, mode: str):
		"""Set the gate mode and re-audit current servers."""

		try:
			normalized = await self.persist_mode(mode)
		except ValueError as exc:
			return await ctx.error(str(exc))
		await ctx.success(f"Gate mode is now `{normalized}`.")
		await self.audit_guilds()


async def setup(bot):
	cog = Plugin(bot)
	ext.state.guild_gate = cog
	await cog.load_runtime_state()
	await bot.add_cog(cog)
