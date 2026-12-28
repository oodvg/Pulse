"""Info commands: userinfo, serverinfo, avatar, roleinfo, channelinfo, invite."""

from __future__ import annotations

import discord
from discord.ext import commands

import core.constants as constants
from ext.state import access_control


FIELD_LIMIT = 1024
MAX_ROLES_SHOWN = 40

KEY_PERMISSIONS = (
	("administrator", "Administrator"),
	("manage_guild", "Manage Server"),
	("manage_roles", "Manage Roles"),
	("manage_channels", "Manage Channels"),
	("manage_messages", "Manage Messages"),
	("manage_nicknames", "Manage Nicknames"),
	("manage_webhooks", "Manage Webhooks"),
	("kick_members", "Kick Members"),
	("ban_members", "Ban Members"),
	("moderate_members", "Timeout Members"),
	("mention_everyone", "Mention Everyone"),
	("view_audit_log", "View Audit Log"),
	("move_members", "Move Members"),
	("mute_members", "Mute Members"),
)


def ts(dt, style: str = "R") -> str:
	if dt is None:
		return "Unknown"
	return f"<t:{int(dt.timestamp())}:{style}>"


def yes_no(value) -> str:
	return "Yes" if value else "No"


def truncate(text: str, limit: int = FIELD_LIMIT) -> str:
	if len(text) <= limit:
		return text
	return text[: limit - 1].rstrip() + "…"


def format_roles(member) -> str:
	"""Mention every role except @everyone, highest first, truncated to fit an embed field."""

	roles = [role for role in getattr(member, "roles", []) if not role.is_default()]
	roles.sort(key=lambda role: role.position, reverse=True)
	if not roles:
		return "None"

	shown = []
	for index, role in enumerate(roles[:MAX_ROLES_SHOWN]):
		candidate = shown + [role.mention]
		remaining = len(roles) - len(candidate)
		suffix = f" and {remaining} more" if remaining else ""
		if len(", ".join(candidate) + suffix) > FIELD_LIMIT:
			break
		shown = candidate

	remaining = len(roles) - len(shown)
	text = ", ".join(shown)
	if remaining:
		text += f" and {remaining} more"
	return text or f"{len(roles)} roles"


def key_permissions(permissions) -> str:
	if getattr(permissions, "administrator", False):
		return "Administrator (all permissions)"
	names = [label for attr, label in KEY_PERMISSIONS if getattr(permissions, attr, False)]
	return truncate(", ".join(names)) if names else "None"


def member_breakdown(guild) -> tuple[int, int | None, int | None]:
	total = guild.member_count or len(guild.members)
	cached = list(guild.members)
	if total and len(cached) >= total:
		bots = sum(1 for m in cached if m.bot)
		return total, total - bots, bots
	if cached:
		bots = sum(1 for m in cached if m.bot)
		return total, None, bots
	return total, None, None


def build_userinfo(member) -> discord.Embed:
	embed = discord.Embed(colour=constants.EMBED_COLOUR, title=f"{member.display_name}")
	avatar = getattr(member, "display_avatar", None)
	if avatar is not None:
		embed.set_thumbnail(url=avatar.url)

	username = str(member)
	embed.add_field(name="Username", value=f"{username}\n{member.mention}", inline=True)
	embed.add_field(name="ID", value=str(member.id), inline=True)
	embed.add_field(name="Bot", value=yes_no(getattr(member, "bot", False)), inline=True)

	embed.add_field(name="Account created", value=f"{ts(member.created_at, 'D')} ({ts(member.created_at)})", inline=False)

	joined_at = getattr(member, "joined_at", None)
	if joined_at is not None:
		embed.add_field(name="Joined server", value=f"{ts(joined_at, 'D')} ({ts(joined_at)})", inline=False)

	premium_since = getattr(member, "premium_since", None)
	if premium_since is not None:
		embed.add_field(name="Boosting since", value=f"{ts(premium_since, 'D')} ({ts(premium_since)})", inline=False)

	top_role = getattr(member, "top_role", None)
	if top_role is not None and hasattr(member, "roles"):
		embed.add_field(
			name="Top role",
			value=top_role.mention if not top_role.is_default() else "None",
			inline=True,
		)
		roles = [r for r in member.roles if not r.is_default()]
		embed.add_field(name=f"Roles [{len(roles)}]", value=format_roles(member), inline=False)

	embed.set_footer(text=f"ID: {member.id}")
	return embed


