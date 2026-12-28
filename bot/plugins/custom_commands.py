"""Custom commands.

Custom commands can be defined in the guild YAML config under `custom_commands`
(a list of {name, action, value} entries: action 0 sends `value` as a message,
action 1 toggles the role with ID `value`).

Admins can also manage message-style custom commands from Discord with
`-customcmd add|edit|remove|list|info`. Those are stored in the
`custom_commands` Postgres table, so hand-written YAML (and its comments) is
never rewritten, changes are live immediately and survive restarts.

Precedence: a Discord-managed command overrides a YAML command with the same
name. Removing a YAML command from Discord stores a hidden marker so the YAML
entry is ignored without touching the YAML itself; adding it again clears it.
"""

import re
from datetime import datetime, timezone

import discord

import core.constants as constants
import core.prefix as prefix

from discord.ext import commands


MAX_NAME_LENGTH = 32
MAX_RESPONSE_LENGTH = 1900
LIST_PAGE_SIZE = 15
NAME_RE = re.compile(r"^[a-z0-9_-]+$")

NO_PERMISSION_MESSAGE = (
	"Only server **Administrators**, members with **Manage Server**, admins (access level 100) "
	"or the server owner can manage custom commands."
)

SAFE_MENTIONS = discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=False)

SCHEMA_STATEMENTS = (
	"""CREATE TABLE IF NOT EXISTS custom_commands (
		guild_id BIGINT NOT NULL,
		name TEXT NOT NULL,
		response TEXT,
		deleted BOOLEAN NOT NULL DEFAULT FALSE,
		created_by BIGINT,
		updated_by BIGINT,
		created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
		updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
		PRIMARY KEY (guild_id, name)
	);""",
)


class ActionEnum:
	SEND_MESSAGE = 0
	TOGGLE_ROLE  = 1


class Command:
	def __init__(self, bot, **options):
		self.bot = bot

		self.name = options.pop("name")
		self.action = options.pop("action")
		self.value = options.pop("value")

	def triggers(self):
		result = []
		for p in prefix.all_prefixes(self.bot):
			# we have to ommit mentions here as it doesn't seem to work,
			# might investigate and try to fix one day
			if p != self.bot.user.mention:
				result.append(f"{p}{self.name}")

		return result


class Config:
	def __init__(self, bot, guild, config):
		raw = config.get("custom_commands", []) if isinstance(config, dict) else []
		self.commands = []
		if isinstance(raw, list):
			for c in raw:
				if isinstance(c, dict) and "name" in c and "action" in c and "value" in c:
					try:
						self.commands.append(Command(bot, name=c["name"], action=c["action"], value=c["value"]))
					except Exception:
						continue
		elif isinstance(raw, dict):
			# Mapping form: trigger -> response text (or {response: ...}).
			for name, value in raw.items():
				if isinstance(value, dict):
					value = value.get("response", value.get("value"))
				if value is None:
					continue
				self.commands.append(Command(bot, name=str(name), action=ActionEnum.SEND_MESSAGE, value=str(value)))

	@classmethod
	async def new(cls, bot, guild):
		config = await bot.get_config(guild)
		return cls(bot, guild, config or {})


def yaml_entries(config) -> dict:
	"""YAML custom commands keyed by lowercase name."""

	result = {}
	for command in Config(None, None, config or {}).commands:
		result.setdefault(str(command.name).lower(), command)
	return result


def validate_name(name: str) -> tuple[str | None, str | None]:
	"""Return (normalized name, error)."""

	name = (name or "").strip().lower()
	if name.startswith(tuple(p for p in (prefix.default,) if p)):
		name = name[len(prefix.default):]
	if not name:
		return None, "Please provide a command name."
	if len(name) > MAX_NAME_LENGTH:
		return None, f"Command names can be at most {MAX_NAME_LENGTH} characters."
	if not NAME_RE.match(name):
		return None, "Command names may only contain lowercase letters, numbers, `-` and `_`."
	return name, None


