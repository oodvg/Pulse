import os

import pytest
from psycopg2 import connect

from dashboard import create_app
from ext.schema import ensure_schema
from manage import add_global_admin

DSN = os.getenv("TEST_POSTGRES_DSN", "postgres://captain:captain@127.0.0.1:5432/captain")


class FakeDiscord:
	def __init__(self, user_id, guilds=None, bot_guilds=None, known_guilds=None):
		self.user = {"id": str(user_id), "username": "Tester"}
		self._guilds = guilds or []
		self._bot_guilds = bot_guilds or []
		self._known = known_guilds or {}

	@property
	def guilds(self):
		return self._guilds

	def bot_guilds(self):
		return self._bot_guilds

	def get_guild(self, guild_id, with_counts=True):
		return self._known.get(str(guild_id))


def _postgres():
	try:
		connection = connect(DSN)
	except Exception as exc:
		pytest.skip(f"Postgres is not available: {exc}")
	connection.set_session(autocommit=True)
	ensure_schema(connection)
	return connection


def _app(db, owner_ids=None):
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
		},
		connect_db=False,
		db=db,
	)
	app.config["TESTING"] = True
	return app


def test_regular_user_cannot_open_unmanaged_guild(monkeypatch):
	db = _postgres()
	app = _app(db)
	fake = FakeDiscord(
		42,
		guilds=[{"id": "100", "name": "Mine", "permissions": "0"}],
		known_guilds={"200": {"id": "200", "name": "Other", "owner_id": "1"}},
	)
	monkeypatch.setattr("ext.models.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("ext.utils.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("plugins.ui.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	client = app.test_client()
	with client.session_transaction() as session:
		session["oauth2_token"] = {"access_token": "x"}
	denied = client.get("/dash/200")
	assert denied.status_code == 403
	listing = client.get("/dash")
	assert listing.status_code == 200
	assert b"Other" not in listing.data
	assert b"Global Admin" not in listing.data
	db.close()


def test_global_admin_can_manage_any_bot_guild(monkeypatch):
	db = _postgres()
	add_global_admin(77, dsn=DSN)
	app = _app(db)
	fake = FakeDiscord(
		77,
		guilds=[],
		bot_guilds=[{"id": "200", "name": "Other"}],
		known_guilds={"200": {"id": "200", "name": "Other", "owner_id": "1", "widget_enabled": False}},
	)
	monkeypatch.setattr("ext.models.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("ext.utils.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("plugins.ui.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("plugins.api.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	client = app.test_client()
	with client.session_transaction() as session:
		session["oauth2_token"] = {"access_token": "x"}

	listing = client.get("/dash")
	assert listing.status_code == 200
	body = listing.get_data(as_text=True)
	assert "Global Admin" in body
	assert "Other" in body
	assert "every server Pulse is in" in body
	assert "Gate" not in body
	assert client.get("/dash/admin").status_code == 403

	overview = client.get("/dash/200")
	assert overview.status_code == 200
	assert b"Other" in overview.data

	tickets = client.get("/dash/200/tickets")
	assert tickets.status_code == 200
	assert b"Ticket settings" in tickets.data

	saved = client.put(
		"/api/200/tickets",
		json={
			"enabled": True,
			"category": "11",
			"staff_roles": "22,33",
			"log_channel": "44",
			"panel_channel": "55",
			"welcome_message": "Hello",
			"max_open_per_user": 1,
		},
	)
	assert saved.status_code == 200
	assert saved.get_json()["settings"]["enabled"] is True
	assert saved.get_json()["settings"]["staff_roles"] == [22, 33]

	with db.cursor() as con:
		con.execute("DELETE FROM global_admins WHERE user_id = 77;")
		con.execute("DELETE FROM guild_configs WHERE id = 200;")
	db.close()


def test_owner_ids_count_as_global_admin(monkeypatch):
	db = _postgres()
	app = _app(db, owner_ids=[88])
	fake = FakeDiscord(
		88,
		bot_guilds=[{"id": "300", "name": "Owner Guild"}],
		known_guilds={"300": {"id": "300", "name": "Owner Guild", "owner_id": "1"}},
	)
	monkeypatch.setattr("ext.models.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("ext.utils.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("plugins.ui.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	client = app.test_client()
	with client.session_transaction() as session:
		session["oauth2_token"] = {"access_token": "x"}
	response = client.get("/dash/300")
	assert response.status_code == 200
	listing = client.get("/dash")
	assert listing.status_code == 200
	assert b"Gate" in listing.data
	assert client.get("/dash/admin").status_code == 200
	db.close()
