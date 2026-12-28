from discord import Message
from discord.ext import commands

import core.constants as constants

default: str = constants.PREFIX_DEFAULT
aliases: list = list(constants.PREFIX_ALIASES)
mention: bool = constants.PREFIX_MENTION


def all_prefixes(bot: commands.Bot) -> list:
	"""Return every prefix that can invoke a command."""

	prefixes = [default, *aliases]
	if mention and bot.user is not None:
		prefixes.append(bot.user.mention)
	return prefixes


def processor(bot: commands.Bot, msg: Message):
	"""Resolve command prefixes for discord.py."""

	prefixes = [default, *aliases]
	if mention:
		return commands.when_mentioned_or(*prefixes)(bot, msg)
	return prefixes