def validate_response(response: str) -> tuple[str | None, str | None]:
	response = (response or "").strip()
	if not response:
		return None, "Please provide a response for the custom command."
	if len(response) > MAX_RESPONSE_LENGTH:
		return None, f"Responses can be at most {MAX_RESPONSE_LENGTH} characters (yours is {len(response)})."
	return response, None


def builtin_names(bot) -> set[str]:
	names = set()
	for command in bot.walk_commands():
		if command.parent is None:
			names.add(command.name.lower())
			names.update(a.lower() for a in command.aliases)
	return names


def access_level(member, config) -> int:
	levels = (config or {}).get("access_control") or {}
	if not isinstance(levels, dict):
		return 0
	role_ids = {getattr(role, "id", role) for role in getattr(member, "roles", []) or []}
	best = 0
	for key, options in levels.items():
		if not isinstance(options, dict):
			continue
		try:
			level = int(options.get("level", 0) or 0)
		except (TypeError, ValueError):
			continue
		if isinstance(key, str) and key.lower() in ("everyone", "@everyone"):
			best = max(best, level)
			continue
		try:
			parsed = int(key)
		except (TypeError, ValueError):
			continue
		if parsed in role_ids:
			best = max(best, level)
	return best


def can_manage_custom_commands(member, guild, config, *, bot_owner=False) -> bool:
	if bot_owner:
		return True
	if guild is not None and getattr(guild, "owner_id", None) == getattr(member, "id", None):
		return True
	perms = getattr(member, "guild_permissions", None)
	if perms is not None and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)):
		return True
	return access_level(member, config) >= 100


def render_response(value, message) -> str:
	text = str(value)
	try:
		return text.format(ctx=message)
	except Exception:
		return text


def _ts(value):
	if value is None:
		return "*unknown*"
	if isinstance(value, datetime):
		if value.tzinfo is None:
			value = value.replace(tzinfo=timezone.utc)
		unix = int(value.timestamp())
		return f"<t:{unix}:F> (<t:{unix}:R>)"
	return str(value)


def _preview(text, limit=80):
	text = str(text if text is not None else "").replace("\n", " ")
	return text if len(text) <= limit else text[:limit - 3] + "..."