def build_serverinfo(guild) -> discord.Embed:
	embed = discord.Embed(colour=constants.EMBED_COLOUR, title=guild.name)
	if guild.icon is not None:
		embed.set_thumbnail(url=guild.icon.url)

	owner = guild.owner
	owner_text = owner.mention if owner is not None else (f"<@{guild.owner_id}>" if guild.owner_id else "Unknown")
	embed.add_field(name="Owner", value=owner_text, inline=True)
	embed.add_field(name="ID", value=str(guild.id), inline=True)
	embed.add_field(name="Created", value=f"{ts(guild.created_at, 'D')}\n{ts(guild.created_at)}", inline=True)

	total, humans, bots = member_breakdown(guild)
	if humans is not None and bots is not None:
		members_text = f"Total: {total}\nHumans: {humans}\nBots: {bots}"
	else:
		members_text = f"Total: {total}"
	embed.add_field(name="Members", value=members_text, inline=True)

	text_count = len(guild.text_channels)
	voice_count = len(guild.voice_channels)
	stage_count = len(getattr(guild, "stage_channels", []) or [])
	forum_count = len(getattr(guild, "forums", []) or [])
	category_count = len(guild.categories)
	channels_text = f"Text: {text_count}\nVoice: {voice_count}"
	if stage_count:
		channels_text += f"\nStage: {stage_count}"
	if forum_count:
		channels_text += f"\nForum: {forum_count}"
	channels_text += f"\nCategories: {category_count}"
	embed.add_field(name="Channels", value=channels_text, inline=True)

	embed.add_field(
		name="Other",
		value=f"Roles: {len(guild.roles)}\nEmojis: {len(guild.emojis)}\nStickers: {len(getattr(guild, 'stickers', []) or [])}",
		inline=True,
	)

	boosts = guild.premium_subscription_count or 0
	embed.add_field(name="Boosts", value=f"Tier {guild.premium_tier}\n{boosts} boost{'s' if boosts != 1 else ''}", inline=True)
	embed.add_field(name="Verification level", value=str(guild.verification_level).replace("_", " ").title(), inline=True)

	embed.set_footer(text=f"ID: {guild.id}")
	return embed


def build_avatar(user) -> discord.Embed:
	avatar = user.display_avatar
	embed = discord.Embed(colour=constants.EMBED_COLOUR, title=f"{user.display_name}'s avatar")
	links = [f"[Open original]({avatar.url})"]
	guild_avatar = getattr(user, "guild_avatar", None)
	if guild_avatar is not None and getattr(user, "avatar", None) is not None:
		links.append(f"[Global avatar]({user.avatar.url})")
	embed.description = " · ".join(links)
	embed.set_image(url=avatar.url)
	embed.set_footer(text=f"ID: {user.id}")
	return embed


def build_roleinfo(role) -> discord.Embed:
	colour = role.colour if role.colour.value else constants.EMBED_COLOUR
	embed = discord.Embed(colour=colour, title=f"@{role.name}")
	embed.add_field(name="ID", value=str(role.id), inline=True)
	embed.add_field(name="Colour", value=str(role.colour).upper() if role.colour.value else "Default", inline=True)
	embed.add_field(name="Members", value=str(len(role.members)), inline=True)
	embed.add_field(name="Created", value=f"{ts(role.created_at, 'D')} ({ts(role.created_at)})", inline=False)
	embed.add_field(name="Position", value=str(role.position), inline=True)
	embed.add_field(name="Hoisted", value=yes_no(role.hoist), inline=True)
	embed.add_field(name="Mentionable", value=yes_no(role.mentionable), inline=True)
	managed = role.managed
	if managed and getattr(role, "tags", None) is not None and role.tags.is_bot_managed():
		managed_text = "Yes (bot)"
	elif managed and getattr(role, "tags", None) is not None and role.tags.is_premium_subscriber():
		managed_text = "Yes (booster)"
	else:
		managed_text = yes_no(managed)
	embed.add_field(name="Managed", value=managed_text, inline=True)
	embed.add_field(name="Key permissions", value=key_permissions(role.permissions), inline=False)
	embed.set_footer(text=f"ID: {role.id}")
	return embed


def channel_type_name(channel) -> str:
	kind = getattr(channel, "type", None)
	if kind is None:
		return type(channel).__name__
	return str(kind).replace("_", " ").title()


def build_channelinfo(channel) -> discord.Embed:
	embed = discord.Embed(colour=constants.EMBED_COLOUR, title=f"#{channel.name}")
	embed.add_field(name="ID", value=str(channel.id), inline=True)
	embed.add_field(name="Type", value=channel_type_name(channel), inline=True)

	category = getattr(channel, "category", None)
	embed.add_field(name="Category", value=category.name if category is not None else "None", inline=True)

	topic = getattr(channel, "topic", None)
	if topic:
		embed.add_field(name="Topic", value=truncate(topic), inline=False)

	slowmode = getattr(channel, "slowmode_delay", None)
	if slowmode is not None:
		embed.add_field(name="Slowmode", value=f"{slowmode}s" if slowmode else "Off", inline=True)

	is_nsfw = getattr(channel, "is_nsfw", None)
	if callable(is_nsfw):
		embed.add_field(name="NSFW", value=yes_no(is_nsfw()), inline=True)

	created_at = getattr(channel, "created_at", None)
	if created_at is not None:
		embed.add_field(name="Created", value=f"{ts(created_at, 'D')} ({ts(created_at)})", inline=False)

	embed.set_footer(text=f"ID: {channel.id}")
	return embed


