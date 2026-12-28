"""Fun commands: 8ball, coinflip, roll, choose, rps, rate, poll."""

from __future__ import annotations

import hashlib
import random
import re

import discord
from discord.ext import commands

import core.constants as constants
from ext.state import access_control


EIGHT_BALL_ANSWERS = (
	# Positive
	("It is certain.", "positive"),
	("It is decidedly so.", "positive"),
	("Without a doubt.", "positive"),
	("Yes, definitely.", "positive"),
	("You may rely on it.", "positive"),
	("As I see it, yes.", "positive"),
	("Most likely.", "positive"),
	("Outlook good.", "positive"),
	("Yes.", "positive"),
	("Signs point to yes.", "positive"),
	# Neutral
	("Reply hazy, try again.", "neutral"),
	("Ask again later.", "neutral"),
	("Better not tell you now.", "neutral"),
	("Cannot predict now.", "neutral"),
	("Concentrate and ask again.", "neutral"),
	# Negative
	("Don't count on it.", "negative"),
	("My reply is no.", "negative"),
	("My sources say no.", "negative"),
	("Outlook not so good.", "negative"),
	("Very doubtful.", "negative"),
)

EIGHT_BALL_COLOURS = {
	"positive": discord.Colour.green(),
	"neutral": constants.EMBED_COLOUR,
	"negative": discord.Colour.red(),
}

MAX_DICE = 20
MAX_SIDES = 10000
MAX_QUESTION = 240
MAX_OPTION = 80
MIN_POLL_OPTIONS = 2
MAX_POLL_OPTIONS = 10

NUMBER_EMOJIS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟")
YES_EMOJI = "👍"
NO_EMOJI = "👎"

ROLL_RE = re.compile(r"^(\d*)d(\d+)$|^(\d+)$", re.IGNORECASE)

RPS_CHOICES = ("rock", "paper", "scissors")
RPS_ALIASES = {
	"r": "rock", "rock": "rock",
	"p": "paper", "paper": "paper",
	"s": "scissors", "scissors": "scissors", "scissor": "scissors",
}
RPS_EMOJI = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
RPS_BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}

RATE_COMMENTS = (
	(0, "Absolutely not."),
	(2, "Rough."),
	(4, "Could be worse... maybe."),
	(6, "Pretty decent."),
	(8, "Really good!"),
	(10, "Perfect. No notes."),
)


class FunInputError(Exception):
	"""Friendly, user-facing input problem."""


def parse_roll(spec: str | None) -> tuple[int, int]:
	"""Parse 'd20', '2d6', '100', or None (1d6) into (count, sides)."""

	if spec is None or not spec.strip():
		return 1, 6

	cleaned = spec.strip().lower().replace(" ", "")
	match = ROLL_RE.match(cleaned)
	if not match:
		raise FunInputError("I couldn't read that roll. Try something like `d20`, `2d6`, or `100`.")

	if match.group(3) is not None:
		count, sides = 1, int(match.group(3))
	else:
		count = int(match.group(1)) if match.group(1) else 1
		sides = int(match.group(2))

	if count < 1:
		raise FunInputError("You need to roll at least 1 die.")
	if count > MAX_DICE:
		raise FunInputError(f"You can roll at most {MAX_DICE} dice at once.")
	if sides < 2:
		raise FunInputError("Dice need at least 2 sides.")
	if sides > MAX_SIDES:
		raise FunInputError(f"Dice can have at most {MAX_SIDES} sides.")
	return count, sides


def split_options(text: str) -> list[str]:
	separator = "|" if "|" in text else ","
	return [part.strip() for part in text.split(separator) if part.strip()]


def parse_poll(spec: str) -> tuple[str, list[str] | None]:
	"""Return (question, options). options is None for a Yes/No poll."""

	spec = (spec or "").strip()
	if not spec:
		raise FunInputError("Give me a question to poll.")

	if "|" not in spec:
		return spec, None

	parts = [part.strip() for part in spec.split("|")]
	question = parts[0]
	options = [part for part in parts[1:] if part]
	if not question:
		raise FunInputError("Give me a question before the first `|`.")
	if len(options) < MIN_POLL_OPTIONS:
		raise FunInputError(f"A multiple-choice poll needs at least {MIN_POLL_OPTIONS} options, separated by `|`.")
	if len(options) > MAX_POLL_OPTIONS:
		raise FunInputError(f"A poll can have at most {MAX_POLL_OPTIONS} options.")
	return question, options


def normalize_rps(choice: str) -> str | None:
	return RPS_ALIASES.get((choice or "").strip().lower())


def rps_result(player: str, bot_choice: str) -> str:
	if player == bot_choice:
		return "tie"
	return "win" if RPS_BEATS[player] == bot_choice else "lose"


def rate_value(thing: str) -> float:
	"""Deterministic 0.0-10.0 rating (one decimal) for a given thing."""

	key = " ".join((thing or "").lower().split())
	digest = hashlib.sha256(key.encode("utf-8")).digest()
	return (int.from_bytes(digest[:4], "big") % 101) / 10


def rate_comment(value: float) -> str:
	comment = RATE_COMMENTS[0][1]
	for threshold, text in RATE_COMMENTS:
		if value >= threshold:
			comment = text
	return comment


