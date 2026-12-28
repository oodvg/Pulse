"""Polished interactive help menu for Pulse.

- `-help` shows a rich blurple overview: branding, prefix, quick-start tips, the
  number of commands you can use, and a grid of categories with command counts
  and (in a server) configured-module indicators.
- A category dropdown jumps to any category you can access; Home / Prev / Next
  buttons paginate long categories; a Search button opens a modal that finds
  commands by name, alias or description.
- Dashboard, Docs and Invite link buttons sit on the bottom row.
- `-help <command|alias|group sub|category>` shows a detail view with a permission
  badge, usage, aliases, subcommands and examples. Typos get "Did you mean...?"
  suggestions.
- Only the person who ran `-help` can use the controls. After 180s the controls
  are disabled, but the link buttons keep working.
- Hidden commands are skipped; owner-only commands/categories only show for
  configured bot owners (never for global admins or anyone else).
"""

from __future__ import annotations

import difflib
import os
from dataclasses import dataclass, field
from urllib.parse import urlparse

import discord
from discord.ext import commands

import core.constants as constants
import core.prefix as prefix

from ext.admins import is_bot_owner
from ext.state import access_control


MENU_TIMEOUT = 180
PAGE_SIZE = 7
SEARCH_PAGE_SIZE = 6
HOME_VALUE = "__home__"
NOT_AUTHOR_MESSAGE = "Run -help yourself to browse the menu."
NOT_FOUND_COLOUR = 0xED4245
BLURPLE = 0x5865F2
DEFAULT_DASHBOARD_URL = "https://pulse.oodvg.xyz"
INVITE_SCOPES = ("bot", "applications.commands")

CONFIGURED_MARK = "✅"
AVAILABLE_MARK = "⚙️"

# Cogs whose commands are owner-only (guarded by an owner cog_check).
OWNER_COGS = {"Owner", "Guild Gate", "Bot Logs"}


@dataclass
class Category:
	key: str
	name: str
	emoji: str
	description: str
	cogs: tuple[str, ...]
	owner_only: bool = False
	aliases: tuple[str, ...] = ()
	# Guild-config modules that belong to this category (for indicators).
	modules: tuple[str, ...] = ()
	commands: list = field(default_factory=list)


CATEGORY_DEFS: tuple[Category, ...] = (
	Category("moderation", "Moderation", "🛡️", "Bans, mutes, warns, strikes, cases, purges, lockdowns, the honeypot trap and member reports",
		("User Infractions", "Channel Lockdown", "Purge", "Nickname Commands", "Honeypot", "Reports"),
		aliases=("mod", "moderation commands"), modules=("infractions", "strikes", "lockdown", "honeypot", "reports")),
	Category("tickets", "Tickets", "🎫", "Open, claim and close support tickets",
		("Tickets",), aliases=("ticket system", "support"), modules=("tickets",)),
	Category("leveling", "Leveling", "📈", "XP, ranks and the server leaderboard",
		("Leveling",), aliases=("levels", "xp"), modules=("leveling",)),
	Category("utility", "Server & Utility", "🧰", "Setup wizard, ping, archives, reminders, suggestions, custom commands, verification and nicknames",
		("Setup", "Utility Commands", "Message Archiving", "Reminders", "Suggestions", "Custom Commands", "User Verification", "Nickname Requests"),
		aliases=("server", "utility", "utilities", "general"), modules=("suggestions", "nickname_requests", "gatekeeper")),
	Category("info", "Info", "ℹ️", "User, server, role, channel and avatar info, plus the invite link",
		("Info",), aliases=("information",)),
	Category("fun", "Fun", "🎲", "8-ball, dice, polls and other games",
		("Fun",), aliases=("games",)),
	Category("roles", "Roles & Starboard", "⭐", "Self-role panels, roles for badges and role features",
		("Self Roles", "Roles for Badges", "Starboard", "Reaction Roles"),
		aliases=("roles", "starboard", "rfb"), modules=("self_roles", "starboard", "roles_for_badges")),
	Category("owner", "Owner", "👑", "Bot owner controls, diagnostics and the guild gate",
		("Owner", "Guild Gate", "Bot Logs"), owner_only=True, aliases=("owner commands", "gate")),
)

FALLBACK_CATEGORY = Category("other", "Other", "📦", "Other commands", ())


def _clone(category: Category) -> Category:
	return Category(category.key, category.name, category.emoji, category.description,
		category.cogs, category.owner_only, category.aliases, category.modules, [])


# ---------------------------------------------------------------- urls


def dashboard_url() -> str:
	"""Public dashboard URL for the link button."""

	for name in ("DASHBOARD_URL", "PULSE_DASHBOARD_URL"):
		raw = (os.getenv(name) or "").strip()
		if raw.startswith(("http://", "https://")):
			return raw
	raw = (os.getenv("DISCORD_REDIRECT_URI") or "").strip()
	if raw.startswith(("http://", "https://")):
		parsed = urlparse(raw)
		host = (parsed.hostname or "").lower()
		if host and host not in {"localhost", "127.0.0.1", "::1"}:
			return f"{parsed.scheme}://{parsed.netloc}"
	return DEFAULT_DASHBOARD_URL


def docs_url() -> str:
	return dashboard_url().rstrip("/") + "/docs"


def invite_url(bot) -> str | None:
	"""OAuth2 invite URL for Pulse, or None before the bot user is known."""

	user = getattr(bot, "user", None)
	client_id = getattr(user, "id", None) or getattr(bot, "application_id", None)
	if not client_id:
		return None
	try:
		return discord.utils.oauth_url(
			int(client_id),
			permissions=discord.Permissions(administrator=True),
			scopes=INVITE_SCOPES,
		)
	except Exception:
		return None


def display_prefix(ctx) -> str:
	used = getattr(ctx, "prefix", None)
	if not used or used.startswith("<@"):
		return prefix.default
	return used


# ---------------------------------------------------------------- commands


