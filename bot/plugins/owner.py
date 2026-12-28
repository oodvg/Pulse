import asyncio
import contextlib
import io
import platform
from time import perf_counter

import discord
from discord.ext import commands

import core.constants as constants
from ext import support_setup
from ext.owner_ops import (
	can_unload_plugin,
	format_guild_line,
	format_uptime,
	health_label,
	paginate_guilds,
	parse_activity,
	resolve_plugin_name,
)
from ext import owner_eval
from ext.paginator import send_paginator
from ext.exceptions import MissingSubcommand

EVAL_ERROR_COLOUR = 0xED4245
SQL_MAX_ROWS = 25


class Plugin(commands.Cog, name="Owner"):
	def __init__(self, bot):
		self.bot = bot
		self._last_eval = None

	async def cog_check(self, ctx):
		return await self.bot.is_owner(ctx.author)

	@commands.group("control",
		usage="control",
		invoke_without_command=True
	)
	async def control(self, ctx):
		"""Allows configured OWNER_IDS users to control the bot from Discord."""

		raise MissingSubcommand()

	@control.command("shutdown",
		usage="control shutdown",
		aliases=["kill", "close", "quit", "exit"]
	)
	async def control_shutdown(self, ctx):
		"""Gracefully shuts down."""

		await ctx.success("Shutting down, later taters!")
		await self.bot.shutdown()

	@commands.command("guilds", usage="guilds")
	async def guilds(self, ctx):
		"""List servers Pulse is in, with ID, name, and member count."""

		rows = [
			{
				"id": guild.id,
				"name": guild.name,
				"member_count": guild.member_count or 0,
			}
			for guild in sorted(self.bot.guilds, key=lambda item: item.name.lower())
		]
		pages = []
		chunks = paginate_guilds(rows, 10)
		for index, chunk in enumerate(chunks, start=1):
			embed = discord.Embed(
				colour=constants.EMBED_COLOUR,
				title="Pulse servers",
				description="\n".join(format_guild_line(item) for item in chunk) or "Pulse is not in any servers.",
			)
			embed.set_footer(text=f"Page {index}/{len(chunks)} · {len(rows)} servers")
			pages.append(embed)
		if not pages:
			return await ctx.send("Pulse is not in any servers.")
		await send_paginator(ctx, pages)

	@commands.command("leaveguild", usage="leaveguild <guild_id>")
	async def leaveguild(self, ctx, guild_id: int):
		"""Leave a server by ID."""

		guild = self.bot.get_guild(int(guild_id))
		if guild is None:
			return await ctx.error(f"Pulse is not in guild `{guild_id}`.")
		name = guild.name
		await guild.leave()
		await ctx.success(f"Left **{name}** (`{guild_id}`).")

	async def _extension_action(self, ctx, action: str, plugin: str):
		try:
			name = resolve_plugin_name(plugin)
		except ValueError as exc:
			return await ctx.error(str(exc))

		if action == "unload" and not can_unload_plugin(name):
			return await ctx.error(f"`{name}` is a core plugin and cannot be unloaded.")

		try:
			if action == "load":
				await self.bot.load_extension(name)
			elif action == "unload":
				await self.bot.unload_extension(name)
			else:
				await self.bot.reload_extension(name)
		except commands.ExtensionAlreadyLoaded:
			return await ctx.error(f"`{name}` is already loaded.")
		except commands.ExtensionNotLoaded:
			return await ctx.error(f"`{name}` is not loaded.")
		except commands.ExtensionNotFound:
			return await ctx.error(f"`{name}` was not found.")
		except Exception as exc:
			return await ctx.error(f"Could not {action} `{name}`: {exc}")

		await ctx.success(f"{action.title()}ed `{name}`.")

	@commands.command("load", usage="load <plugin>")
	async def load_plugin(self, ctx, plugin: str):
		"""Load a bot plugin without restarting."""

		await self._extension_action(ctx, "load", plugin)

	@commands.command("unload", usage="unload <plugin>")
	async def unload_plugin(self, ctx, plugin: str):
		"""Unload a bot plugin without restarting."""

		await self._extension_action(ctx, "unload", plugin)

	@commands.command("reload", usage="reload <plugin>")
	async def reload_plugin(self, ctx, plugin: str):
		"""Reload a bot plugin without restarting."""

		await self._extension_action(ctx, "reload", plugin)

	@commands.command("status", usage="status <watching|playing|listening|competing|clear> [text]")
	async def status(self, ctx, kind: str, *, text: str = None):
		"""Update the bot presence."""

		try:
			activity = parse_activity(kind, text)
		except ValueError as exc:
			return await ctx.error(str(exc))

		presence = self.bot.get_cog("Presence")
		if presence is not None and hasattr(presence, "apply_activity"):
			await presence.apply_activity(activity["type"], activity["name"])
		elif activity["type"] == "clear":
			await self.bot.change_presence(activity=None)
		else:
			mapping = {
				"watching": discord.ActivityType.watching,
				"playing": discord.ActivityType.playing,
				"listening": discord.ActivityType.listening,
				"competing": discord.ActivityType.competing,
			}
			await self.bot.change_presence(
				activity=discord.Activity(type=mapping[activity["type"]], name=activity["name"])
			)

		if activity["type"] == "clear":
			await ctx.success("Cleared the bot presence.")
		else:
			await ctx.success(f"Presence set to **{activity['type']}** {activity['name']}.")

	async def _postgres_ok(self) -> bool | None:
		if self.bot.postgres is None:
			return None
		try:
			async with self.bot.postgres.acquire() as con:
				await con.fetchval("SELECT 1;")
			return True
		except Exception:
			return False

	def _redis_ok(self) -> bool | None:
		if self.bot.redis is None:
			return None
		try:
			return bool(self.bot.redis.ping())
		except Exception:
			return False

	@commands.command("botinfo", usage="botinfo")
	async def botinfo(self, ctx):
		"""Show uptime, latency, guild counts, versions, and service health."""

		members = sum(guild.member_count or 0 for guild in self.bot.guilds)
		embed = discord.Embed(colour=constants.EMBED_COLOUR, title="Pulse status")
		embed.add_field(name="Uptime", value=format_uptime(getattr(self.bot, "started_at", None)), inline=True)
		embed.add_field(name="Latency", value=f"{round(self.bot.latency * 1000)} ms", inline=True)
		embed.add_field(name="Servers", value=str(len(self.bot.guilds)), inline=True)
		embed.add_field(name="Members", value=str(members), inline=True)
		embed.add_field(name="Python", value=platform.python_version(), inline=True)
		embed.add_field(name="discord.py", value=discord.__version__, inline=True)
		embed.add_field(name="Postgres", value=health_label(await self._postgres_ok()), inline=True)
		embed.add_field(name="Redis", value=health_label(self._redis_ok()), inline=True)
		await ctx.send(embed=embed)

	@commands.group("globaladmins", usage="globaladmins [add|remove <user_id>]", invoke_without_command=True)
	async def globaladmins(self, ctx):
		"""List global admins from OWNER_IDS and the database."""

		table_ids = []
		if self.bot.postgres is not None:
			async with self.bot.postgres.acquire() as con:
				rows = await con.fetch("SELECT user_id FROM global_admins ORDER BY user_id;")
				table_ids = [int(row["user_id"]) for row in rows]
		admin_ids = sorted(await self.bot.global_admin_ids())
		if not admin_ids:
			return await ctx.send("No global admins are configured.")
		lines = []
		owners = set(getattr(self.bot, "configured_owner_ids", set()))
		for user_id in admin_ids:
			sources = []
			if user_id in owners:
				sources.append("OWNER_IDS")
			if user_id in table_ids:
				sources.append("database")
			lines.append(f"`{user_id}` ({', '.join(sources) or 'unknown'})")
		await ctx.send("Global admins:\n" + "\n".join(lines))

	@globaladmins.command("add", usage="globaladmins add <user_id>")
	async def globaladmins_add(self, ctx, user_id: int):
		"""Add a global admin to the database."""

		if self.bot.postgres is None:
			return await ctx.error("Postgres is required to manage global admins.")
		async with self.bot.postgres.acquire() as con:
			await con.execute(
				"""INSERT INTO global_admins (user_id, added_by)
				   VALUES ($1, $2)
				   ON CONFLICT (user_id) DO NOTHING;""",
				int(user_id),
				ctx.author.id,
			)
		await ctx.success(f"`{user_id}` is now a global admin.")

	@globaladmins.command("remove", usage="globaladmins remove <user_id>")
	async def globaladmins_remove(self, ctx, user_id: int):
		"""Remove a global admin from the database."""

		if self.bot.postgres is None:
			return await ctx.error("Postgres is required to manage global admins.")
		async with self.bot.postgres.acquire() as con:
			await con.execute("DELETE FROM global_admins WHERE user_id = $1;", int(user_id))
		message = f"Removed `{user_id}` from the global_admins table."
		if int(user_id) in getattr(self.bot, "configured_owner_ids", set()):
			message += " OWNER_IDS still grants access."
		await ctx.success(message)

	@commands.command("setupsupport",
		usage="setupsupport [--force]",
		aliases=["supportsetup", "setup-support"],
	)
	@commands.guild_only()
	async def setupsupport(self, ctx, *, flags: str = ""):
		"""One-time setup of a Pulse support server: roles, categories, channels, embeds, and a ready-to-paste config."""

		# The Owner cog_check already restricts this to configured OWNER_IDS;
		# re-check here so the command stays owner-only even if invoked directly.
		if not await self.bot.is_owner(ctx.author):
			return await ctx.error("Only configured Pulse owners can use this command.")

		guild = ctx.guild
		if not support_setup.bot_has_administrator(guild):
			return await ctx.error(
				"Pulse needs the **Administrator** permission in this server before I can set up the support server. "
				"Grant it, then run this command again."
			)

		force = support_setup.parse_force(flags)
		markers = support_setup.existing_setup_markers(guild)
		if markers and not force:
			return await ctx.error(
				"This server already looks set up (" + ", ".join(markers) + "). "
				"Run `-setupsupport --force` to fill in any missing roles or channels without duplicating existing ones."
			)

		view = support_setup.SetupConfirmView(self.bot, guild, ctx.author.id, force=force)
		view.message = await ctx.send(embed=support_setup.confirmation_embed(guild, force, markers), view=view)


	# ------------------------------------------------------------------
	# Owner-only developer / diagnostic commands
	# ------------------------------------------------------------------

	def _secrets(self) -> list[str]:
		return owner_eval.collect_secrets(self.bot)

	async def _owner_only(self, ctx) -> bool:
		# The Owner cog_check already restricts this cog to OWNER_IDS; re-check
		# so these commands stay owner-only even if invoked directly.
		if await self.bot.is_owner(ctx.author):
			return True
		await ctx.error("Only configured Pulse owners can use this command.")
		return False

	async def _send_block(self, ctx, title: str, body: str, *, colour: int, footer: str,
			language: str, filename: str, description: str | None = None):
		embed = discord.Embed(colour=colour, title=title)
		if description:
			embed.description = description
		embed.set_footer(text=footer)
		if len(body) <= owner_eval.INLINE_OUTPUT_LIMIT:
			block = f"```{language}\n{owner_eval.escape_code_block(body)}\n```"
			embed.description = f"{description}\n{block}" if description else block
			return await ctx.send(embed=embed)
		file = discord.File(io.BytesIO(body.encode("utf-8")), filename=filename)
		note = f"Output is {len(body):,} characters; see `{filename}`."
		embed.description = f"{description}\n{note}" if description else note
		return await ctx.send(embed=embed, file=file)

	@commands.command("eval",
		usage="eval <code>",
		aliases=["py", "ev"],
	)
	async def eval_code(self, ctx, *, code: str):
		"""Owner only: evaluate Python code (supports await) with secrets redacted from the output."""

		if not await self._owner_only(ctx):
			return

		source = owner_eval.strip_code_fences(code)
		if not source:
			return await ctx.error("Provide some Python code to evaluate.")

		namespace = {
			"bot": self.bot,
			"ctx": ctx,
			"guild": ctx.guild,
			"channel": ctx.channel,
			"author": ctx.author,
			"message": ctx.message,
			"discord": discord,
			"commands": commands,
			"asyncio": asyncio,
			"db": getattr(self.bot, "postgres", None),
			"postgres": getattr(self.bot, "postgres", None),
			"redis": getattr(self.bot, "redis", None),
			"_": self._last_eval,
		}
		namespace["__builtins__"] = __builtins__

		stdout = io.StringIO()
		result = None
		error: BaseException | None = None
		started = perf_counter()
		try:
			func = owner_eval.build_eval_function(source)
			func.__globals__.update(namespace)
			with contextlib.redirect_stdout(stdout):
				result = await func()
		except BaseException as exc:
			if isinstance(exc, (KeyboardInterrupt, SystemExit)):
				raise
			error = exc
		elapsed_ms = (perf_counter() - started) * 1000

		secrets = self._secrets()
		printed = stdout.getvalue()

		if error is not None:
			body = printed + owner_eval.format_exception(error)
			body = owner_eval.redact(body.rstrip(), secrets)
			return await self._send_block(
				ctx, "Eval error", body,
				colour=EVAL_ERROR_COLOUR,
				footer=f"Failed in {elapsed_ms:.2f} ms",
				language="py",
				filename="eval-output.txt",
			)

		if result is not None:
			self._last_eval = result

		parts = []
		if printed:
			parts.append(printed.rstrip("\n"))
		if result is not None:
			parts.append(owner_eval.safe_repr(result))
		if not parts:
			try:
				return await ctx.message.add_reaction("✅")
			except Exception:
				embed = discord.Embed(
					colour=constants.EMBED_COLOUR,
					description=f"Completed in {elapsed_ms:.2f} ms (no output)",
				)
				return await ctx.send(embed=embed)

		body = owner_eval.redact("\n".join(parts), secrets)
		await self._send_block(
			ctx, "Eval", body,
			colour=constants.EMBED_COLOUR,
			footer=f"Executed in {elapsed_ms:.2f} ms",
			language="py",
			filename="eval-output.txt",
		)

	@commands.command("sql",
		usage="sql <query>",
		aliases=["query"],
	)
	async def sql_query(self, ctx, *, query: str):
		"""Owner only: run a Postgres query (SELECT/WITH/SHOW/EXPLAIN return rows; other statements show the status)."""

		if not await self._owner_only(ctx):
			return

		statement = owner_eval.strip_code_fences(query).strip()
		if not statement:
			return await ctx.error("Provide a SQL query to run.")
		pool = getattr(self.bot, "postgres", None)
		if pool is None:
			return await ctx.error("Postgres is not connected.")

		secrets = self._secrets()
		started = perf_counter()
		try:
			async with pool.acquire() as con:
				if owner_eval.is_read_query(statement):
					records = await con.fetch(statement)
					status = None
				else:
					records = None
					status = await con.execute(statement)
		except Exception as exc:
			elapsed_ms = (perf_counter() - started) * 1000
			body = owner_eval.redact(f"{type(exc).__name__}: {exc}", secrets)
			return await self._send_block(
				ctx, "SQL error", body,
				colour=EVAL_ERROR_COLOUR,
				footer=f"Failed in {elapsed_ms:.2f} ms",
				language="",
				filename="sql-output.txt",
			)
		elapsed_ms = (perf_counter() - started) * 1000

		if records is None:
			body = owner_eval.redact(str(status or "OK"), secrets)
			return await self._send_block(
				ctx, "SQL", body,
				colour=constants.EMBED_COLOUR,
				footer=f"Executed in {elapsed_ms:.2f} ms",
				language="",
				filename="sql-output.txt",
			)

		total = len(records)
		shown = records[:SQL_MAX_ROWS]
		if shown:
			columns = list(shown[0].keys())
			body = owner_eval.format_table(columns, [[row[col] for col in columns] for row in shown], max_col_width=4000)
		else:
			body = "(no rows)"
		body = owner_eval.redact(body, secrets)
		summary = f"{total} row{'' if total == 1 else 's'}"
		if total > SQL_MAX_ROWS:
			summary += f" (showing first {SQL_MAX_ROWS})"
		await self._send_block(
			ctx, "SQL", body,
			colour=constants.EMBED_COLOUR,
			footer=f"{summary} · {elapsed_ms:.2f} ms",
			language="",
			filename="sql-output.txt",
			description=summary,
		)

	@commands.command("debug",
		usage="debug",
		aliases=["sysinfo", "perf"],
	)
	async def debug_info(self, ctx):
		"""Owner only: compact diagnostics (latency, versions, uptime, plugins, servers, database health, memory)."""

		if not await self._owner_only(ctx):
			return

		members = sum(guild.member_count or 0 for guild in self.bot.guilds)
		rss = owner_eval.process_rss_mb()
		embed = discord.Embed(colour=constants.EMBED_COLOUR, title="Pulse diagnostics")
		latency = getattr(self.bot, "latency", float("nan"))
		ping = "n/a" if latency is None or latency != latency else f"{round(latency * 1000)} ms"
		embed.add_field(name="Gateway ping", value=ping, inline=True)
		embed.add_field(name="Uptime", value=format_uptime(getattr(self.bot, "started_at", None)), inline=True)
		embed.add_field(name="Memory (RSS)", value=f"{rss:.1f} MB" if rss is not None else "unknown", inline=True)
		embed.add_field(name="Python", value=platform.python_version(), inline=True)
		embed.add_field(name="discord.py", value=discord.__version__, inline=True)
		embed.add_field(name="Plugins", value=str(len(getattr(self.bot, "extensions", {}) or {})), inline=True)
		embed.add_field(name="Servers", value=str(len(self.bot.guilds)), inline=True)
		embed.add_field(name="Members", value=str(members), inline=True)
		embed.add_field(name="Commands", value=str(len(set(self.bot.walk_commands()))), inline=True)
		embed.add_field(name="Postgres", value=health_label(await self._postgres_ok()), inline=True)
		embed.add_field(name="Redis", value=health_label(self._redis_ok()), inline=True)
		secrets = self._secrets()
		for field in embed.fields:
			field.value = owner_eval.redact(field.value, secrets)
		await ctx.send(embed=embed)

	@commands.command("reloadall",
		usage="reloadall",
		aliases=["rall"],
	)
	async def reload_all(self, ctx):
		"""Owner only: reload every loaded plugin and report any that failed."""

		if not await self._owner_only(ctx):
			return

		names = list(getattr(self.bot, "extensions", {}).keys())
		# Reload this plugin last so the running command's cog stays intact.
		names.sort(key=lambda name: name == "plugins.owner")
		succeeded = []
		failed = []
		for name in names:
			try:
				await self.bot.reload_extension(name)
				succeeded.append(name)
			except Exception as exc:
				failed.append((name, f"{type(exc).__name__}: {exc}"))

		secrets = self._secrets()
		lines = [f"Reloaded **{len(succeeded)}/{len(names)}** plugins."]
		if failed:
			lines.append("Failed:")
			for name, reason in failed:
				lines.append(f"• `{name}` — {reason}")
		text = owner_eval.redact("\n".join(lines), secrets)
		if len(text) > 1900:
			text = text[:1900] + "…"
		embed = discord.Embed(
			colour=EVAL_ERROR_COLOUR if failed else constants.EMBED_COLOUR,
			title="Reload all plugins",
			description=text,
		)
		await ctx.send(embed=embed)


async def setup(bot):
	await bot.add_cog(Plugin(bot))
