"""Load bot configuration from YAML and overlay environment variables."""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import Any

from yaml import safe_load

import core.constants as constants
import core.enumerators as enums


DEFAULT_ACTIONS = {
	"base": "[`{at}`] {emoji} | {text}",
	"dm_fail_base": "[`{at}`] ❓ | I couldn't notify {target} (`{target.id}`) about their {infraction}.",
	"time_format": "%H:%M:%S",
}


def _as_bool(value: Any, default: bool) -> bool:
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: Any, default: int) -> int:
	if value is None or value == "":
		return default
	return int(value)


def _as_id_list(value: Any) -> list[int]:
	if value is None:
		return []
	if isinstance(value, str):
		parts = [part.strip() for part in value.split(",") if part.strip()]
		return [int(part) for part in parts]
	return [int(item) for item in value]


def _load_file(path: str) -> dict[str, Any]:
	config_path = Path(path)
	if not config_path.is_file():
		return {}

	if constants.CONFIG_FORMAT == enums.ConfigFormatterEnum.JSON:
		from json import load

		with config_path.open(encoding="utf-8") as handle:
			return load(handle) or {}

	with config_path.open(encoding="utf-8") as handle:
		return safe_load(handle) or {}


def apply_env_overrides(config: dict[str, Any]) -> dict[str, Any]:
	"""Overlay environment variables onto a loaded config mapping."""

	merged = deepcopy(config) if config else {}

	if os.getenv("DISCORD_TOKEN"):
		merged["token"] = os.environ["DISCORD_TOKEN"]
	if os.getenv("OWNER_IDS"):
		merged["owner_ids"] = _as_id_list(os.environ["OWNER_IDS"])
	if os.getenv("POSTGRES_DSN"):
		merged["postgres"] = os.environ["POSTGRES_DSN"]
	if os.getenv("BOT_PREFIX"):
		merged["prefix"] = os.environ["BOT_PREFIX"]

	redis_cfg = dict(merged.get("redis") or {})
	if os.getenv("REDIS_HOST"):
		redis_cfg["host"] = os.environ["REDIS_HOST"]
	if os.getenv("REDIS_PORT"):
		redis_cfg["port"] = int(os.environ["REDIS_PORT"])
	if os.getenv("REDIS_PASSWORD") is not None:
		redis_cfg["password"] = os.environ["REDIS_PASSWORD"] or None
	if os.getenv("REDIS_DB"):
		redis_cfg["database"] = int(os.environ["REDIS_DB"])
	if redis_cfg:
		merged["redis"] = redis_cfg

	gate = dict(merged.get("semi_public") or {})
	if os.getenv("GATE_MODE"):
		gate["gate_mode"] = os.environ["GATE_MODE"]
	if os.getenv("ENFORCE_MEMBER_GATE") is not None:
		gate["enforce_member_gate"] = _as_bool(os.environ["ENFORCE_MEMBER_GATE"], True)
	if os.getenv("MIN_MEMBERS"):
		gate["min_members"] = int(os.environ["MIN_MEMBERS"])
	if os.getenv("GUILD_ALLOWLIST") is not None:
		gate["guild_allowlist"] = _as_id_list(os.environ["GUILD_ALLOWLIST"])
	if os.getenv("GUILD_DENYLIST") is not None:
		gate["guild_denylist"] = _as_id_list(os.environ["GUILD_DENYLIST"])
	if os.getenv("GATE_CHECK_ON_STARTUP") is not None:
		gate["check_on_startup"] = _as_bool(os.environ["GATE_CHECK_ON_STARTUP"], True)

	from ext.gate import normalize_gate_mode

	enforce = gate.get("enforce_member_gate")
	if enforce is not None and not isinstance(enforce, bool):
		enforce = _as_bool(enforce, True)
	merged["semi_public"] = {
		"gate_mode": normalize_gate_mode(
			gate.get("gate_mode"),
			enforce_member_gate=enforce if "enforce_member_gate" in gate and not gate.get("gate_mode") else None,
		),
		"enforce_member_gate": _as_bool(gate.get("enforce_member_gate"), True),
		"min_members": _as_int(gate.get("min_members"), 50),
		"guild_allowlist": _as_id_list(gate.get("guild_allowlist")),
		"guild_denylist": _as_id_list(gate.get("guild_denylist")),
		"check_on_startup": _as_bool(gate.get("check_on_startup"), True),
	}

	merged.setdefault("emojis", {"tick": "✅", "cross": "❌"})
	merged.setdefault("actions", DEFAULT_ACTIONS)
	merged.setdefault("prefix", constants.PREFIX_DEFAULT)
	merged.setdefault("owner_ids", list(constants.OWNER_IDS))
	merged.setdefault("token", constants.TOKEN)
	return merged


def load_config(path: str | None = None) -> dict[str, Any]:
	"""Load YAML config when present, then apply environment overrides."""

	if not constants.CONFIG_ENABLED:
		return apply_env_overrides({})

	loaded = _load_file(path or constants.CONFIG_PATH)
	return apply_env_overrides(loaded)


config = load_config()