def is_owner_command(command: commands.Command) -> bool:
	cog = command.cog
	while cog is None and command.parent is not None:
		command = command.parent
		cog = command.cog
	return cog is not None and cog.qualified_name in OWNER_COGS


def _is_hidden(command: commands.Command) -> bool:
	current = command
	while current is not None:
		if current.hidden:
			return True
		current = current.parent
	return False


def is_visible(command: commands.Command, *, owner: bool) -> bool:
	if _is_hidden(command):
		return False
	if is_owner_command(command) and not owner:
		return False
	return True


def visible_subcommands(group: commands.Command) -> list:
	if not isinstance(group, commands.Group):
		return []
	return sorted((sub for sub in group.commands if not sub.hidden), key=lambda c: c.name.lower())


def count_with_subcommands(command: commands.Command) -> int:
	total = 1
	for sub in visible_subcommands(command):
		total += count_with_subcommands(sub)
	return total


def short_description(command: commands.Command, limit: int = 140) -> str:
	text = (command.short_doc or "").strip() or "No description available."
	text = " ".join(text.split())
	if len(text) > limit:
		text = text[:limit - 3].rstrip() + "..."
	return text


def usage_text(command: commands.Command, pfx: str) -> str:
	usage = (command.usage or "").strip()
	if not usage:
		usage = command.qualified_name
		if command.signature:
			usage = f"{usage} {command.signature}"
	return f"{pfx}{usage}"


def plural(n: int, word: str = "command") -> str:
	return f"{n} {word}{'' if n == 1 else 's'}"


def build_categories(bot: commands.Bot, *, owner: bool) -> list[Category]:
	"""Group every visible top-level command into logical categories."""

	categories = [_clone(c) for c in CATEGORY_DEFS]
	by_cog: dict[str, Category] = {}
	for category in categories:
		for cog_name in category.cogs:
			by_cog[cog_name] = category
	fallback = _clone(FALLBACK_CATEGORY)

	for command in bot.commands:
		if command.hidden:
			continue
		if is_owner_command(command) and not owner:
			continue
		cog_name = command.cog.qualified_name if command.cog is not None else ""
		target = by_cog.get(cog_name)
		if target is None:
			target = fallback
		if target.owner_only and not owner:
			continue
		target.commands.append(command)

	result = []
	for category in categories:
		if category.owner_only and not owner:
			continue
		if not category.commands:
			continue
		category.commands.sort(key=lambda c: c.name.lower())
		result.append(category)
	if fallback.commands:
		fallback.commands.sort(key=lambda c: c.name.lower())
		result.append(fallback)
	return result


def category_for_command(categories: list[Category], command: commands.Command) -> Category | None:
	root = command.root_parent or command
	for category in categories:
		if any(c is root or c.name == root.name for c in category.commands):
			return category
	return None


def find_command(bot: commands.Bot, query: str):
	"""Case-insensitive lookup of a command, alias or subcommand path."""

	parts = query.lower().split()
	if not parts:
		return None
	pool = list(bot.commands)
	found = None
	for index, part in enumerate(parts):
		match = None
		for command in pool:
			names = [command.name.lower(), *(a.lower() for a in command.aliases)]
			if part in names:
				match = command
				break
		if match is None:
			return None
		found = match
		if index < len(parts) - 1:
			if not isinstance(match, commands.Group):
				return None
			pool = list(match.commands)
	return found


def find_category(categories: list[Category], query: str) -> Category | None:
	q = " ".join(query.lower().split())
	for category in categories:
		names = {category.key, category.name.lower(), *(a.lower() for a in category.aliases)}
		names.update(c.lower() for c in category.cogs)
		if q in names:
			return category
	return None


def iter_visible_commands(bot: commands.Bot, *, owner: bool):
	"""Yield every visible command and subcommand the caller may see."""

	def walk(command):
		if not is_visible(command, owner=owner):
			return
		yield command
		if isinstance(command, commands.Group):
			for sub in command.commands:
				yield from walk(sub)

	for command in bot.commands:
		yield from walk(command)


def suggestion_index(bot: commands.Bot, categories: list[Category], *, owner: bool) -> dict[str, str]:
	"""Map searchable names to the display text shown in suggestions."""

	index: dict[str, str] = {}
	pfx = prefix.default

	def add_command(command):
		if not is_visible(command, owner=owner):
			return
		label = f"{pfx}{command.qualified_name}"
		index.setdefault(command.qualified_name.lower(), label)
		index.setdefault(command.name.lower(), label)
		for alias in command.aliases:
			full = f"{command.full_parent_name} {alias}".strip()
			index.setdefault(full.lower(), label)
			index.setdefault(alias.lower(), label)
		if isinstance(command, commands.Group):
			for sub in command.commands:
				add_command(sub)

	for command in bot.commands:
		add_command(command)
	for category in categories:
		if category.owner_only and not owner:
			continue
		index.setdefault(category.name.lower(), category.name)
		index.setdefault(category.key, category.name)
	return index


def close_matches(query: str, index: dict[str, str], limit: int = 5) -> list[str]:
	q = " ".join(query.lower().split())
	matches = difflib.get_close_matches(q, list(index.keys()), n=limit * 2, cutoff=0.5)
	if not matches and len(q) >= 2:
		matches = [name for name in index if name.startswith(q)][:limit]
	seen: list[str] = []
	for name in matches:
		label = index[name]
		if label not in seen:
			seen.append(label)
	return seen[:limit]


# ---------------------------------------------------------------- permissions


def _closure_level(check) -> int | None:
	"""Read the level captured by an access_control.require(...) predicate."""

	qualname = getattr(check, "__qualname__", "") or ""
	if "require" not in qualname or "predicate" not in qualname:
		return None
	code = getattr(check, "__code__", None)
	closure = getattr(check, "__closure__", None)
	if code is None or not closure:
		return None
	for name, cell in zip(code.co_freevars, closure):
		if name == "level":
			try:
				return int(cell.cell_contents)
			except (TypeError, ValueError):
				return None
	return None


