"""Guild ticket settings stored inside the existing YAML config document."""

from __future__ import annotations

from yaml import safe_dump, safe_load

DEFAULT_WELCOME = "Thanks for opening a ticket. Support will be with you shortly."
DEFAULT_PANEL_MESSAGE = "Need help? Click the button below to open a private ticket."


def _as_bool(value, default=False):
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_optional_int(value):
	if value is None or str(value).strip() == "":
		return None
	return int(value)


def _as_id_list(value):
	if value is None or value == "":
		return []
	if isinstance(value, (list, tuple)):
		return [int(item) for item in value if str(item).strip()]
	return [int(part.strip()) for part in str(value).split(",") if part.strip()]


def normalize_ticket_settings(raw: dict | None) -> dict:
	raw = raw or {}
	limit = raw.get("max_open_per_user", 1) or 1
	return {
		"enabled": _as_bool(raw.get("enabled"), False),
		"category": _as_optional_int(raw.get("category")),
		"staff_roles": _as_id_list(raw.get("staff_roles", raw.get("staff_role"))),
		"log_channel": _as_optional_int(raw.get("log_channel")),
		"panel_channel": _as_optional_int(raw.get("panel_channel")),
		"welcome_message": str(raw.get("welcome_message") or DEFAULT_WELCOME),
		"panel_message": str(raw.get("panel_message") or DEFAULT_PANEL_MESSAGE),
		"max_open_per_user": max(1, int(limit)),
	}


def load_guild_document(db, guild_id) -> dict:
	if db is None:
		return {}
	with db.cursor() as con:
		con.execute("SELECT config FROM guild_configs WHERE id = %s;", (int(guild_id),))
		row = con.fetchone()
	if row is None or not row[0]:
		return {}
	return safe_load(row[0]) or {}


def save_guild_document(db, guild_id, document: dict) -> None:
	text = safe_dump(document, sort_keys=False, default_flow_style=False)
	with db.cursor() as con:
		con.execute(
			"""INSERT INTO guild_configs (id, config)
			   VALUES (%s, %s)
			   ON CONFLICT (id) DO UPDATE SET config = EXCLUDED.config;""",
			(int(guild_id), text),
		)


def load_ticket_settings(db, guild_id) -> dict:
	document = load_guild_document(db, guild_id)
	return normalize_ticket_settings(document.get("tickets"))


def save_ticket_settings(db, guild_id, settings: dict) -> dict:
	document = load_guild_document(db, guild_id)
	normalized = normalize_ticket_settings(settings)
	document["tickets"] = normalized
	save_guild_document(db, guild_id, document)
	return normalized


def list_open_tickets(db, guild_id) -> list[tuple]:
	if db is None:
		return []
	with db.cursor() as con:
		con.execute(
			"""SELECT id, channel_id, opener_id, claimed_by, created_at
			   FROM tickets
			   WHERE guild_id = %s AND status = 'open'
			   ORDER BY id DESC;""",
			(int(guild_id),),
		)
		return con.fetchall()
