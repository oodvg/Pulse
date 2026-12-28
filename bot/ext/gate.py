"""Pure guild-gate evaluation used by the bot and unit tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

GATE_MODES = ("whitelist", "member_count", "open")
DEFAULT_GATE_MODE = "whitelist"


def normalize_gate_mode(value, *, enforce_member_gate=None) -> str:
	"""Return a supported gate mode.

	``GATE_MODE`` / ``gate_mode`` wins. Legacy ``enforce_member_gate: false``
	maps to ``open`` when no explicit mode is set. Otherwise the default is
	strict whitelist-only.
	"""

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


@dataclass(frozen=True)
class GateSettings:
	gate_mode: str = DEFAULT_GATE_MODE
	min_members: int = 50
	guild_allowlist: tuple[int, ...] = ()
	guild_denylist: tuple[int, ...] = ()
	check_on_startup: bool = True

	@property
	def enforce_member_gate(self) -> bool:
		return self.gate_mode == "member_count"

	@classmethod
	def from_mapping(cls, raw: dict | None, extra_allowlist: Iterable[int] | None = None) -> "GateSettings":
		raw = raw or {}
		allowlist = {int(value) for value in raw.get("guild_allowlist") or []}
		if extra_allowlist:
			allowlist.update(int(value) for value in extra_allowlist)
		enforce = raw.get("enforce_member_gate")
		if isinstance(enforce, str):
			enforce = enforce.strip().lower() in {"1", "true", "yes", "on"}
		return cls(
			gate_mode=normalize_gate_mode(raw.get("gate_mode"), enforce_member_gate=enforce if "enforce_member_gate" in raw else None),
			min_members=int(raw.get("min_members", 50)),
			guild_allowlist=tuple(sorted(allowlist)),
			guild_denylist=tuple(sorted(int(value) for value in raw.get("guild_denylist") or [])),
			check_on_startup=bool(raw.get("check_on_startup", True)),
		)


@dataclass(frozen=True)
class GateDecision:
	allowed: bool
	reason: str
	guild_id: int
	member_count: int

	@property
	def message(self) -> str:
		if self.allowed:
			return "This server is allowed to use the bot."
		if self.reason == "denylist":
			return "This server is on the bot denylist, so I am leaving."
		if self.reason == "not_whitelisted":
			return "This bot is whitelist-only. This server is not on the allowlist, so I am leaving."
		if self.reason == "min_members":
			return (
				f"This bot currently requires at least the configured "
				f"member count. This server has {self.member_count} members, so I am leaving."
			)
		return "This server is not allowed to use the bot, so I am leaving."


def evaluate_guild_gate(guild_id: int, member_count: int, settings: GateSettings) -> GateDecision:
	"""Decide whether a guild may keep the bot.

	Denylist always wins. Allowlist is required in whitelist mode and bypasses
	the member-count check in member_count mode. Open mode allows every guild
	that is not denylisted.
	"""

	guild_id = int(guild_id)
	member_count = int(member_count or 0)
	mode = normalize_gate_mode(settings.gate_mode)

	if guild_id in settings.guild_denylist:
		return GateDecision(False, "denylist", guild_id, member_count)

	if mode == "open":
		return GateDecision(True, "open", guild_id, member_count)

	if guild_id in settings.guild_allowlist:
		return GateDecision(True, "allowlist", guild_id, member_count)

	if mode == "whitelist":
		return GateDecision(False, "not_whitelisted", guild_id, member_count)

	if member_count < settings.min_members:
		return GateDecision(False, "min_members", guild_id, member_count)

	return GateDecision(True, "ok", guild_id, member_count)