def access_level_required(command: commands.Command) -> int | None:
	"""Highest access_control level required by a command or its parents."""

	levels = []
	current = command
	while current is not None:
		for check in current.checks:
			level = _closure_level(check)
			if level is not None:
				levels.append(level)
		current = current.parent
	return max(levels) if levels else None


def level_label(level: int) -> str:
	if level <= 0:
		return "Everyone"
	if level >= 100:
		return f"Admin ({level})"
	if level >= 90:
		return f"Moderator ({level})"
	if level >= 50:
		return f"Helper ({level})"
	return f"Trusted ({level})"


# Commands that check permissions inside the command body instead of a check.
MANUAL_BADGES: dict[str, str] = {
	"setup": "Admin (100)",
	"customcmd": "Admin (100)",
	"rolepanel": "Admin (100)",
	"honeypot": "Admin (100)",
	"addxp": "Admin (100)",
	"setxp": "Admin (100)",
	"resetxp": "Admin (100)",
	"reports": "Staff",
	"reportinfo": "Staff",
	"suggeststatus": "Staff",
	"ticket panel": "Staff",
	"ticket claim": "Staff",
	"strikes": "Everyone (mods for others)",
}


def _manual_badge(command: commands.Command) -> str | None:
	current = command
	while current is not None:
		badge = MANUAL_BADGES.get(current.qualified_name)
		if badge is not None:
			return badge
		current = current.parent
	return None


def permission_badge(command: commands.Command) -> str:
	"""Human readable permission badge, e.g. 'Moderator (90)' or 'Bot Owner'."""

	if is_owner_command(command):
		return "Bot Owner"
	manual = _manual_badge(command)
	if manual is not None:
		return manual
	level = access_level_required(command)
	if level is not None:
		return level_label(level)
	if isinstance(command, commands.Group):
		badges = {permission_badge(sub) for sub in visible_subcommands(command)}
		if len(badges) == 1:
			return badges.pop()
		if len(badges) > 1:
			return "Varies by subcommand"
	return "Everyone"


# ---------------------------------------------------------------- examples

