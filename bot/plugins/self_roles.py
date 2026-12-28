"""Button & dropdown self-role panels.

Admins post panels with -rolepanel create (or -rolepanel post for panels defined
in YAML under self_roles.panels). Members click a role button to toggle that
role, or pick roles from a dropdown to sync them. Buttons and selects are
discord.ui.DynamicItem components whose custom_id carries the panel id (and role
id), and the panel definition is loaded from Postgres, so panels keep working
after restarts.
"""

from __future__ import annotations

import json
import logging
import re

import discord
from discord.ext import commands

import core.constants as constants

log = logging.getLogger("pulse:bot")

# Same advisory lock key as plugins/postgres.py and web/ext/schema.py.
SCHEMA_LOCK_KEY = 7_265_873_001

ADMIN_LEVEL = 100
MAX_PANEL_ROLES = 25
MAX_TITLE = 256
MAX_DESCRIPTION = 2000

MODE_BUTTONS = "buttons"
MODE_DROPDOWN = "dropdown"

BUTTON_PREFIX = "pulse:selfroles:btn"
SELECT_PREFIX = "pulse:selfroles:sel"

STYLES = {
	"primary": discord.ButtonStyle.primary,
	"blurple": discord.ButtonStyle.primary,
	"secondary": discord.ButtonStyle.secondary,
	"grey": discord.ButtonStyle.secondary,
	"gray": discord.ButtonStyle.secondary,
	"success": discord.ButtonStyle.success,
	"green": discord.ButtonStyle.success,
	"danger": discord.ButtonStyle.danger,
	"red": discord.ButtonStyle.danger,
}

ROLE_TOKEN = re.compile(r"^(?:<@&(?P<mention>[0-9]+)>|(?P<plain>[0-9]{15,22}))$")
SINGLE_FLAGS = {"--single", "-single", "single", "--exclusive"}

USAGE_CREATE = "-rolepanel create <buttons|dropdown> [--single] <title> | <@role1> [@role2 ...]"

SCHEMA_STATEMENTS = (
	"""CREATE TABLE IF NOT EXISTS self_role_panels (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT NOT NULL,
		channel_id BIGINT,
		message_id BIGINT,
		title TEXT,
		description TEXT,
		mode TEXT NOT NULL DEFAULT 'buttons',
		single_select BOOLEAN NOT NULL DEFAULT FALSE,
		roles_json JSONB NOT NULL DEFAULT '[]'::jsonb,
		created_by BIGINT,
		created_at TIMESTAMPTZ DEFAULT NOW()
	);""",
	"""CREATE INDEX IF NOT EXISTS self_role_panels_guild
		ON self_role_panels (guild_id, id);""",
)


def _as_bool(value, default=False):
	if value is None:
		return default
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)


def _as_int(value, default=None):
	if value is None or isinstance(value, bool):
		return default
	try:
		return int(value)
	except (TypeError, ValueError):
		return default


def normalize_mode(value) -> str | None:
	text = str(value or "").strip().lower()
	if text in ("buttons", "button", "btn"):
		return MODE_BUTTONS
	if text in ("dropdown", "drop", "select", "menu", "dropdowns"):
		return MODE_DROPDOWN
	return None


def parse_emoji(value):
	if value is None:
		return None
	text = str(value).strip()
	if not text:
		return None
	try:
		emoji = discord.PartialEmoji.from_str(text)
	except Exception:
		return None
	if emoji.id is None and not emoji.name:
		return None
	return emoji


def normalize_role_entry(entry) -> dict | None:
	"""Accept {role_id|id|role: ..., label, emoji, description, style} or a bare ID."""

	if isinstance(entry, dict):
		role_id = None
		for key in ("role_id", "id", "role"):
			role_id = _as_int(entry.get(key))
			if role_id is not None:
				break
		if role_id is None:
			return None
		label = entry.get("label")
		description = entry.get("description")
		style = str(entry.get("style") or "secondary").strip().lower()
		return {
			"role_id": role_id,
			"label": str(label).strip()[:80] if label else None,
			"emoji": str(entry.get("emoji")).strip() if entry.get("emoji") else None,
			"description": str(description).strip()[:100] if description else None,
			"style": style if style in STYLES else "secondary",
		}
	role_id = _as_int(entry)
	if role_id is None:
		return None
	return {"role_id": role_id, "label": None, "emoji": None, "description": None, "style": "secondary"}


