"""Interactive -setup wizard for Pulse guild configuration.

Server administrators can configure Pulse from Discord without writing YAML:

- Pick a preset (Basic or Advanced) and tweak roles, channels and features.
- Auto-create a Muted role and a #mod-logs channel when they are missing.
- Preview the generated YAML, then save it straight to the guild_configs
  table the dashboard uses. The bot reads that table on every config lookup,
  so the new config is live immediately without a restart.
- Existing configs are merged by default (custom settings are kept) and a
  backup of the previous YAML is always attached.
"""

from __future__ import annotations

import io
import os
from copy import deepcopy
from dataclasses import dataclass, field
from urllib.parse import urlparse

import discord
from discord.ext import commands
from yaml import safe_dump, safe_load

import core.constants as constants


WIZARD_TIMEOUT = 300
DEFAULT_DASHBOARD_URL = "https://pulse.oodvg.xyz"
NOT_AUTHOR_MESSAGE = "Only the admin who ran -setup can use this wizard."
NO_PERMISSION_MESSAGE = (
	"Only server **Administrators** (or the server owner) can run the setup wizard. "
	"Ask an admin to run `-setup` for you."
)

PRESET_BASIC = "basic"
PRESET_ADVANCED = "advanced"

FEATURES: tuple[tuple[str, str, str], ...] = (
	("logging", "Core Logging", "Moderation and server events posted to your log channels"),
	("automod", "Anti-Spam & Anti-Invite", "Mute spammers and warn for Discord invite links"),
	("strikes", "Escalating Strikes", "Warnings escalate to mute, kick and ban"),
	("ping_mute", "Ping Mute", "Mute members who ping the Admin role for 10 minutes"),
	("tickets", "Tickets", "Private support tickets opened from a panel"),
	("leveling", "Leveling", "XP, ranks and the server leaderboard"),
	("nickname_requests", "Nickname Requests", "Members request nicknames, staff approve them"),
	("starboard", "Starboard", "Highlight popular messages with star reactions"),
	("persistent_roles", "Persistent Roles", "Restore the Muted role if a muted member rejoins"),
	("lockdown", "Lockdown", "Lock channels during raids or spam waves"),
	("suggestions", "Suggestions Board", "Members post suggestions that others vote on"),
	("honeypot", "Honeypot Trap", "Auto-punish anyone who posts in a trap channel"),
	("self_roles", "Self-Role Panels", "Button or dropdown panels for self-assignable roles"),
	("reports", "Member Reports", "Members report users or messages to a staff queue"),
)
FEATURE_KEYS = tuple(key for key, _, _ in FEATURES)
FEATURE_LABELS = {key: label for key, label, _ in FEATURES}

PRESET_FEATURES = {
	PRESET_BASIC: frozenset({"logging", "automod"}),
	PRESET_ADVANCED: frozenset(FEATURE_KEYS),
}

MOD_LOG_EVENTS = [
	"MEMBER_BAN",
	"MEMBER_TEMPBAN",
	"MEMBER_BAN_EXPIRE",
	"MEMBER_UNBAN",
	"MEMBER_KICK",
	"MEMBER_MUTE",
	"MEMBER_REMUTE",
	"MEMBER_TEMPMUTE",
	"MEMBER_MUTE_EXPIRE",
	"MEMBER_UNMUTE",
	"MEMBER_WARN",
	"LOCKDOWN",
	"LOCKDOWN_TEMP",
	"LOCKDOWN_EXPIRE",
	"LOCKDOWN_CANCEL",
]

SERVER_LOG_EVENTS = [
	"MESSAGE_EDIT",
	"MESSAGE_DELETE",
	"MESSAGE_BULK_DELETE",
	"MEMBER_JOIN",
	"MEMBER_LEAVE",
	"ROLE_CREATE",
	"ROLE_DELETE",
	"CHANNEL_CREATE",
	"CHANNEL_DELETE",
	"NICKNAME_ADD",
	"NICKNAME_CHANGE",
	"NICKNAME_REMOVE",
]

BASIC_LOG_EVENTS = [
	"MEMBER_BAN",
	"MEMBER_UNBAN",
	"MEMBER_KICK",
	"MEMBER_MUTE",
	"MEMBER_UNMUTE",
	"MEMBER_WARN",
	"MESSAGE_DELETE",
]

ADMIN_LEVEL = 100
MOD_LEVEL = 90

MUTED_ROLE_NAME = "Muted"
MOD_LOG_CHANNEL_NAME = "mod-logs"


def dashboard_url() -> str:
	for name in ("DASHBOARD_URL", "PULSE_DASHBOARD_URL"):
		raw = (os.getenv(name) or "").strip()
		if raw.startswith(("http://", "https://")):
			return raw.rstrip("/")
	raw = (os.getenv("DISCORD_REDIRECT_URI") or "").strip()
	if raw.startswith(("http://", "https://")):
		parsed = urlparse(raw)
		host = (parsed.hostname or "").lower()
		if host and host not in {"localhost", "127.0.0.1", "::1"}:
			return f"{parsed.scheme}://{parsed.netloc}"
	return DEFAULT_DASHBOARD_URL


def can_run_setup(member, guild, *, bot_owner: bool = False) -> bool:
	"""Server administrators, the guild owner and the bot owner may run -setup."""

	if bot_owner:
		return True
	if guild is None or member is None:
		return False
	if getattr(guild, "owner_id", None) == getattr(member, "id", None):
		return True
	perms = getattr(member, "guild_permissions", None)
	return bool(getattr(perms, "administrator", False))


def _as_int(value):
	if isinstance(value, bool):
		return None
	try:
		return int(value)
	except (TypeError, ValueError):
		return None


def _as_bool(value, default=False) -> bool:
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _section(config, key) -> dict:
	raw = (config or {}).get(key)
	return raw if isinstance(raw, dict) else {}


# Wizard state --------------------------------------------------------------