EXAMPLES: dict[str, tuple[str, ...]] = {
	"ban": ("{p}ban @User spamming invites", "{p}ban 123456789012345678 raid account"),
	"tempban": ("{p}tempban @User 3d repeated spam",),
	"unban": ("{p}unban 123456789012345678",),
	"kick": ("{p}kick @User ignoring warnings",),
	"mute": ("{p}mute @User arguing in general",),
	"tempmute": ("{p}tempmute @User 2h caps spam",),
	"unmute": ("{p}unmute @User",),
	"warn": ("{p}warn @User please keep it friendly",),
	"strikes": ("{p}strikes", "{p}strikes @User"),
	"clearstrikes": ("{p}clearstrikes @User",),
	"case": ("{p}case 42",),
	"reason": ("{p}reason 42 spam in #general",),
	"history": ("{p}history @User", "{p}history"),
	"inf": ("{p}inf recent", "{p}inf search @User"),
	"inf search": ("{p}inf search @User", "{p}inf search 42"),
	"inf recent": ("{p}inf recent",),
	"inf clear": ("{p}inf clear @User", "{p}inf clear 42"),
	"purge": ("{p}purge here 50", "{p}purge user 20 @User"),
	"purge here": ("{p}purge here 50",),
	"purge user": ("{p}purge user 20 @User",),
	"purge bots": ("{p}purge bots 30",),
	"purge channel": ("{p}purge channel 100 #general",),
	"lockdown": ("{p}lockdown start 30m", "{p}lockdown end"),
	"lockdown start": ("{p}lockdown start", "{p}lockdown start 30m"),
	"lockdown end": ("{p}lockdown end",),
	"nickname": ("{p}nickname add @User Cool Name", "{p}nick remove @User"),
	"nickname add": ("{p}nickname add @User Cool Name",),
	"nickname remove": ("{p}nickname remove @User",),
	"honeypot": ("{p}honeypot status", "{p}honeypot setup #trap"),
	"honeypot setup": ("{p}honeypot setup #trap",),
	"honeypot status": ("{p}honeypot status",),
	"report": ("{p}report @User posting scam links", "{p}report https://discord.com/channels/1/2/3 offensive image"),
	"reports": ("{p}reports", "{p}reports resolved"),
	"reportinfo": ("{p}reportinfo 12",),
	"ticket": ("{p}ticket panel #support", "{p}ticket open"),
	"ticket panel": ("{p}ticket panel", "{p}ticket panel #support"),
	"ticket open": ("{p}ticket open",),
	"ticket claim": ("{p}ticket claim",),
	"ticket close": ("{p}ticket close",),
	"ticket transcript": ("{p}ticket transcript",),
	"rank": ("{p}rank", "{p}rank @User"),
	"leaderboard": ("{p}leaderboard", "{p}lb"),
	"addxp": ("{p}addxp @User 250",),
	"setxp": ("{p}setxp @User 1000",),
	"resetxp": ("{p}resetxp @User",),
	"setup": ("{p}setup", "{p}wizard"),
	"ping": ("{p}ping",),
	"source": ("{p}source ban",),
	"archive": ("{p}archive here 100", "{p}archive user @User 50"),
	"archive here": ("{p}archive here 100",),
	"archive channel": ("{p}archive channel #general 100",),
	"archive user": ("{p}archive user @User 50",),
	"archive bots": ("{p}archive bots 50",),
	"remindme": ("{p}remindme 2h30m check the oven", "{p}remindme 1d renew the domain"),
	"reminders": ("{p}reminders",),
	"delreminder": ("{p}delreminder 3",),
	"suggest": ("{p}suggest Add a movie night channel",),
	"suggeststatus": ("{p}suggeststatus 7 approve great idea",),
	"customcmd": ("{p}customcmd add rules Read #rules first!", "{p}customcmd list"),
	"customcmd add": ("{p}customcmd add rules Read #rules first!",),
	"customcmd edit": ("{p}customcmd edit rules Check out #rules and #faq",),
	"customcmd remove": ("{p}customcmd remove rules",),
	"customcmd list": ("{p}customcmd list",),
	"customcmd info": ("{p}customcmd info rules",),
	"verify": ("{p}verify me", "{p}verify user @User"),
	"verify me": ("{p}verify me",),
	"verify user": ("{p}verify user @User",),
	"nickrequest": ("{p}nickrequest Cool Name",),
	"cancelnick": ("{p}cancelnick",),
	"avatar": ("{p}avatar", "{p}avatar @User"),
	"userinfo": ("{p}userinfo", "{p}whois @User"),
	"serverinfo": ("{p}serverinfo",),
	"roleinfo": ("{p}roleinfo @Moderator",),
	"channelinfo": ("{p}channelinfo", "{p}channelinfo #general"),
	"invite": ("{p}invite",),
	"8ball": ("{p}8ball will it snow tomorrow?",),
	"choose": ("{p}choose pizza | tacos | sushi",),
	"coinflip": ("{p}coinflip",),
	"poll": ("{p}poll Game night tonight?", "{p}poll Best snack? | Pizza | Chips | Cookies"),
	"rate": ("{p}rate my setup",),
	"roll": ("{p}roll d20", "{p}roll 2d6"),
	"rps": ("{p}rps rock",),
	"rolepanel": ("{p}rolepanel create buttons Pick your colours | @Red @Blue", "{p}rolepanel list"),
	"rolepanel create": ("{p}rolepanel create buttons Pick your colours | @Red @Blue", "{p}rolepanel create dropdown --single Choose a game | @Chess @Poker"),
	"rolepanel post": ("{p}rolepanel post colours",),
	"rolepanel list": ("{p}rolepanel list",),
	"rolepanel delete": ("{p}rolepanel delete 3",),
	"rfb": ("{p}rfb sync me",),
	"rfb sync": ("{p}rfb sync me",),
	"rfb sync me": ("{p}rfb sync me",),
	"rfb sync user": ("{p}rfb sync user @User",),
	"eval": ("{p}eval 1 + 1",),
	"sql": ("{p}sql SELECT count(*) FROM guild_configs",),
	"debug": ("{p}debug",),
	"reloadall": ("{p}reloadall",),
	"reload": ("{p}reload plugins.help",),
	"load": ("{p}load plugins.help",),
	"unload": ("{p}unload plugins.fun",),
	"botlogs": ("{p}botlogs status", "{p}botlogs guilds #bot-logs"),
	"botlogs guilds": ("{p}botlogs guilds #bot-logs", "{p}botlogs guilds off"),
	"botlogs errors": ("{p}botlogs errors #bot-errors",),
	"botlogs status": ("{p}botlogs status",),
	"botlogs test": ("{p}botlogs test all",),
	"gate": ("{p}gate status", "{p}gate allow 123456789012345678"),
	"gate allow": ("{p}gate allow 123456789012345678",),
	"gate unallow": ("{p}gate unallow 123456789012345678",),
	"gate list": ("{p}gate list",),
	"gate mode": ("{p}gate mode whitelist",),
	"gate status": ("{p}gate status",),
	"setupsupport": ("{p}setupsupport",),
	"guilds": ("{p}guilds",),
	"leaveguild": ("{p}leaveguild 123456789012345678",),
	"botinfo": ("{p}botinfo",),
	"status": ("{p}status watching {guilds} servers",),
	"globaladmins": ("{p}globaladmins", "{p}globaladmins add 123456789012345678"),
	"control": ("{p}control shutdown",),
}


def _sample_for(param) -> str:
	name = param.name
	annotation = str(getattr(param, "annotation", "")).lower()
	if "member" in annotation or "user" in annotation or name in {"target", "member", "user"}:
		return "@User"
	if "channel" in annotation or "channel" in name:
		return "#channel"
	if "role" in annotation or name == "role":
		return "@Role"
	if "int" in annotation or name in {"amount", "id", "num"}:
		return "10"
	return f"<{name}>"


def examples_for(command: commands.Command, pfx: str) -> list[str]:
	"""Curated examples when available, otherwise one built from the signature."""

	curated = EXAMPLES.get(command.qualified_name)
	if curated:
		return [example.replace("{p}", pfx) for example in curated]
	if isinstance(command, commands.Group) and visible_subcommands(command):
		first = visible_subcommands(command)[0]
		return [f"{pfx}{command.qualified_name} {first.name}", f"{pfx}help {command.qualified_name} {first.name}"]
	parts = [f"{pfx}{command.qualified_name}"]
	try:
		for param in command.clean_params.values():
			sample = _sample_for(param)
			if not param.required:
				sample = f"[{sample.strip('<>')}]"
			parts.append(sample)
	except Exception:
		pass
	return [" ".join(parts)]


# ---------------------------------------------------------------- guild modules


def _section(config, key) -> dict:
	value = config.get(key) if isinstance(config, dict) else None
	return value if isinstance(value, dict) else {}


def _as_bool(value, default=False) -> bool:
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	if isinstance(value, (int, float)):
		return bool(value)
	return str(value).strip().lower() in {"1", "true", "yes", "on", "enabled"}