def normalize_roles(entries) -> list[dict]:
	if isinstance(entries, (str, bytes)):
		try:
			entries = json.loads(entries)
		except ValueError:
			return []
	if not isinstance(entries, (list, tuple)):
		return []
	result = []
	seen = set()
	for entry in entries:
		parsed = normalize_role_entry(entry)
		if parsed is not None and parsed["role_id"] not in seen:
			seen.add(parsed["role_id"])
			result.append(parsed)
	return result


def yaml_panels(config) -> dict:
	raw = (config or {}).get("self_roles") or {}
	if not isinstance(raw, dict):
		return {}
	panels = raw.get("panels") or {}
	if not isinstance(panels, dict):
		return {}
	return {str(name): value for name, value in panels.items() if isinstance(value, dict)}


def find_yaml_panel(config, name):
	panels = yaml_panels(config)
	if name in panels:
		return name, panels[name]
	lowered = str(name).lower()
	for key, value in panels.items():
		if key.lower() == lowered:
			return key, value
	return None, None


def panel_from_yaml(definition: dict) -> tuple[dict | None, str | None]:
	mode = normalize_mode(definition.get("mode") or MODE_BUTTONS)
	if mode is None:
		return None, "its `mode` must be `buttons` or `dropdown`"
	roles = normalize_roles(definition.get("roles"))
	if not roles:
		return None, "it has no valid `roles`"
	if len(roles) > MAX_PANEL_ROLES:
		return None, f"it lists more than {MAX_PANEL_ROLES} roles"
	single = _as_bool(definition.get("single"), False) or _as_bool(definition.get("single_select"), False)
	if _as_int(definition.get("max_values")) == 1:
		single = True
	title = str(definition.get("title") or "").strip()[:MAX_TITLE]
	description = definition.get("description")
	description = str(description).strip()[:MAX_DESCRIPTION] if description else None
	return {
		"title": title,
		"description": description,
		"mode": mode,
		"single_select": single,
		"roles": roles,
	}, None


def parse_create_args(text: str) -> tuple[dict | None, str | None]:
	"""Parse `<buttons|dropdown> [--single] <title> | <@role> [@role ...]`."""

	tokens = (text or "").split()
	if not tokens:
		return None, f"Usage: `{USAGE_CREATE}`"
	mode = normalize_mode(tokens[0])
	if mode is None:
		return None, f"The first word must be `buttons` or `dropdown`. Usage: `{USAGE_CREATE}`"
	rest = tokens[1:]
	single = False
	while rest and rest[0].lower() in SINGLE_FLAGS:
		single = True
		rest = rest[1:]

	if "|" in rest:
		index = rest.index("|")
		title_tokens = rest[:index]
		role_tokens = rest[index + 1:]
	else:
		# No separator: roles are the trailing mentions/IDs, the rest is the title.
		split_at = len(rest)
		while split_at > 0 and ROLE_TOKEN.match(rest[split_at - 1]):
			split_at -= 1
		title_tokens = rest[:split_at]
		role_tokens = rest[split_at:]

	role_ids: list[int] = []
	bad = []
	for token in role_tokens:
		if token == "|":
			continue
		match = ROLE_TOKEN.match(token.strip(","))
		if match is None:
			bad.append(token)
			continue
		role_id = int(match.group("mention") or match.group("plain"))
		if role_id not in role_ids:
			role_ids.append(role_id)
	if bad:
		shown = ", ".join(f"`{b}`" for b in bad[:5])
		return None, f"I couldn't read these as roles: {shown}. Mention the roles (or use their IDs) after the title."
	if not role_ids:
		return None, "Please mention at least one role, e.g. `-rolepanel create buttons Colors | @Red @Blue`."
	if len(role_ids) > MAX_PANEL_ROLES:
		return None, f"A panel can have at most {MAX_PANEL_ROLES} roles."
	title = " ".join(title_tokens).strip() or "Self-assignable roles"
	return {
		"mode": mode,
		"single_select": single,
		"title": title[:MAX_TITLE],
		"roles": [
			{"role_id": rid, "label": None, "emoji": None, "description": None, "style": "secondary"}
			for rid in role_ids
		],
	}, None


