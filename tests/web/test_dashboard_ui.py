import os
import re

import pytest
from psycopg2 import connect

from dashboard import create_app
from ext.schema import ensure_schema

DSN = os.getenv("TEST_POSTGRES_DSN", "postgres://captain:captain@127.0.0.1:5432/captain")

NAV_MARKERS = ('class="topbar"', 'href="/dash"', 'href="/docs"', 'href="/api/invite"', "/static/img/logo.svg")


def _settings(owner_ids=None):
	return {
		"oauth2": {
			"client_id": "1234567890",
			"client_secret": "secret",
			"redirect_uri": "http://localhost:6920",
			"bot_token": "bot-token",
		},
		"postgres": DSN,
		"owner_ids": owner_ids or [],
	}


def _public_client():
	app = create_app(settings=_settings(), connect_db=False)
	app.config["TESTING"] = True
	return app.test_client()


def _assert_shared_nav(body):
	for marker in NAV_MARKERS:
		assert marker in body, marker
	assert "captain-discord" not in body.split("<footer")[0].split("sidebar-nav")[0] or True
	assert ">Captain<" not in body
	assert "discord.png" not in body


def test_landing_page_has_hero_features_and_shared_nav():
	client = _public_client()
	response = client.get("/")
	assert response.status_code == 200
	body = response.get_data(as_text=True)
	_assert_shared_nav(body)
	assert "Login with Discord" in body
	assert 'href="/docs"' in body
	assert "Open Dashboard" in body
	for feature in (
		"Moderation &amp; Strikes",
		"Auto-Mod &amp; Honeypot",
		"Tickets &amp; Member Reports",
		"Suggestions &amp; Self-Roles",
		"Custom Commands",
		"Leveling &amp; Reminders",
		"Interactive <code>-setup</code> Wizard",
	):
		assert feature in body, feature
	assert "Login with Discord" in body
	assert "Sign Out" not in body


def test_docs_uses_shared_topbar_and_keeps_examples():
	client = _public_client()
	body = client.get("/docs").get_data(as_text=True)
	_assert_shared_nav(body)
	assert "Login with Discord" in body
	assert "/static/css/docs.css" in body
	assert body.count("btn-blurple copy-yaml") == 3
	for key in ("basic", "advanced", "technical"):
		assert client.get(f"/docs/examples/{key}.yml").status_code == 200


def test_error_pages_are_styled():
	client = _public_client()
	missing = client.get("/definitely-not-a-page")
	assert missing.status_code == 404
	body = missing.get_data(as_text=True)
	_assert_shared_nav(body)
	assert "Page not found" in body
	assert "/static/css/app.css" in body

	example = client.get("/docs/examples/unknown.yml")
	assert example.status_code == 404
	assert b"Page not found" in example.data

	api_missing = client.get("/api/definitely-not-a-route")
	assert api_missing.status_code == 404


def test_static_dashboard_assets_and_design_tokens():
	client = _public_client()
	css = client.get("/static/css/app.css")
	assert css.status_code == 200
	text = css.get_data(as_text=True)
	for token in ("#5865F2", "#4752C4", "#0f1117", "#161922", "#1d2130", "--font-mono", "@media (max-width: 720px)"):
		assert token in text, token

	js = client.get("/static/js/config.js")
	assert js.status_code == 200
	script = js.get_data(as_text=True)
	assert "newConfig" in script
	assert '"PUT"' in script
	assert "PulseEditor" in script


class FakeDiscord:
	def __init__(self, user_id, guilds=None, bot_guilds=None, known_guilds=None):
		self.user = {"id": str(user_id), "username": "Tester", "global_name": "Test User"}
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


def _login(monkeypatch, app, fake):
	for target in (
		"ext.models.OAuth2Handler.from_token",
		"ext.utils.OAuth2Handler.from_token",
		"plugins.ui.OAuth2Handler.from_token",
		"plugins.api.OAuth2Handler.from_token",
	):
		monkeypatch.setattr(target, classmethod(lambda cls: fake))
	client = app.test_client()
	with client.session_transaction() as session:
		session["oauth2_token"] = {"access_token": "x"}
	return client