def module_states(config: dict) -> dict[str, bool]:
	"""Which configurable modules are active in a guild config."""

	infractions = _section(config, "infractions")
	honeypot = _section(config, "honeypot")
	reports = _section(config, "reports")
	suggestions = _section(config, "suggestions")
	gatekeeper = _section(config, "gatekeeper")
	return {
		"infractions": bool(infractions.get("mute_role")),
		"strikes": _as_bool(_section(config, "strikes").get("enabled")),
		"lockdown": "lockdown" in config,
		"honeypot": bool(honeypot.get("channel") or honeypot.get("channel_id")) and _as_bool(honeypot.get("enabled"), True),
		"reports": bool(reports.get("channel") or reports.get("channel_id")) and _as_bool(reports.get("enabled"), True),
		"tickets": _as_bool(_section(config, "tickets").get("enabled")),
		"leveling": _as_bool(_section(config, "leveling").get("enabled")),
		"suggestions": bool(suggestions.get("channel") or suggestions.get("channel_id")) and _as_bool(suggestions.get("enabled"), True),
		"nickname_requests": _as_bool(_section(config, "nickname_requests").get("enabled")),
		"gatekeeper": _as_bool(gatekeeper.get("enabled"), False),
		"self_roles": bool(_section(config, "self_roles")),
		"starboard": _as_bool(_section(config, "starboard").get("enabled")),
		"roles_for_badges": bool(_section(config, "roles_for_badges")),
	}


async def guild_config_for(bot, guild) -> dict | None:
	"""Guild config dict, or None when it can't be read (DMs, no database)."""

	if guild is None:
		return None
	getter = getattr(bot, "get_config", None)
	if getter is None:
		return None
	try:
		config = await getter(guild)
	except Exception:
		return None
	return config if isinstance(config, dict) else {}


def category_indicator(category: Category, states: dict[str, bool] | None) -> str:
	if states is None or not category.modules:
		return ""
	active = any(states.get(module) for module in category.modules)
	return f" {CONFIGURED_MARK}" if active else f" {AVAILABLE_MARK}"


# ---------------------------------------------------------------- embeds


def _brand(embed: discord.Embed, bot) -> None:
	user = getattr(bot, "user", None)
	icon = getattr(getattr(user, "display_avatar", None), "url", None)
	if icon:
		embed.set_author(name="Pulse Help", icon_url=icon)
	else:
		embed.set_author(name="Pulse Help")


def _colour() -> int:
	return getattr(constants, "EMBED_COLOUR", BLURPLE) or BLURPLE


def overview_embed(bot, categories: list[Category], pfx: str, *, owner: bool,
		module_states_: dict[str, bool] | None = None) -> discord.Embed:
	total = sum(count_with_subcommands(c) for cat in categories for c in cat.commands)
	top_level = sum(len(cat.commands) for cat in categories)
	embed = discord.Embed(
		colour=_colour(),
		title="Pulse Help",
		description=(
			f"Your prefix in this server is `{pfx}`.\n"
			f"🛠️ **Admins:** run `{pfx}setup` to configure Pulse with the interactive wizard.\n"
			f"🔎 **Details:** run `{pfx}help <command>` (for example `{pfx}help ban`), or use 🔍 Search.\n"
			f"📚 **Browse:** pick a category from the menu below.\n"
			f"You can use **{plural(total)}** ({top_level} top-level) across **{len(categories)} categories**."
		),
	)
	_brand(embed, bot)
	for category in categories:
		count = sum(count_with_subcommands(c) for c in category.commands)
		indicator = category_indicator(category, module_states_)
		embed.add_field(
			name=f"{category.emoji} {category.name}{indicator}",
			value=f"{category.description}\n`{plural(count)}`",
			inline=True,
		)
	footer = f"{plural(total)} · {len(categories)} categories · Prefix: {pfx}"
	if module_states_ is not None:
		footer += f" · {CONFIGURED_MARK} configured  {AVAILABLE_MARK} available to set up"
	if owner:
		footer += " · Owner view"
	embed.set_footer(text=footer)
	return embed


def _command_block(command: commands.Command, pfx: str) -> list[str]:
	badge = permission_badge(command)
	lines = [f"`{usage_text(command, pfx)}` · {badge}", f"╰ {short_description(command)}"]
	for sub in visible_subcommands(command):
		lines.append(f"\u3000↳ `{pfx}{sub.qualified_name}` — {short_description(sub, 90)}")
		for subsub in visible_subcommands(sub):
			lines.append(f"\u3000\u3000↳ `{pfx}{subsub.qualified_name}` — {short_description(subsub, 80)}")
	return lines


def paginate_blocks(blocks: list[list[str]], per_page: int = PAGE_SIZE, max_chars: int = 3400) -> list[list[int]]:
	"""Split block indexes into pages of at most per_page blocks and max_chars."""

	pages: list[list[int]] = []
	current: list[int] = []
	size = 0
	for index, block in enumerate(blocks):
		length = sum(len(line) + 1 for line in block) + 1
		if current and (len(current) >= per_page or size + length > max_chars):
			pages.append(current)
			current, size = [], 0
		current.append(index)
		size += length
	if current or not pages:
		pages.append(current)
	return pages


def category_pages(category: Category, pfx: str) -> list[list[int]]:
	blocks = [_command_block(command, pfx) for command in category.commands]
	return paginate_blocks(blocks)


def category_embed(bot, category: Category, pfx: str, page: int | None = None) -> discord.Embed:
	"""Category listing. page=None lists everything; otherwise one page."""

	count = sum(count_with_subcommands(c) for c in category.commands)
	blocks = [_command_block(command, pfx) for command in category.commands]
	pages = paginate_blocks(blocks)
	if page is None:
		indexes = list(range(len(blocks)))
		page_index, page_count = 0, len(pages)
	else:
		page_index = max(0, min(page, len(pages) - 1))
		indexes = pages[page_index]
		page_count = len(pages)
	lines: list[str] = []
	for index in indexes:
		lines.extend(blocks[index])
		lines.append("")
	description = f"{category.description}\n\u200b\n" + "\n".join(lines).rstrip()
	embed = discord.Embed(
		colour=_colour(),
		title=f"{category.emoji} {category.name}",
		description=description[:4096],
	)
	_brand(embed, bot)
	footer = plural(count)
	if page is not None:
		footer = f"Page {page_index + 1}/{page_count} · " + footer
	footer += f" · {pfx}help <command> for details · Prefix: {pfx}"
	embed.set_footer(text=footer)
	return embed


