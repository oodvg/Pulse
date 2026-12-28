import os
import subprocess
import sys
from pathlib import Path

import pytest
from psycopg2 import connect

from manage import (
	add_global_admin,
	add_whitelisted_guild,
	list_allowlisted_guilds,
	list_global_admins,
	main,
	remove_global_admin,
	remove_whitelisted_guild,
)

DSN = os.getenv("TEST_POSTGRES_DSN", "postgres://captain:captain@127.0.0.1:5432/captain")
WEB_DIR = Path(__file__).resolve().parents[2] / "web"
MANAGE = WEB_DIR / "manage.py"


def _db():
	try:
		connection = connect(DSN)
	except Exception as exc:
		pytest.skip(f"Postgres is not available: {exc}")
	connection.set_session(autocommit=True)
	return connection


def test_manage_py_is_executable_cli():
	assert MANAGE.is_file()
	assert os.access(MANAGE, os.X_OK)
	assert MANAGE.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3")


def test_manage_global_admin_round_trip(monkeypatch):
	monkeypatch.delenv("OWNER_IDS", raising=False)
	connection = _db()
	user_id = 900001
	try:
		with connection.cursor() as con:
			con.execute("DELETE FROM global_admins WHERE user_id = %s;", (user_id,))
		assert "added" in add_global_admin(user_id, dsn=DSN)
		listed = dict(list_global_admins(dsn=DSN))
		assert listed[user_id] == "db"
		assert "removed" in remove_global_admin(user_id, dsn=DSN)
		listed = dict(list_global_admins(dsn=DSN))
		assert user_id not in listed
	finally:
		with connection.cursor() as con:
			con.execute("DELETE FROM global_admins WHERE user_id = %s;", (user_id,))
		connection.close()


def test_manage_cli_commands(monkeypatch):
	monkeypatch.setenv("POSTGRES_DSN", DSN)
	monkeypatch.setenv("CONFIG_ENABLED", "false")
	_db().close()
	user_id = 900002
	env = os.environ.copy()
	env["POSTGRES_DSN"] = DSN
	env["CONFIG_ENABLED"] = "false"
	env["PYTHONPATH"] = str(WEB_DIR)
	try:
		added = subprocess.run(
			[sys.executable, str(MANAGE), "add-global-admin", str(user_id)],
			check=True,
			capture_output=True,
			text=True,
			env=env,
			cwd=str(WEB_DIR),
		)
		assert f"added {user_id}" in added.stdout
		listed = subprocess.run(
			[sys.executable, str(MANAGE), "list-global-admins"],
			check=True,
			capture_output=True,
			text=True,
			env=env,
			cwd=str(WEB_DIR),
		)
		assert str(user_id) in listed.stdout
		removed = subprocess.run(
			[sys.executable, str(MANAGE), "remove-global-admin", str(user_id)],
			check=True,
			capture_output=True,
			text=True,
			env=env,
			cwd=str(WEB_DIR),
		)
		assert str(user_id) in removed.stdout
	finally:
		connection = connect(DSN)
		connection.set_session(autocommit=True)
		with connection.cursor() as con:
			con.execute("DELETE FROM global_admins WHERE user_id = %s;", (user_id,))
		connection.close()


def test_owner_ids_remain_listed(monkeypatch):
	monkeypatch.setenv("OWNER_IDS", "900003")
	monkeypatch.setenv("CONFIG_ENABLED", "false")
	_db().close()
	rows = dict(list_global_admins(dsn=DSN))
	assert 900003 in rows
	assert "env" in rows[900003]
	assert main(["--dsn", DSN, "list-global-admins"]) == 0


def test_manage_whitelist_round_trip():
	connection = _db()
	guild_id = 900101
	try:
		with connection.cursor() as con:
			con.execute("DELETE FROM guild_gate_allowlist WHERE guild_id = %s;", (guild_id,))
		assert "whitelisted" in add_whitelisted_guild(guild_id, dsn=DSN)
		assert guild_id in list_allowlisted_guilds(dsn=DSN)
		assert "removed" in remove_whitelisted_guild(guild_id, dsn=DSN)
		assert guild_id not in list_allowlisted_guilds(dsn=DSN)
	finally:
		with connection.cursor() as con:
			con.execute("DELETE FROM guild_gate_allowlist WHERE guild_id = %s;", (guild_id,))
		connection.close()


def test_manage_whitelist_cli_commands(monkeypatch):
	monkeypatch.setenv("POSTGRES_DSN", DSN)
	monkeypatch.setenv("CONFIG_ENABLED", "false")
	_db().close()
	guild_id = 900102
	env = os.environ.copy()
	env["POSTGRES_DSN"] = DSN
	env["CONFIG_ENABLED"] = "false"
	env["PYTHONPATH"] = str(WEB_DIR)
	try:
		added = subprocess.run(
			[sys.executable, str(MANAGE), "whitelist-guild", str(guild_id)],
			check=True,
			capture_output=True,
			text=True,
			env=env,
			cwd=str(WEB_DIR),
		)
		assert f"whitelisted guild {guild_id}" in added.stdout
		listed = subprocess.run(
			[sys.executable, str(MANAGE), "list-whitelisted-guilds"],
			check=True,
			capture_output=True,
			text=True,
			env=env,
			cwd=str(WEB_DIR),
		)
		assert str(guild_id) in listed.stdout
		removed = subprocess.run(
			[sys.executable, str(MANAGE), "unwhitelist-guild", str(guild_id)],
			check=True,
			capture_output=True,
			text=True,
			env=env,
			cwd=str(WEB_DIR),
		)
		assert str(guild_id) in removed.stdout
	finally:
		connection = connect(DSN)
		connection.set_session(autocommit=True)
		with connection.cursor() as con:
			con.execute("DELETE FROM guild_gate_allowlist WHERE guild_id = %s;", (guild_id,))
		connection.close()