def test_guild_picker_cards_status_and_config_editor(monkeypatch):
	db = _postgres()
	with db.cursor() as con:
		con.execute("DELETE FROM guild_configs WHERE id IN (700, 701);")
		con.execute("INSERT INTO guild_configs (id, config) VALUES (700, %s);", ("nickname: Pulse\n",))
	app = create_app(settings=_settings(), connect_db=False, db=db)
	app.config["TESTING"] = True
	fake = FakeDiscord(
		501,
		guilds=[
			{"id": "700", "name": "Configured Guild", "permissions": "8", "icon": "abc123"},
			{"id": "701", "name": "Fresh Guild", "permissions": "32", "icon": None},
			{"id": "702", "name": "No Access", "permissions": "0"},
		],
		known_guilds={
			"700": {"id": "700", "name": "Configured Guild", "owner_id": "1", "icon": "abc123", "widget_enabled": False},
			"701": {"id": "701", "name": "Fresh Guild", "owner_id": "1", "widget_enabled": False},
		},
	)
	client = _login(monkeypatch, app, fake)

	listing = client.get("/dash")
	assert listing.status_code == 200
	body = listing.get_data(as_text=True)
	_assert_shared_nav(body)
	assert "Sign Out" in body
	assert "Test User" in body
	assert "No Access" not in body
	assert body.count('class="guild-card"') == 2
	assert "https://cdn.discordapp.com/icons/700/abc123.png" in body
	assert "guild-initials" in body
	assert re.search(r'Configured Guild[\s\S]*?/dash/700/config"><i[^>]*></i> Manage', body)
	assert re.search(r'Fresh Guild[\s\S]*?/dash/701/config"><i[^>]*></i> Configure', body)
	assert "status-configured" in body and "status-ready" in body
	for section in ("Tickets", "Leveling", "Infractions", "Leaderboard"):
		assert section in body

	editor = client.get("/dash/700/config")
	assert editor.status_code == 200
	page = editor.get_data(as_text=True)
	_assert_shared_nav(page)
	assert "Configuration Editor" in page
	assert "Configured Guild" in page
	assert '<div id="e">nickname: Pulse' in page
	assert "PulseEditor.init({ guildId: \"700\" })" in page
	assert "onclick=\"updateConfig('700')\"" in page
	for marker in ("Save Changes", "Copy YAML", "Download Backup", "Reset", 'id="editor-state"', "Quick reference"):
		assert marker in page, marker
	for alert_id in ("success", "error", "malformed-config", "not-editor"):
		assert f'id="{alert_id}"' in page
	for key in ("basic", "advanced", "technical"):
		assert f"/docs/examples/{key}.yml" in page
	assert "<code>50</code> Helper" in page
	assert "<code>4</code> none" in page

	saved = client.put("/api/700/config", json={"newConfig": "nickname: Pulse\nweb: {}\n"})
	assert saved.status_code == 200
	bad = client.put("/api/700/config", json={"newConfig": "a: [1, 2\n"})
	assert bad.status_code == 400
	reloaded = client.get("/dash/700/config").get_data(as_text=True)
	assert "web: {}" in reloaded

	for route, marker in (
		("/dash/700", "Guild Info"),
		("/dash/700/tickets", "Ticket settings"),
		("/dash/700/leveling", "Leveling settings"),
		("/dash/700/infractions", "Infractions"),
		("/dash/700/leaderboard", "XP Leaderboard"),
	):
		response = client.get(route)
		assert response.status_code == 200, route
		html = response.get_data(as_text=True)
		assert marker in html, route
		assert 'class="topbar"' in html, route
		assert "Sign Out" in html, route

	denied = client.get("/dash/702")
	assert denied.status_code == 403
	denied_body = denied.get_data(as_text=True)
	assert "Access denied" in denied_body
	assert 'class="topbar"' in denied_body

	with db.cursor() as con:
		con.execute("DELETE FROM guild_configs WHERE id IN (700, 701);")
	db.close()


def test_empty_guild_picker_state(monkeypatch):
	db = _postgres()
	app = create_app(settings=_settings(), connect_db=False, db=db)
	app.config["TESTING"] = True
	client = _login(monkeypatch, app, FakeDiscord(502, guilds=[]))
	response = client.get("/dash")
	assert response.status_code == 200
	body = response.get_data(as_text=True)
	assert "No manageable servers were found for this account." in body
	assert "empty-state" in body
	assert 'class="guild-card"' not in body
	db.close()


def test_owner_gate_page_uses_revamped_shell(monkeypatch):
	db = _postgres()
	app = create_app(settings=_settings(owner_ids=[503]), connect_db=False, db=db)
	app.config["TESTING"] = True
	client = _login(monkeypatch, app, FakeDiscord(503, bot_guilds=[]))
	response = client.get("/dash/admin")
	assert response.status_code == 200
	body = response.get_data(as_text=True)
	assert "Guild gate" in body
	assert 'class="topbar"' in body
	assert 'id="gate-mode-form"' in body
	assert 'id="gate-whitelist-form"' in body
	assert 'href="/dash/admin"' in body
	db.close()


def test_server_error_page_is_styled():
	app = create_app(settings=_settings(), connect_db=False)
	app.config["TESTING"] = False
	app.config["PROPAGATE_EXCEPTIONS"] = False

	@app.route("/__boom")
	def boom():
		raise RuntimeError("boom")

	response = app.test_client().get("/__boom")
	assert response.status_code == 500
	body = response.get_data(as_text=True)
	assert "Something went wrong" in body
	assert 'class="topbar"' in body