def role_problem(role, me) -> str | None:
	"""Why the bot must not hand out this role, or None if it is safe."""

	if role is None:
		return "role not found"
	if getattr(role, "is_default", lambda: False)():
		return "@everyone can't be self-assigned"
	if getattr(role, "managed", False):
		return "managed by an integration or bot"
	if getattr(getattr(role, "permissions", None), "administrator", False):
		return "has Administrator permission"
	if me is not None:
		top = getattr(me, "top_role", None)
		if top is not None and role >= top:
			return "is above or equal to my highest role"
		perms = getattr(me, "guild_permissions", None)
		if perms is not None and not getattr(perms, "manage_roles", False):
			return "I don't have Manage Roles"
	return None


def compute_button_changes(member_role_ids, panel_role_ids, clicked_role_id, single: bool):
	"""Return (to_add, to_remove) for a button click."""

	member_roles = set(member_role_ids)
	if clicked_role_id in member_roles:
		return [], [clicked_role_id]
	remove = []
	if single:
		remove = [rid for rid in panel_role_ids if rid != clicked_role_id and rid in member_roles]
	return [clicked_role_id], remove


def compute_select_changes(member_role_ids, panel_role_ids, selected_role_ids):
	"""Return (to_add, to_remove) so the member's panel roles match the selection."""

	member_roles = set(member_role_ids)
	panel = list(panel_role_ids)
	selected = set(rid for rid in selected_role_ids if rid in panel)
	to_add = [rid for rid in panel if rid in selected and rid not in member_roles]
	to_remove = [rid for rid in panel if rid not in selected and rid in member_roles]
	return to_add, to_remove


def can_manage_panels(member, guild, config, *, bot_owner=False) -> bool:
	if bot_owner:
		return True
	if guild is not None and getattr(guild, "owner_id", None) == getattr(member, "id", None):
		return True
	perms = getattr(member, "guild_permissions", None)
	if perms is not None and (getattr(perms, "administrator", False) or getattr(perms, "manage_roles", False)):
		return True
	levels = (config or {}).get("access_control") or {}
	if not isinstance(levels, dict):
		return False
	role_ids = {getattr(role, "id", role) for role in getattr(member, "roles", []) or []}
	for key, options in levels.items():
		if not isinstance(options, dict):
			continue
		if (_as_int(options.get("level"), 0) or 0) < ADMIN_LEVEL:
			continue
		if isinstance(key, str) and key.lower() in ("everyone", "@everyone"):
			return True
		parsed = _as_int(key)
		if parsed is not None and parsed in role_ids:
			return True
	return False


_MARKDOWN = re.compile(r"([\\\\`*_~|>])")


def escape_markdown(text: str) -> str:
	"""Escape Discord markdown without discord.utils.escape_markdown (deprecated re usage on 3.13)."""

	return _MARKDOWN.sub(lambda m: "\\" + m.group(1), str(text))


def role_label(guild, entry) -> str:
	if entry.get("label"):
		return entry["label"][:80]
	role = guild.get_role(entry["role_id"]) if guild is not None else None
	if role is not None:
		return role.name[:80]
	return f"Role {entry['role_id']}"


def build_panel_embed(panel_id, title, description, mode, single, roles, guild) -> discord.Embed:
	lines = []
	for entry in roles:
		emoji = f"{entry['emoji']} " if entry.get("emoji") else ""
		text = f"{emoji}<@&{entry['role_id']}>"
		role = guild.get_role(entry["role_id"]) if guild is not None else None
		if entry.get("label") and (role is None or entry["label"] != role.name):
			text += f" - {escape_markdown(entry['label'])}"
		if entry.get("description"):
			text += f"\n\u2003*{escape_markdown(entry['description'])}*"
		lines.append(text)
	body = (description.strip() + "\n\n") if description else ""
	if mode == MODE_DROPDOWN:
		hint = "Pick one role from the dropdown below." if single else "Pick your roles from the dropdown below. Unchecking a role removes it."
	else:
		hint = "Click a button to get or remove that role."
		if single:
			hint += " You can only have one role from this panel."
	embed = discord.Embed(
		title=title or "Self-assignable roles",
		description=(body + "\n".join(lines) + "\n\n" + hint)[:4096],
		colour=discord.Colour(constants.EMBED_COLOUR),
	)
	embed.set_footer(text=f"Role panel #{panel_id}")
	return embed


