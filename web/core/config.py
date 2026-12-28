from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import Any

from yaml import safe_load

import core.constants as constants


def _load_file(path: str) -> dict[str, Any]:
	config_path = Path(path)
	if not config_path.is_file():
		return {}
	with config_path.open(encoding="utf-8") as handle:
		return safe_load(handle) or {}


def apply_env_overrides(config: dict[str, Any]) -> dict[str, Any]:
	merged = deepcopy(config) if config else {}
	oauth = dict(merged.get("oauth2") or {})

	if os.getenv("DISCORD_CLIENT_ID"):
		oauth["client_id"] = os.environ["DISCORD_CLIENT_ID"]
	if os.getenv("DISCORD_CLIENT_SECRET"):
		oauth["client_secret"] = os.environ["DISCORD_CLIENT_SECRET"]
	if os.getenv("DISCORD_REDIRECT_URI"):
		oauth["redirect_uri"] = os.environ["DISCORD_REDIRECT_URI"]
	if os.getenv("DISCORD_BOT_TOKEN"):
		oauth["bot_token"] = os.environ["DISCORD_BOT_TOKEN"]
	if oauth:
		merged["oauth2"] = oauth

	if os.getenv("POSTGRES_DSN"):
		merged["postgres"] = os.environ["POSTGRES_DSN"]
	if os.getenv("OWNER_IDS"):
		merged["owner_ids"] = [int(part.strip()) for part in os.environ["OWNER_IDS"].split(",") if part.strip()]

	gate = dict(merged.get("semi_public") or {})
	if os.getenv("GATE_MODE"):
		gate["gate_mode"] = os.environ["GATE_MODE"]
	if os.getenv("GUILD_ALLOWLIST") is not None:
		gate["guild_allowlist"] = [
			int(part.strip()) for part in os.environ["GUILD_ALLOWLIST"].split(",") if part.strip()
		]
	if os.getenv("GUILD_DENYLIST") is not None:
		gate["guild_denylist"] = [
			int(part.strip()) for part in os.environ["GUILD_DENYLIST"].split(",") if part.strip()
		]
	if os.getenv("MIN_MEMBERS"):
		gate["min_members"] = int(os.environ["MIN_MEMBERS"])
	if gate:
		merged["semi_public"] = gate

	return merged


def load_config(path: str | None = None) -> dict[str, Any]:
	if not constants.CONFIG_ENABLED:
		return apply_env_overrides({})
	return apply_env_overrides(_load_file(path or constants.CONFIG_PATH))


config = load_config()