@dataclass
class SetupState:
	preset: str = PRESET_BASIC
	admin_role: int | None = None
	mod_role: int | None = None
	mute_role: int | None = None
	mod_log: int | None = None
	server_log: int | None = None
	review_channel: int | None = None
	starboard_channel: int | None = None
	ticket_category: int | None = None
	suggestions_channel: int | None = None
	honeypot_channel: int | None = None
	reports_channel: int | None = None
	features: set = field(default_factory=lambda: set(PRESET_FEATURES[PRESET_BASIC]))
	existing: dict | None = None
	existing_raw: str | None = None
	notes: list = field(default_factory=list)

	@property
	def has_existing(self) -> bool:
		return bool(self.existing) or bool(self.existing_raw)

	def apply_preset(self, preset: str) -> None:
		if preset not in PRESET_FEATURES:
			return
		self.preset = preset
		self.features = set(PRESET_FEATURES[preset])

	def prefill(self, existing: dict | None) -> None:
		"""Pre-populate selections from an existing guild config."""

		if not existing or not isinstance(existing, dict):
			return
		self.existing = existing

		access = _section(existing, "access_control")
		for role_id, options in access.items():
			if str(role_id) in ("everyone", "@everyone") or not isinstance(options, dict):
				continue
			rid = _as_int(role_id)
			level = _as_int(options.get("level"))
			if rid is None or level is None:
				continue
			if level >= ADMIN_LEVEL and self.admin_role is None:
				self.admin_role = rid
			elif level >= MOD_LEVEL and self.mod_role is None:
				self.mod_role = rid

		self.mute_role = _as_int(_section(existing, "infractions").get("mute_role"))

		logs = _section(existing, "logs")
		log_ids = [cid for cid in (_as_int(k) for k in logs.keys()) if cid is not None]
		if log_ids:
			self.mod_log = log_ids[0]
			if len(log_ids) > 1:
				self.server_log = log_ids[1]

		self.review_channel = _as_int(_section(existing, "nickname_requests").get("review_channel"))
		self.starboard_channel = _as_int(_section(existing, "starboard").get("channel"))
		tickets = _section(existing, "tickets")
		self.ticket_category = _as_int(tickets.get("category", tickets.get("category_id")))
		self.suggestions_channel = _as_int(_section(existing, "suggestions").get("channel"))
		self.honeypot_channel = _as_int(_section(existing, "honeypot").get("channel"))
		self.reports_channel = _as_int(_section(existing, "reports").get("channel"))

		enabled = set()
		if logs:
			enabled.add("logging")
		if _as_bool(_section(existing, "anti_spam").get("enabled")) or _as_bool(_section(existing, "anti_invite").get("enabled")):
			enabled.add("automod")
		for key in ("strikes", "ping_mute", "tickets", "leveling", "nickname_requests", "starboard", "persistent_roles"):
			if _as_bool(_section(existing, key).get("enabled")):
				enabled.add(key)
		if "lockdown" in existing:
			enabled.add("lockdown")
		suggestions = _section(existing, "suggestions")
		if self.suggestions_channel is not None and _as_bool(suggestions.get("enabled"), True):
			enabled.add("suggestions")
		if self.honeypot_channel is not None:
			enabled.add("honeypot")
		if isinstance(existing.get("self_roles"), dict):
			enabled.add("self_roles")
		reports = _section(existing, "reports")
		if self.reports_channel is not None and _as_bool(reports.get("enabled"), True):
			enabled.add("reports")
		self.features = enabled
		self.preset = PRESET_ADVANCED if enabled - PRESET_FEATURES[PRESET_BASIC] else PRESET_BASIC


# Config generation ---------------------------------------------------------


def _staff_roles(state: SetupState) -> list[int]:
	roles = []
	for rid in (state.admin_role, state.mod_role):
		if rid is not None and rid not in roles:
			roles.append(int(rid))
	return roles


