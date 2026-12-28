"""Per-guild XP, ranks, leaderboards, and role rewards."""

from __future__ import annotations

import io
from random import randint

import discord
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont

import core.constants as constants
import core.prefix as prefix
from ext.leveling import (
	LevelingSettings,
	level_from_xp,
	progress_bar,
	progress_in_level,
	should_award_xp,
)
from ext.paginator import send_paginator
from ext.utils import naive_utc, utcnow

FONT_CANDIDATES = (
	"/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
	"/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


def _font(size: int):
	for candidate in FONT_CANDIDATES:
		try:
			return ImageFont.truetype(candidate, size)
		except OSError:
			continue
	return ImageFont.load_default()


def render_rank_card(*, display_name: str, level: int, current: int, needed: int, rank: int | None, xp: int) -> io.BytesIO:
	image = Image.new("RGB", (720, 220), "#1e1f22")
	draw = ImageDraw.Draw(image)
	draw.rounded_rectangle((16, 16, 704, 204), radius=24, fill="#2b2d31")
	draw.rounded_rectangle((16, 16, 28, 204), radius=8, fill="#5865F2")
	draw.text((52, 36), display_name[:28], font=_font(32), fill="#f2f3f5")
	draw.text((52, 84), f"Level {level}   Rank #{rank or '-'}", font=_font(22), fill="#7289DA")
	draw.text((52, 122), f"{current} / {needed} XP   Total {xp}", font=_font(18), fill="#b5bac1")
	bar_left, bar_top, bar_right, bar_bottom = 52, 162, 680, 186
	draw.rounded_rectangle((bar_left, bar_top, bar_right, bar_bottom), radius=10, fill="#3f4147")
	ratio = 0 if needed <= 0 else max(0, min(1, current / needed))
	fill_right = bar_left + int((bar_right - bar_left) * ratio)
	if fill_right > bar_left:
		draw.rounded_rectangle((bar_left, bar_top, fill_right, bar_bottom), radius=10, fill="#5865F2")
	buffer = io.BytesIO()
	image.save(buffer, format="PNG")
	buffer.seek(0)
	return buffer


class Plugin(commands.Cog, name="Leveling"):
	def __init__(self, bot):
		self.bot = bot

	async def settings_for(self, guild: discord.Guild) -> LevelingSettings:
		config = await self.bot.get_config(guild)
		return LevelingSettings.from_mapping((config or {}).get("leveling"))

	async def _fetch_row(self, guild_id: int, user_id: int):
		if self.bot.postgres is None:
			return None
		async with self.bot.postgres.acquire() as con:
			return await con.fetchrow(
				"SELECT xp, level, last_xp_at FROM guild_xp WHERE guild_id = $1 AND user_id = $2;",
				int(guild_id),
				int(user_id),
			)

	async def _upsert(self, guild_id: int, user_id: int, xp: int, *, touch: bool) -> tuple[int, int]:
		xp = max(0, int(xp))
		level = level_from_xp(xp)
		async with self.bot.postgres.acquire() as con:
			await con.execute(
				"""INSERT INTO guild_xp (guild_id, user_id, xp, level, last_xp_at)
				   VALUES ($1, $2, $3, $4, $5)
				   ON CONFLICT (guild_id, user_id) DO UPDATE
				   SET xp = EXCLUDED.xp,
				       level = EXCLUDED.level,
				       last_xp_at = CASE WHEN $6 THEN EXCLUDED.last_xp_at ELSE guild_xp.last_xp_at END;""",
				int(guild_id),
				int(user_id),
				xp,
				level,
				utcnow() if touch else None,
				touch,
			)
		return xp, level

	async def _rank_for(self, guild_id: int, user_id: int) -> int | None:
		async with self.bot.postgres.acquire() as con:
			return await con.fetchval(
				"""SELECT 1 + COUNT(*) FROM guild_xp AS other
				   WHERE other.guild_id = $1
				     AND (
				       other.xp > COALESCE((SELECT xp FROM guild_xp WHERE guild_id = $1 AND user_id = $2), 0)
				       OR (
				         other.xp = COALESCE((SELECT xp FROM guild_xp WHERE guild_id = $1 AND user_id = $2), 0)
				         AND other.user_id < $2
				       )
				     );""",
				int(guild_id),
				int(user_id),
			)

	async def _grant_rewards(self, member: discord.Member, settings: LevelingSettings, level: int) -> None:
		for role_id in settings.rewards_for_level(level):
			role = member.guild.get_role(int(role_id))
			if role is not None and role not in member.roles:
				try:
					await member.add_roles(role, reason=f"Pulse level reward for level {level}")
				except discord.HTTPException:
					self.bot.log.info("Could not grant level role %s to %s.", role_id, member.id)

	async def _announce(self, message: discord.Message, settings: LevelingSettings, member: discord.Member, level: int) -> None:
		if settings.announce_mode == "none":
			return
		channel = message.channel
		if settings.announce_mode == "channel" and settings.announce_channel_id:
			channel = message.guild.get_channel(settings.announce_channel_id) or channel
		try:
			await channel.send(f"{member.mention} reached **level {level}**.")
		except discord.HTTPException:
			pass

	@commands.Cog.listener()
	async def on_message(self, message: discord.Message):
		if message.guild is None or message.author.bot or self.bot.postgres is None:
			return
		if not isinstance(message.author, discord.Member):
			return

		content = message.content or ""
		prefixes = [prefix.default, *prefix.aliases]
		if any(content.startswith(item) for item in prefixes if item):
			return
		if self.bot.user is not None and content.startswith(self.bot.user.mention):
			return

		settings = await self.settings_for(message.guild)
		row = await self._fetch_row(message.guild.id, message.author.id)
		last_xp_at = naive_utc(row["last_xp_at"]) if row else None
		if not should_award_xp(
			enabled=True,
			author_is_bot=message.author.bot,
			channel_id=message.channel.id,
			role_ids=[role.id for role in message.author.roles],
			settings=settings,
			last_xp_at=last_xp_at,
			now=utcnow(),
		):
			return

		gained = randint(settings.xp_min, settings.xp_max)
		previous_level = int(row["level"]) if row else 0
		current_xp = int(row["xp"]) if row else 0
		new_xp, new_level = await self._upsert(message.guild.id, message.author.id, current_xp + gained, touch=True)
		if new_level > previous_level:
			await self._grant_rewards(message.author, settings, new_level)
			await self._announce(message, settings, message.author, new_level)

	@commands.command("rank", usage="rank [@user]")
	async def rank(self, ctx, member: discord.Member = None):
		"""Show level, XP progress, and server rank."""

		if self.bot.postgres is None:
			return await ctx.error("Leveling requires the database.")
		member = member or ctx.author
		row = await self._fetch_row(ctx.guild.id, member.id)
		xp = int(row["xp"]) if row else 0
		level, current, needed = progress_in_level(xp)
		rank = await self._rank_for(ctx.guild.id, member.id) if row else None
		embed = discord.Embed(colour=constants.EMBED_COLOUR, title=f"{member.display_name}'s rank")
		embed.add_field(name="Level", value=str(level), inline=True)
		embed.add_field(name="Rank", value=f"#{rank}" if rank else "Unranked", inline=True)
		embed.add_field(name="XP", value=f"{current} / {needed}  ({xp} total)", inline=False)
		embed.add_field(name="Progress", value=progress_bar(current, needed), inline=False)
		card = render_rank_card(
			display_name=member.display_name,
			level=level,
			current=current,
			needed=needed,
			rank=rank,
			xp=xp,
		)
		file = discord.File(card, filename="rank.png")
		embed.set_image(url="attachment://rank.png")
		await ctx.send(embed=embed, file=file)

	@commands.command("leaderboard", usage="leaderboard", aliases=["lb"])
	async def leaderboard(self, ctx):
		"""Show the server XP leaderboard."""

		if self.bot.postgres is None:
			return await ctx.error("Leveling requires the database.")
		async with self.bot.postgres.acquire() as con:
			rows = await con.fetch(
				"""SELECT user_id, xp, level FROM guild_xp
				   WHERE guild_id = $1
				   ORDER BY xp DESC, user_id ASC
				   LIMIT 100;""",
				ctx.guild.id,
			)
		if not rows:
			return await ctx.send("No XP has been earned in this server yet.")

		pages = []
		page_size = 10
		chunks = [rows[index:index + page_size] for index in range(0, len(rows), page_size)]
		for page_index, chunk in enumerate(chunks, start=1):
			lines = []
			for offset, row in enumerate(chunk):
				place = (page_index - 1) * page_size + offset + 1
				member = ctx.guild.get_member(int(row["user_id"]))
				name = member.display_name if member else str(row["user_id"])
				lines.append(f"**#{place}** {name} — level {row['level']} ({row['xp']} XP)")
			embed = discord.Embed(
				colour=constants.EMBED_COLOUR,
				title=f"{ctx.guild.name} leaderboard",
				description="\n".join(lines),
			)
			embed.set_footer(text=f"Page {page_index}/{len(chunks)}")
			pages.append(embed)
		await send_paginator(ctx, pages)

	async def _require_admin(self, ctx) -> bool:
		if ctx.author.guild_permissions.administrator or ctx.author.guild_permissions.manage_guild:
			return True
		if await self.bot.is_global_admin(ctx.author):
			return True
		await ctx.error("Only administrators can change XP.")
		return False

	@commands.command("addxp", usage="addxp <@user> <amount>")
	async def addxp(self, ctx, member: discord.Member, amount: int):
		"""Add XP to a member."""

		if not await self._require_admin(ctx):
			return
		if self.bot.postgres is None:
			return await ctx.error("Leveling requires the database.")
		row = await self._fetch_row(ctx.guild.id, member.id)
		current = int(row["xp"]) if row else 0
		xp, level = await self._upsert(ctx.guild.id, member.id, current + int(amount), touch=False)
		settings = await self.settings_for(ctx.guild)
		await self._grant_rewards(member, settings, level)
		await ctx.success(f"{member.mention} now has {xp} XP (level {level}).")

	@commands.command("setxp", usage="setxp <@user> <amount>")
	async def setxp(self, ctx, member: discord.Member, amount: int):
		"""Set a member's XP."""

		if not await self._require_admin(ctx):
			return
		if self.bot.postgres is None:
			return await ctx.error("Leveling requires the database.")
		xp, level = await self._upsert(ctx.guild.id, member.id, int(amount), touch=False)
		settings = await self.settings_for(ctx.guild)
		await self._grant_rewards(member, settings, level)
		await ctx.success(f"{member.mention} is now at {xp} XP (level {level}).")

	@commands.command("resetxp", usage="resetxp <@user>")
	async def resetxp(self, ctx, member: discord.Member):
		"""Reset a member's XP."""

		if not await self._require_admin(ctx):
			return
		if self.bot.postgres is None:
			return await ctx.error("Leveling requires the database.")
		await self._upsert(ctx.guild.id, member.id, 0, touch=False)
		await ctx.success(f"Reset XP for {member.mention}.")


async def setup(bot):
	await bot.add_cog(Plugin(bot))
