"""Runtime constants loaded from environment variables with safe defaults.

Secrets such as the Discord token belong in the environment or config.yml,
never in source control.
"""

from __future__ import annotations

import logging
import os

import discord

import core.enumerators as enums


def _env_bool(name: str, default: bool) -> bool:
	raw = os.getenv(name)
	if raw is None:
		return default
	return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
	raw = os.getenv(name)
	if raw is None or raw.strip() == "":
		return default
	return int(raw)


def _env_list(name: str) -> list[str]:
	raw = os.getenv(name, "")
	if not raw.strip():
		return []
	return [part.strip() for part in raw.split(",") if part.strip()]


TOKEN: str = os.getenv("DISCORD_TOKEN", "")

OWNER_IDS: list[int] = [int(value) for value in _env_list("OWNER_IDS")]

MESSAGE_CACHE_SIZE: int = _env_int("MESSAGE_CACHE_SIZE", 10000)

PREFIX_DEFAULT: str = os.getenv("BOT_PREFIX", "-")
PREFIX_ALIASES: list[str] = _env_list("BOT_PREFIX_ALIASES")
PREFIX_MENTION: bool = _env_bool("BOT_PREFIX_MENTION", True)

PLUGINS: list[str] = [
	"plugins.postgres",
	"plugins.redis",
	"plugins.access_control",
	"plugins.checks",
	"plugins.errors",
	"plugins.guild_gate",
	"plugins.archive",
	"plugins.auto_mod",
	"plugins.bot_filter",
	"plugins.custom_commands",
	"plugins.help",
	"plugins.gatekeeper",
	"plugins.general",
	"plugins.infractions",
	"plugins.lockdown",
	"plugins.logging",
	"plugins.nickname",
	"plugins.owner",
	"plugins.persistent_roles",
	"plugins.presence",
	"plugins.purge",
	"plugins.reaction_roles",
	"plugins.reminders",
	"plugins.roles_for_badges",
	"plugins.starboard",
	"plugins.stat_counters",
	"plugins.timers",
	"plugins.tickets",
	"plugins.leveling",
	"plugins.ping_mute",
	"plugins.nickname_requests",
	"plugins.info",
	"plugins.fun",
	"plugins.setup",
	"plugins.suggestions",
	"plugins.self_roles",
	"plugins.honeypot",
	"plugins.reports",
	"plugins.bot_logs",
]

CONFIG_PATH: str = os.getenv("CAPTAIN_CONFIG", "config.yml")
CONFIG_FORMAT: int = enums.ConfigFormatterEnum.YAML
CONFIG_ENABLED: bool = _env_bool("CONFIG_ENABLED", True)

LOGGING_LEVEL: int = getattr(logging, os.getenv("LOGGING_LEVEL", "INFO").upper(), enums.LoggingLevelEnum.INFO)
LOGGING_FORMAT: str = "%(asctime)s.%(msecs)03d %(levelname)-8.8s  [%(name)s]: %(message)s"
LOGGING_DATE_FORMAT: str = "%d-%m-%Y %H:%M:%S"
LOGGING_FORMATTER: type[logging.Formatter] = logging.Formatter
LOGGING_NAME: str = "pulse:bot"
LOGGING_FILES: list[str] = [path for path in _env_list("LOGGING_FILES")]
LOGGING_CONSOLE_HANDLER: bool = _env_bool("LOGGING_CONSOLE_HANDLER", True)

PRESENCE_ENABLED: bool = _env_bool("PRESENCE_ENABLED", True)
PRESENCE_STATUS: discord.Status = discord.Status.online
PRESENCE_NAME: str = os.getenv("PRESENCE_NAME", "moderating {guilds} servers")
PRESENCE_TYPE: discord.ActivityType = discord.ActivityType.watching
PRESENCE_URL: str = os.getenv("PRESENCE_URL", "")

SKIP_EXTERNAL_SERVICES: bool = _env_bool("CAPTAIN_SKIP_CONNECT", False)
READY_FILE: str = os.getenv("CAPTAIN_READY_FILE", "/tmp/captain-bot-ready")

EMBED_COLOUR: int = 0x5865F2
