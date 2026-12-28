"""Persistent ticket panels, private ticket channels, and transcripts."""

from __future__ import annotations

import io

import discord
from discord.ext import commands

import core.constants as constants
from ext.tickets import (
	CLAIM_ID,
	CLOSE_CANCEL_ID,
	CLOSE_CONFIRM_ID,
	CLOSE_ID,
	PANEL_OPEN_ID,
	TRANSCRIPT_ID,
	TicketRecord,
	TicketSettings,
	can_manage_ticket,
	can_open_ticket,
	format_transcript_html,
	format_transcript_text,
	is_ticket_staff,
	sanitize_channel_name,
	ticket_overwrite_spec,
)
from ext.utils import format_user, utcnow


def _record_from_row(row) -> TicketRecord:
	return TicketRecord(
		id=int(row["id"]),
		guild_id=int(row["guild_id"]),
		channel_id=int(row["channel_id"]) if row["channel_id"] is not None else None,
		opener_id=int(row["opener_id"]),
		claimed_by=int(row["claimed_by"]) if row["claimed_by"] is not None else None,
		status=row["status"],
		created_at=row["created_at"],
		closed_at=row["closed_at"],
		closed_by=int(row["closed_by"]) if row["closed_by"] is not None else None,
	)


class TicketPanelView(discord.ui.View):
	def __init__(self):
		super().__init__(timeout=None)

	@discord.ui.button(label="Open Ticket", style=discord.ButtonStyle.primary, custom_id=PANEL_OPEN_ID)
	async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
		cog = interaction.client.get_cog("Tickets")
		if cog is None:
			return await interaction.response.send_message("Tickets are unavailable right now.", ephemeral=True)
		await cog.handle_open(interaction)


class TicketControlView(discord.ui.View):
	def __init__(self):
		super().__init__(timeout=None)

	@discord.ui.button(label="Claim", style=discord.ButtonStyle.secondary, custom_id=CLAIM_ID)
	async def claim_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
		cog = interaction.client.get_cog("Tickets")
		if cog is None:
			return await interaction.response.send_message("Tickets are unavailable right now.", ephemeral=True)
		await cog.handle_claim(interaction)

	@discord.ui.button(label="Close", style=discord.ButtonStyle.danger, custom_id=CLOSE_ID)
	async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
		cog = interaction.client.get_cog("Tickets")
		if cog is None:
			return await interaction.response.send_message("Tickets are unavailable right now.", ephemeral=True)
		await cog.handle_close_prompt(interaction)

	@discord.ui.button(label="Transcript", style=discord.ButtonStyle.primary, custom_id=TRANSCRIPT_ID)
	async def transcript_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
		cog = interaction.client.get_cog("Tickets")
		if cog is None:
			return await interaction.response.send_message("Tickets are unavailable right now.", ephemeral=True)
		await cog.handle_transcript(interaction)


class CloseConfirmView(discord.ui.View):
	def __init__(self, cog: "Plugin"):
		super().__init__(timeout=60)
		self.cog = cog

	@discord.ui.button(label="Confirm close", style=discord.ButtonStyle.danger, custom_id=CLOSE_CONFIRM_ID)
	async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
		await self.cog.handle_close(interaction)
		self.stop()

	@discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, custom_id=CLOSE_CANCEL_ID)
	async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
		await interaction.response.edit_message(content="Close cancelled.", view=None)
		self.stop()


