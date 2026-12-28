import os
import re

import pytest
from psycopg2 import connect

from dashboard import create_app
from ext.leveling import list_leaderboard, load_leveling_settings, save_leveling_settings
from ext.schema import ensure_schema

DSN = os.getenv("TEST_POSTGRES_DSN", "postgres://captain:captain@127.0.0.1:5432/captain")


class FakeDiscord:
	def __init__(self, user_id):
		self.user = {"id": str(user_id), "username": "Admin"}
		self._guilds = [{"id": "400", "name": "Level Guild", "permissions": "8"}]

	@property
	def guilds(self):
		return self._guilds

	def get_guild(self, guild_id, with_counts=True):
		return {"id": str(guild_id), "name": "Level Guild", "owner_id": "1"}


def _postgres():
	try:
		connection = connect(DSN)
	except Exception as exc:
		pytest.skip(f"Postgres is not available: {exc}")
	connection.set_session(autocommit=True)
	ensure_schema(connection)
	return connection


def test_leveling_settings_round_trip():
	db = _postgres()
	saved = save_leveling_settings(
		db,
		400,
		{
			"enabled": True,
			"xp_min": 12,
			"xp_max": 18,
			"cooldown": 45,
			"ignored_channels": "11,12",
			"ignored_roles": "21",
			"announce_channel": "none",
			"role_rewards": "5:99",
		},
	)
	assert saved["enabled"] is True
	assert saved["cooldown"] == 45
	assert saved["ignored_channels"] == [11, 12]
	assert saved["role_rewards"] == {"5": 99}
	loaded = load_leveling_settings(db, 400)
	assert loaded["announce_channel"] == "none"
	with db.cursor() as con:
		con.execute("DELETE FROM guild_configs WHERE id = 400;")
	db.close()


def test_leveling_dashboard_pages(monkeypatch):
	db = _postgres()
	save_leveling_settings(db, 400, {"enabled": True, "cooldown": 60})
	with db.cursor() as con:
		con.execute("DELETE FROM guild_xp WHERE guild_id = 400;")
		con.execute(
			"""INSERT INTO guild_xp (guild_id, user_id, xp, level, last_xp_at)
			   VALUES (400, 123, 250, 2, NOW());"""
		)

	app = create_app(
		settings={
			"oauth2": {
				"client_id": "1",
				"client_secret": "s",
				"redirect_uri": "http://localhost:6920",
				"bot_token": "t",
			},
			"postgres": DSN,
			"owner_ids": [],
		},
		connect_db=False,
		db=db,
	)
	app.config["TESTING"] = True
	fake = FakeDiscord(55)
	monkeypatch.setattr("ext.models.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("ext.utils.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("plugins.ui.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	monkeypatch.setattr("plugins.api.OAuth2Handler.from_token", classmethod(lambda cls: fake))
	client = app.test_client()
	with client.session_transaction() as session:
		session["oauth2_token"] = {"access_token": "x"}

	page = client.get("/dash/400/leveling")
	assert page.status_code == 200
	assert b"Leveling settings" in page.data
	assert b"Cooldown seconds" in page.data

	board = client.get("/dash/400/leaderboard")
	assert board.status_code == 200
	assert b"XP Leaderboard" in board.data
	assert b"123" in board.data
	assert re.search(rb"\d{2}:\d{2}:\d{2}\.\d+", board.data) is None
	assert list_leaderboard(db, 400)[0][0] == 123

	saved = client.put(
		"/api/400/leveling",
		json={"enabled": True, "xp_min": 20, "xp_max": 30, "cooldown": 90, "announce_channel": "current"},
	)
	assert saved.status_code == 200
	assert saved.get_json()["settings"]["xp_min"] == 20
	assert saved.get_json()["settings"]["cooldown"] == 90

	invalid = client.put("/api/400/leveling", json={"announce_channel": "not-a-channel"})
	assert invalid.status_code == 400

	with db.cursor() as con:
		con.execute("DELETE FROM guild_xp WHERE guild_id = 400;")
		con.execute("DELETE FROM guild_configs WHERE id = 400;")
	db.close()