class RoleButton(discord.ui.DynamicItem[discord.ui.Button], template=r"pulse:selfroles:btn:(?P<pid>[0-9]+):(?P<rid>[0-9]+)"):
	def __init__(self, button, panel_id: int, role_id: int):
		super().__init__(button)
		self.panel_id = int(panel_id)
		self.role_id = int(role_id)

	@classmethod
	async def from_custom_id(cls, interaction, item, match, /):
		return cls(item, int(match["pid"]), int(match["rid"]))

	async def callback(self, interaction: discord.Interaction):
		cog = interaction.client.get_cog("Self Roles")
		if cog is None:
			return await interaction.response.send_message("Self-role panels are unavailable right now.", ephemeral=True)
		await cog.handle_button(interaction, self.panel_id, self.role_id)


class RoleSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"pulse:selfroles:sel:(?P<pid>[0-9]+)"):
	def __init__(self, select, panel_id: int):
		super().__init__(select)
		self.panel_id = int(panel_id)

	@classmethod
	async def from_custom_id(cls, interaction, item, match, /):
		return cls(item, int(match["pid"]))

	async def callback(self, interaction: discord.Interaction):
		cog = interaction.client.get_cog("Self Roles")
		if cog is None:
			return await interaction.response.send_message("Self-role panels are unavailable right now.", ephemeral=True)
		values = list(getattr(self.item, "values", []) or [])
		if not values:
			values = list((getattr(interaction, "data", None) or {}).get("values") or [])
		await cog.handle_select(interaction, self.panel_id, values)


DYNAMIC_ITEMS = (RoleButton, RoleSelect)


def panel_view(panel_id: int, mode: str, single: bool, roles: list[dict], guild) -> discord.ui.View:
	view = discord.ui.View(timeout=None)
	if mode == MODE_DROPDOWN:
		options = [
			discord.SelectOption(
				label=role_label(guild, entry),
				value=str(entry["role_id"]),
				description=entry.get("description") or None,
				emoji=parse_emoji(entry.get("emoji")),
			)
			for entry in roles[:MAX_PANEL_ROLES]
		]
		select = discord.ui.Select(
			custom_id=f"{SELECT_PREFIX}:{panel_id}",
			placeholder="Choose a role..." if single else "Choose your roles...",
			min_values=0,
			max_values=1 if single else max(1, len(options)),
			options=options,
		)
		view.add_item(RoleSelect(select, panel_id))
		return view
	for index, entry in enumerate(roles[:MAX_PANEL_ROLES]):
		button = discord.ui.Button(
			label=role_label(guild, entry),
			style=STYLES.get(entry.get("style") or "secondary", discord.ButtonStyle.secondary),
			emoji=parse_emoji(entry.get("emoji")),
			custom_id=f"{BUTTON_PREFIX}:{panel_id}:{entry['role_id']}",
			row=index // 5,
		)
		view.add_item(RoleButton(button, panel_id, entry["role_id"]))
	return view