def _alias_text(command: commands.Command, pfx: str) -> str:
	parent = f"{command.full_parent_name} " if command.full_parent_name else ""
	return ", ".join(f"`{pfx}{parent}{alias}`" for alias in command.aliases)


def _subcommand_lines(group: commands.Command, pfx: str, depth: int = 0) -> list[str]:
	lines = []
	for sub in visible_subcommands(group):
		indent = "\u3000" * depth
		lines.append(f"{indent}`{usage_text(sub, pfx)}` · {permission_badge(sub)} — {short_description(sub, 110)}")
		lines.extend(_subcommand_lines(sub, pfx, depth + 1))
	return lines


def _fit_lines(lines: list[str], limit: int = 1024) -> str:
	out: list[str] = []
	size = 0
	for index, line in enumerate(lines):
		if size + len(line) + 1 > limit - 20:
			out.append(f"… and {len(lines) - index} more")
			break
		out.append(line)
		size += len(line) + 1
	return "\n".join(out)


def command_embed(bot, command: commands.Command, categories: list[Category], pfx: str) -> discord.Embed:
	description = (command.help or "").strip() or (command.short_doc or "").strip() or "No description available."
	embed = discord.Embed(
		colour=_colour(),
		title=f"{pfx}{command.qualified_name}",
		description=description[:4096],
	)
	_brand(embed, bot)
	category = category_for_command(categories, command)
	if category is not None:
		embed.add_field(name="Category", value=f"{category.emoji} {category.name}", inline=True)
	embed.add_field(name="Permission", value=f"🔐 {permission_badge(command)}", inline=True)
	if command.parent is not None:
		embed.add_field(name="Parent", value=f"`{pfx}{command.parent.qualified_name}`", inline=True)
	embed.add_field(name="Usage", value=f"`{usage_text(command, pfx)}`", inline=False)
	if command.aliases:
		embed.add_field(name="Aliases", value=_alias_text(command, pfx), inline=False)
	subs = _subcommand_lines(command, pfx)
	if subs:
		embed.add_field(name=f"Subcommands ({len(visible_subcommands(command))})", value=_fit_lines(subs), inline=False)
	examples = examples_for(command, pfx)
	if examples:
		embed.add_field(name="Examples", value="\n".join(f"`{e}`" for e in examples)[:1024], inline=False)
	buckets = getattr(command, "_buckets", None)
	cd = getattr(buckets, "_cooldown", None) if buckets is not None else None
	if cd is not None:
		embed.add_field(name="Cooldown", value=f"{cd.rate} per {cd.per:g}s", inline=True)
	embed.set_footer(text=f"<> required · [] optional · {pfx}help for the overview · Prefix: {pfx}")
	return embed


def not_found_embed(query: str, suggestions: list[str], pfx: str) -> discord.Embed:
	safe = discord.utils.escape_markdown(query)[:100]
	description = f"No command or category matches **{safe}**."
	if suggestions:
		description += "\n\n**Did you mean?**\n" + "\n".join(
			f"• `{s}` → `{pfx}help {s[len(pfx):]}`" if s.startswith(pfx) else f"• {s} (category) → `{pfx}help {s}`"
			for s in suggestions
		)
	description += f"\n\nRun `{pfx}help` to browse every category, or use 🔍 Search."
	embed = discord.Embed(colour=NOT_FOUND_COLOUR, title="Nothing found", description=description)
	embed.set_footer(text=f"Prefix: {pfx}")
	return embed


# ---------------------------------------------------------------- search


def search_commands(bot, query: str, *, owner: bool) -> list[commands.Command]:
	"""Find visible commands matching a keyword by name, alias or description."""

	q = " ".join((query or "").lower().split())
	if q.startswith(prefix.default) and len(q) > len(prefix.default):
		q = q[len(prefix.default):].strip()
	if not q:
		return []
	words = q.split()
	hits: list[tuple[int, str, commands.Command]] = []
	for command in iter_visible_commands(bot, owner=owner):
		names = [command.qualified_name.lower(), command.name.lower(), *(a.lower() for a in command.aliases)]
		text = " ".join(((command.help or "") + " " + (command.short_doc or "")).lower().split())
		score = 0
		if q in names:
			score = 100
		elif any(name.startswith(q) for name in names):
			score = 80
		elif any(q in name for name in names):
			score = 60
		elif q in text:
			score = 40
		elif len(words) > 1 and all(any(word in name for name in names) or word in text for word in words):
			score = 30
		elif len(q) >= 3 and difflib.get_close_matches(q, names, n=1, cutoff=0.75):
			score = 20
		if score:
			hits.append((score, command.qualified_name.lower(), command))
	hits.sort(key=lambda hit: (-hit[0], hit[1]))
	return [hit[2] for hit in hits]


def search_pages(results: list[commands.Command]) -> list[list[commands.Command]]:
	if not results:
		return [[]]
	return [results[i:i + SEARCH_PAGE_SIZE] for i in range(0, len(results), SEARCH_PAGE_SIZE)]


