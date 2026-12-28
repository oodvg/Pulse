"""Pure XP and leveling helpers used by the bot, dashboard, and tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable


DEFAULT_XP_MIN = 15
DEFAULT_XP_MAX = 25
DEFAULT_COOLDOWN = 60


def _as_bool(value, default: bool = False) -> bool:
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value, default: int) -> int:
	if value is None or value == "":
		return default
	return int(value)


def _as_id_list(value) -> list[int]:
	if value is None or value == "":
		return []
	if isinstance(value, (list, tuple, set)):
		return [int(item) for item in value if item not in (None, "")]
	return [int(part.strip()) for part in str(value).split(",") if part.strip()]


def parse_role_rewards(value) -> dict[int, int]:
	if not value:
		return {}
	if isinstance(value, dict):
		return {int(level): int(role_id) for level, role_id in value.items() if str(role_id).strip()}
	rewards = {}
	for chunk in str(value).replace("\n", ",").split(","):
		if ":" not in chunk:
			continue
		level, role_id = chunk.split(":", 1)
		if level.strip() and role_id.strip():
			rewards[int(level.strip())] = int(role_id.strip())
	return rewards


def format_role_rewards(rewards: dict[int, int] | None) -> str:
	if not rewards:
		return ""
	return ", ".join(f"{level}:{role_id}" for level, role_id in sorted(rewards.items()))


@dataclass(frozen=True)
class LevelingSettings:
	enabled: bool = False
	xp_min: int = DEFAULT_XP_MIN
	xp_max: int = DEFAULT_XP_MAX
	cooldown: int = DEFAULT_COOLDOWN
	ignored_channels: tuple[int, ...] = ()
	ignored_roles: tuple[int, ...] = ()
	announce_mode: str = "current"
	announce_channel_id: int | None = None
	role_rewards: tuple[tuple[int, int], ...] = ()

	@classmethod
	def from_mapping(cls, raw: dict | None) -> "LevelingSettings":
		raw = raw or {}
		xp_min = max(0, _as_int(raw.get("xp_min"), DEFAULT_XP_MIN))
		xp_max = max(xp_min, _as_int(raw.get("xp_max"), DEFAULT_XP_MAX))
		announce = raw.get("announce_channel", raw.get("announce_mode", "current"))
		announce_channel_id = None
		announce_mode = "current"
		if announce in (None, "", "none", False):
			announce_mode = "none"
		elif str(announce).strip().lower() in {"current", "here"}:
			announce_mode = "current"
		else:
			announce_mode = "channel"
			announce_channel_id = int(announce)
		rewards = parse_role_rewards(raw.get("role_rewards"))
		return cls(
			enabled=_as_bool(raw.get("enabled"), False),
			xp_min=xp_min,
			xp_max=xp_max,
			cooldown=max(0, _as_int(raw.get("cooldown", raw.get("cooldown_seconds")), DEFAULT_COOLDOWN)),
			ignored_channels=tuple(_as_id_list(raw.get("ignored_channels"))),
			ignored_roles=tuple(_as_id_list(raw.get("ignored_roles"))),
			announce_mode=announce_mode,
			announce_channel_id=announce_channel_id,
			role_rewards=tuple(sorted(rewards.items())),
		)

	def to_mapping(self) -> dict:
		announce: str | int | None
		if self.announce_mode == "none":
			announce = "none"
		elif self.announce_mode == "channel":
			announce = self.announce_channel_id
		else:
			announce = "current"
		return {
			"enabled": self.enabled,
			"xp_min": self.xp_min,
			"xp_max": self.xp_max,
			"cooldown": self.cooldown,
			"ignored_channels": list(self.ignored_channels),
			"ignored_roles": list(self.ignored_roles),
			"announce_channel": announce,
			"role_rewards": {str(level): role_id for level, role_id in self.role_rewards},
		}

	def rewards_for_level(self, level: int) -> list[int]:
		return [role_id for reward_level, role_id in self.role_rewards if reward_level <= int(level)]


def xp_to_next_level(level: int) -> int:
	level = max(0, int(level))
	return 5 * (level ** 2) + 50 * level + 100


def total_xp_for_level(level: int) -> int:
	return sum(xp_to_next_level(current) for current in range(max(0, int(level))))


def level_from_xp(xp: int) -> int:
	remaining = max(0, int(xp))
	level = 0
	while remaining >= xp_to_next_level(level):
		remaining -= xp_to_next_level(level)
		level += 1
		if level > 1000:
			break
	return level


def progress_in_level(xp: int) -> tuple[int, int, int]:
	level = level_from_xp(xp)
	current = max(0, int(xp) - total_xp_for_level(level))
	needed = xp_to_next_level(level)
	return level, current, needed


def progress_bar(current: int, needed: int, width: int = 10) -> str:
	if needed <= 0:
		filled = width
	else:
		filled = max(0, min(width, round((current / needed) * width)))
	return "▰" * filled + "▱" * (width - filled)


def cooldown_ready(last_xp_at: datetime | None, cooldown: int, now: datetime | None = None) -> bool:
	if last_xp_at is None or cooldown <= 0:
		return True
	current = now or datetime.now(timezone.utc).replace(tzinfo=None)
	return current - last_xp_at >= timedelta(seconds=int(cooldown))


def should_award_xp(
	*,
	enabled: bool,
	author_is_bot: bool,
	channel_id: int | None,
	role_ids: Iterable[int],
	settings: LevelingSettings,
	last_xp_at: datetime | None,
	now: datetime | None = None,
) -> bool:
	if not enabled or not settings.enabled or author_is_bot:
		return False
	if channel_id is not None and int(channel_id) in settings.ignored_channels:
		return False
	if set(int(role_id) for role_id in role_ids) & set(settings.ignored_roles):
		return False
	return cooldown_ready(last_xp_at, settings.cooldown, now)


def rank_position(entries: list[tuple[int, int]], user_id: int) -> int | None:
	ordered = sorted(entries, key=lambda item: (-int(item[1]), int(item[0])))
	for index, (entry_user_id, _xp) in enumerate(ordered, start=1):
		if int(entry_user_id) == int(user_id):
			return index
	return None
