from datetime import datetime, timezone
from random import choice
from re import finditer
from string import ascii_lowercase, ascii_uppercase, digits

import core.prefix as prefix


def utcnow() -> datetime:
	"""Return a naive UTC timestamp for existing TIMESTAMP columns."""

	return datetime.now(timezone.utc).replace(tzinfo=None)


def naive_utc(value: datetime | None) -> datetime | None:
	"""Convert aware datetimes to naive UTC for arithmetic with utcnow()."""

	if value is None:
		return None
	if value.tzinfo is not None:
		return value.astimezone(timezone.utc).replace(tzinfo=None)
	return value


def format_user(user) -> str:
	"""Format a Discord user for modern handles and legacy discriminators."""

	discriminator = getattr(user, "discriminator", None)
	if discriminator and discriminator != "0":
		return f"{user.name}#{discriminator}"
	return getattr(user, "global_name", None) or user.name


def dedent(text):
	"""Remove leading whitespace from each line in a string."""

	return "\n".join(line.lstrip() for line in text.split("\n"))


def first(iterable, condition):
	"""Return the first item matching a condition, or None."""

	try:
		return next(item for item in iterable if condition(item))
	except StopIteration:
		return None


def human_list(values):
	"""Return a grammatically correct English list."""

	if len(values) == 1:
		return values[0]

	return ", ".join(values[:-1]) + f" and {values[-1]}"


def time_since(seconds=None, since=None, pretty=True, granularity=8, skip_empty=True, ms=False):
	"""Calculate a duration in each unit of time."""

	result = []
	if since is not None:
		if since.tzinfo is not None:
			since = since.replace(tzinfo=None)
		seconds = (utcnow() - since).total_seconds()
	elif seconds is None:
		seconds = 0

	for name, count in (
		("years", 60 ** 2 * 24 * 365),
		("months", 60 ** 2 * 24 * 30),
		("weeks", 60 ** 2 * 24 * 7),
		("days", 60 ** 2 * 24),
		("hours", 60 ** 2),
		("minutes", 60),
		("seconds", 1),
		("milliseconds", 1 / 1000),
	):
		if name == "milliseconds" and not ms:
			continue

		value = seconds // count

		if skip_empty and value == 0:
			continue

		seconds -= value * count

		if value == 1 and pretty:
			name = name.rstrip("s")

		result.append((round(value), name))

	if pretty:
		if not result:
			return "0 seconds"
		return human_list([f"{value} {name}" for value, name in result[:granularity]])

	return {name: value for value, name in result[:granularity]}


def ordinal_indicator(num):
	"""Append the ordinal indicator to a number."""

	return "%d%s" % (num, "tsnrhtdd"[(num // 10 % 10 != 1) * (num % 10 < 4) * num % 10 :: 4])


def shorten(text, length, add="..."):
	"""Shorten text if it is longer than the given length."""

	if text is None:
		return ""

	shortened = text[: length - len(add)]

	if shortened != text:
		return shortened + add

	return shortened


def gen_jump_url(message_id, channel_id, guild_id=None):
	"""Generate a jump URL for a message."""

	base = "https://discord.com/channels/"

	if guild_id:
		return base + f"{guild_id}/{channel_id}/{message_id}"

	return base + f"@me/{channel_id}/{message_id}"


def spacer(text, times, char="\u2000"):
	"""Prepend a specified number of characters to text."""

	return char * times + text


def identifier(fmt):
	"""Generate a new identifier with a given format."""

	symbols = r"!\"£$%^&*()-=[]{};'#:@~,./<>?`¬|"

	digit_codes = [code.start() for code in finditer("%d", fmt)]
	letter_codes = [code.start() for code in finditer("%a", fmt)]
	letter_digit_codes = [code.start() for code in finditer("%A", fmt)]
	lower_codes = [code.start() for code in finditer("%l", fmt)]
	upper_codes = [code.start() for code in finditer("%L", fmt)]
	symbol_codes = [code.start() for code in finditer("%s", fmt)]
	random_codes = [code.start() for code in finditer("%r", fmt)]

	result = list(fmt)
	for code in digit_codes:
		result[code] = choice(digits)
		result[code + 1] = ""

	for code in letter_codes:
		result[code] = choice(ascii_lowercase + ascii_uppercase)
		result[code + 1] = ""

	for code in letter_digit_codes:
		result[code] = choice(digits + ascii_lowercase + ascii_uppercase)
		result[code + 1] = ""

	for code in lower_codes:
		result[code] = choice(ascii_lowercase)
		result[code + 1] = ""

	for code in upper_codes:
		result[code] = choice(ascii_uppercase)
		result[code + 1] = ""

	for code in symbol_codes:
		result[code] = choice(symbols)
		result[code + 1] = ""

	for code in random_codes:
		result[code] = choice(symbols + ascii_lowercase + ascii_uppercase + digits)
		result[code + 1] = ""

	return "".join(result)


def bytes_4_humans(count):
	if 1024 > count >= 1:
		return f"{round(count, 2)} B"

	if 1024 > count / 1024 >= 1:
		return f"{round(count / 1024, 2)} KB"

	if 1024 > count / 1024 ** 2 >= 1:
		return f"{round(count / 1024 ** 2, 2)} MB"

	if 1024 > count / 1024 ** 3 >= 1:
		return f"{round(count / 1024 ** 3, 2)} GB"

	if 1024 > count / 1024 ** 4 >= 1:
		return f"{round(count / 1024 ** 4, 2)} TB"

	return f"{round(count / 1024 ** 5, 2)} PB"


def clean_user(guild, user_id):
	member = guild.get_member(user_id)

	if member is not None:
		return member

	return user_id


def fmt_prefix(command):
	return prefix.default + command