DEFAULT_DASHBOARD_URL = "https://pulse.oodvg.xyz"
WHITELIST_GATE_NOTE = "Note: Guild whitelist gate is active — servers must be whitelisted first."
INVITE_SCOPES = ("bot", "applications.commands")


def build_invite_url(client_id) -> str:
	"""OAuth2 invite URL for Pulse with Administrator permissions."""

	return discord.utils.oauth_url(
		client_id,
		permissions=discord.Permissions(administrator=True),
		scopes=INVITE_SCOPES,
	)


def dashboard_url() -> str:
	"""Public dashboard URL, resolved the same way as the help menu."""

	try:
		from plugins.help import dashboard_url as help_dashboard_url

		return help_dashboard_url()
	except Exception:
		return DEFAULT_DASHBOARD_URL


def whitelist_gate_active(bot) -> bool:
	"""True when the guild gate is in whitelist mode; False if it can't be determined."""

	try:
		cog = bot.get_cog("Guild Gate")
		if cog is not None and callable(getattr(cog, "settings", None)):
			return cog.settings().gate_mode == "whitelist"

		from ext.gate import GateSettings

		raw = dict((getattr(bot, "config", None) or {}).get("semi_public") or {})
		return GateSettings.from_mapping(raw).gate_mode == "whitelist"
	except Exception:
		return False


def build_invite_embed(invite: str, bot_user=None, *, whitelist_active: bool = False) -> discord.Embed:
	embed = discord.Embed(
		colour=constants.EMBED_COLOUR,
		title="Invite Pulse",
		description=(
			"Add Pulse to your server with the button below, or use this link:\n"
			f"[Invite Pulse]({invite})\n\n"
			"Configure Pulse afterwards from the dashboard."
		),
	)
	avatar = getattr(bot_user, "display_avatar", None) if bot_user is not None else None
	if avatar is not None and getattr(avatar, "url", None):
		embed.set_thumbnail(url=avatar.url)
	if whitelist_active:
		embed.set_footer(text=WHITELIST_GATE_NOTE)
	return embed


class InviteView(discord.ui.View):
	"""Link buttons for the invite URL and the dashboard."""

	def __init__(self, invite: str, dashboard: str):
		super().__init__(timeout=None)
		self.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="Invite Pulse", url=invite, emoji="➕"))
		self.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="Dashboard", url=dashboard, emoji="🌐"))


class Plugin(commands.Cog, name="Info"):
	"""Look up information about members, the server, avatars, roles, and channels, and share the invite link."""

	def __init__(self, bot):
		self.bot = bot

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("userinfo", usage="userinfo [member]", aliases=["ui", "user", "whois"])
	@commands.guild_only()
	async def userinfo(self, ctx, member: discord.Member = None):
		"""Show information about a member (defaults to you)."""

		member = member or ctx.author
		await ctx.send(embed=build_userinfo(member))

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("serverinfo", usage="serverinfo", aliases=["si", "server", "guildinfo"])
	@commands.guild_only()
	async def serverinfo(self, ctx):
		"""Show information about this server."""

		await ctx.send(embed=build_serverinfo(ctx.guild))

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("avatar", usage="avatar [member]", aliases=["av", "pfp"])
	async def avatar(self, ctx, *, user: discord.User = None):
		"""Show a member's full-size avatar (defaults to you)."""

		if user is None:
			user = ctx.author
		elif ctx.guild is not None:
			user = ctx.guild.get_member(user.id) or user
		await ctx.send(embed=build_avatar(user))

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("roleinfo", usage="roleinfo <role>", aliases=["ri"])
	@commands.guild_only()
	async def roleinfo(self, ctx, *, role: discord.Role):
		"""Show information about a role."""

		await ctx.send(embed=build_roleinfo(role))

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("channelinfo", usage="channelinfo [channel]", aliases=["ci"])
	@commands.guild_only()
	async def channelinfo(self, ctx, channel: discord.abc.GuildChannel | discord.Thread = None):
		"""Show information about a channel (defaults to this one)."""

		channel = channel or ctx.channel
		await ctx.send(embed=build_channelinfo(channel))


	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("invite", usage="invite", aliases=["inv", "addbot"])
	async def invite(self, ctx):
		"""Show Pulse's invite link and the dashboard link."""

		user = self.bot.user
		if user is None:
			await ctx.send("Pulse isn't ready to build an invite link yet. Try again in a moment.")
			return
		url = build_invite_url(user.id)
		embed = build_invite_embed(url, user, whitelist_active=whitelist_gate_active(self.bot))
		await ctx.send(embed=embed, view=InviteView(url, dashboard_url()))


async def setup(bot):
	await bot.add_cog(Plugin(bot))
