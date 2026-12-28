"""Unit tests for the interactive -setup wizard."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core import Core  # noqa: E402
from core.constants import PLUGINS  # noqa: E402
from plugins import setup as setup_plugin  # noqa: E402
from plugins import help as help_plugin  # noqa: E402
from plugins.checks import Plugin as ChecksPlugin  # noqa: E402

ADMIN = 111111111111111112
MOD = 111111111111111113
MUTED = 111111111111111114
MODLOG = 222222222222222221
SERVERLOG = 222222222222222222
STAR = 222222222222222223
REVIEW = 222222222222222227
TICKETS = 444444444444444441
AUTHOR = 111111111111111111


def full_state(preset):
	state = setup_plugin.SetupState()
	state.apply_preset(preset)
	state.admin_role = ADMIN
	state.mod_role = MOD
	state.mute_role = MUTED
	state.mod_log = MODLOG
	state.server_log = SERVERLOG
	state.review_channel = REVIEW
	state.starboard_channel = STAR
	state.ticket_category = TICKETS
	return state


def test_plugin_registered():
	assert "plugins.setup" in PLUGINS


def test_basic_preset_yaml():
	config = setup_plugin.build_generated_config(full_state(setup_plugin.PRESET_BASIC), AUTHOR)
	assert config["access_control"][ADMIN]["level"] == 100
	assert config["access_control"][MOD]["level"] == 90
	assert config["access_control"]["everyone"]["level"] == 0
	assert config["infractions"]["mute_role"] == MUTED
	assert config["logs"][MODLOG] == setup_plugin.BASIC_LOG_EVENTS
	assert "MESSAGE_DELETE" not in config["logs"][SERVERLOG]
	assert config["anti_spam"]["enabled"] is True and config["anti_spam"]["action"] == 2
	assert config["anti_invite"]["enabled"] is True and config["anti_invite"]["action"] == 3
	assert "tickets" not in config and "strikes" not in config
	assert config["web"] == {AUTHOR: 0}
	loaded = yaml.safe_load(setup_plugin.dump_yaml(config))
	assert loaded == config
	assert setup_plugin.validate_config(config) == []


def test_advanced_preset_yaml():
	config = setup_plugin.build_generated_config(full_state(setup_plugin.PRESET_ADVANCED), AUTHOR)
	assert config["logs"][MODLOG] == setup_plugin.MOD_LOG_EVENTS
	assert config["logs"][SERVERLOG] == setup_plugin.SERVER_LOG_EVENTS
	assert config["anti_ping_spam"]["enabled"] is True
	assert config["strikes"]["enabled"] is True
	assert config["strikes"]["thresholds"][3] == {"action": "mute", "duration": 3600}
	assert config["strikes"]["thresholds"][7]["action"] == "ban"
	assert config["ping_mute"]["enabled"] is True
	assert config["ping_mute"]["protected_roles"] == [ADMIN]
	assert config["ping_mute"]["duration"] == 600
	assert config["nickname_requests"]["review_channel"] == REVIEW
	assert config["tickets"]["enabled"] is True and config["tickets"]["category"] == TICKETS
	assert config["tickets"]["staff_roles"] == [ADMIN, MOD]
	assert config["leveling"]["enabled"] is True
	assert config["starboard"]["channel"] == STAR
	assert config["persistent_roles"] == {"enabled": True, "whitelist": [MUTED]}
	assert config["lockdown"] == {"locked_role": "everyone", "whitelist": [ADMIN, MOD]}
	loaded = yaml.safe_load(setup_plugin.dump_yaml(config))
	assert loaded == config
	assert setup_plugin.validate_config(config) == []


def test_advanced_matches_docs_example_keys():
	example = yaml.safe_load((BOT_DIR.parent / "docs" / "examples" / "advanced.yml").read_text())
	config = setup_plugin.build_generated_config(full_state(setup_plugin.PRESET_ADVANCED), AUTHOR)
	for key in ("strikes", "ping_mute", "nickname_requests", "tickets", "leveling", "starboard", "persistent_roles", "lockdown"):
		assert set(config[key]) <= set(example[key]) | {"log_channel"}, key
		assert set(example[key]) - set(config[key]) <= {"panel_channel", "role_rewards"} or key != "tickets", key


def test_server_log_defaults_to_mod_log():
	state = full_state(setup_plugin.PRESET_ADVANCED)
	state.server_log = None
	config = setup_plugin.build_generated_config(state)
	assert list(config["logs"]) == [MODLOG]
	for event in setup_plugin.SERVER_LOG_EVENTS:
		assert event in config["logs"][MODLOG]


def test_missing_requirements_disable_dependent_features():
	state = setup_plugin.SetupState()
	state.apply_preset(setup_plugin.PRESET_ADVANCED)
	config = setup_plugin.build_generated_config(state)
	assert "logs" not in config
	assert config["ping_mute"]["enabled"] is False
	assert config["tickets"]["enabled"] is False
	assert config["starboard"]["enabled"] is False
	assert config["nickname_requests"]["enabled"] is False
	assert config["persistent_roles"]["enabled"] is False
	assert "mute_role" not in config["infractions"]
	assert setup_plugin.validate_config(config) == []
	assert setup_plugin.missing_requirements(state)


def test_feature_toggle_off():
	state = full_state(setup_plugin.PRESET_BASIC)
	state.features.discard("automod")
	config = setup_plugin.build_generated_config(state)
	assert config["anti_spam"]["enabled"] is False
	assert config["anti_invite"]["enabled"] is False


EXISTING = {
	"nickname": "Captain",
	"web": {5: 1},
	"access_control": {
		ADMIN: {"level": 100, "overwrites": {"lockdown start": True}},
		777: {"level": 10, "overwrites": {}},
		"everyone": {"level": 0},
	},
	"infractions": {"mute_role": 1, "ban_purge_days": 3},
	"logs": {MODLOG: ["MEMBER_BAN"], 333: ["MEMBER_JOIN"]},
	"anti_spam": {"enabled": False, "action": 3, "count": 9, "ignored_roles": [42]},
	"custom_commands": {"hello": "hi"},
	"gatekeeper": {"enabled": True, "role": 9},
	"tickets": {"enabled": False, "category": 8, "welcome_message": "Custom"},
}


def test_merge_preserves_custom_settings():
	state = full_state(setup_plugin.PRESET_ADVANCED)
	state.prefill(EXISTING)
	state.apply_preset(setup_plugin.PRESET_ADVANCED)
	state.admin_role, state.mod_role, state.mute_role = ADMIN, MOD, MUTED
	state.mod_log, state.server_log = MODLOG, SERVERLOG
	generated = setup_plugin.build_generated_config(state, AUTHOR)
	merged = setup_plugin.merge_configs(EXISTING, generated, state)

	assert merged["nickname"] == "Captain"
	assert merged["web"] == {5: 1}
	assert merged["custom_commands"] == {"hello": "hi"}
	assert merged["gatekeeper"] == {"enabled": True, "role": 9}
	assert merged["access_control"][ADMIN]["overwrites"] == {"lockdown start": True}
	assert merged["access_control"][777]["level"] == 10
	assert merged["access_control"][MOD]["level"] == 90
	assert merged["infractions"] == {"mute_role": MUTED, "ban_purge_days": 3}
	assert merged["logs"][MODLOG][0] == "MEMBER_BAN"
	assert "MEMBER_WARN" in merged["logs"][MODLOG]
	assert merged["logs"][333] == ["MEMBER_JOIN"]
	assert merged["logs"][SERVERLOG] == setup_plugin.SERVER_LOG_EVENTS
	assert merged["anti_spam"] == {"enabled": True, "action": 3, "count": 9, "ignored_roles": [42]}
	assert merged["tickets"]["enabled"] is True
	assert merged["tickets"]["category"] == 8  # existing custom category kept
	assert merged["tickets"]["welcome_message"] == "Custom"
	assert EXISTING["infractions"]["mute_role"] == 1  # input not mutated
	assert setup_plugin.validate_config(merged) == []
	assert yaml.safe_load(setup_plugin.dump_yaml(merged)) == merged


def test_replace_keeps_web_and_nickname():
	state = full_state(setup_plugin.PRESET_BASIC)
	generated = setup_plugin.build_generated_config(state, AUTHOR)
	replaced = setup_plugin.replace_config(EXISTING, generated)
	assert replaced["nickname"] == "Captain"
	assert replaced["web"][5] == 1 and replaced["web"][AUTHOR] == 0
	assert "custom_commands" not in replaced
	assert setup_plugin.validate_config(replaced) == []


def test_prefill_from_existing():
	state = setup_plugin.SetupState()
	existing = dict(EXISTING)
	existing["strikes"] = {"enabled": True}
	state.prefill(existing)
	assert state.has_existing
	assert state.admin_role == ADMIN
	assert state.mute_role == 1
	assert state.mod_log == MODLOG
	assert state.server_log == 333
	assert "strikes" in state.features
	assert "automod" not in state.features
	assert state.preset == setup_plugin.PRESET_ADVANCED


def test_validation_catches_bad_values():
	assert setup_plugin.validate_config([]) != []
	bad = {"access_control": {"everyone": {"level": "x"}}, "anti_spam": {"action": 7},
		"logs": {MODLOG: "MEMBER_BAN"}, "strikes": {"thresholds": {3: {"action": "explode"}}}}
	errors = setup_plugin.validate_config(bad)
	assert len(errors) >= 4


def _member(admin=False, uid=10):
	return SimpleNamespace(id=uid, guild_permissions=SimpleNamespace(administrator=admin))


def test_permission_checks():
	guild = SimpleNamespace(owner_id=50)
	assert setup_plugin.can_run_setup(_member(admin=True), guild)
	assert not setup_plugin.can_run_setup(_member(admin=False), guild)
	assert setup_plugin.can_run_setup(_member(admin=False, uid=50), guild)
	assert setup_plugin.can_run_setup(_member(admin=False), guild, bot_owner=True)
	assert "Administrator" in setup_plugin.NO_PERMISSION_MESSAGE


@pytest.mark.asyncio
async def test_unconfigured_guild_allows_setup_only():
	bot = SimpleNamespace(is_global_admin=AsyncMock(return_value=False), get_config=AsyncMock(return_value={}), add_check=lambda c: None)
	checks = ChecksPlugin(bot)
	guild = SimpleNamespace()
	setup_ctx = SimpleNamespace(guild=guild, author=_member(), command=SimpleNamespace(name="setup", root_parent=None))
	assert await checks.is_configured(setup_ctx) is True
	other_ctx = SimpleNamespace(guild=guild, author=_member(), command=SimpleNamespace(name="ping", root_parent=None))
	with pytest.raises(Exception):
		await checks.is_configured(other_ctx)


async def _load_bot():
	bot = Core(loaded_config={
		"token": "t", "owner_ids": [1], "emojis": {}, "actions": {},
		"semi_public": {"gate_mode": "whitelist", "min_members": 50, "guild_allowlist": [], "guild_denylist": [], "check_on_startup": False},
	})
	await bot.setup_hook()
	return bot


@pytest.mark.asyncio
async def test_command_and_aliases_no_collisions():
	bot = await _load_bot()
	try:
		assert "Setup" in bot.cogs
		command = bot.get_command("setup")
		assert command is not None
		assert set(command.aliases) == {"wizard", "quickstart"}
		assert bot.get_command("wizard") is command
		assert bot.get_command("quickstart") is command
		assert bot.get_command("setupsupport") is not command
		seen = {}
		for cmd in bot.walk_commands():
			if cmd.parent is not None:
				continue
			for name in [cmd.name, *cmd.aliases]:
				assert name not in seen, f"collision on {name}: {seen.get(name)} and {cmd.qualified_name}"
				seen[name] = cmd.qualified_name
		categories = help_plugin.build_categories(bot, owner=False)
		utility = [c for c in categories if c.key == "utility"][0]
		assert command in utility.commands
	finally:
		await bot.close()


@pytest.mark.asyncio
async def test_wizard_views_fit_component_limits():
	state = full_state(setup_plugin.PRESET_ADVANCED)
	view = setup_plugin.SetupWizard(SimpleNamespace(), SimpleNamespace(get_role=lambda i: None, get_channel=lambda i: None), AUTHOR, state)
	assert view.timeout == 300
	for page in ("hub", "roles", "channels", "extras", "confirm"):
		view.page = page
		view.render()
		assert len(view.children) <= 25
		rows = {}
		for item in view.children:
			rows.setdefault(item.row, []).append(item)
		assert max(rows) <= 4
		for row, items in rows.items():
			assert len(items) <= 5
	embed = view.hub_embed()
	assert embed.colour.value == 0x5865F2
	await view.on_timeout()


class FakeConn:
	def __init__(self, store):
		self.store = store

	async def fetchval(self, query, gid):
		return self.store.get(gid)

	async def execute(self, query, gid, text):
		assert "guild_configs" in query and "ON CONFLICT" in query
		self.store[gid] = text


class FakeAcquire:
	def __init__(self, store):
		self.store = store

	async def __aenter__(self):
		return FakeConn(self.store)

	async def __aexit__(self, *exc):
		return False


@pytest.mark.asyncio
async def test_storage_roundtrip():
	store = {}
	bot = SimpleNamespace(postgres=SimpleNamespace(acquire=lambda: FakeAcquire(store)))
	assert await setup_plugin.load_existing(bot, 1) == ({}, None)
	config = setup_plugin.build_generated_config(full_state(setup_plugin.PRESET_BASIC), AUTHOR)
	await setup_plugin.save_config(bot, 1, setup_plugin.dump_yaml(config))
	loaded, raw = await setup_plugin.load_existing(bot, 1)
	assert loaded == config and isinstance(raw, str)


class FakeRole:
	def __hash__(self):
		return hash(self.id)

	def __eq__(self, other):
		return isinstance(other, FakeRole) and other.id == self.id

	def __init__(self, id, name):
		self.id = id
		self.name = name
		self.mention = f"<@&{id}>"

	def is_default(self):
		return False

	def __ge__(self, other):
		return False


class FakeMember(FakeRole):
	def __init__(self):
		super().__init__(9, "Pulse")
		self.top_role = FakeRole(50, "Pulse")
		self.guild_permissions = SimpleNamespace(manage_roles=True, manage_channels=True, administrator=False)


class FakeChannel:
	def __hash__(self):
		return hash(self.id)

	def __init__(self, id, name):
		self.id = id
		self.name = name
		self.mention = f"<#{id}>"
		self.perms = []

	def overwrites_for(self, role):
		return SimpleNamespace(send_messages=None, add_reactions=None)

	async def set_permissions(self, role, overwrite=None, reason=None):
		self.perms.append(role.id)


@pytest.mark.asyncio
async def test_auto_create_creates_and_skips_without_perms():
	state = setup_plugin.SetupState()
	created_roles, created_channels = [], []

	async def create_role(name, reason=None):
		role = FakeRole(900, name)
		created_roles.append(role)
		return role

	async def create_text_channel(name, overwrites=None, reason=None):
		channel = FakeChannel(901, name)
		created_channels.append(channel)
		return channel

	general = FakeChannel(1, "general")
	guild = SimpleNamespace(
		roles=[], text_channels=[general], channels=[general], owner_id=5,
		default_role=FakeRole(0, "@everyone"),
		me=FakeMember(),
		create_role=create_role, create_text_channel=create_text_channel, get_role=lambda i: None,
	)
	guild.default_role.is_default = lambda: True
	notes = await setup_plugin.auto_create_missing(guild, state)
	assert state.mute_role == 900 and state.mod_log == 901
	assert general.perms == [900]
	assert any("Created" in n for n in notes)

	state2 = setup_plugin.SetupState()
	guild.me.guild_permissions = SimpleNamespace(manage_roles=False, manage_channels=False, administrator=False)
	guild.roles = []
	guild.text_channels = [general]
	notes = await setup_plugin.auto_create_missing(guild, state2)
	assert state2.mute_role is None and state2.mod_log is None
	assert any("Manage Roles" in n for n in notes) and any("Manage Channels" in n for n in notes)


# ------------------------------------------------ new community modules

SUGGESTIONS = 222222222222222231
HONEYPOT = 222222222222222232


def community_state(preset=setup_plugin.PRESET_ADVANCED):
	state = full_state(preset)
	state.suggestions_channel = SUGGESTIONS
	state.honeypot_channel = HONEYPOT
	return state


def test_new_features_listed_and_in_advanced_preset():
	for key in ("suggestions", "honeypot", "self_roles"):
		assert key in setup_plugin.FEATURE_KEYS
		assert key in setup_plugin.PRESET_FEATURES[setup_plugin.PRESET_ADVANCED]
		assert key not in setup_plugin.PRESET_FEATURES[setup_plugin.PRESET_BASIC]
	assert len(setup_plugin.FEATURES) <= 25
	labels = {label for _, label, _ in setup_plugin.FEATURES}
	assert {"Suggestions Board", "Honeypot Trap", "Self-Role Panels"} <= labels


def test_advanced_generates_community_modules():
	config = setup_plugin.build_generated_config(community_state(), AUTHOR)
	assert config["suggestions"] == {"channel": SUGGESTIONS, "allow_threads": False, "dm_author": True}
	assert config["honeypot"] == {"channel": HONEYPOT, "action": "softban", "delete_message_seconds": 3600, "dm_user": True}
	assert config["self_roles"] == {"panels": {}}
	assert setup_plugin.validate_config(config) == []
	assert yaml.safe_load(setup_plugin.dump_yaml(config)) == config


def test_basic_preset_omits_community_modules_unless_toggled():
	state = community_state(setup_plugin.PRESET_BASIC)
	config = setup_plugin.build_generated_config(state)
	assert not {"suggestions", "honeypot", "self_roles"} & set(config)
	state.features.update({"suggestions", "honeypot", "self_roles"})
	config = setup_plugin.build_generated_config(state)
	assert config["suggestions"]["channel"] == SUGGESTIONS
	assert config["honeypot"]["channel"] == HONEYPOT
	assert "self_roles" in config


def test_community_modules_need_channels():
	state = full_state(setup_plugin.PRESET_ADVANCED)
	config = setup_plugin.build_generated_config(state)
	assert "suggestions" not in config and "honeypot" not in config
	notes = " ".join(setup_plugin.missing_requirements(state))
	assert "Suggestions Board needs" in notes and "Honeypot Trap needs" in notes and "-rolepanel create" in notes


def test_feature_toggle_off_community_modules():
	state = community_state()
	state.features -= {"suggestions", "honeypot", "self_roles"}
	config = setup_plugin.build_generated_config(state)
	assert not {"suggestions", "honeypot", "self_roles"} & set(config)


def test_prefill_community_modules():
	state = setup_plugin.SetupState()
	state.prefill({
		"suggestions": {"channel": SUGGESTIONS},
		"honeypot": {"channel": HONEYPOT, "action": "ban"},
		"self_roles": {"panels": {"colors": {}}},
	})
	assert state.suggestions_channel == SUGGESTIONS and state.honeypot_channel == HONEYPOT
	assert {"suggestions", "honeypot", "self_roles"} <= state.features

	state = setup_plugin.SetupState()
	state.prefill({"suggestions": {"channel": SUGGESTIONS, "enabled": False}})
	assert "suggestions" not in state.features


def test_merge_community_modules():
	existing = {
		"suggestions": {"channel": 5, "staff_roles": [7], "allow_threads": True},
		"honeypot": {"channel": 6, "action": "ban", "ignored_roles": [8]},
		"self_roles": {"panels": {"colors": {"mode": "buttons"}}},
	}
	state = community_state()
	state.prefill(existing)
	state.apply_preset(setup_plugin.PRESET_ADVANCED)
	state.suggestions_channel, state.honeypot_channel = SUGGESTIONS, HONEYPOT
	generated = setup_plugin.build_generated_config(state, AUTHOR)
	merged = setup_plugin.merge_configs(existing, generated, state)
	assert merged["suggestions"]["channel"] == SUGGESTIONS
	assert merged["suggestions"]["staff_roles"] == [7] and merged["suggestions"]["allow_threads"] is True
	assert merged["honeypot"]["channel"] == HONEYPOT
	assert merged["honeypot"]["action"] == "ban" and merged["honeypot"]["ignored_roles"] == [8]
	assert merged["self_roles"]["panels"] == {"colors": {"mode": "buttons"}}
	assert existing["suggestions"]["channel"] == 5

	# Unticking disables them on merge without deleting custom settings.
	state.features -= {"suggestions", "honeypot"}
	generated = setup_plugin.build_generated_config(state, AUTHOR)
	merged = setup_plugin.merge_configs(existing, generated, state)
	assert merged["suggestions"]["enabled"] is False and merged["suggestions"]["staff_roles"] == [7]
	assert "channel" not in merged["honeypot"] and merged["honeypot"]["ignored_roles"] == [8]

	# Merging into a config without these sections adds them.
	state = community_state()
	generated = setup_plugin.build_generated_config(state, AUTHOR)
	merged = setup_plugin.merge_configs({"nickname": "X"}, generated, state)
	assert merged["suggestions"]["channel"] == SUGGESTIONS and merged["honeypot"]["channel"] == HONEYPOT
	assert merged["self_roles"] == {"panels": {}}


def test_validation_checks_community_modules():
	assert setup_plugin.validate_config({"honeypot": {"channel": "abc"}})
	assert setup_plugin.validate_config({"honeypot": {"channel": 1, "action": "explode"}})
	assert setup_plugin.validate_config({"suggestions": []})
	assert setup_plugin.validate_config({"suggestions": {"channel": 1}, "honeypot": {"channel": 2, "action": "softban"}}) == []


def test_extra_channel_pages_within_limits():
	state = community_state()
	view = setup_plugin.SetupWizard(SimpleNamespace(), SimpleNamespace(get_role=lambda i: None, get_channel=lambda i: None), AUTHOR, state)
	view.page = "extras2"
	view.render()
	placeholders = [getattr(i, "placeholder", None) or getattr(i, "label", None) for i in view.children]
	assert "Suggestions channel" in placeholders and "Honeypot trap channel" in placeholders
	rows = {}
	for item in view.children:
		rows.setdefault(item.row, []).append(item)
	assert max(rows) <= 4 and len(view.children) <= 25
	view.page = "extras"
	view.render()
	assert any(getattr(i, "label", None) == "More Channels" for i in view.children)
	assert max(i.row for i in view.children) <= 4
	embed = view.hub_embed()
	text = "\n".join(f.value for f in embed.fields)
	assert "Suggestions Board" in text and "Honeypot Trap" in text and "Self-Role Panels" in text