def build_generated_config(state: SetupState, author_id: int | None = None) -> dict:
	"""Build the config the wizard selections describe (no merging)."""

	staff = _staff_roles(state)
	features = set(state.features)
	advanced = state.preset == PRESET_ADVANCED

	config: dict = {"nickname": "Pulse"}
	if author_id is not None:
		config["web"] = {int(author_id): 0}

	access: dict = {}
	if state.admin_role is not None:
		access[int(state.admin_role)] = {"level": ADMIN_LEVEL, "overwrites": {}}
	if state.mod_role is not None and state.mod_role != state.admin_role:
		access[int(state.mod_role)] = {"level": MOD_LEVEL, "overwrites": {}}
	access["everyone"] = {"level": 0}
	config["access_control"] = access

	infractions: dict = {}
	if state.mute_role is not None:
		infractions["mute_role"] = int(state.mute_role)
	infractions["ban_purge_days"] = 7
	config["infractions"] = infractions

	if "lockdown" in features:
		config["lockdown"] = {"locked_role": "everyone", "whitelist": list(staff)}

	if "logging" in features and state.mod_log is not None:
		server_log = state.server_log
		split = server_log is not None and server_log != state.mod_log
		if split and advanced:
			config["logs"] = {
				int(state.mod_log): list(MOD_LOG_EVENTS),
				int(server_log): list(SERVER_LOG_EVENTS),
			}
		elif split:
			config["logs"] = {
				int(state.mod_log): list(BASIC_LOG_EVENTS),
				int(server_log): [e for e in SERVER_LOG_EVENTS if e != "MESSAGE_DELETE"],
			}
		else:
			events = list(MOD_LOG_EVENTS) + list(SERVER_LOG_EVENTS) if advanced else list(BASIC_LOG_EVENTS)
			config["logs"] = {int(state.mod_log): events}

	automod_on = "automod" in features
	config["anti_spam"] = {
		"enabled": automod_on,
		"action": 2,
		"duration": 1800,
		"count": 5,
		"threshold": 5,
		"ignored_roles": list(staff),
		"ignored_channels": [],
	}
	if advanced:
		config["anti_ping_spam"] = {
			"enabled": automod_on,
			"action": 2,
			"duration": 1800,
			"count": 5,
			"threshold": 5,
			"ignored_roles": list(staff),
			"ignored_channels": [],
		}
	config["anti_invite"] = {
		"enabled": automod_on,
		"action": 3,
		"duration": None,
		"whitelist": [],
		"ignored_roles": list(staff),
		"ignored_channels": [],
	}

	if advanced or "strikes" in features:
		config["strikes"] = {
			"enabled": "strikes" in features,
			"window_days": 30,
			"thresholds": {
				3: {"action": "mute", "duration": 3600},
				5: {"action": "kick"},
				7: {"action": "ban"},
			},
		}

	if advanced or "ping_mute" in features:
		protected = [int(state.admin_role)] if state.admin_role is not None else []
		config["ping_mute"] = {
			"enabled": "ping_mute" in features and bool(protected),
			"protected_roles": protected,
			"duration": 600,
			"ignore_replies": True,
			"ignored_roles": list(staff),
			"ignored_channels": [],
			"reason": "Pinged a protected role",
		}

	if advanced or "nickname_requests" in features:
		review = state.review_channel or state.mod_log
		nick: dict = {"enabled": "nickname_requests" in features and review is not None}
		if review is not None:
			nick["review_channel"] = int(review)
		nick.update({
			"staff_roles": list(staff),
			"allowed_roles": [],
			"only_when_disallowed": True,
			"cooldown": 300,
			"min_length": 2,
			"max_length": 32,
		})
		config["nickname_requests"] = nick

	if advanced or "tickets" in features:
		tickets: dict = {"enabled": "tickets" in features and state.ticket_category is not None}
		if state.ticket_category is not None:
			tickets["category"] = int(state.ticket_category)
		tickets["staff_roles"] = list(staff)
		log_channel = state.server_log or state.mod_log
		if log_channel is not None:
			tickets["log_channel"] = int(log_channel)
		tickets.update({
			"welcome_message": "Thanks for opening a ticket! A staff member will be with you shortly.",
			"panel_message": "Need help? Click the button below to open a private support ticket.",
			"max_open_per_user": 1,
		})
		config["tickets"] = tickets

	if advanced or "leveling" in features:
		config["leveling"] = {
			"enabled": "leveling" in features,
			"xp_min": 15,
			"xp_max": 25,
			"cooldown": 60,
			"ignored_channels": [],
			"ignored_roles": [],
			"announce_channel": "current",
			"role_rewards": {},
		}

	if advanced or "starboard" in features:
		star: dict = {
			"enabled": "starboard" in features and state.starboard_channel is not None,
			"emoji": "\u2b50",
			"required_stars": 3,
		}
		if state.starboard_channel is not None:
			star["channel"] = int(state.starboard_channel)
		star["ignored_roles"] = []
		star["ignored_channels"] = []
		config["starboard"] = star

	if advanced or "persistent_roles" in features:
		config["persistent_roles"] = {
			"enabled": "persistent_roles" in features and state.mute_role is not None,
			"whitelist": [int(state.mute_role)] if state.mute_role is not None else [],
		}

	if "suggestions" in features and state.suggestions_channel is not None:
		config["suggestions"] = {
			"channel": int(state.suggestions_channel),
			"allow_threads": False,
			"dm_author": True,
		}

	if "honeypot" in features and state.honeypot_channel is not None:
		config["honeypot"] = {
			"channel": int(state.honeypot_channel),
			"action": "softban",
			"delete_message_seconds": 3600,
			"dm_user": True,
		}

	if "self_roles" in features:
		config["self_roles"] = {"panels": {}}

	if "reports" in features and state.reports_channel is not None:
		config["reports"] = {
			"channel": int(state.reports_channel),
			"ping_staff": False,
			"dm_reporter": True,
			"delete_command": True,
			"cooldown_seconds": 60,
		}

	return config


