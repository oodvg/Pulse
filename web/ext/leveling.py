"""Guild leveling settings and leaderboard queries for the dashboard."""

from __future__ import annotations

from ext.tickets import load_guild_document, save_guild_document

DEFAULT_XP_MIN = 15
DEFAULT_XP_MAX = 25
DEFAULT_COOLDOWN = 60


def _as_bool(value, default=False):
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value, default):
	if value is None or str(value).strip() == "":
		return default
	return int(value)


def _as_id_list(value):
	if value is None or value == "":
		return []
	if isinstance(value, (list, tuple)):
		return [int(item) for item in value if str(item).strip()]
	return [int(part.strip()) for part in str(value).split(",") if part.strip()]


def parse_role_rewards(value):
	if not value:
		return {}
	if isinstance(value, dict):
		return {str(int(level)): int(role_id) for level, role_id in value.items() if str(role_id).strip()}
	rewards = {}
	for chunk in str(value).replace("\n", ",").split(","):
		if ":" not in chunk:
			continue
		level, role_id = chunk.split(":", 1)
		if level.strip() and role_id.strip():
			rewards[str(int(level.strip()))] = int(role_id.strip())
	return rewards


def normalize_leveling_settings(raw: dict | None) -> dict:
	raw = raw or {}
	xp_min = max(0, _as_int(raw.get("xp_min"), DEFAULT_XP_MIN))
	xp_max = max(xp_min, _as_int(raw.get("xp_max"), DEFAULT_XP_MAX))
	announce = raw.get("announce_channel", "current")
	if announce in (None, "", "none"):
		announce_channel = "none"
	elif str(announce).strip().lower() in {"current", "here"}:
		announce_channel = "current"
	else:
		announce_channel = str(int(announce))
	return {
		"enabled": _as_bool(raw.get("enabled"), False),
		"xp_min": xp_min,
		"xp_max": xp_max,
		"cooldown": max(0, _as_int(raw.get("cooldown", raw.get("cooldown_seconds")), DEFAULT_COOLDOWN)),
		"ignored_channels": _as_id_list(raw.get("ignored_channels")),
		"ignored_roles": _as_id_list(raw.get("ignored_roles")),
		"announce_channel": announce_channel,
		"role_rewards": parse_role_rewards(raw.get("role_rewards")),
	}


def load_leveling_settings(db, guild_id) -> dict:
	document = load_guild_document(db, guild_id)
	return normalize_leveling_settings(document.get("leveling"))


def save_leveling_settings(db, guild_id, settings: dict) -> dict:
	document = load_guild_document(db, guild_id)
	normalized = normalize_leveling_settings(settings)
	document["leveling"] = normalized
	save_guild_document(db, guild_id, document)
	return normalized


def list_leaderboard(db, guild_id, limit: int = 50) -> list[tuple]:
	if db is None:
		return []
	with db.cursor() as con:
		con.execute(
			"""SELECT user_id, xp, level, last_xp_at
			   FROM guild_xp
			   WHERE guild_id = %s
			   ORDER BY xp DESC, user_id ASC
			   LIMIT %s;""",
			(int(guild_id), int(limit)),
		)
		return con.fetchall()