def clip(text: str, limit: int) -> str:
	text = (text or "").strip()
	return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class Plugin(commands.Cog, name="Fun"):
	"""Light-hearted commands like 8ball, dice rolls, and polls."""

	def __init__(self, bot):
		self.bot = bot

	async def _fail(self, ctx, message):
		error = getattr(ctx, "error", None)
		if error is not None:
			return await error(message)
		return await ctx.send(f"🚫 {message}")

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("8ball", usage="8ball <question>", aliases=["eightball", "magic8ball"])
	async def eightball(self, ctx, *, question: str):
		"""Ask the Magic 8-Ball a question."""

		answer, mood = random.choice(EIGHT_BALL_ANSWERS)
		embed = discord.Embed(colour=EIGHT_BALL_COLOURS[mood], title="🎱 Magic 8-Ball")
		embed.add_field(name="Question", value=clip(question, MAX_QUESTION) or "?", inline=False)
		embed.add_field(name="Answer", value=answer, inline=False)
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("coinflip", usage="coinflip", aliases=["flip", "coin"])
	async def coinflip(self, ctx):
		"""Flip a coin: Heads or Tails."""

		result = random.choice(("Heads", "Tails"))
		embed = discord.Embed(colour=constants.EMBED_COLOUR, title="🪙 Coin flip", description=f"It's **{result}**!")
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("roll", usage="roll [dice]", aliases=["dice"])
	async def roll(self, ctx, *, spec: str = None):
		"""Roll dice, e.g. `d20`, `2d6`, or `100`. Defaults to 1d6."""

		try:
			count, sides = parse_roll(spec)
		except FunInputError as exc:
			return await self._fail(ctx, str(exc))

		rolls = [random.randint(1, sides) for _ in range(count)]
		embed = discord.Embed(colour=constants.EMBED_COLOUR, title=f"🎲 Rolling {count}d{sides}")
		if count == 1:
			embed.description = f"You rolled **{rolls[0]}**."
		else:
			detail = clip(" + ".join(str(r) for r in rolls), 900)
			embed.description = f"{detail}\nTotal: **{sum(rolls)}**"
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("choose", usage="choose <option> | <option> [| ...]", aliases=["pick"])
	async def choose(self, ctx, *, options: str):
		"""Pick one option at random. Separate options with `|` (or `,`)."""

		choices = split_options(options)
		if len(choices) < 2:
			return await self._fail(ctx, "Give me at least 2 options, separated by `|` (or `,`).")

		picked = random.choice(choices)
		embed = discord.Embed(colour=constants.EMBED_COLOUR, title="🤔 I choose...", description=f"**{clip(picked, 1000)}**")
		embed.set_footer(text=f"{len(choices)} options")
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("rps", usage="rps <rock|paper|scissors>")
	async def rps(self, ctx, *, choice: str):
		"""Play Rock, Paper, Scissors against Pulse."""

		player = normalize_rps(choice)
		if player is None:
			return await self._fail(ctx, "Choose `rock`, `paper`, or `scissors`.")

		bot_choice = random.choice(RPS_CHOICES)
		outcome = rps_result(player, bot_choice)
		if outcome == "win":
			text, colour = "You win! 🎉", discord.Colour.green()
		elif outcome == "lose":
			text, colour = "I win! 😎", discord.Colour.red()
		else:
			text, colour = "It's a tie!", constants.EMBED_COLOUR

		embed = discord.Embed(colour=colour, title="Rock, Paper, Scissors")
		embed.add_field(name="You", value=f"{RPS_EMOJI[player]} {player.title()}", inline=True)
		embed.add_field(name="Pulse", value=f"{RPS_EMOJI[bot_choice]} {bot_choice.title()}", inline=True)
		embed.add_field(name="Result", value=text, inline=False)
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("rate", usage="rate <thing>")
	async def rate(self, ctx, *, thing: str):
		"""Rate something out of 10."""

		value = rate_value(thing)
		shown = f"{value:.1f}".rstrip("0").rstrip(".")
		filled = round(value)
		bar = "█" * filled + "░" * (10 - filled)
		embed = discord.Embed(
			colour=constants.EMBED_COLOUR,
			title="⭐ Rating",
			description=f"I'd rate **{clip(thing, 200)}** a **{shown}/10**.\n`{bar}`\n{rate_comment(value)}",
		)
		await ctx.send(embed=embed)

	@access_control.require(access_control.Level.DEFAULT)
	@commands.command("poll", usage="poll <question> [| option | option ...]")
	@commands.guild_only()
	async def poll(self, ctx, *, spec: str):
		"""Start a Yes/No poll, or a multiple-choice poll with `|` separated options."""

		try:
			question, options = parse_poll(spec)
		except FunInputError as exc:
			return await self._fail(ctx, str(exc))

		embed = discord.Embed(colour=constants.EMBED_COLOUR, title=f"📊 {clip(question, 240)}")
		if options is None:
			embed.description = f"{YES_EMOJI} Yes\n{NO_EMOJI} No"
			emojis = (YES_EMOJI, NO_EMOJI)
		else:
			embed.description = "\n".join(
				f"{NUMBER_EMOJIS[i]} {clip(option, MAX_OPTION)}" for i, option in enumerate(options)
			)
			emojis = NUMBER_EMOJIS[: len(options)]
		embed.set_footer(text=f"Poll by {ctx.author.display_name}")

		message = await ctx.send(embed=embed)
		try:
			for emoji in emojis:
				await message.add_reaction(emoji)
		except discord.HTTPException:
			await self._fail(ctx, "I couldn't add the poll reactions. Check my Add Reactions permission.")


async def setup(bot):
	await bot.add_cog(Plugin(bot))