def search_embed(bot, query: str, results: list[commands.Command], categories: list[Category], pfx: str,
		page: int = 0, *, owner: bool = False) -> discord.Embed:
	safe = discord.utils.escape_markdown(query)[:100]
	pages = search_pages(results)
	page = max(0, min(page, len(pages) - 1))
	if not results:
		index = suggestion_index(bot, categories, owner=owner)
		suggestions = close_matches(query, index)
		description = f"No commands match **{safe}**."
		if suggestions:
			description += "\n\n**Did you mean?**\n" + "\n".join(
				f"• `{s}`" if s.startswith(pfx) else f"• {s} (category)" for s in suggestions
			)
		embed = discord.Embed(colour=NOT_FOUND_COLOUR, title=f"🔍 Search: {safe}", description=description)
		_brand(embed, bot)
		embed.set_footer(text=f"Try another keyword · Prefix: {pfx}")
		return embed

	lines = []
	for command in pages[page]:
		category = category_for_command(categories, command)
		cat_text = f"{category.emoji} {category.name}" if category is not None else "📦 Other"
		lines.append(
			f"`{usage_text(command, pfx)}` · {cat_text} · {permission_badge(command)}\n╰ {short_description(command, 110)}"
		)
	embed = discord.Embed(
		colour=_colour(),
		title=f"🔍 Search: {safe}",
		description=f"{plural(len(results), 'match')} · `{pfx}help <command>` for full details\n\u200b\n" + "\n\n".join(lines),
	)
	_brand(embed, bot)
	embed.set_footer(text=f"Page {page + 1}/{len(pages)} · {plural(len(results), 'match')} · Prefix: {pfx}")
	return embed


# ---------------------------------------------------------------- view


class CategorySelect(discord.ui.Select):
	def __init__(self, categories: list[Category], current: str = HOME_VALUE):
		options = [discord.SelectOption(
			label="Home / Overview",
			value=HOME_VALUE,
			emoji="🏠",
			description="Back to the Pulse Help overview",
			default=current == HOME_VALUE,
		)]
		for category in categories[:24]:
			count = sum(count_with_subcommands(c) for c in category.commands)
			desc = f"{plural(count)} · {category.description}"
			options.append(discord.SelectOption(
				label=category.name[:100],
				value=category.key,
				emoji=category.emoji,
				description=desc[:100],
				default=current == category.key,
			))
		super().__init__(placeholder="📚 Browse help categories…", min_values=1, max_values=1, options=options, row=0)

	async def callback(self, interaction: discord.Interaction):
		menu: HelpMenu = self.view  # type: ignore[assignment]
		value = self.values[0]
		if value != HOME_VALUE and any(c.key == value for c in menu.categories):
			menu.show_category(value, 0)
		else:
			menu.show_home()
		menu.sync_components()
		await interaction.response.edit_message(embed=menu.current_embed(), view=menu)


class SearchModal(discord.ui.Modal, title="Search Pulse commands"):
	def __init__(self, menu: "HelpMenu"):
		super().__init__(timeout=MENU_TIMEOUT)
		self.menu = menu
		self.query = discord.ui.TextInput(
			label="Command name, alias or keyword",
			placeholder="e.g. ban, reminder, ticket",
			min_length=1,
			max_length=100,
			required=True,
		)
		self.add_item(self.query)

	async def on_submit(self, interaction: discord.Interaction):
		menu = self.menu
		if interaction.user.id != menu.author_id:
			await interaction.response.send_message(
				NOT_AUTHOR_MESSAGE.replace("-help", f"{menu.prefix}help"), ephemeral=True
			)
			return
		menu.show_search(str(self.query.value or "").strip(), 0)
		menu.sync_components()
		await interaction.response.edit_message(embed=menu.current_embed(), view=menu)


class HelpMenu(discord.ui.View):
	def __init__(self, bot, *, author_id: int, categories: list[Category], pfx: str, owner: bool,
		current: str = HOME_VALUE, timeout: float = MENU_TIMEOUT,
		module_states_: dict[str, bool] | None = None, detail_embed: discord.Embed | None = None):
		super().__init__(timeout=timeout)
		self.bot = bot
		self.author_id = author_id
		self.categories = categories
		self.prefix = pfx
		self.owner = owner
		self.module_states = module_states_
		self.message: discord.Message | None = None
		self.detail_embed = detail_embed
		self.mode = "detail" if detail_embed is not None else "home"
		self.category_key: str | None = None
		self.page = 0
		self.search_query = ""
		self.search_results: list[commands.Command] = []
		if detail_embed is None and current != HOME_VALUE and any(c.key == current for c in categories):
			self.show_category(current, 0)

		self.select = CategorySelect(categories, self.category_key or HOME_VALUE)
		self.add_item(self.select)

		self.home_button = discord.ui.Button(style=discord.ButtonStyle.primary, label="Home", emoji="🏠", row=1)
		self.prev_button = discord.ui.Button(style=discord.ButtonStyle.secondary, label="Prev", emoji="◀️", row=1)
		self.next_button = discord.ui.Button(style=discord.ButtonStyle.secondary, label="Next", emoji="▶️", row=1)
		self.search_button = discord.ui.Button(style=discord.ButtonStyle.success, label="Search", emoji="🔍", row=1)
		self.home_button.callback = self._on_home
		self.prev_button.callback = self._on_prev
		self.next_button.callback = self._on_next
		self.search_button.callback = self._on_search
		for button in (self.home_button, self.prev_button, self.next_button, self.search_button):
			self.add_item(button)

		self.link_buttons: list[discord.ui.Button] = []
		dash = dashboard_url()
		if dash:
			self.link_buttons.append(discord.ui.Button(style=discord.ButtonStyle.link, label="Dashboard", url=dash, emoji="🌐", row=2))
			self.link_buttons.append(discord.ui.Button(style=discord.ButtonStyle.link, label="Docs", url=docs_url(), emoji="📖", row=2))
		invite = invite_url(bot)
		if invite:
			self.link_buttons.append(discord.ui.Button(style=discord.ButtonStyle.link, label="Invite", url=invite, emoji="➕", row=2))
		for button in self.link_buttons:
			self.add_item(button)
		self.sync_components()

	# ---- state

	def show_home(self) -> None:
		self.mode = "home"
		self.category_key = None
		self.page = 0

	def show_category(self, key: str, page: int = 0) -> None:
		self.mode = "category"
		self.category_key = key
		self.page = page

	def show_search(self, query: str, page: int = 0) -> None:
		self.mode = "search"
		self.category_key = None
		self.search_query = query
		self.search_results = search_commands(self.bot, query, owner=self.owner)
		self.page = page

	def current_category(self) -> Category | None:
		return next((c for c in self.categories if c.key == self.category_key), None)

	def page_count(self) -> int:
		if self.mode == "category":
			category = self.current_category()
			return len(category_pages(category, self.prefix)) if category else 1
		if self.mode == "search":
			return len(search_pages(self.search_results))
		return 1

	def home_embed(self) -> discord.Embed:
		return overview_embed(self.bot, self.categories, self.prefix, owner=self.owner,
			module_states_=self.module_states)

	def current_embed(self) -> discord.Embed:
		if self.mode == "category":
			category = self.current_category()
			if category is not None:
				return category_embed(self.bot, category, self.prefix, page=self.page)
		elif self.mode == "search":
			return search_embed(self.bot, self.search_query, self.search_results, self.categories, self.prefix,
				self.page, owner=self.owner)
		elif self.mode == "detail" and self.detail_embed is not None:
			return self.detail_embed
		return self.home_embed()

	def sync_components(self) -> None:
		pages = self.page_count()
		self.page = max(0, min(self.page, pages - 1))
		self.home_button.disabled = self.mode == "home"
		self.prev_button.disabled = pages <= 1 or self.page <= 0
		self.next_button.disabled = pages <= 1 or self.page >= pages - 1
		if self.mode == "category":
			selected = self.category_key
		elif self.mode == "home":
			selected = HOME_VALUE
		else:
			selected = None
		for option in self.select.options:
			option.default = option.value == selected

	# ---- callbacks

	async def _on_home(self, interaction: discord.Interaction):
		self.show_home()
		self.sync_components()
		await interaction.response.edit_message(embed=self.current_embed(), view=self)

	async def _on_prev(self, interaction: discord.Interaction):
		self.page = max(0, self.page - 1)
		self.sync_components()
		await interaction.response.edit_message(embed=self.current_embed(), view=self)

	async def _on_next(self, interaction: discord.Interaction):
		self.page = min(self.page_count() - 1, self.page + 1)
		self.sync_components()
		await interaction.response.edit_message(embed=self.current_embed(), view=self)

	async def _on_search(self, interaction: discord.Interaction):
		await interaction.response.send_modal(SearchModal(self))

	async def interaction_check(self, interaction: discord.Interaction) -> bool:
		if interaction.user.id != self.author_id:
			await interaction.response.send_message(
				NOT_AUTHOR_MESSAGE.replace("-help", f"{self.prefix}help"), ephemeral=True
			)
			return False
		return True

	async def on_timeout(self) -> None:
		for item in self.children:
			if isinstance(item, discord.ui.Button) and item.style == discord.ButtonStyle.link:
				item.disabled = False
				continue
			if isinstance(item, (discord.ui.Button, discord.ui.Select)):
				item.disabled = True
		self.select.placeholder = "Help menu expired · run help again"
		if self.message is None:
			return
		try:
			await self.message.edit(view=self)
		except (discord.HTTPException, discord.NotFound):
			pass


