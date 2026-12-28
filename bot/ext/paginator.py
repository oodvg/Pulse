"""Button-based paginator used by help and reminder menus."""

from __future__ import annotations

import discord
from discord.ext import commands


class PaginatorView(discord.ui.View):
	def __init__(self, pages: list[discord.Embed], *, author_id: int, timeout: float = 120):
		super().__init__(timeout=timeout)
		self.pages = pages
		self.author_id = author_id
		self.index = 0
		self._sync_buttons()

	def _sync_buttons(self) -> None:
		self.previous_page.disabled = self.index <= 0
		self.next_page.disabled = self.index >= len(self.pages) - 1

	async def interaction_check(self, interaction: discord.Interaction) -> bool:
		if interaction.user.id != self.author_id:
			await interaction.response.send_message("Only the command author can change pages.", ephemeral=True)
			return False
		return True

	@discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
	async def previous_page(self, interaction: discord.Interaction, button: discord.ui.Button):
		self.index = max(0, self.index - 1)
		self._sync_buttons()
		await interaction.response.edit_message(embed=self.pages[self.index], view=self)

	@discord.ui.button(label="Next", style=discord.ButtonStyle.primary)
	async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
		self.index = min(len(self.pages) - 1, self.index + 1)
		self._sync_buttons()
		await interaction.response.edit_message(embed=self.pages[self.index], view=self)

	@discord.ui.button(label="Close", style=discord.ButtonStyle.danger)
	async def close_page(self, interaction: discord.Interaction, button: discord.ui.Button):
		await interaction.response.edit_message(view=None)
		self.stop()


async def send_paginator(ctx: commands.Context, pages: list[discord.Embed]) -> discord.Message:
	if not pages:
		return await ctx.send("Nothing to display.")
	if len(pages) == 1:
		return await ctx.send(embed=pages[0])
	view = PaginatorView(pages, author_id=ctx.author.id)
	return await ctx.send(embed=pages[0], view=view)