class Plugin(commands.Cog, name="Self Roles"):
	"""Self-assignable role panels with buttons or a dropdown."""

	def __init__(self, bot):
		self.bot = bot
		self._schema_ready = False

	async def cog_load(self):
		self.bot.add_dynamic_items(*DYNAMIC_ITEMS)
		if getattr(self.bot, "postgres", None) is not None:
			try:
				await self.ensure_schema()
			except Exception:
				log.warning("Could not create the self_role_panels table at startup; will retry on first use.", exc_info=True)

	async def cog_unload(self):
		self.bot.remove_dynamic_items(*DYNAMIC_ITEMS)

	async def ensure_schema(self):
		if self._schema_ready or getattr(self.bot, "postgres", None) is None:
			return
		async with self.bot.postgres.acquire() as con:
			await con.execute("SELECT pg_advisory_lock($1);", SCHEMA_LOCK_KEY)
			try:
				for statement in SCHEMA_STATEMENTS:
					await con.execute(statement)
			finally:
				await con.execute("SELECT pg_advisory_unlock($1);", SCHEMA_LOCK_KEY)
		self._schema_ready = True

	async def _is_admin(self, ctx) -> bool:
		config = await self.bot.get_config(ctx.guild) or {}
		bot_owner = False
		try:
			bot_owner = await self.bot.is_global_admin(ctx.author)
		except Exception:
			bot_owner = False
		return can_manage_panels(ctx.author, ctx.guild, config, bot_owner=bot_owner)

	async def _deny(self, ctx):
		return await ctx.error("Only admins (Administrator, Manage Roles, or access level 100) can manage role panels.")

	# ------------------------------------------------------------ interactions

	async def _load_for_interaction(self, interaction, panel_id):
		if interaction.guild is None:
			await interaction.response.send_message("Role panels only work inside a server.", ephemeral=True)
			return None
		if getattr(self.bot, "postgres", None) is None:
			await interaction.response.send_message("Role panels are unavailable because the database is not connected.", ephemeral=True)
			return None
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow(
				"SELECT * FROM self_role_panels WHERE id = $1 AND guild_id = $2;",
				panel_id, interaction.guild.id,
			)
		if row is None:
			await interaction.response.send_message("This role panel no longer exists.", ephemeral=True)
			return None
		member = interaction.user
		if not hasattr(member, "roles"):
			member = interaction.guild.get_member(interaction.user.id)
		if member is None:
			await interaction.response.send_message("I couldn't find you in this server.", ephemeral=True)
			return None
		return row, member

	async def _apply(self, interaction, member, to_add, to_remove):
		guild = interaction.guild
		me = guild.me
		added, removed, problems = [], [], []
		add_roles, remove_roles = [], []

		for rid in to_add:
			role = guild.get_role(rid)
			problem = role_problem(role, me)
			if problem:
				problems.append(f"{role.mention if role is not None else f'Role {rid}'}: {problem}")
			else:
				add_roles.append(role)
		for rid in to_remove:
			role = guild.get_role(rid)
			if role is None:
				continue
			problem = role_problem(role, me)
			if problem:
				problems.append(f"{role.mention}: {problem}")
			else:
				remove_roles.append(role)

		if add_roles:
			try:
				await member.add_roles(*add_roles, reason="Self-role panel")
				added = add_roles
			except discord.Forbidden:
				problems.append("I don't have permission to add those roles.")
			except discord.HTTPException:
				problems.append("Discord rejected the role change. Try again in a moment.")
		if remove_roles:
			try:
				await member.remove_roles(*remove_roles, reason="Self-role panel")
				removed = remove_roles
			except discord.Forbidden:
				problems.append("I don't have permission to remove those roles.")
			except discord.HTTPException:
				problems.append("Discord rejected the role change. Try again in a moment.")

		parts = []
		if added:
			parts.append("Added " + ", ".join(role.mention for role in added) + ".")
		if removed:
			parts.append("Removed " + ", ".join(role.mention for role in removed) + ".")
		if not added and not removed and not problems:
			parts.append("No changes were needed.")
		if problems:
			parts.append("Couldn't change: " + "; ".join(problems) + ".")
		await interaction.response.send_message(
			" ".join(parts), ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
		)

	async def handle_button(self, interaction: discord.Interaction, panel_id: int, role_id: int):
		loaded = await self._load_for_interaction(interaction, panel_id)
		if loaded is None:
			return
		row, member = loaded
		roles = normalize_roles(row["roles_json"])
		panel_role_ids = [entry["role_id"] for entry in roles]
		if role_id not in panel_role_ids:
			return await interaction.response.send_message("That role is no longer part of this panel.", ephemeral=True)
		member_role_ids = [role.id for role in member.roles]
		to_add, to_remove = compute_button_changes(member_role_ids, panel_role_ids, role_id, bool(row["single_select"]))
		await self._apply(interaction, member, to_add, to_remove)

	async def handle_select(self, interaction: discord.Interaction, panel_id: int, values):
		loaded = await self._load_for_interaction(interaction, panel_id)
		if loaded is None:
			return
		row, member = loaded
		roles = normalize_roles(row["roles_json"])
		panel_role_ids = [entry["role_id"] for entry in roles]
		selected = [parsed for parsed in (_as_int(value) for value in values) if parsed is not None]
		if row["single_select"] and len(selected) > 1:
			selected = selected[:1]
		member_role_ids = [role.id for role in member.roles]
		to_add, to_remove = compute_select_changes(member_role_ids, panel_role_ids, selected)
		await self._apply(interaction, member, to_add, to_remove)

	# ---------------------------------------------------------------- commands

	async def _post_panel(self, ctx, panel: dict):
		channel = ctx.channel
		me = ctx.guild.me
		if me is not None:
			perms = channel.permissions_for(me)
			if not (perms.send_messages and perms.embed_links):
				return await ctx.error("I need permission to send messages and embed links in this channel.")

		problems = []
		for entry in panel["roles"]:
			role = ctx.guild.get_role(entry["role_id"])
			problem = role_problem(role, me)
			if problem:
				name = role.mention if role is not None else f"`{entry['role_id']}`"
				problems.append(f"{name} ({problem})")
		if problems:
			return await ctx.error(
				"I can't manage these roles: " + ", ".join(problems) + ". "
				"Remove them or move my role above them, then try again.",
				allowed_mentions=discord.AllowedMentions.none(),
			)

		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			panel_id = await con.fetchval(
				"""INSERT INTO self_role_panels
				   (guild_id, channel_id, title, description, mode, single_select, roles_json, created_by, created_at)
				   VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, NOW()) RETURNING id;""",
				ctx.guild.id, channel.id, panel["title"], panel.get("description"), panel["mode"],
				bool(panel["single_select"]), json.dumps(panel["roles"]), ctx.author.id,
			)

		embed = build_panel_embed(
			panel_id, panel["title"], panel.get("description"), panel["mode"],
			panel["single_select"], panel["roles"], ctx.guild,
		)
		view = panel_view(panel_id, panel["mode"], panel["single_select"], panel["roles"], ctx.guild)
		try:
			message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
		except discord.HTTPException:
			async with self.bot.postgres.acquire() as con:
				await con.execute("DELETE FROM self_role_panels WHERE id = $1;", panel_id)
			return await ctx.error("I couldn't post the role panel in this channel.")

		async with self.bot.postgres.acquire() as con:
			await con.execute("UPDATE self_role_panels SET message_id = $2 WHERE id = $1;", panel_id, message.id)
		kind = "dropdown" if panel["mode"] == MODE_DROPDOWN else "button"
		count = len(panel["roles"])
		await ctx.success(f"Posted {kind} role panel **#{panel_id}** ({count} role{'s' if count != 1 else ''}).")

	@commands.guild_only()
	@commands.group("rolepanel", usage="rolepanel <create|post|list|delete>", aliases=["selfroles", "sr"], invoke_without_command=True)
	async def rolepanel(self, ctx):
		"""Manage self-assignable role panels (admin)."""

		if not await self._is_admin(ctx):
			return await self._deny(ctx)
		await ctx.send(
			embed=discord.Embed(
				title="Role panels",
				colour=discord.Colour(constants.EMBED_COLOUR),
				description=(
					f"`{USAGE_CREATE}`\n"
					"Examples:\n"
					"\u2022 `-rolepanel create buttons Colors | @Red @Green @Blue`\n"
					"\u2022 `-rolepanel create dropdown --single Region | @NA @EU @Asia`\n\n"
					"`-rolepanel post <panel_name>` - post a panel defined under `self_roles.panels` in the config\n"
					"`-rolepanel list` - list this server's panels\n"
					"`-rolepanel delete <panel_id>` - remove a panel"
				),
			),
		)

	@rolepanel.command("create", usage="rolepanel create <buttons|dropdown> [--single] <title> | <@role1> [@role2 ...]")
	async def rolepanel_create(self, ctx, *, args: str = ""):
		"""Create and post a button or dropdown role panel."""

		if not await self._is_admin(ctx):
			return await self._deny(ctx)
		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Role panels are unavailable because the database is not connected.")
		panel, error = parse_create_args(args)
		if error:
			return await ctx.error(error)
		panel["description"] = None
		await self._post_panel(ctx, panel)

	@rolepanel.command("post", usage="rolepanel post <panel_name>")
	async def rolepanel_post(self, ctx, *, name: str = ""):
		"""Post a role panel defined in the server config (self_roles.panels)."""

		if not await self._is_admin(ctx):
			return await self._deny(ctx)
		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Role panels are unavailable because the database is not connected.")
		name = (name or "").strip()
		config = await self.bot.get_config(ctx.guild) or {}
		panels = yaml_panels(config)
		available = ", ".join(f"`{key}`" for key in panels) or "none"
		if not name:
			return await ctx.error(f"Usage: `-rolepanel post <panel_name>`. Configured panels: {available}.")
		key, definition = find_yaml_panel(config, name)
		if definition is None:
			return await ctx.error(f"No panel named `{name}` under `self_roles.panels`. Configured panels: {available}.")
		panel, problem = panel_from_yaml(definition)
		if problem:
			return await ctx.error(f"Panel `{key}` can't be posted because {problem}.")
		if not panel["title"]:
			panel["title"] = key
		await self._post_panel(ctx, panel)

	@rolepanel.command("list", usage="rolepanel list")
	async def rolepanel_list(self, ctx):
		"""List this server's role panels."""

		if not await self._is_admin(ctx):
			return await self._deny(ctx)
		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Role panels are unavailable because the database is not connected.")
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			rows = await con.fetch("SELECT * FROM self_role_panels WHERE guild_id = $1 ORDER BY id;", ctx.guild.id)
		config = await self.bot.get_config(ctx.guild) or {}
		yaml_names = list(yaml_panels(config))
		lines = []
		for row in rows:
			roles = normalize_roles(row["roles_json"])
			link = "no message"
			if row["channel_id"] and row["message_id"]:
				link = f"[jump](https://discord.com/channels/{ctx.guild.id}/{row['channel_id']}/{row['message_id']}) in <#{row['channel_id']}>"
			single = ", single choice" if row["single_select"] else ""
			title = escape_markdown(row["title"] or "Untitled")
			lines.append(f"**#{row['id']}** {title} - {row['mode']}{single}, {len(roles)} roles - {link}")
		description = "\n".join(lines) if lines else "No role panels have been posted in this server yet."
		if yaml_names:
			description += "\n\n**Config panels (`-rolepanel post <name>`):** " + ", ".join(f"`{n}`" for n in yaml_names)
		embed = discord.Embed(title="Role panels", description=description[:4096], colour=discord.Colour(constants.EMBED_COLOUR))
		await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

	@rolepanel.command("delete", usage="rolepanel delete <panel_id>", aliases=["remove", "del"])
	async def rolepanel_delete(self, ctx, panel_id: str = ""):
		"""Delete a role panel and try to delete its message."""

		if not await self._is_admin(ctx):
			return await self._deny(ctx)
		if getattr(self.bot, "postgres", None) is None:
			return await ctx.error("Role panels are unavailable because the database is not connected.")
		parsed = _as_int((panel_id or "").lstrip("#"))
		if parsed is None:
			return await ctx.error("Usage: `-rolepanel delete <panel_id>` (see `-rolepanel list`).")
		await self.ensure_schema()
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow(
				"DELETE FROM self_role_panels WHERE id = $1 AND guild_id = $2 RETURNING *;",
				parsed, ctx.guild.id,
			)
		if row is None:
			return await ctx.error(f"Role panel #{parsed} was not found in this server.")
		deleted_message = False
		if row["channel_id"] and row["message_id"]:
			channel = ctx.guild.get_channel(int(row["channel_id"]))
			if channel is None and hasattr(ctx.guild, "get_thread"):
				channel = ctx.guild.get_thread(int(row["channel_id"]))
			if channel is not None:
				try:
					message = await channel.fetch_message(int(row["message_id"]))
					await message.delete()
					deleted_message = True
				except discord.HTTPException:
					deleted_message = False
		note = "" if deleted_message else " I couldn't delete its message, so you may want to remove it manually."
		await ctx.success(f"Deleted role panel #{parsed}.{note}")


async def setup(bot):
	await bot.add_cog(Plugin(bot))