# ---------------------------------------------------------------- cog


class Plugin(commands.Cog, name="Help", command_attrs=dict(hidden=True)):
	def __init__(self, bot):
		self.bot = bot

	async def _is_owner(self, user) -> bool:
		"""Only configured bot owners; database global admins are not owners."""

		try:
			return bool(await is_bot_owner(self.bot, user))
		except Exception:
			try:
				return int(getattr(user, "id", 0)) in {int(v) for v in (getattr(self.bot, "configured_owner_ids", None) or set())}
			except (TypeError, ValueError):
				return False

	async def send_menu(self, ctx, embed: discord.Embed, categories: list[Category], pfx: str, owner: bool,
		current: str = HOME_VALUE, module_states_: dict[str, bool] | None = None,
		detail_embed: discord.Embed | None = None):
		view = HelpMenu(self.bot, author_id=ctx.author.id, categories=categories, pfx=pfx, owner=owner,
			current=current, module_states_=module_states_, detail_embed=detail_embed)
		message = await ctx.send(embed=embed, view=view)
		view.message = message
		return message

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("help",
		usage="help [command|category]",
		aliases=["commands"]
	)
	async def help(self, ctx, *, command_lookup: str = None):
		"""Browse Pulse commands by category, or look up one command."""

		pfx = display_prefix(ctx)
		owner = await self._is_owner(ctx.author)
		categories = build_categories(self.bot, owner=owner)
		config = await guild_config_for(self.bot, getattr(ctx, "guild", None))
		states = module_states(config) if config is not None else None

		if command_lookup is None or not command_lookup.strip():
			embed = overview_embed(self.bot, categories, pfx, owner=owner, module_states_=states)
			return await self.send_menu(ctx, embed, categories, pfx, owner, module_states_=states)

		query = command_lookup.strip()
		if query.lower().startswith("category:"):
			query = query[len("category:"):].strip()
		if query.startswith(pfx) and len(query) > len(pfx):
			query = query[len(pfx):].strip()

		command = find_command(self.bot, query)
		if command is not None and not is_visible(command, owner=owner):
			command = None
		if command is not None:
			embed = command_embed(self.bot, command, categories, pfx)
			return await self.send_menu(ctx, embed, categories, pfx, owner, module_states_=states, detail_embed=embed)

		category = find_category(categories, query)
		if category is not None:
			embed = category_embed(self.bot, category, pfx, page=0)
			return await self.send_menu(ctx, embed, categories, pfx, owner, current=category.key, module_states_=states)

		index = suggestion_index(self.bot, categories, owner=owner)
		suggestions = close_matches(query, index)
		if pfx != prefix.default:
			suggestions = [pfx + s[len(prefix.default):] if s.startswith(prefix.default) else s for s in suggestions]
		embed = not_found_embed(query, suggestions, pfx)
		return await self.send_menu(ctx, embed, categories, pfx, owner, module_states_=states, detail_embed=embed)


async def setup(bot):
	bot.remove_command("help")
	await bot.add_cog(Plugin(bot))
