from pathlib import Path

from core.config import apply_env_overrides, load_config


def test_apply_env_overrides(monkeypatch):
	monkeypatch.setenv("DISCORD_TOKEN", "token-from-env")
	monkeypatch.setenv("OWNER_IDS", "11,22")
	monkeypatch.setenv("POSTGRES_DSN", "postgres://captain:captain@db:5432/captain")
	monkeypatch.setenv("REDIS_HOST", "redis")
	monkeypatch.setenv("REDIS_PORT", "6380")
	monkeypatch.setenv("GATE_MODE", "member_count")
	monkeypatch.setenv("ENFORCE_MEMBER_GATE", "false")
	monkeypatch.setenv("MIN_MEMBERS", "75")
	monkeypatch.setenv("GUILD_ALLOWLIST", "100,200")
	monkeypatch.setenv("GUILD_DENYLIST", "300")

	config = apply_env_overrides({"token": "old", "semi_public": {"min_members": 10}})

	assert config["token"] == "token-from-env"
	assert config["owner_ids"] == [11, 22]
	assert config["postgres"].endswith("/captain")
	assert config["redis"]["host"] == "redis"
	assert config["redis"]["port"] == 6380
	assert config["semi_public"]["gate_mode"] == "member_count"
	assert config["semi_public"]["enforce_member_gate"] is False
	assert config["semi_public"]["min_members"] == 75
	assert config["semi_public"]["guild_allowlist"] == [100, 200]
	assert config["semi_public"]["guild_denylist"] == [300]


def test_default_gate_mode_is_whitelist(monkeypatch):
	monkeypatch.delenv("GATE_MODE", raising=False)
	monkeypatch.delenv("ENFORCE_MEMBER_GATE", raising=False)
	config = apply_env_overrides({})
	assert config["semi_public"]["gate_mode"] == "whitelist"


def test_legacy_enforce_member_gate_false_maps_to_open(monkeypatch):
	monkeypatch.delenv("GATE_MODE", raising=False)
	monkeypatch.setenv("ENFORCE_MEMBER_GATE", "false")
	config = apply_env_overrides({})
	assert config["semi_public"]["gate_mode"] == "open"


def test_load_config_reads_yaml(tmp_path, monkeypatch):
	config_path = tmp_path / "config.yml"
	config_path.write_text(
		"token: yaml-token\n"
		"semi_public:\n"
		"  gate_mode: whitelist\n"
		"  min_members: 50\n"
		"  guild_allowlist: [5]\n"
		"  guild_denylist: []\n",
		encoding="utf-8",
	)
	monkeypatch.delenv("DISCORD_TOKEN", raising=False)
	monkeypatch.delenv("MIN_MEMBERS", raising=False)
	monkeypatch.delenv("GATE_MODE", raising=False)
	monkeypatch.delenv("ENFORCE_MEMBER_GATE", raising=False)
	monkeypatch.setattr("core.constants.CONFIG_ENABLED", True)
	monkeypatch.setattr("core.constants.CONFIG_PATH", str(config_path))

	loaded = load_config(str(config_path))
	assert loaded["token"] == "yaml-token"
	assert loaded["semi_public"]["gate_mode"] == "whitelist"
	assert loaded["semi_public"]["min_members"] == 50
	assert loaded["semi_public"]["guild_allowlist"] == [5]
	assert Path(config_path).is_file()


def test_example_config_contains_gate_defaults():
	example = Path(__file__).resolve().parents[2] / "bot" / "config.example.yml"
	text = example.read_text(encoding="utf-8")
	assert "gate_mode: whitelist" in text
	assert "min_members: 50" in text
	assert "guild_allowlist:" in text
	assert "guild_denylist:" in text
