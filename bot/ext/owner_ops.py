"""Pure helpers for owner/global-admin bot operations."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable

PROTECTED_PLUGINS = {
	"plugins.postgres",
	"plugins.redis",
	"plugins.checks",
	"plugins.errors",
	"plugins.owner",
}

ACTIVITY_TYPES = {
	"watching": "watching",
	"playing": "playing",
	"listening": "listening",
	"competing": "competing",
	"clear": "clear",
}


def resolve_plugin_name(raw: str) -> str:
	name = (raw or "").strip()
	if not name:
		raise ValueError("Plugin name is required.")
	if name.startswith("plugins."):
		return name
	return f"plugins.{name}"


def can_unload_plugin(name: str) -> bool:
	return resolve_plugin_name(name) not in PROTECTED_PLUGINS


def parse_activity(kind: str, text: str | None = None) -> dict:
	normalized = (kind or "").strip().lower()
	if normalized not in ACTIVITY_TYPES:
		raise ValueError("Activity must be watching, playing, listening, competing, or clear.")
	if normalized == "clear":
		return {"type": "clear", "name": None}
	label = (text or "").strip()
	if not label:
		raise ValueError("Activity text is required unless clearing presence.")
	return {"type": normalized, "name": label}


def format_uptime(started_at: datetime | None, now: datetime | None = None) -> str:
	if started_at is None:
		return "unknown"
	current = now or datetime.now(timezone.utc).replace(tzinfo=None)
	delta = current - started_at
	if delta < timedelta(0):
		delta = timedelta(0)
	seconds = int(delta.total_seconds())
	days, seconds = divmod(seconds, 86400)
	hours, seconds = divmod(seconds, 3600)
	minutes, seconds = divmod(seconds, 60)
	parts = []
	if days:
		parts.append(f"{days}d")
	if hours or days:
		parts.append(f"{hours}h")
	if minutes or hours or days:
		parts.append(f"{minutes}m")
	parts.append(f"{seconds}s")
	return " ".join(parts)


def paginate_guilds(guilds: Iterable[dict], page_size: int = 10) -> list[list[dict]]:
	items = list(guilds)
	if not items:
		return []
	size = max(1, int(page_size))
	return [items[index:index + size] for index in range(0, len(items), size)]


def format_guild_line(guild: dict) -> str:
	return f"`{guild['id']}` **{guild['name']}** — {guild.get('member_count', 0)} members"


def health_label(ok: bool | None) -> str:
	if ok is True:
		return "ok"
	if ok is False:
		return "unavailable"
	return "not connected"
