import os

import pytest
from psycopg2 import connect

from dashboard import create_app
from ext.gate import gate_snapshot, list_whitelisted_guilds
from ext.schema import ensure_schema
from manage import add_global_admin

DSN = os.getenv("TEST_POSTGRES_DSN", "postgres://captain:captain@127.0.0.1:5432/captain")


class FakeDiscord:
	def __init__(self, user_id):
		self.user = {"id": str(user_id), "username": "Admin"}
		self._guilds = []

	@property
	def guilds(self):
		return self._guilds

	def bot_guilds(self):
		return []

	def get_guild(self, guild_id, with_counts=True):
		return None


def _postgres():
	try:
		connection = connect(DSN)
	except Exception as exc:
		pytest.skip(f"Postgres is not available: {exc}")
	connection.set_session(autocommit=True)
	ensure_schema(connection)
	return connection


def _client(db, user_id, monkeypatch, owner_ids=None):
	app = create_app(
		settings={
			"oauth2": {
				"client_id": "1",
				"client_secret": "s",
				"redirect_uri": "http://localhost:6920",
				"bot_token": "t",
			},
			"postgres": DSN,
			"owner_ids": owner_ids or [],
			"semi_public": {"gate_mode": "whitelist", "guild_allowlist": [111]},
		},
		connect_db=False,
		db=db,
	)
	app.config["TESTING"] = True
	fake = FakeDiscord(user_id)
	monkeypatch.setattr("ext.models.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("ext.utils.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("plugins.ui.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("plugins.api.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	client = app.test_client()
	with client.session_transaction() as session:
		session["oauth2_token"] = {"access_token": "x"}
	return client


def test_regular_user_cannot_manage_gate(monkeypatch):
	db = _postgres()
	client = _client(db, 42, monkeypatch)
	assert client.get("/dash/admin").status_code == 403
	assert client.post("/api/admin/gate/whitelist", json={"guild_id": 55}).status_code == 403
	db.close()


def test_non_owner_global_admin_cannot_manage_gate(monkeypatch):
	db = _postgres()
	add_global_admin(77, dsn=DSN)
	client = _client(db, 77, monkeypatch)
	assert client.get("/dash/admin").status_code == 403
	assert client.get("/dash/gate").status_code == 403
	assert client.get("/api/admin/gate").status_code == 403
	assert client.post("/api/admin/gate/whitelist", json={"guild_id": 55}).status_code == 403
	assert client.delete("/api/admin/gate/whitelist/55").status_code == 403
	assert client.put("/api/admin/gate/mode", json={"mode": "open"}).status_code == 403
	listing = client.get("/dash")
	assert listing.status_code == 200
	assert b"Gate" not in listing.data
	with db.cursor() as con:
		con.execute("DELETE FROM global_admins WHERE user_id = 77;")
	db.close()


def test_owner_can_manage_whitelist_and_mode(monkeypatch):
	db = _postgres()
	guild_id = 900201
	with db.cursor() as con:
		con.execute("DELETE FROM guild_gate_allowlist WHERE guild_id = %s;", (guild_id,))
		con.execute("DELETE FROM guild_gate_settings WHERE key = 'gate_mode';")

	client = _client(db, 88, monkeypatch, owner_ids=[88])
	page = client.get("/dash/admin")
	assert page.status_code == 200
	assert b"Guild gate" in page.data
	assert b"whitelist" in page.data
	assert b"111" in page.data

	added = client.post("/api/admin/gate/whitelist", json={"guild_id": guild_id})
	assert added.status_code == 200
	assert guild_id in list_whitelisted_guilds(db)

	mode = client.put("/api/admin/gate/mode", json={"mode": "member_count"})
	assert mode.status_code == 200
	assert mode.get_json()["gate"]["mode"] == "member_count"

	removed = client.delete(f"/api/admin/gate/whitelist/{guild_id}")
	assert removed.status_code == 200
	assert guild_id not in list_whitelisted_guilds(db)
	assert 111 in gate_snapshot(db, {"semi_public": {"guild_allowlist": [111]}})["config_allowlist"]

	with db.cursor() as con:
		con.execute("DELETE FROM guild_gate_allowlist WHERE guild_id = %s;", (guild_id,))
		con.execute("DELETE FROM guild_gate_settings WHERE key = 'gate_mode';")
	db.close()
