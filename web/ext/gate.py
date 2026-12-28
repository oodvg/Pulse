"""Guild whitelist and gate-mode storage for the dashboard and manage.py."""

from __future__ import annotations

import os

GATE_MODES = ("whitelist", "member_count", "open")
DEFAULT_GATE_MODE = "whitelist"


def normalize_gate_mode(value, *, enforce_member_gate=None) -> str:
	if value is not None and str(value).strip():
		mode = str(value).strip().lower().replace("-", "_")
		if mode in {"members", "membercount"}:
			mode = "member_count"
		if mode in GATE_MODES:
			return mode
		return DEFAULT_GATE_MODE
	if enforce_member_gate is False:
		return "open"
	return DEFAULT_GATE_MODE


def configured_gate_mode(settings: dict | None = None) -> str:
	if os.getenv("GATE_MODE"):
		return normalize_gate_mode(os.environ["GATE_MODE"])
	source = settings or {}
	gate = source.get("semi_public") or source
	enforce = gate.get("enforce_member_gate") if isinstance(gate, dict) else None
	if isinstance(enforce, str):
		enforce = enforce.strip().lower() in {"1", "true", "yes", "on"}
	mode = gate.get("gate_mode") if isinstance(gate, dict) else None
	return normalize_gate_mode(mode, enforce_member_gate=enforce if mode in (None, "") else None)


def configured_allowlist(settings: dict | None = None) -> list[int]:
	raw = os.getenv("GUILD_ALLOWLIST")
	if raw is None and settings:
		gate = settings.get("semi_public") or {}
		raw = gate.get("guild_allowlist") if isinstance(gate, dict) else None
	if raw is None or raw == "":
		return []
	if isinstance(raw, str):
		return [int(part.strip()) for part in raw.split(",") if part.strip()]
	return [int(item) for item in raw]


def list_whitelisted_guilds(db) -> list[int]:
	if db is None:
		return []
	with db.cursor() as con:
		con.execute("SELECT guild_id FROM guild_gate_allowlist ORDER BY guild_id;")
		return [int(row[0]) for row in con.fetchall()]


def whitelist_guild(db, guild_id: int, added_by: int | None = None) -> None:
	with db.cursor() as con:
		con.execute(
			"""INSERT INTO guild_gate_allowlist (guild_id, added_by)
			   VALUES (%s, %s)
			   ON CONFLICT (guild_id) DO NOTHING;""",
			(int(guild_id), added_by),
		)


def unwhitelist_guild(db, guild_id: int) -> bool:
	with db.cursor() as con:
		con.execute("DELETE FROM guild_gate_allowlist WHERE guild_id = %s;", (int(guild_id),))
		return con.rowcount > 0


def stored_gate_mode(db) -> str | None:
	if db is None:
		return None
	with db.cursor() as con:
		con.execute("SELECT value FROM guild_gate_settings WHERE key = 'gate_mode';")
		row = con.fetchone()
	if not row:
		return None
	return normalize_gate_mode(row[0])


def set_gate_mode(db, mode: str) -> str:
	raw = str(mode).strip().lower().replace("-", "_")
	if raw not in {*GATE_MODES, "members", "membercount"}:
		raise ValueError("Gate mode must be whitelist, member_count, or open.")
	normalized = normalize_gate_mode(raw)
	with db.cursor() as con:
		con.execute(
			"""INSERT INTO guild_gate_settings (key, value)
			   VALUES ('gate_mode', %s)
			   ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;""",
			(normalized,),
		)
	return normalized


def effective_gate_mode(db, settings: dict | None = None) -> str:
	return stored_gate_mode(db) or configured_gate_mode(settings)


def gate_snapshot(db, settings: dict | None = None) -> dict:
	database_ids = list_whitelisted_guilds(db)
	config_ids = configured_allowlist(settings)
	return {
		"mode": effective_gate_mode(db, settings),
		"configured_mode": configured_gate_mode(settings),
		"database_allowlist": database_ids,
		"config_allowlist": config_ids,
		"effective_allowlist": sorted(set(database_ids) | set(config_ids)),
	}