class Plugin(commands.Cog, name="Tickets"):
	def __init__(self, bot):
		self.bot = bot

	async def cog_load(self):
		self.bot.add_view(TicketPanelView())
		self.bot.add_view(TicketControlView())

	async def settings_for(self, guild: discord.Guild) -> TicketSettings:
		config = await self.bot.get_config(guild)
		return TicketSettings.from_mapping((config or {}).get("tickets"))

	async def _member_is_staff(self, member: discord.Member) -> bool:
		settings = await self.settings_for(member.guild)
		perms = member.guild_permissions
		return is_ticket_staff(
			[role.id for role in member.roles],
			settings.staff_role_ids,
			administrator=perms.administrator,
			manage_guild=perms.manage_guild,
			global_admin=await self.bot.is_global_admin(member),
		)

	async def _fetch_ticket(self, channel_id: int) -> TicketRecord | None:
		if self.bot.postgres is None:
			return None
		async with self.bot.postgres.acquire() as con:
			row = await con.fetchrow("SELECT * FROM tickets WHERE channel_id = $1;", int(channel_id))
		return _record_from_row(row) if row else None

	async def _open_count(self, guild_id: int, opener_id: int) -> int:
		async with self.bot.postgres.acquire() as con:
			return int(
				await con.fetchval(
					"""SELECT COUNT(*) FROM tickets
					   WHERE guild_id = $1 AND opener_id = $2 AND status = 'open';""",
					int(guild_id),
					int(opener_id),
				)
				or 0
			)

	def _overwrites(self, guild: discord.Guild, opener: discord.Member, settings: TicketSettings):
		specs = ticket_overwrite_spec(
			everyone_id=guild.default_role.id,
			opener_id=opener.id,
			bot_id=guild.me.id,
			staff_role_ids=settings.staff_role_ids,
		)
		overwrites = {}
		for spec in specs:
			target = guild.get_role(spec["id"]) if spec["target"] == "role" else guild.get_member(spec["id"])
			if target is None and spec["target"] == "member" and spec["id"] == guild.me.id:
				target = guild.me
			if target is None:
				continue
			kwargs = {key: value for key, value in spec.items() if key not in {"id", "target"}}
			overwrites[target] = discord.PermissionOverwrite(**kwargs)
		return overwrites

	async def open_ticket_for(self, guild: discord.Guild, opener: discord.Member) -> tuple[discord.TextChannel | None, str]:
		if self.bot.postgres is None:
			return None, "Tickets require the database."

		settings = await self.settings_for(guild)
		if not settings.enabled:
			return None, "Tickets are disabled in this server."

		open_count = await self._open_count(guild.id, opener.id)
		if not can_open_ticket(open_count, settings.max_open_per_user):
			existing = None
			async with self.bot.postgres.acquire() as con:
				existing = await con.fetchrow(
					"""SELECT channel_id FROM tickets
					   WHERE guild_id = $1 AND opener_id = $2 AND status = 'open'
					   ORDER BY id DESC LIMIT 1;""",
					guild.id,
					opener.id,
				)
			if existing and existing["channel_id"]:
				return None, f"You already have an open ticket: <#{existing['channel_id']}>."
			return None, "You already have the maximum number of open tickets."

		async with self.bot.postgres.acquire() as con:
			async with con.transaction():
				locked_count = int(
					await con.fetchval(
						"""SELECT COUNT(*) FROM tickets
						   WHERE guild_id = $1 AND opener_id = $2 AND status = 'open';""",
						guild.id,
						opener.id,
					)
					or 0
				)
				if not can_open_ticket(locked_count, settings.max_open_per_user):
					return None, "You already have the maximum number of open tickets."
				ticket_id = await con.fetchval(
					"""INSERT INTO tickets (guild_id, opener_id, status, created_at)
					   VALUES ($1, $2, 'open', $3) RETURNING id;""",
					guild.id,
					opener.id,
					utcnow(),
				)

		category = guild.get_channel(settings.category_id) if settings.category_id else None
		if category is not None and not isinstance(category, discord.CategoryChannel):
			category = None

		try:
			channel = await guild.create_text_channel(
				sanitize_channel_name(opener.name, ticket_id),
				category=category,
				overwrites=self._overwrites(guild, opener, settings),
				reason=f"Ticket #{ticket_id} opened by {opener.id}",
				topic=f"Pulse ticket #{ticket_id} for {opener.id}",
			)
		except discord.HTTPException:
			async with self.bot.postgres.acquire() as con:
				await con.execute(
					"""UPDATE tickets SET status = 'closed', closed_at = $2, closed_by = $3
					   WHERE id = $1;""",
					ticket_id,
					utcnow(),
					self.bot.user.id if self.bot.user else opener.id,
				)
			return None, "I could not create a ticket channel. Check my Manage Channels permission."

		async with self.bot.postgres.acquire() as con:
			await con.execute("UPDATE tickets SET channel_id = $2 WHERE id = $1;", ticket_id, channel.id)

		embed = discord.Embed(
			colour=constants.EMBED_COLOUR,
			title=f"Ticket #{ticket_id}",
			description=settings.welcome_message,
		)
		embed.add_field(name="Opened by", value=opener.mention, inline=True)
		await channel.send(
			content=f"{opener.mention} welcome.",
			embed=embed,
			view=TicketControlView(),
		)
		return channel, f"Ticket created: {channel.mention}"

	async def handle_open(self, interaction: discord.Interaction):
		if interaction.guild is None or not isinstance(interaction.user, discord.Member):
			return await interaction.response.send_message("Tickets can only be opened in a server.", ephemeral=True)
		await interaction.response.defer(ephemeral=True)
		channel, message = await self.open_ticket_for(interaction.guild, interaction.user)
		await interaction.followup.send(message, ephemeral=True)
		return channel

	async def _require_ticket_actor(self, interaction: discord.Interaction, action: str):
		if interaction.guild is None or interaction.channel is None or not isinstance(interaction.user, discord.Member):
			await interaction.response.send_message("This button only works inside a ticket.", ephemeral=True)
			return None
		ticket = await self._fetch_ticket(interaction.channel.id)
		if ticket is None:
			await interaction.response.send_message("This channel is not an open ticket.", ephemeral=True)
			return None
		staff = await self._member_is_staff(interaction.user)
		if not can_manage_ticket(interaction.user.id, ticket, staff=staff, action=action):
			await interaction.response.send_message("You cannot do that in this ticket.", ephemeral=True)
			return None
		return ticket

	async def handle_claim(self, interaction: discord.Interaction):
		ticket = await self._require_ticket_actor(interaction, "claim")
		if ticket is None:
			return
		if not await self._member_is_staff(interaction.user):
			return await interaction.response.send_message("Only staff can claim tickets.", ephemeral=True)
		async with self.bot.postgres.acquire() as con:
			await con.execute("UPDATE tickets SET claimed_by = $2 WHERE id = $1;", ticket.id, interaction.user.id)
		await interaction.response.send_message(f"{interaction.user.mention} claimed ticket #{ticket.id}.")

	async def handle_close_prompt(self, interaction: discord.Interaction):
		ticket = await self._require_ticket_actor(interaction, "close")
		if ticket is None:
			return
		await interaction.response.send_message(
			f"Close ticket #{ticket.id}? A transcript will be saved first.",
			view=CloseConfirmView(self),
			ephemeral=True,
		)

	async def _collect_messages(self, channel: discord.abc.Messageable) -> list[dict]:
		collected = []
		async for message in channel.history(limit=1000, oldest_first=True):
			collected.append(
				{
					"created_at": message.created_at.isoformat(sep=" ", timespec="seconds") if message.created_at else "",
					"author": f"{format_user(message.author)} ({message.author.id})",
					"content": message.content,
					"attachments": [attachment.url for attachment in message.attachments],
				}
			)
		return collected

	async def build_transcript_files(self, guild: discord.Guild, channel: discord.TextChannel, ticket: TicketRecord):
		messages = await self._collect_messages(channel)
		text = format_transcript_text(ticket=ticket, guild_name=guild.name, messages=messages)
		html = format_transcript_html(ticket=ticket, guild_name=guild.name, messages=messages)
		return (
			discord.File(io.BytesIO(text.encode("utf-8")), filename=f"ticket-{ticket.id}.txt"),
			discord.File(io.BytesIO(html.encode("utf-8")), filename=f"ticket-{ticket.id}.html"),
			text,
		)

	async def deliver_transcript(self, guild: discord.Guild, channel: discord.TextChannel, ticket: TicketRecord, actor: discord.abc.User):
		settings = await self.settings_for(guild)
		text_file, html_file, _text = await self.build_transcript_files(guild, channel, ticket)
		caption = f"Transcript for ticket #{ticket.id} requested by {format_user(actor)}."
		delivered = []

		log_channel = guild.get_channel(settings.log_channel_id) if settings.log_channel_id else None
		if isinstance(log_channel, discord.TextChannel):
			try:
				await log_channel.send(caption, files=[text_file, html_file])
				delivered.append(log_channel.mention)
			except discord.HTTPException:
				self.bot.log.info("Could not post ticket transcript to log channel %s.", log_channel.id)

		opener = guild.get_member(ticket.opener_id)
		if opener is not None:
			try:
				text_file, html_file, _text = await self.build_transcript_files(guild, channel, ticket)
				await opener.send(caption, files=[text_file, html_file])
				delivered.append("your DMs")
			except discord.HTTPException:
				pass

		return delivered

	async def handle_transcript(self, interaction: discord.Interaction):
		ticket = await self._require_ticket_actor(interaction, "transcript")
		if ticket is None:
			return
		if not isinstance(interaction.channel, discord.TextChannel):
			return await interaction.response.send_message("Transcripts need a text channel.", ephemeral=True)
		await interaction.response.defer(ephemeral=True)
		delivered = await self.deliver_transcript(interaction.guild, interaction.channel, ticket, interaction.user)
		if delivered:
			await interaction.followup.send("Transcript sent to " + " and ".join(delivered) + ".", ephemeral=True)
		else:
			text_file, html_file, _text = await self.build_transcript_files(
				interaction.guild, interaction.channel, ticket
			)
			await interaction.followup.send("Transcript attached.", files=[text_file, html_file], ephemeral=True)

	async def close_ticket_record(self, ticket: TicketRecord, actor_id: int) -> None:
		async with self.bot.postgres.acquire() as con:
			await con.execute(
				"""UPDATE tickets
				   SET status = 'closed', closed_at = $2, closed_by = $3
				   WHERE id = $1;""",
				ticket.id,
				utcnow(),
				int(actor_id),
			)

	async def handle_close(self, interaction: discord.Interaction):
		ticket = await self._require_ticket_actor(interaction, "close")
		if ticket is None:
			return
		if not isinstance(interaction.channel, discord.TextChannel):
			return await interaction.response.send_message("Tickets can only be closed from the ticket channel.", ephemeral=True)

		await interaction.response.defer(ephemeral=True)
		await self.deliver_transcript(interaction.guild, interaction.channel, ticket, interaction.user)
		await self.close_ticket_record(ticket, interaction.user.id)
		await interaction.followup.send(f"Ticket #{ticket.id} closed.", ephemeral=True)
		try:
			await interaction.channel.delete(reason=f"Ticket #{ticket.id} closed by {interaction.user.id}")
		except discord.HTTPException:
			try:
				await interaction.channel.set_permissions(
					interaction.guild.default_role,
					view_channel=False,
					send_messages=False,
				)
			except discord.HTTPException:
				self.bot.log.info("Could not delete or lock ticket channel %s.", interaction.channel.id)

	async def deploy_panel(self, guild: discord.Guild, channel: discord.TextChannel) -> discord.Message:
		settings = await self.settings_for(guild)
		embed = discord.Embed(
			colour=constants.EMBED_COLOUR,
			title="Support tickets",
			description=settings.panel_message,
		)
		message = await channel.send(embed=embed, view=TicketPanelView())
		if self.bot.postgres is not None:
			async with self.bot.postgres.acquire() as con:
				await con.execute(
					"""INSERT INTO ticket_panels (guild_id, channel_id, message_id)
					   VALUES ($1, $2, $3)
					   ON CONFLICT (guild_id, message_id) DO NOTHING;""",
					guild.id,
					channel.id,
					message.id,
				)
		return message

	@commands.Cog.listener()
	async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
		if self.bot.postgres is None:
			return
		async with self.bot.postgres.acquire() as con:
			await con.execute(
				"""UPDATE tickets
				   SET status = 'closed', closed_at = COALESCE(closed_at, $2)
				   WHERE channel_id = $1 AND status = 'open';""",
				channel.id,
				utcnow(),
			)

	@commands.group("ticket", usage="ticket", invoke_without_command=True)
	async def ticket(self, ctx):
		"""Open, claim, close, or deploy support tickets."""

		await ctx.send(
			"Ticket commands: `ticket panel`, `ticket open`, `ticket claim`, `ticket close`, `ticket transcript`."
		)

	@ticket.command("panel", usage="ticket panel [channel]")
	async def ticket_panel(self, ctx, channel: discord.TextChannel | None = None):
		"""Post a persistent Open Ticket button panel."""

		if not await self._member_is_staff(ctx.author):
			return await ctx.error("Only staff can deploy a ticket panel.")
		settings = await self.settings_for(ctx.guild)
		if not settings.enabled:
			return await ctx.error("Tickets are disabled in this server.")
		target = channel or (ctx.guild.get_channel(settings.panel_channel_id) if settings.panel_channel_id else None) or ctx.channel
		if not isinstance(target, discord.TextChannel):
			return await ctx.error("Choose a text channel for the ticket panel.")
		message = await self.deploy_panel(ctx.guild, target)
		await ctx.success(f"Ticket panel posted in {target.mention} (`{message.id}`).")

	@ticket.command("open", usage="ticket open")
	async def ticket_open(self, ctx):
		"""Open a private ticket channel."""

		_channel, message = await self.open_ticket_for(ctx.guild, ctx.author)
		if _channel is None:
			return await ctx.error(message)
		await ctx.success(message)

	@ticket.command("claim", usage="ticket claim")
	async def ticket_claim(self, ctx):
		"""Claim the current ticket as staff."""

		ticket = await self._fetch_ticket(ctx.channel.id)
		if ticket is None or ticket.status != "open":
			return await ctx.error("This channel is not an open ticket.")
		if not await self._member_is_staff(ctx.author):
			return await ctx.error("Only staff can claim tickets.")
		async with self.bot.postgres.acquire() as con:
			await con.execute("UPDATE tickets SET claimed_by = $2 WHERE id = $1;", ticket.id, ctx.author.id)
		await ctx.success(f"You claimed ticket #{ticket.id}.")

	@ticket.command("close", usage="ticket close")
	async def ticket_close(self, ctx):
		"""Close the current ticket after confirmation."""

		ticket = await self._fetch_ticket(ctx.channel.id)
		if ticket is None or ticket.status != "open":
			return await ctx.error("This channel is not an open ticket.")
		staff = await self._member_is_staff(ctx.author)
		if not can_manage_ticket(ctx.author.id, ticket, staff=staff, action="close"):
			return await ctx.error("You cannot close this ticket.")
		await ctx.send(
			f"Close ticket #{ticket.id}? A transcript will be saved first.",
			view=CloseConfirmView(self),
		)

	@ticket.command("transcript", usage="ticket transcript")
	async def ticket_transcript(self, ctx):
		"""Export this ticket's transcript to the log channel and opener DMs."""

		ticket = await self._fetch_ticket(ctx.channel.id)
		if ticket is None:
			return await ctx.error("This channel is not a ticket.")
		staff = await self._member_is_staff(ctx.author)
		if not can_manage_ticket(ctx.author.id, ticket, staff=staff, action="transcript"):
			return await ctx.error("You cannot export this transcript.")
		delivered = await self.deliver_transcript(ctx.guild, ctx.channel, ticket, ctx.author)
		if delivered:
			return await ctx.success("Transcript sent to " + " and ".join(delivered) + ".")
		text_file, html_file, _text = await self.build_transcript_files(ctx.guild, ctx.channel, ticket)
		await ctx.send("Transcript attached.", files=[text_file, html_file])


async def setup(bot):
	await bot.add_cog(Plugin(bot))