def merge_configs(existing: dict | None, generated: dict, state: SetupState) -> dict:
	"""Overlay wizard selections onto an existing config, keeping custom settings."""

	if not existing or not isinstance(existing, dict):
		return deepcopy(generated)

	merged = deepcopy(existing)
	features = set(state.features)

	merged.setdefault("nickname", generated.get("nickname", "Pulse"))
	if "web" not in merged and "web" in generated:
		merged["web"] = deepcopy(generated["web"])

	access = merged.get("access_control")
	if not isinstance(access, dict):
		access = {}
		merged["access_control"] = access
	for rid, level in ((state.admin_role, ADMIN_LEVEL), (state.mod_role, MOD_LEVEL)):
		if rid is None:
			continue
		if state.mod_role == state.admin_role and level == MOD_LEVEL:
			continue
		key = rid if rid in access else (str(rid) if str(rid) in access else int(rid))
		entry = access.get(key)
		if isinstance(entry, dict):
			entry["level"] = level
			entry.setdefault("overwrites", {})
		else:
			access[key] = {"level": level, "overwrites": {}}
	access.setdefault("everyone", {"level": 0})

	infractions = merged.get("infractions")
	if not isinstance(infractions, dict):
		infractions = {}
		merged["infractions"] = infractions
	if state.mute_role is not None:
		infractions["mute_role"] = int(state.mute_role)
	infractions.setdefault("ban_purge_days", 7)

	if "logging" in features and "logs" in generated:
		logs = merged.get("logs")
		if not isinstance(logs, dict):
			logs = {}
			merged["logs"] = logs
		for cid, events in generated["logs"].items():
			key = cid if cid in logs else (str(cid) if str(cid) in logs else cid)
			current = logs.get(key)
			if isinstance(current, list):
				logs[key] = current + [e for e in events if e not in current]
			else:
				logs[key] = list(events)

	for key in ("anti_spam", "anti_ping_spam", "anti_invite"):
		if key not in generated:
			continue
		old = merged.get(key)
		if isinstance(old, dict):
			old["enabled"] = generated[key]["enabled"]
		else:
			merged[key] = deepcopy(generated[key])

	for key in ("strikes", "ping_mute", "nickname_requests", "tickets", "leveling", "starboard", "persistent_roles"):
		if key not in generated:
			continue
		old = merged.get(key)
		if isinstance(old, dict):
			old["enabled"] = generated[key]["enabled"]
			for required in ("protected_roles", "review_channel", "category", "channel", "whitelist", "staff_roles"):
				if required in generated[key] and not old.get(required):
					old[required] = deepcopy(generated[key][required])
		elif generated[key].get("enabled") or state.preset == PRESET_ADVANCED:
			merged[key] = deepcopy(generated[key])

	if "lockdown" in generated and not isinstance(merged.get("lockdown"), dict):
		merged["lockdown"] = deepcopy(generated["lockdown"])

	# Suggestions board: enabled when a channel is configured (and not disabled).
	if "suggestions" in features:
		old = merged.get("suggestions")
		if isinstance(old, dict):
			if state.suggestions_channel is not None:
				old["channel"] = int(state.suggestions_channel)
			if old.get("channel"):
				old.pop("enabled", None)
			old.setdefault("allow_threads", False)
			old.setdefault("dm_author", True)
		elif "suggestions" in generated:
			merged["suggestions"] = deepcopy(generated["suggestions"])
	elif isinstance(merged.get("suggestions"), dict) and merged["suggestions"].get("channel"):
		merged["suggestions"]["enabled"] = False

	# Honeypot trap: active when honeypot.channel is set.
	if "honeypot" in features:
		old = merged.get("honeypot")
		if isinstance(old, dict):
			if state.honeypot_channel is not None:
				old["channel"] = int(state.honeypot_channel)
			old.setdefault("action", "softban")
			old.setdefault("delete_message_seconds", 3600)
			old.setdefault("dm_user", True)
		elif "honeypot" in generated:
			merged["honeypot"] = deepcopy(generated["honeypot"])
	elif isinstance(merged.get("honeypot"), dict) and "channel" in merged["honeypot"]:
		merged["honeypot"].pop("channel", None)

	if "self_roles" in features and not isinstance(merged.get("self_roles"), dict):
		merged["self_roles"] = {"panels": {}}

	# Member reports: enabled when a staff queue channel is configured (and not disabled).
	if "reports" in features:
		old = merged.get("reports")
		if isinstance(old, dict):
			if state.reports_channel is not None:
				old["channel"] = int(state.reports_channel)
			if old.get("channel"):
				old.pop("enabled", None)
			old.setdefault("dm_reporter", True)
			old.setdefault("delete_command", True)
			old.setdefault("cooldown_seconds", 60)
		elif "reports" in generated:
			merged["reports"] = deepcopy(generated["reports"])
	elif isinstance(merged.get("reports"), dict) and merged["reports"].get("channel"):
		merged["reports"]["enabled"] = False

	return merged


def replace_config(existing: dict | None, generated: dict) -> dict:
	"""Replace the config, but keep dashboard access (web) and the nickname."""

	result = deepcopy(generated)
	if isinstance(existing, dict):
		if isinstance(existing.get("web"), dict):
			web = deepcopy(existing["web"])
			for uid, level in (generated.get("web") or {}).items():
				web.setdefault(uid, level)
			result["web"] = web
		if existing.get("nickname"):
			result["nickname"] = existing["nickname"]
	return result


def dump_yaml(config: dict) -> str:
	return safe_dump(config, sort_keys=False, allow_unicode=True, default_flow_style=False)


KNOWN_LOG_EVENTS = set(MOD_LOG_EVENTS) | set(SERVER_LOG_EVENTS)


def validate_config(config) -> list[str]:
	"""Validate a generated config against the rules Pulse relies on.

	The dashboard accepts any YAML mapping (yaml.safe_load), so this checks the
	structure and value ranges the plugins actually read.
	"""

	errors: list[str] = []
	if not isinstance(config, dict):
		return ["Config must be a YAML mapping."]

	try:
		roundtrip = safe_load(dump_yaml(config))
	except Exception as exc:
		return [f"Config is not valid YAML: {exc}"]
	if roundtrip != config:
		errors.append("Config did not round-trip through YAML unchanged.")

	access = config.get("access_control", {})
	if not isinstance(access, dict):
		errors.append("access_control must be a mapping.")
	else:
		for role_id, options in access.items():
			if str(role_id) not in ("everyone", "@everyone") and _as_int(role_id) is None:
				errors.append(f"access_control key {role_id!r} is not a role ID.")
			if not isinstance(options, dict) or _as_int(options.get("level")) is None:
				errors.append(f"access_control entry {role_id!r} needs a numeric level.")

	infractions = config.get("infractions", {})
	if infractions and not isinstance(infractions, dict):
		errors.append("infractions must be a mapping.")
	elif isinstance(infractions, dict) and "mute_role" in infractions and _as_int(infractions["mute_role"]) is None:
		errors.append("infractions.mute_role must be a role ID.")

	logs = config.get("logs", {})
	if logs and not isinstance(logs, dict):
		errors.append("logs must be a mapping of channel ID to events.")
	elif isinstance(logs, dict):
		for cid, events in logs.items():
			if _as_int(cid) is None:
				errors.append(f"logs key {cid!r} is not a channel ID.")
			if not isinstance(events, list):
				errors.append(f"logs entry {cid!r} must be a list of events.")

	for key in ("anti_spam", "anti_ping_spam", "anti_invite", "anti_curse"):
		section = config.get(key)
		if isinstance(section, dict) and section.get("action") is not None and section.get("action") not in (0, 1, 2, 3, 4):
			errors.append(f"{key}.action must be 0-4.")

	strikes = config.get("strikes")
	if isinstance(strikes, dict):
		for count, rule in (strikes.get("thresholds") or {}).items():
			if _as_int(count) is None:
				errors.append(f"strikes.thresholds key {count!r} must be a number.")
			if not isinstance(rule, dict) or rule.get("action") not in ("mute", "kick", "ban"):
				errors.append(f"strikes.thresholds[{count}] action must be mute, kick or ban.")

	for key in ("strikes", "ping_mute", "tickets", "leveling", "nickname_requests", "starboard",
			"persistent_roles", "anti_spam", "anti_invite", "lockdown", "web", "suggestions", "honeypot", "self_roles", "reports"):
		section = config.get(key)
		if section is not None and not isinstance(section, dict):
			errors.append(f"{key} must be a mapping.")

	for key in ("suggestions", "honeypot", "reports"):
		section = config.get(key)
		if isinstance(section, dict) and section.get("channel") is not None and _as_int(section.get("channel")) is None:
			errors.append(f"{key}.channel must be a channel ID.")
	honeypot = config.get("honeypot")
	if isinstance(honeypot, dict) and honeypot.get("action") is not None and str(honeypot.get("action")).lower() not in ("softban", "ban", "kick", "mute"):
		errors.append("honeypot.action must be softban, ban, kick or mute.")

	return errors