class Plugin(commands.Cog, name="Custom Commands"):
	def __init__(self, bot):
		self.bot = bot
		self._schema_ready = False

	async def cog_load(self):
		try:
			await self.ensure_schema()
		except Exception:
			self.bot.log.warning("custom_commands: could not create table at startup; will retry on first use.", exc_info=True)

	async def ensure_schema(self):
		if self._schema_ready or getattr(self.bot, "postgres", None) is None:
			return
		async with self.bot.postgres.acquire() as con:
			for statement in SCHEMA_STATEMENTS:
				await con.execute(statement)
		self._schema_ready = True

	async def db_rows(self, guild_id) -> dict:
		if getattr(self.bot, "postgres", None) is None:
			return {}
		try:
			await self.ensure_schema()
			async with self.bot.postgres.acquire() as con:
				rows = await con.fetch(
					"SELECT * FROM custom_commands WHERE guild_id = $1 ORDER BY name;", int(guild_id)
				)
		except Exception:
			self.bot.log.warning("custom_commands: could not read Discord-managed commands.", exc_info=True)
			return {}
		return {row["name"]: row for row in rows}

	async def merged(self, guild) -> list[dict]:
		"""All active custom commands: YAML entries overridden/hidden by DB rows."""

		config = await self.bot.get_config(guild)
		yaml_cmds = yaml_entries(config)
		db = await self.db_rows(guild.id)
		result = {}
		for name, command in yaml_cmds.items():
			result[name] = {
				"name": name, "action": command.action, "value": command.value,
				"source": "yaml", "row": None, "command": command,
			}
		for name, row in db.items():
			if row["deleted"]:
				result.pop(name, None)
				continue
			result[name] = {
				"name": name, "action": ActionEnum.SEND_MESSAGE, "value": row["response"],
				"source": "discord (overrides YAML)" if name in yaml_cmds else "discord",
				"row": row, "command": None,
			}
		return [result[k] for k in sorted(result)]

	@commands.Cog.listener()
	async def on_message(self, message):
		if message.guild is None or message.author.bot:
			return

		config = await Config.new(self.bot, message.guild)
		db = await self.db_rows(message.guild.id)
		if not config.commands and not db:
			return

		prefixes = [p for p in prefix.all_prefixes(self.bot) if p and p != self.bot.user.mention]
		used = next((p for p in sorted(prefixes, key=len, reverse=True) if message.content.startswith(p)), None)
		if used is None:
			return
		# Discord-managed commands (longest name first so -rules2 wins over -rules).
		for name in sorted(db, key=len, reverse=True):
			if message.content.startswith(tuple(f"{p}{name}" for p in prefixes)):
				if db[name]["deleted"]:
					continue
				return await message.channel.send(render_response(db[name]["response"], message), allowed_mentions=SAFE_MENTIONS)

		for command in config.commands:
			if str(command.name).lower() in db and db[str(command.name).lower()]["deleted"]:
				continue
			if message.content.startswith(tuple(command.triggers())):
				if command.action == ActionEnum.SEND_MESSAGE:
					return await message.channel.send(render_response(command.value, message), allowed_mentions=SAFE_MENTIONS)

				elif command.action == ActionEnum.TOGGLE_ROLE:
					role = message.guild.get_role(command.value)
					if role is None:
						return await message.channel.send(f"{self.bot.custom_emojis.get('cross', '❌')} | {message.author.mention}: The configured role for this command doesn't exist, please contact a server Administrator!")

					if role.position >= message.guild.me.top_role.position:
						return await message.channel.send(f"{self.bot.custom_emojis.get('cross', '❌')} | {message.author.mention}: The role is too high for me to add it to users, please contact a server Administrator!")

					if not message.guild.me.guild_permissions.manage_roles:
						return await message.channel.send(f"{self.bot.custom_emojis.get('cross', '❌')} | {message.author.mention}: I'm missing the `manage_roles` permission, please contact a server Administrator!")

					try:
						if role in message.author.roles:
							await message.author.remove_roles(role)
							await message.channel.send(f"{self.bot.custom_emojis.get('tick', '✅')} | {message.author.mention}: I've removed the {role} role from you!")

						else:
							await message.author.add_roles(role)
							await message.channel.send(f"{self.bot.custom_emojis.get('tick', '✅')} | {message.author.mention}: I've given you the {role} role!")

					except discord.HTTPException:
						return await message.channel.send(f"{self.bot.custom_emojis.get('cross', '❌')} | {message.author.mention}: Something went wrong when trying to toggle the role, please contact a server Administrator!")

	# ------------------------------------------------------------ management

	async def _allowed(self, ctx) -> bool:
		try:
			owner = await self.bot.is_owner(ctx.author)
		except Exception:
			owner = False
		try:
			config = await self.bot.get_config(ctx.guild)
		except Exception:
			config = {}
		if can_manage_custom_commands(ctx.author, ctx.guild, config, bot_owner=owner):
			return True
		await ctx.error(NO_PERMISSION_MESSAGE)
		return False

	async def _find(self, guild, name):
		for entry in await self.merged(guild):
			if entry["name"] == name:
				return entry
		return None

	@commands.group("customcmd",
		usage="customcmd [add|edit|remove|list|info] ...",
		aliases=["cc", "customcmds", "customcommand"],
		invoke_without_command=True,
	)
	@commands.guild_only()
	async def customcmd(self, ctx):
		"""Manage custom commands: add, edit, remove, list and inspect them (admin)."""

		if not await self._allowed(ctx):
			return
		await self._send_list(ctx)

	@customcmd.command("add", usage="customcmd add <name> <response>", aliases=["create"])
	async def customcmd_add(self, ctx, name: str, *, response: str = ""):
		"""Creates a new custom command that replies with the given response (admin)."""

		if not await self._allowed(ctx):
			return
		name, error = validate_name(name)
		if error:
			return await ctx.error(error)
		response, error = validate_response(response)
		if error:
			return await ctx.error(error)
		if name in builtin_names(self.bot):
			return await ctx.error(f"`{name}` is a built-in Pulse command, so it can't be used as a custom command.")
		if await self._find(ctx.guild, name) is not None:
			return await ctx.error(f"A custom command named `{name}` already exists. Use `-customcmd edit {name} <new response>` to change it.")

		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			await con.execute(
				"""INSERT INTO custom_commands (guild_id, name, response, deleted, created_by, updated_by, created_at, updated_at)
				   VALUES ($1, $2, $3, FALSE, $4, $4, NOW(), NOW())
				   ON CONFLICT (guild_id, name) DO UPDATE SET response = EXCLUDED.response, deleted = FALSE,
				     created_by = EXCLUDED.created_by, updated_by = EXCLUDED.updated_by,
				     created_at = NOW(), updated_at = NOW();""",
				ctx.guild.id, name, response, ctx.author.id,
			)
		await ctx.success(f"Custom command `{prefix.default}{name}` has been added. It's live now.")

	@customcmd.command("edit", usage="customcmd edit <name> <new response>", aliases=["update", "set"])
	async def customcmd_edit(self, ctx, name: str, *, response: str = ""):
		"""Changes the response of an existing custom command (admin)."""

		if not await self._allowed(ctx):
			return
		name, error = validate_name(name)
		if error:
			return await ctx.error(error)
		response, error = validate_response(response)
		if error:
			return await ctx.error(error)
		entry = await self._find(ctx.guild, name)
		if entry is None:
			return await ctx.error(f"No custom command named `{name}` exists. Use `-customcmd add {name} <response>` to create it.")

		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			await con.execute(
				"""INSERT INTO custom_commands (guild_id, name, response, deleted, created_by, updated_by, created_at, updated_at)
				   VALUES ($1, $2, $3, FALSE, $4, $4, NOW(), NOW())
				   ON CONFLICT (guild_id, name) DO UPDATE SET response = EXCLUDED.response, deleted = FALSE,
				     updated_by = EXCLUDED.updated_by, updated_at = NOW();""",
				ctx.guild.id, name, response, ctx.author.id,
			)
		note = " It overrides the YAML definition; your YAML file is unchanged." if entry["source"].startswith("yaml") else ""
		extra = " It now sends a message instead of toggling a role." if entry["action"] == ActionEnum.TOGGLE_ROLE else ""
		await ctx.success(f"Custom command `{prefix.default}{name}` has been updated.{note}{extra}")

	@customcmd.command("remove", usage="customcmd remove <name>", aliases=["delete", "del", "rm"])
	async def customcmd_remove(self, ctx, name: str):
		"""Removes a custom command (admin)."""

		if not await self._allowed(ctx):
			return
		name, error = validate_name(name)
		if error:
			return await ctx.error(error)
		entry = await self._find(ctx.guild, name)
		if entry is None:
			return await ctx.error(f"No custom command named `{name}` exists.")

		config = await self.bot.get_config(ctx.guild)
		in_yaml = name in yaml_entries(config)
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			if in_yaml:
				await con.execute(
					"""INSERT INTO custom_commands (guild_id, name, response, deleted, created_by, updated_by, created_at, updated_at)
					   VALUES ($1, $2, NULL, TRUE, $3, $3, NOW(), NOW())
					   ON CONFLICT (guild_id, name) DO UPDATE SET deleted = TRUE, response = NULL,
					     updated_by = EXCLUDED.updated_by, updated_at = NOW();""",
					ctx.guild.id, name, ctx.author.id,
				)
			else:
				await con.execute("DELETE FROM custom_commands WHERE guild_id = $1 AND name = $2;", ctx.guild.id, name)
		note = " It's defined in the server YAML, which was left untouched; add it again with `-customcmd add` to restore it." if in_yaml else ""
		await ctx.success(f"Custom command `{prefix.default}{name}` has been removed.{note}")

	@customcmd.command("list", usage="customcmd list")
	async def customcmd_list(self, ctx):
		"""Lists all custom commands in this server (admin)."""

		if not await self._allowed(ctx):
			return
		await self._send_list(ctx)

	@customcmd.command("info", usage="customcmd info <name>", aliases=["show"])
	async def customcmd_info(self, ctx, name: str):
		"""Shows the full response, source, creator and last update of a custom command (admin)."""

		if not await self._allowed(ctx):
			return
		name, error = validate_name(name)
		if error:
			return await ctx.error(error)
		entry = await self._find(ctx.guild, name)
		if entry is None:
			return await ctx.error(f"No custom command named `{name}` exists.")

		embed = discord.Embed(title=f"Custom command • {prefix.default}{name}", colour=constants.EMBED_COLOUR)
		if entry["action"] == ActionEnum.TOGGLE_ROLE:
			role = ctx.guild.get_role(entry["value"]) if isinstance(entry["value"], int) else None
			body = f"Toggles the role {role.mention if role else entry['value']}"
		else:
			body = str(entry["value"] or "")
		embed.add_field(name="Response", value=f"```\n{body[:1000].replace('```', '')}\n```" if body else "*empty*", inline=False)
		embed.add_field(name="Source", value={"yaml": "Server YAML config", "discord": "Created in Discord"}.get(entry["source"], "Edited in Discord (overrides YAML)"), inline=True)
		row = entry["row"]
		if row is not None:
			creator = f"<@{row['created_by']}>" if row["created_by"] else "*unknown*"
			updater = f"<@{row['updated_by']}>" if row["updated_by"] else "*unknown*"
			embed.add_field(name="Created by", value=creator, inline=True)
			embed.add_field(name="Last updated by", value=updater, inline=True)
			embed.add_field(name="Created", value=_ts(row["created_at"]), inline=False)
			embed.add_field(name="Last updated", value=_ts(row["updated_at"]), inline=False)
		await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

	def _list_pages(self, entries, guild_name):
		total = len(entries)
		count = max(1, (total + LIST_PAGE_SIZE - 1) // LIST_PAGE_SIZE)
		pages = []
		for index in range(count):
			chunk = entries[index * LIST_PAGE_SIZE:(index + 1) * LIST_PAGE_SIZE]
			embed = discord.Embed(title=f"Custom commands • {guild_name}", colour=constants.EMBED_COLOUR)
			if not chunk:
				embed.description = "No custom commands yet. Add one with `-customcmd add <name> <response>`."
			else:
				lines = []
				for entry in chunk:
					if entry["action"] == ActionEnum.TOGGLE_ROLE:
						preview = f"*toggles role {entry['value']}*"
					else:
						preview = _preview(entry["value"])
					source = "YAML" if entry["source"] == "yaml" else "Discord"
					lines.append(f"`{prefix.default}{entry['name']}` — {preview} *({source})*")
				embed.description = "\n".join(lines)
			embed.set_footer(text=f"Page {index + 1} of {count} • {total} custom command{'s' if total != 1 else ''} • -customcmd info <name> for details")
			pages.append(embed)
		return pages

	async def _send_list(self, ctx):
		from plugins.infractions import CaseHistoryView

		entries = await self.merged(ctx.guild)
		pages = self._list_pages(entries, ctx.guild.name)
		if len(pages) == 1:
			return await ctx.send(embed=pages[0], allowed_mentions=discord.AllowedMentions.none())
		view = CaseHistoryView(pages, author_id=ctx.author.id)
		view.message = await ctx.send(embed=pages[0], view=view, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
	await bot.add_cog(Plugin(bot))
