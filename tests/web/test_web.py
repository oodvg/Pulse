import compileall
from pathlib import Path

from dashboard import create_app


def _client():
	app = create_app(
		settings={
			"oauth2": {
				"client_id": "1234567890",
				"client_secret": "secret",
				"redirect_uri": "http://localhost:6920",
				"bot_token": "bot-token",
			},
			"postgres": None,
		},
		connect_db=False,
	)
	app.config["TESTING"] = True
	return app.test_client()


def test_index_uses_new_logo_and_blurple_login():
	client = _client()
	response = client.get("/")
	assert response.status_code == 200
	body = response.get_data(as_text=True)
	assert "/static/img/logo.svg" in body
	assert "Pulse" in body
	assert "Captain" not in body
	assert "Login with Discord" in body
	assert "favicon.ico" not in body
	assert "discord.png" not in body


def test_health_and_static_logo():
	client = _client()
	health = client.get("/health")
	assert health.status_code == 200
	assert health.get_json()["status"] == "ok"

	logo = client.get("/static/img/logo.svg")
	assert logo.status_code == 200
	assert b"#5865F2" in logo.data
	assert b"#7289DA" in logo.data
	assert b"Pulse waveform logo" in logo.data
	assert b"shield" not in logo.data.lower()


def test_login_requires_oauth_client_id():
	app = create_app(
		settings={"oauth2": {"client_id": None, "client_secret": "s", "redirect_uri": "http://localhost:6920", "bot_token": "t"}},
		connect_db=False,
	)
	client = app.test_client()
	response = client.get("/api/login")
	assert response.status_code == 503
	assert b"OAuth is not configured" in response.data


def test_dashboard_requires_auth():
	client = _client()
	response = client.get("/dash", follow_redirects=False)
	assert response.status_code in {301, 302}
	assert "/api/login" in response.headers["Location"]


def test_templates_render_dashboard_shell():
	app = create_app(
		settings={"oauth2": {"client_id": "1", "client_secret": "s", "redirect_uri": "http://localhost:6920", "bot_token": "t"}},
		connect_db=False,
	)
	with app.app_context():
		from flask import render_template

		html = render_template(
			"dash/guilds.html",
			guilds=[{"id": "1", "name": "Example"}],
			discord=None,
			user_name="Tester",
			user_avatar="/static/img/logo.svg",
		)
		assert "Pulse" in html
		assert "Captain Dashboard" not in html
		assert ">Captain<" not in html
		assert "captain-discord/captain" in html
		assert "/static/img/logo.svg" in html
		assert "Your servers" in html
		assert "guild-card" in html
		assert "Tickets" in html
		assert "Leveling" in html


def test_web_modules_compile():
	web_dir = Path(__file__).resolve().parents[2] / "web"
	assert compileall.compile_dir(str(web_dir), quiet=1, force=True)


def test_no_original_captain_logo_assets():
	root = Path(__file__).resolve().parents[2]
	forbidden = [
		root / "web" / "static" / "img" / "favicon.ico",
		root / "web" / "static" / "img" / "discord.png",
		root / "docs" / "img" / "logo.png",
	]
	for path in forbidden:
		assert not path.exists()