def missing_requirements(state: SetupState) -> list[str]:
	"""Notes about selections that leave a feature inactive."""

	notes = []
	features = state.features
	if state.mute_role is None:
		notes.append("No Muted role picked: mutes won't work until `infractions.mute_role` is set.")
	if "logging" in features and state.mod_log is None:
		notes.append("No mod log channel picked: logging stays off.")
	if "ping_mute" in features and state.admin_role is None:
		notes.append("Ping Mute needs an Admin role to protect, so it stays off.")
	if "nickname_requests" in features and not (state.review_channel or state.mod_log):
		notes.append("Nickname Requests need a review channel (or a mod log channel), so they stay off.")
	if "tickets" in features and state.ticket_category is None:
		notes.append("Tickets need a ticket category (Extra Channels), so they stay off until one is set.")
	if "starboard" in features and state.starboard_channel is None:
		notes.append("Starboard needs a starboard channel (Extra Channels), so it stays off until one is set.")
	if "persistent_roles" in features and state.mute_role is None:
		notes.append("Persistent Roles need a Muted role, so they stay off.")
	if "suggestions" in features and state.suggestions_channel is None:
		notes.append("Suggestions Board needs a suggestions channel (Extra Channels → More), so it stays off until one is set.")
	if "honeypot" in features and state.honeypot_channel is None:
		notes.append("Honeypot Trap needs a trap channel (Extra Channels → More), so it stays off until one is set.")
	if "reports" in features and state.reports_channel is None:
		notes.append("Member Reports needs a staff report channel (Extra Channels → More), so it stays off until one is set.")
	if "self_roles" in features:
		notes.append("Self-Role Panels: create panels in Discord with `-rolepanel create <buttons|dropdown> <title> | @role1 @role2`, or define them under `self_roles.panels` in YAML.")
	if state.has_existing and "lockdown" not in features and isinstance((state.existing or {}).get("lockdown"), dict):
		notes.append("Lockdown is unticked, but an existing `lockdown` section is kept on merge (remove it in the dashboard if unwanted).")
	return notes


# Storage -------------------------------------------------------------------


async def load_existing(bot, guild_id: int) -> tuple[dict, str | None]:
	if getattr(bot, "postgres", None) is None:
		raise RuntimeError("Postgres is unavailable.")
	async with bot.postgres.acquire() as con:
		raw = await con.fetchval("SELECT config FROM guild_configs WHERE id = $1;", int(guild_id))
	if raw is None:
		return {}, None
	try:
		parsed = safe_load(raw) or {}
	except Exception:
		parsed = {}
	return (parsed if isinstance(parsed, dict) else {}), raw


async def save_config(bot, guild_id: int, text: str) -> None:
	"""Upsert into guild_configs exactly like the dashboard's config endpoint."""

	if getattr(bot, "postgres", None) is None:
		raise RuntimeError("Postgres is unavailable.")
	async with bot.postgres.acquire() as con:
		await con.execute(
			"""INSERT INTO guild_configs (id, config)
			   VALUES ($1, $2)
			   ON CONFLICT (id) DO UPDATE SET config = EXCLUDED.config;""",
			int(guild_id),
			text,
		)


# Auto-create ---------------------------------------------------------------


def muted_overwrite() -> discord.PermissionOverwrite:
	return discord.PermissionOverwrite(send_messages=False, add_reactions=False, speak=False)


async def auto_create_missing(guild, state: SetupState) -> list[str]:
	"""Create a Muted role and #mod-logs channel if not selected. Returns notes."""

	notes: list[str] = []
	me = guild.me
	perms = me.guild_permissions

	if state.mute_role is None:
		role = discord.utils.find(lambda r: r.name.lower() == MUTED_ROLE_NAME.lower(), guild.roles)
		if role is None:
			if not (perms.manage_roles or perms.administrator):
				notes.append("Skipped creating the Muted role: I need **Manage Roles**.")
			else:
				try:
					role = await guild.create_role(name=MUTED_ROLE_NAME, reason="Pulse -setup")
					notes.append(f"Created the {role.mention} role.")
				except discord.HTTPException:
					notes.append("Couldn't create the Muted role.")
		else:
			notes.append(f"Using the existing {role.mention} role as the Muted role.")
		if role is not None:
			state.mute_role = role.id
			applied = 0
			failed = 0
			if perms.manage_roles or perms.manage_channels or perms.administrator:
				for channel in list(getattr(guild, "channels", []) or []):
					if not hasattr(channel, "set_permissions"):
						continue
					try:
						current = channel.overwrites_for(role)
						if current.send_messages is False and current.add_reactions is False:
							continue
						await channel.set_permissions(role, overwrite=muted_overwrite(), reason="Pulse -setup: Muted role")
						applied += 1
					except (discord.HTTPException, AttributeError):
						failed += 1
				if applied:
					notes.append(f"Denied Send Messages, Add Reactions and Speak for the Muted role in {applied} channels/categories.")
				if failed:
					notes.append(f"Couldn't update Muted role permissions in {failed} channels.")
			else:
				notes.append("Couldn't set Muted role channel permissions: I need **Manage Roles** or **Manage Channels**.")
			try:
				if role >= me.top_role:
					notes.append("Move my role above the Muted role so I can apply mutes.")
			except TypeError:
				pass

	if state.mod_log is None:
		existing = discord.utils.get(getattr(guild, "text_channels", []) or [], name=MOD_LOG_CHANNEL_NAME)
		if existing is not None:
			state.mod_log = existing.id
			notes.append(f"Using the existing {existing.mention} channel for mod logs.")
		elif not (perms.manage_channels or perms.administrator):
			notes.append("Skipped creating #mod-logs: I need **Manage Channels**.")
		else:
			overwrites = {
				guild.default_role: discord.PermissionOverwrite(view_channel=False),
				me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True),
			}
			for rid in (state.admin_role, state.mod_role):
				role = guild.get_role(rid) if rid is not None else None
				if role is not None and not role.is_default():
					overwrites[role] = discord.PermissionOverwrite(view_channel=True, read_message_history=True)
			try:
				channel = await guild.create_text_channel(
					MOD_LOG_CHANNEL_NAME, overwrites=overwrites, reason="Pulse -setup"
				)
				state.mod_log = channel.id
				notes.append(f"Created {channel.mention} (hidden from @everyone).")
			except discord.HTTPException:
				notes.append("Couldn't create #mod-logs.")

	if not notes:
		notes.append("Nothing to create: a Muted role and mod log channel are already selected.")
	return notes


