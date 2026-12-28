"""One-time Pulse support server scaffold used by the owner-only -setupsupport command.

The command itself lives in plugins/owner.py so it inherits the Owner cog's
strict OWNER_IDS check. This module holds the layout, permission overwrites,
idempotent creation helpers, info embeds, and the generated guild YAML.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

import discord
from yaml import safe_dump

import core.constants as constants


DASHBOARD_URL = "https://pulse.oodvg.xyz"
CONFIG_FILENAME = "pulse-support-config.yml"
CONFIRM_TIMEOUT = 60
SETUP_REASON = "Pulse support server setup"

ROLE_SUPPORT_STAFF = "Support Staff"
ROLE_MEMBER = "Member"
ROLE_MUTED = "Muted"

CAT_INFO = "📌 INFO"
CAT_COMMUNITY = "💬 COMMUNITY"
CAT_SUPPORT = "🎫 SUPPORT"
CAT_TICKETS = "🎟️ TICKETS"
CAT_STAFF = "🛡️ STAFF"

MOD_LOG_EVENTS = [
	"MEMBER_BAN",
	"MEMBER_TEMPBAN",
	"MEMBER_BAN_EXPIRE",
	"MEMBER_UNBAN",
	"MEMBER_KICK",
	"MEMBER_MUTE",
	"MEMBER_REMUTE",
	"MEMBER_TEMPMUTE",
	"MEMBER_MUTE_EXPIRE",
	"MEMBER_UNMUTE",
	"MEMBER_WARN",
	"LOCKDOWN",
	"LOCKDOWN_TEMP",
	"LOCKDOWN_EXPIRE",
	"LOCKDOWN_CANCEL",
]

SERVER_LOG_EVENTS = [
	"MESSAGE_EDIT",
	"MESSAGE_DELETE",
	"MESSAGE_BULK_DELETE",
	"MEMBER_JOIN",
	"MEMBER_LEAVE",
	"ROLE_CREATE",
	"ROLE_DELETE",
	"CHANNEL_CREATE",
	"CHANNEL_DELETE",
	"NICKNAME_ADD",
	"NICKNAME_CHANGE",
	"NICKNAME_REMOVE",
]


# Permission profiles -------------------------------------------------------

PROFILE_DEFAULT = "default"      # normal channel, only the Muted overwrite is added
PROFILE_INFO = "info"            # read-only for @everyone, writable by Support Staff
PROFILE_PANEL = "panel"          # read-only for @everyone (ticket panel stays clean)
PROFILE_TICKETS = "tickets"      # private: hidden from @everyone, visible to staff + bot
PROFILE_STAFF = "staff"          # hidden from @everyone, visible to Support Staff


@dataclass(frozen=True)
class ChannelSpec:
	name: str
	profile: str = PROFILE_DEFAULT
	topic: str | None = None
	embed: str | None = None


@dataclass(frozen=True)
class CategorySpec:
	name: str
	profile: str
	channels: tuple[ChannelSpec, ...]


ROLE_SPECS = (
	(ROLE_SUPPORT_STAFF, {"colour": discord.Colour(0x5865F2), "hoist": True, "mentionable": True}),
	(ROLE_MEMBER, {"colour": discord.Colour.default(), "hoist": False}),
	(ROLE_MUTED, {"colour": discord.Colour.dark_grey(), "hoist": False}),
)

LAYOUT: tuple[CategorySpec, ...] = (
	CategorySpec(CAT_INFO, PROFILE_INFO, (
		ChannelSpec("welcome", PROFILE_INFO, "Welcome to the Pulse support server.", "welcome"),
		ChannelSpec("announcements", PROFILE_INFO, "Pulse updates and releases."),
		ChannelSpec("rules", PROFILE_INFO, "Server rules.", "rules"),
		ChannelSpec("faq", PROFILE_INFO, "Frequently asked questions about Pulse.", "faq"),
	)),
	CategorySpec(CAT_COMMUNITY, PROFILE_DEFAULT, (
		ChannelSpec("general", PROFILE_DEFAULT, "General chat."),
		ChannelSpec("bot-commands", PROFILE_DEFAULT, "Try Pulse commands here."),
		ChannelSpec("suggestions", PROFILE_DEFAULT, "Suggest features and improvements for Pulse."),
	)),
	CategorySpec(CAT_SUPPORT, PROFILE_DEFAULT, (
		ChannelSpec("open-a-ticket", PROFILE_PANEL, "Click the button below to open a private support ticket."),
		ChannelSpec("help", PROFILE_DEFAULT, "Ask the community for help with Pulse."),
		ChannelSpec("bug-reports", PROFILE_DEFAULT, "Report bugs you find in Pulse."),
	)),
	CategorySpec(CAT_TICKETS, PROFILE_TICKETS, ()),
	CategorySpec(CAT_STAFF, PROFILE_STAFF, (
		ChannelSpec("staff-chat", PROFILE_STAFF, "Support staff discussion."),
		ChannelSpec("mod-logs", PROFILE_STAFF, "Pulse moderation logs."),
		ChannelSpec("server-logs", PROFILE_STAFF, "Pulse server event logs."),
		ChannelSpec("ticket-logs", PROFILE_STAFF, "Pulse ticket transcripts and logs."),
		ChannelSpec("nick-requests", PROFILE_STAFF, "Nickname requests awaiting staff review."),
	)),
)

CATEGORY_COUNT = len(LAYOUT)
CHANNEL_COUNT = sum(len(category.channels) for category in LAYOUT)
ROLE_COUNT = len(ROLE_SPECS)


def normalize_name(name: str) -> str:
	"""Lowercase and drop emoji/punctuation so a decorated category matches its plain name."""

	return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


# Lookups -------------------------------------------------------------------


def find_role(guild, name):
	target = name.lower()
	for role in getattr(guild, "roles", []) or []:
		if (getattr(role, "name", "") or "").lower() == target:
			return role
	return None


def find_category(guild, name):
	target = normalize_name(name)
	for category in getattr(guild, "categories", []) or []:
		if normalize_name(getattr(category, "name", "")) == target:
			return category
	return None


def find_text_channel(guild, name, category=None):
	target = name.lower()
	channels = list(getattr(guild, "text_channels", []) or [])
	if category is not None:
		for channel in channels:
			if (getattr(channel, "name", "") or "").lower() == target and getattr(channel, "category_id", None) == category.id:
				return channel
	for channel in channels:
		if (getattr(channel, "name", "") or "").lower() == target:
			return channel
	return None


def existing_setup_markers(guild) -> list[str]:
	"""Return human-readable markers showing this guild was already set up."""

	markers = []
	for category in getattr(guild, "categories", []) or []:
		label = normalize_name(getattr(category, "name", ""))
		if label in {"support", "staff", "tickets"}:
			markers.append(f"category **{category.name}**")
	names = {(getattr(c, "name", "") or "").lower() for c in getattr(guild, "text_channels", []) or []}
	if "open-a-ticket" in names and "mod-logs" in names:
		markers.append("channels **#open-a-ticket** and **#mod-logs**")
	return markers


def parse_force(flags: str | None) -> bool:
	tokens = (flags or "").lower().replace(",", " ").split()
	return any(token in {"--force", "-f", "force"} for token in tokens)


def bot_has_administrator(guild) -> bool:
	me = getattr(guild, "me", None)
	perms = getattr(me, "guild_permissions", None)
	return bool(getattr(perms, "administrator", False))


# Overwrites ----------------------------------------------------------------


def muted_overwrite() -> discord.PermissionOverwrite:
	return discord.PermissionOverwrite(send_messages=False, add_reactions=False, speak=False)


def build_overwrites(guild, profile: str, staff_role, muted_role) -> dict:
	"""Build the permission overwrites for a category/channel profile."""

	everyone = guild.default_role
	overwrites: dict = {}
	read_only = discord.PermissionOverwrite(
		send_messages=False,
		add_reactions=False,
		create_public_threads=False,
		create_private_threads=False,
		send_messages_in_threads=False,
	)

	if profile in {PROFILE_INFO, PROFILE_PANEL}:
		overwrites[everyone] = read_only
		if staff_role is not None:
			overwrites[staff_role] = discord.PermissionOverwrite(
				view_channel=True, send_messages=True, embed_links=True, attach_files=True,
				manage_messages=profile == PROFILE_INFO,
			)
	elif profile in {PROFILE_TICKETS, PROFILE_STAFF}:
		overwrites[everyone] = discord.PermissionOverwrite(view_channel=False)
		if staff_role is not None:
			overwrites[staff_role] = discord.PermissionOverwrite(
				view_channel=True, send_messages=True, read_message_history=True,
			)
		me = getattr(guild, "me", None)
		if me is not None:
			overwrites[me] = discord.PermissionOverwrite(
				view_channel=True, send_messages=True, read_message_history=True, manage_channels=True,
			)

	if muted_role is not None:
		overwrites[muted_role] = muted_overwrite()
	return overwrites


# Embeds --------------------------------------------------------------------


def welcome_embed(guild) -> discord.Embed:
	embed = discord.Embed(
		colour=constants.EMBED_COLOUR,
		title=f"Welcome to {guild.name}!",
		description=(
			"This is the official support server for **Pulse**, a moderation and utility bot.\n\n"
			"• Read the rules in #rules\n"
			"• Check #faq for quick answers\n"
			"• Need help from staff? Open a ticket in #open-a-ticket\n"
			"• Chat with the community in #general"
		),
	)
	embed.set_footer(text="Pulse · " + DASHBOARD_URL)
	return embed


def rules_embed() -> discord.Embed:
	rules = [
		"Be respectful. No harassment, hate speech, or personal attacks.",
		"No spam, flooding, or excessive mentions.",
		"No advertising or unsolicited DMs.",
		"Keep content safe for work and appropriate for all ages.",
		"Use channels for their intended purpose.",
		"Don't ping staff for support; open a ticket in #open-a-ticket instead.",
		"Follow the Discord Terms of Service and Community Guidelines.",
		"Staff decisions are final. If you disagree, open a ticket calmly.",
	]
	embed = discord.Embed(
		colour=constants.EMBED_COLOUR,
		title="📜 Server Rules",
		description="\n".join(f"**{index}.** {rule}" for index, rule in enumerate(rules, start=1)),
	)
	embed.set_footer(text="Breaking the rules may result in a warning, mute, kick, or ban.")
	return embed


def faq_embed() -> discord.Embed:
	embed = discord.Embed(colour=constants.EMBED_COLOUR, title="❓ Pulse FAQ")
	embed.add_field(name="What is the prefix?", value="Pulse uses the `-` prefix, for example `-help`.", inline=False)
	embed.add_field(name="How do I see all commands?", value="Run `-help` and browse the categories with the dropdown.", inline=False)
	embed.add_field(name="Where is the dashboard?", value=f"Server managers can configure Pulse at {DASHBOARD_URL}", inline=False)
	embed.add_field(
		name="How do I contact support?",
		value="Go to #open-a-ticket and click **Open Ticket**. A private channel will be created for you and staff.",
		inline=False,
	)
	embed.add_field(
		name="How do I request a nickname?",
		value="Run `-nickrequest <new nickname>` and staff will approve or deny it.",
		inline=False,
	)
	embed.set_footer(text="Pulse · " + DASHBOARD_URL)
	return embed


def info_embed(kind: str, guild) -> discord.Embed:
	if kind == "welcome":
		return welcome_embed(guild)
	if kind == "rules":
		return rules_embed()
	if kind == "faq":
		return faq_embed()
	raise ValueError(f"Unknown info embed: {kind}")


def confirmation_embed(guild, force: bool, markers: list[str]) -> discord.Embed:
	lines = [
		f"Pulse will set up **{guild.name}** as a support server.",
		"",
		f"**Roles ({ROLE_COUNT})**",
		"• Support Staff (blurple, hoisted)",
		"• Member",
		"• Muted (dark grey, silenced in the created channels)",
		"",
		f"**Categories ({CATEGORY_COUNT})** and **channels ({CHANNEL_COUNT})**",
	]
	for category in LAYOUT:
		names = ", ".join(f"#{channel.name}" for channel in category.channels) or "(private ticket channels go here)"
		lines.append(f"• **{category.name}**: {names}")
	lines += [
		"",
		"**Also**",
		"• Welcome, rules, and FAQ embeds in the info channels",
		f"• A pre-filled `{CONFIG_FILENAME}` for {DASHBOARD_URL}",
		"",
		"Existing roles, categories, and channels with the same name are reused, never duplicated.",
	]
	if force and markers:
		lines += ["", "⚠️ `--force`: setup markers already exist (" + ", ".join(markers) + "). Missing pieces will be filled in."]
	embed = discord.Embed(
		colour=constants.EMBED_COLOUR,
		title="Set up the Pulse support server?",
		description="\n".join(lines),
	)
	embed.set_footer(text=f"Only you can confirm. This prompt expires in {CONFIRM_TIMEOUT} seconds.")
	return embed


# Setup ---------------------------------------------------------------------


@dataclass
class SetupResult:
	roles: dict = field(default_factory=dict)
	categories: dict = field(default_factory=dict)
	channels: dict = field(default_factory=dict)
	created: list = field(default_factory=list)
	reused: list = field(default_factory=list)
	embeds_posted: list = field(default_factory=list)
	warnings: list = field(default_factory=list)


async def _channel_has_embed_titled(channel, title) -> bool:
	"""True when the channel already contains an embed with this title."""

	history = getattr(channel, "history", None)
	if history is None:
		return False
	try:
		async for message in history(limit=25):
			for embed in getattr(message, "embeds", None) or []:
				if getattr(embed, "title", None) == title:
					return True
	except Exception:
		return False
	return False


async def _ensure_muted_overwrite(channel, muted_role) -> None:
	"""Make sure a reused channel still silences the Muted role."""

	if muted_role is None or not hasattr(channel, "set_permissions"):
		return
	try:
		current = channel.overwrites_for(muted_role)
	except Exception:
		return
	if current.send_messages is False and current.add_reactions is False and current.speak is False:
		return
	current.send_messages = False
	current.add_reactions = False
	current.speak = False
	try:
		await channel.set_permissions(muted_role, overwrite=current, reason=SETUP_REASON)
	except discord.HTTPException:
		pass


async def run_setup(guild, bot_user=None) -> SetupResult:
	"""Create (or reuse) the support server layout. Safe to run repeatedly."""

	result = SetupResult()
	for name, options in ROLE_SPECS:
		role = find_role(guild, name)
		if role is None:
			role = await guild.create_role(name=name, reason=SETUP_REASON, **options)
			result.created.append(f"role {name}")
		else:
			result.reused.append(f"role {name}")
		result.roles[name] = role

	staff_role = result.roles[ROLE_SUPPORT_STAFF]
	muted_role = result.roles[ROLE_MUTED]

	for category_spec in LAYOUT:
		category = find_category(guild, category_spec.name)
		if category is None:
			category = await guild.create_category(
				category_spec.name,
				overwrites=build_overwrites(guild, category_spec.profile, staff_role, muted_role),
				reason=SETUP_REASON,
			)
			result.created.append(f"category {category_spec.name}")
		else:
			result.reused.append(f"category {category_spec.name}")
			await _ensure_muted_overwrite(category, muted_role)
		result.categories[category_spec.name] = category

		for channel_spec in category_spec.channels:
			channel = find_text_channel(guild, channel_spec.name, category)
			created_now = channel is None
			if created_now:
				kwargs = {
					"category": category,
					"overwrites": build_overwrites(guild, channel_spec.profile, staff_role, muted_role),
					"reason": SETUP_REASON,
				}
				if channel_spec.topic:
					kwargs["topic"] = channel_spec.topic
				channel = await guild.create_text_channel(channel_spec.name, **kwargs)
				result.created.append(f"#{channel_spec.name}")
			else:
				result.reused.append(f"#{channel_spec.name}")
				await _ensure_muted_overwrite(channel, muted_role)
			result.channels[channel_spec.name] = channel

			if channel_spec.embed:
				embed = info_embed(channel_spec.embed, guild)
				if not created_now and await _channel_has_embed_titled(channel, embed.title):
					continue
				try:
					await channel.send(embed=embed)
					result.embeds_posted.append(channel_spec.name)
				except discord.HTTPException:
					result.warnings.append(f"Could not post the {channel_spec.embed} embed in #{channel_spec.name}.")

	return result


# YAML ----------------------------------------------------------------------


def build_config(result: SetupResult, owner_id: int | None = None) -> dict:
	staff = result.roles[ROLE_SUPPORT_STAFF].id
	member = result.roles[ROLE_MEMBER].id
	muted = result.roles[ROLE_MUTED].id
	ch = {name: channel.id for name, channel in result.channels.items()}

	config: dict = {"nickname": "Pulse"}
	if owner_id is not None:
		config["web"] = {int(owner_id): 0}
	config.update({
		"access_control": {
			staff: {"level": 50, "overwrites": {}},
			"everyone": {"level": 0},
		},
		"infractions": {
			"mute_role": muted,
			"ban_purge_days": 7,
		},
		"lockdown": {
			"locked_role": "everyone",
			"whitelist": [staff],
		},
		"logs": {
			ch["mod-logs"]: list(MOD_LOG_EVENTS),
			ch["server-logs"]: list(SERVER_LOG_EVENTS),
		},
		"auto_roles": {
			member: ["HUMAN"],
		},
		"persistent_roles": {
			"enabled": True,
			"whitelist": [muted],
		},
		"ping_mute": {
			"enabled": True,
			"protected_roles": [staff],
			"duration": 600,
			"ignore_replies": True,
			"ignored_roles": [staff],
			"ignored_channels": [],
			"reason": "Pinged a protected role",
		},
		"strikes": {
			"enabled": True,
			"window_days": 30,
			"thresholds": {
				3: {"action": "mute", "duration": 3600},
				5: {"action": "kick"},
				7: {"action": "ban"},
			},
		},
		"tickets": {
			"enabled": True,
			"category": result.categories[CAT_TICKETS].id,
			"staff_roles": [staff],
			"log_channel": ch["ticket-logs"],
			"panel_channel": ch["open-a-ticket"],
			"welcome_message": "Thanks for opening a ticket! A staff member will be with you shortly.",
			"panel_message": "Need help with Pulse? Click the button below to open a private support ticket.",
			"max_open_per_user": 1,
		},
		"nickname_requests": {
			"enabled": True,
			"review_channel": ch["nick-requests"],
			"staff_roles": [staff],
			"allowed_roles": [],
			"only_when_disallowed": True,
			"cooldown": 300,
			"min_length": 2,
			"max_length": 32,
		},
		"leveling": {
			"enabled": True,
			"xp_min": 15,
			"xp_max": 25,
			"cooldown": 60,
			"ignored_channels": [],
			"ignored_roles": [],
			"announce_channel": "current",
			"role_rewards": {},
		},
	})
	return config


def render_config_yaml(result: SetupResult, owner_id: int | None = None) -> str:
	header = (
		"# Pulse support server config generated by -setupsupport\n"
		f"# Paste this into the guild config at {DASHBOARD_URL}\n"
		"# After saving, run -ticket panel in #open-a-ticket to post the ticket button.\n\n"
	)
	body = safe_dump(build_config(result, owner_id), sort_keys=False, allow_unicode=True, default_flow_style=False)
	return header + body


def config_file(result: SetupResult, owner_id: int | None = None) -> discord.File:
	data = render_config_yaml(result, owner_id).encode("utf-8")
	return discord.File(io.BytesIO(data), filename=CONFIG_FILENAME)


def summary_embed(guild, result: SetupResult) -> discord.Embed:
	def mention(channel):
		return getattr(channel, "mention", None) or f"#{channel.name}"

	role_lines = [f"• {name}: {getattr(role, 'mention', None) or role.name}" for name, role in result.roles.items()]
	channel_lines = []
	for category_spec in LAYOUT:
		category = result.categories[category_spec.name]
		kids = [mention(result.channels[c.name]) for c in category_spec.channels]
		channel_lines.append(f"**{category.name}**: " + (", ".join(kids) if kids else "private tickets"))

	embed = discord.Embed(
		colour=constants.EMBED_COLOUR,
		title="✅ Pulse support server is ready",
		description=(
			f"Created **{len(result.created)}** and reused **{len(result.reused)}** roles/categories/channels in **{guild.name}**."
		),
	)
	embed.add_field(name="Roles", value="\n".join(role_lines), inline=False)
	embed.add_field(name="Layout", value="\n".join(channel_lines), inline=False)
	next_steps = [
		f"1. Paste the attached `{CONFIG_FILENAME}` into this server's config at {DASHBOARD_URL}",
		"2. Make sure this server is allowed by the guild gate.",
		"3. Drag Pulse's role above **Support Staff** and **Muted**.",
		"4. Run `-ticket panel` in #open-a-ticket to post the ticket button.",
	]
	if result.warnings:
		next_steps += ["", "⚠️ " + "\n⚠️ ".join(result.warnings)]
	embed.add_field(name="Next steps", value="\n".join(next_steps), inline=False)
	return embed


# Confirmation view ---------------------------------------------------------


class SetupConfirmView(discord.ui.View):
	"""Confirm/Cancel prompt. Only the owner who ran the command may click."""

	def __init__(self, bot, guild, author_id: int, *, force: bool = False):
		super().__init__(timeout=CONFIRM_TIMEOUT)
		self.bot = bot
		self.guild = guild
		self.author_id = int(author_id)
		self.force = force
		self.message = None
		self.confirmed: bool | None = None
		self.running = False

	async def interaction_check(self, interaction: discord.Interaction) -> bool:
		user_id = int(getattr(interaction.user, "id", 0))
		allowed = user_id == self.author_id
		if allowed:
			try:
				allowed = bool(await self.bot.is_owner(interaction.user))
			except Exception:
				allowed = user_id in set(getattr(self.bot, "configured_owner_ids", set()) or set())
		if not allowed:
			await interaction.response.send_message(
				"Only the Pulse owner who ran this command can use these buttons.", ephemeral=True
			)
		return allowed

	def _disable(self) -> None:
		for item in self.children:
			item.disabled = True

	@discord.ui.button(label="Confirm Setup", style=discord.ButtonStyle.success)
	async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
		if self.running:
			return await interaction.response.send_message("Setup is already running.", ephemeral=True)
		self.running = True
		self.confirmed = True
		self._disable()
		progress = discord.Embed(colour=constants.EMBED_COLOUR, title="Setting up the Pulse support server…")
		await interaction.response.edit_message(embed=progress, view=self)
		self.stop()

		try:
			result = await run_setup(self.guild, getattr(self.bot, "user", None))
		except discord.Forbidden:
			return await interaction.followup.send(
				"I don't have permission to create roles or channels here. Give Pulse Administrator and try again."
			)
		except discord.HTTPException as exc:
			return await interaction.followup.send(
				f"Setup failed partway through: {exc}. Fix the problem and rerun with `--force`."
			)

		await interaction.followup.send(
			embed=summary_embed(self.guild, result),
			file=config_file(result, self.author_id),
		)

	@discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
	async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
		self.confirmed = False
		self._disable()
		embed = discord.Embed(
			colour=constants.EMBED_COLOUR,
			title="Support server setup cancelled",
			description="Nothing was created.",
		)
		await interaction.response.edit_message(embed=embed, view=self)
		self.stop()

	async def on_timeout(self) -> None:
		if self.confirmed is not None:
			return
		self._disable()
		if self.message is not None:
			embed = discord.Embed(
				colour=constants.EMBED_COLOUR,
				title="Support server setup timed out",
				description="Nothing was created. Run the command again when you're ready.",
			)
			try:
				await self.message.edit(embed=embed, view=self)
			except discord.HTTPException:
				pass
