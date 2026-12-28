from ext.gate import GateSettings, evaluate_guild_gate, normalize_gate_mode


def test_default_mode_is_strict_whitelist():
	assert normalize_gate_mode(None) == "whitelist"
	settings = GateSettings()
	assert settings.gate_mode == "whitelist"
	decision = evaluate_guild_gate(99, 500, settings)
	assert decision.allowed is False
	assert decision.reason == "not_whitelisted"


def test_whitelist_mode_allows_only_listed_guilds():
	settings = GateSettings(gate_mode="whitelist", guild_allowlist=(42,), guild_denylist=())
	assert evaluate_guild_gate(42, 1, settings).allowed is True
	assert evaluate_guild_gate(42, 1, settings).reason == "allowlist"
	assert evaluate_guild_gate(7, 500, settings).allowed is False
	assert evaluate_guild_gate(7, 500, settings).reason == "not_whitelisted"


def test_denylist_always_rejects():
	settings = GateSettings(gate_mode="open", guild_allowlist=(1,), guild_denylist=(1,))
	decision = evaluate_guild_gate(1, 500, settings)
	assert decision.allowed is False
	assert decision.reason == "denylist"


def test_allowlist_bypasses_member_threshold():
	settings = GateSettings(gate_mode="member_count", min_members=50, guild_allowlist=(42,), guild_denylist=())
	decision = evaluate_guild_gate(42, 3, settings)
	assert decision.allowed is True
	assert decision.reason == "allowlist"


def test_member_threshold_rejects_small_guilds():
	settings = GateSettings(gate_mode="member_count", min_members=50)
	decision = evaluate_guild_gate(99, 49, settings)
	assert decision.allowed is False
	assert decision.reason == "min_members"


def test_member_threshold_allows_large_guilds():
	settings = GateSettings(gate_mode="member_count", min_members=50)
	decision = evaluate_guild_gate(99, 50, settings)
	assert decision.allowed is True
	assert decision.reason == "ok"


def test_open_mode_allows_guilds_except_denylist():
	settings = GateSettings(gate_mode="open", min_members=50, guild_denylist=(7,))
	assert evaluate_guild_gate(8, 1, settings).allowed is True
	assert evaluate_guild_gate(7, 100, settings).allowed is False


def test_legacy_disabled_gate_maps_to_open():
	assert normalize_gate_mode(None, enforce_member_gate=False) == "open"
	settings = GateSettings.from_mapping({"enforce_member_gate": False, "guild_denylist": [7]})
	assert settings.gate_mode == "open"
	assert evaluate_guild_gate(8, 1, settings).allowed is True
	assert evaluate_guild_gate(7, 100, settings).allowed is False


def test_settings_from_mapping_defaults_to_whitelist_and_merges_runtime_allowlist():
	settings = GateSettings.from_mapping(
		{"min_members": 50, "guild_allowlist": [1], "guild_denylist": [2]},
		extra_allowlist=[3],
	)
	assert settings.gate_mode == "whitelist"
	assert settings.guild_allowlist == (1, 3)
	assert settings.guild_denylist == (2,)
	assert evaluate_guild_gate(3, 1, settings).allowed is True
	assert evaluate_guild_gate(9, 500, settings).allowed is False