# UI ------------------------------------------------------------------------


def _role_text(guild, rid):
	if rid is None:
		return "*not set*"
	role = guild.get_role(rid) if guild is not None else None
	return role.mention if role is not None else f"`{rid}` (missing)"


def _channel_text(guild, cid):
	if cid is None:
		return "*not set*"
	channel = guild.get_channel(cid) if guild is not None else None
	return channel.mention if channel is not None else f"`{cid}` (missing)"


class SetupWizard(discord.ui.View):
	def __init__(self, bot, guild, author_id: int, state: SetupState):
		super().__init__(timeout=WIZARD_TIMEOUT)
		self.bot = bot
		self.guild = guild
		self.author_id = author_id
		self.state = state
		self.message: discord.Message | None = None
		self.page = "hub"
		self.saved = False
		self.render()

	async def interaction_check(self, interaction: discord.Interaction) -> bool:
		if interaction.user.id != self.author_id:
			await interaction.response.send_message(NOT_AUTHOR_MESSAGE, ephemeral=True)
			return False
		owner = False
		try:
			owner = await self.bot.is_owner(interaction.user)
		except Exception:
			owner = False
		if not can_run_setup(interaction.user, interaction.guild or self.guild, bot_owner=owner):
			await interaction.response.send_message(NO_PERMISSION_MESSAGE, ephemeral=True)
			return False
		return True

	async def on_timeout(self) -> None:
		for item in self.children:
			item.disabled = True
		if self.message is not None and not self.saved:
			try:
				embed = self.hub_embed()
				embed.set_footer(text="Setup timed out after 5 minutes. Run -setup again to continue.")
				await self.message.edit(embed=embed, view=self)
			except discord.HTTPException:
				pass

	def hub_embed(self) -> discord.Embed:
		state = self.state
		guild = self.guild
		embed = discord.Embed(
			title="Pulse Setup",
			description=(
				"Configure Pulse in a few clicks. Pick a preset, choose roles and channels, "
				"then **Save & Apply**. Everything can be fine-tuned later in the dashboard."
			),
			colour=constants.EMBED_COLOUR,
		)
		if state.has_existing:
			embed.description += (
				"\n\n\u26a0\ufe0f **This server already has a config.** When saving you can **Merge** "
				"(keep custom settings) or **Replace** it. A backup of the current config is always attached."
			)
		else:
			embed.description += "\n\nThis server has no config yet."

		embed.add_field(name="Preset", value=state.preset.capitalize(), inline=True)
		embed.add_field(
			name="Roles",
			value=(
				f"Admin (level {ADMIN_LEVEL}): {_role_text(guild, state.admin_role)}\n"
				f"Moderator (level {MOD_LEVEL}): {_role_text(guild, state.mod_role)}\n"
				f"Muted: {_role_text(guild, state.mute_role)}"
			),
			inline=True,
		)
		server_log = _channel_text(guild, state.server_log) if state.server_log else "same as mod log"
		embed.add_field(
			name="Channels",
			value=(
				f"Mod logs: {_channel_text(guild, state.mod_log)}\n"
				f"Server logs: {server_log}\n"
				f"Nick review: {_channel_text(guild, state.review_channel) if state.review_channel else 'mod log'}\n"
				f"Starboard: {_channel_text(guild, state.starboard_channel)}\n"
				f"Ticket category: {_channel_text(guild, state.ticket_category)}\n"
				f"Suggestions: {_channel_text(guild, state.suggestions_channel)}\n"
				f"Honeypot: {_channel_text(guild, state.honeypot_channel)}\n"
				f"Reports: {_channel_text(guild, state.reports_channel)}"
			),
			inline=True,
		)
		lines = [f"{'\u2705' if key in state.features else '\u2b1c'} {label}" for key, label, _ in FEATURES]
		embed.add_field(name="Features", value="\n".join(lines), inline=False)
		notes = missing_requirements(state) + list(state.notes)
		if notes:
			embed.add_field(name="Notes", value="\n".join(f"\u2022 {n}" for n in notes)[:1024], inline=False)
		embed.set_footer(text="Only you can use these controls \u2022 Times out after 5 minutes")
		return embed

	def render(self):
		self.clear_items()
		{
			"hub": self._hub_items,
			"roles": self._role_items,
			"channels": self._channel_items,
			"extras": self._extra_items,
			"extras2": self._extra2_items,
			"confirm": self._confirm_items,
		}[self.page]()

	def _hub_items(self):
		preset = discord.ui.Select(
			placeholder="Choose a preset",
			options=[
				discord.SelectOption(label="Basic", value=PRESET_BASIC,
					description="Moderation, core logging, anti-spam and anti-invite",
					default=self.state.preset == PRESET_BASIC),
				discord.SelectOption(label="Advanced", value=PRESET_ADVANCED,
					description="Adds strikes, ping mute, tickets, leveling, starboard and more",
					default=self.state.preset == PRESET_ADVANCED),
			],
			row=0,
		)
		preset.callback = self.on_preset
		self.add_item(preset)

		features = discord.ui.Select(
			placeholder="Toggle features on or off",
			min_values=0,
			max_values=len(FEATURES),
			options=[
				discord.SelectOption(label=label, value=key, description=desc, default=key in self.state.features)
				for key, label, desc in FEATURES
			],
			row=1,
		)
		features.callback = self.on_features
		self.add_item(features)

		self.add_item(self._button("Roles", discord.ButtonStyle.secondary, self.goto("roles"), row=2))
		self.add_item(self._button("Channels", discord.ButtonStyle.secondary, self.goto("channels"), row=2))
		self.add_item(self._button("Extra Channels", discord.ButtonStyle.secondary, self.goto("extras"), row=2))
		self.add_item(self._button("Auto-Create Missing", discord.ButtonStyle.secondary, self.on_autocreate, row=2))
		self.add_item(self._button("Preview YAML", discord.ButtonStyle.secondary, self.on_preview, row=3))
		self.add_item(self._button("Save & Apply", discord.ButtonStyle.success, self.on_save, row=3))
		self.add_item(self._button("Cancel", discord.ButtonStyle.danger, self.on_cancel, row=3))

	def _role_items(self):
		for row, (label, attr) in enumerate((
			("Admin role (level 100)", "admin_role"),
			("Moderator role (level 90)", "mod_role"),
			("Muted role", "mute_role"),
		)):
			select = discord.ui.RoleSelect(placeholder=label, min_values=0, max_values=1, row=row)
			select.callback = self.pick_role(attr, select)
			self.add_item(select)
		self.add_item(self._button("Back", discord.ButtonStyle.primary, self.goto("hub"), row=3))

	def _channel_items(self):
		for row, (label, attr) in enumerate((
			("Mod log channel", "mod_log"),
			("Server log channel (optional)", "server_log"),
		)):
			select = discord.ui.ChannelSelect(
				placeholder=label, min_values=0, max_values=1, row=row,
				channel_types=[discord.ChannelType.text, discord.ChannelType.news],
			)
			select.callback = self.pick_channel(attr, select)
			self.add_item(select)
		self.add_item(self._button("Back", discord.ButtonStyle.primary, self.goto("hub"), row=3))

	def _extra_items(self):
		specs = (
			("Nickname review channel", "review_channel", [discord.ChannelType.text, discord.ChannelType.news]),
			("Starboard channel", "starboard_channel", [discord.ChannelType.text, discord.ChannelType.news]),
			("Ticket category", "ticket_category", [discord.ChannelType.category]),
		)
		for row, (label, attr, types) in enumerate(specs):
			select = discord.ui.ChannelSelect(placeholder=label, min_values=0, max_values=1, row=row, channel_types=types)
			select.callback = self.pick_channel(attr, select)
			self.add_item(select)
		self.add_item(self._button("More Channels", discord.ButtonStyle.secondary, self.goto("extras2"), row=3))
		self.add_item(self._button("Back", discord.ButtonStyle.primary, self.goto("hub"), row=3))

	def _extra2_items(self):
		specs = (
			("Suggestions channel", "suggestions_channel", [discord.ChannelType.text, discord.ChannelType.news]),
			("Honeypot trap channel", "honeypot_channel", [discord.ChannelType.text, discord.ChannelType.news]),
			("Reports channel (staff queue)", "reports_channel", [discord.ChannelType.text, discord.ChannelType.news]),
		)
		for row, (label, attr, types) in enumerate(specs):
			select = discord.ui.ChannelSelect(placeholder=label, min_values=0, max_values=1, row=row, channel_types=types)
			select.callback = self.pick_channel(attr, select)
			self.add_item(select)
		self.add_item(self._button("Back", discord.ButtonStyle.primary, self.goto("extras"), row=3))

	def _confirm_items(self):
		self.add_item(self._button("Merge (keep custom settings)", discord.ButtonStyle.success, self.save_merge, row=0))
		self.add_item(self._button("Replace (backup attached)", discord.ButtonStyle.danger, self.save_replace, row=0))
		self.add_item(self._button("Back", discord.ButtonStyle.secondary, self.goto("hub"), row=0))

	def _button(self, label, style, callback, row):
		button = discord.ui.Button(label=label, style=style, row=row)
		button.callback = callback
		return button

	def goto(self, page):
		async def callback(interaction: discord.Interaction):
			self.page = page
			self.state.notes = []
			self.render()
			await interaction.response.edit_message(embed=self.hub_embed(), view=self)
		return callback

	async def refresh(self, interaction: discord.Interaction):
		self.render()
		await interaction.response.edit_message(embed=self.hub_embed(), view=self)

	async def on_preset(self, interaction: discord.Interaction):
		values = interaction.data.get("values") or []
		if values:
			self.state.apply_preset(values[0])
		await self.refresh(interaction)

	async def on_features(self, interaction: discord.Interaction):
		values = interaction.data.get("values") or []
		self.state.features = {v for v in values if v in FEATURE_KEYS}
		await self.refresh(interaction)

	def pick_role(self, attr, select):
		async def callback(interaction: discord.Interaction):
			values = select.values
			if values:
				role = values[0]
				if role.is_default():
					await interaction.response.send_message("@everyone can't be used here. Pick another role.", ephemeral=True)
					return
				if attr == "mute_role" and role.managed:
					await interaction.response.send_message("That role is managed by an integration and can't be used as the Muted role.", ephemeral=True)
					return
				setattr(self.state, attr, role.id)
			else:
				setattr(self.state, attr, None)
			await self.refresh(interaction)
		return callback

	def pick_channel(self, attr, select):
		async def callback(interaction: discord.Interaction):
			values = select.values
			setattr(self.state, attr, values[0].id if values else None)
			await self.refresh(interaction)
		return callback

	async def on_autocreate(self, interaction: discord.Interaction):
		await interaction.response.defer()
		try:
			notes = await auto_create_missing(self.guild, self.state)
		except Exception:
			self.bot.log.exception("Auto-create failed during -setup")
			notes = ["Auto-create ran into an error. You can still pick roles and channels manually."]
		self.state.notes = notes
		self.render()
		await interaction.edit_original_response(embed=self.hub_embed(), view=self)

	def planned_config(self, mode: str) -> dict:
		generated = build_generated_config(self.state, self.author_id)
		if mode == "merge":
			return merge_configs(self.state.existing, generated, self.state)
		if mode == "replace":
			return replace_config(self.state.existing, generated)
		return generated

	async def on_preview(self, interaction: discord.Interaction):
		mode = "merge" if self.state.existing else "new"
		config = self.planned_config(mode)
		text = dump_yaml(config)
		errors = validate_config(config)
		header = "Preview if saved with **Merge** (custom settings kept)." if mode == "merge" else "Preview of the config that will be saved."
		if errors:
			header += "\n\u26a0\ufe0f " + "; ".join(errors)
		file = discord.File(io.BytesIO(text.encode("utf-8")), filename="pulse-config-preview.yml")
		if len(text) < 1700:
			await interaction.response.send_message(f"{header}\n```yaml\n{text}```", file=file, ephemeral=True)
		else:
			await interaction.response.send_message(header + " See the attached file.", file=file, ephemeral=True)

	async def on_save(self, interaction: discord.Interaction):
		if self.state.has_existing:
			self.page = "confirm"
			self.render()
			embed = self.hub_embed()
			embed.title = "Pulse Setup \u2022 Existing config found"
			embed.description = (
				"**Merge** keeps your custom settings and only updates what you picked here.\n"
				"**Replace** swaps in the generated config (dashboard access and nickname are kept).\n"
				"Either way, a backup of your current config is attached."
			)
			await interaction.response.edit_message(embed=embed, view=self)
			return
		await self.finish_save(interaction, "new")

	async def save_merge(self, interaction: discord.Interaction):
		await self.finish_save(interaction, "merge")

	async def save_replace(self, interaction: discord.Interaction):
		await self.finish_save(interaction, "replace")

	async def finish_save(self, interaction: discord.Interaction, mode: str):
		config = self.planned_config(mode)
		errors = validate_config(config)
		if errors:
			await interaction.response.send_message(
				"The resulting config didn't pass validation, so nothing was saved:\n\u2022 " + "\n\u2022 ".join(errors[:10]),
				ephemeral=True,
			)
			return
		text = dump_yaml(config)
		try:
			await save_config(self.bot, self.guild.id, text)
		except Exception:
			self.bot.log.exception("Failed to save guild config from -setup")
			await interaction.response.send_message(
				"I couldn't save the config to the database. Nothing was changed; try again in a moment.",
				ephemeral=True,
			)
			return

		self.saved = True
		for item in self.children:
			item.disabled = True
		base = dashboard_url()
		suffix = {"merge": " (merged with your existing config)", "replace": " (replaced your previous config)"}.get(mode, "")
		embed = discord.Embed(
			title="Pulse Setup \u2022 Saved",
			description=f"Saved the **{self.state.preset.capitalize()}** setup{suffix}. It's live now, no restart needed.",
			colour=constants.EMBED_COLOUR,
		)
		enabled = [FEATURE_LABELS[k] for k in FEATURE_KEYS if k in self.state.features]
		embed.add_field(name="Features on", value=", ".join(enabled) or "None", inline=False)
		notes = missing_requirements(self.state)
		if notes:
			embed.add_field(name="Still to do", value="\n".join(f"\u2022 {n}" for n in notes)[:1024], inline=False)
		if "tickets" in self.state.features and self.state.ticket_category is not None:
			embed.add_field(name="Tickets", value="Set a panel channel and post the panel from the dashboard **Tickets** tab.", inline=False)
		if "honeypot" in self.state.features and self.state.honeypot_channel is not None:
			embed.add_field(name="Honeypot", value="Post the warning embed in the trap channel with `-honeypot setup`.", inline=False)
		if "self_roles" in self.state.features:
			embed.add_field(name="Self-Role Panels", value="Create panels in Discord with `-rolepanel create <buttons|dropdown> <title> | @role1 @role2` (or define `self_roles.panels` in YAML and use `-rolepanel post <name>`).", inline=False)
		embed.add_field(name="Links", value=f"[Dashboard]({base}) \u2022 [Docs]({base}/docs)", inline=False)
		embed.set_footer(text=f"Saved by {interaction.user}")

		files = [discord.File(io.BytesIO(text.encode("utf-8")), filename="pulse-config.yml")]
		if self.state.existing_raw:
			files.append(discord.File(io.BytesIO(self.state.existing_raw.encode("utf-8")), filename="pulse-config-backup.yml"))
		await interaction.response.edit_message(embed=embed, view=self, attachments=files)
		self.stop()

	async def on_cancel(self, interaction: discord.Interaction):
		for item in self.children:
			item.disabled = True
		embed = discord.Embed(
			title="Pulse Setup \u2022 Cancelled",
			description="Nothing was changed. Run `-setup` whenever you're ready.",
			colour=constants.EMBED_COLOUR,
		)
		await interaction.response.edit_message(embed=embed, view=self)
		self.stop()


class Plugin(commands.Cog, name="Setup"):
	def __init__(self, bot):
		self.bot = bot

	@commands.command("setup", usage="setup", aliases=["wizard", "quickstart"])
	@commands.guild_only()
	async def setup_command(self, ctx):
		"""Interactive setup wizard: configure Pulse for this server without writing YAML."""

		owner = await self.bot.is_owner(ctx.author)
		if not can_run_setup(ctx.author, ctx.guild, bot_owner=owner):
			return await ctx.error(NO_PERMISSION_MESSAGE)

		state = SetupState()
		try:
			existing, raw = await load_existing(self.bot, ctx.guild.id)
		except Exception:
			self.bot.log.exception("Could not load existing guild config for -setup")
			return await ctx.error("I couldn't read this server's current config. Try again in a moment.")
		state.existing_raw = raw
		state.prefill(existing)

		view = SetupWizard(self.bot, ctx.guild, ctx.author.id, state)
		view.message = await ctx.send(embed=view.hub_embed(), view=view)


async def setup(bot):
	await bot.add_cog(Plugin(bot))
