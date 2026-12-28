import html
import re
from pathlib import Path

import yaml

from dashboard import create_app

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_KEYS = ("basic", "advanced", "technical")
LOG_EVENTS = (
	"MEMBER_BAN", "MEMBER_TEMPBAN", "MEMBER_BAN_EXPIRE", "MEMBER_UNBAN", "MEMBER_KICK",
	"MEMBER_MUTE", "MEMBER_REMUTE", "MEMBER_TEMPMUTE", "MEMBER_MUTE_EXPIRE", "MEMBER_UNMUTE",
	"MEMBER_WARN", "LOCKDOWN", "LOCKDOWN_TEMP", "LOCKDOWN_EXPIRE", "LOCKDOWN_CANCEL",
	"MESSAGE_EDIT", "MESSAGE_DELETE", "MESSAGE_BULK_DELETE", "MEMBER_JOIN", "MEMBER_LEAVE",
	"ROLE_CREATE", "ROLE_DELETE", "CHANNEL_CREATE", "CHANNEL_DELETE",
	"NICKNAME_ADD", "NICKNAME_CHANGE", "NICKNAME_REMOVE",
)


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


def _blocks(body):
	found = re.findall(r'<code id="yaml-(\w+)" data-example="\w+">(.*?)</code>', body, re.S)
	return {key: html.unescape(text) for key, text in found}


def test_docs_route_returns_examples_with_valid_yaml():
	client = _client()
	for route in ("/docs", "/docs/"):
		response = client.get(route)
		assert response.status_code == 200
		body = response.get_data(as_text=True)
		assert "Pulse" in body
		assert "/static/css/app.css" in body
		assert "/static/css/docs.css" in body
		assert body.count("btn-blurple copy-yaml") == 3

		blocks = _blocks(body)
		assert set(blocks) == set(EXAMPLE_KEYS)
		for key, text in blocks.items():
			parsed = yaml.safe_load(text)
			assert isinstance(parsed, dict), key
			assert "access_control" in parsed, key
			repo_copy = (ROOT / "docs" / "examples" / f"{key}.yml").read_text(encoding="utf-8")
			assert text == repo_copy, f"{key} example differs between web and docs/"

	for anchor in (
		"examples", "getting-started", "moderation", "logging", "automod",
		"tickets-leveling", "nickname-requests", "roles-starboard", "info-fun", "owner",
	):
		assert f'id="{anchor}"' in body

	for command in ("-invite", "-strikes", "-clearstrikes", "-nickrequest", "-cancelnick", "-userinfo", "-serverinfo", "-8ball", "-poll", "-setupsupport", "-help"):
		assert command in body


def test_technical_example_lists_every_log_event():
	technical = yaml.safe_load((ROOT / "docs" / "examples" / "technical.yml").read_text(encoding="utf-8"))
	events = {event for channel_events in technical["logs"].values() for event in channel_events}
	assert set(LOG_EVENTS) <= events
	assert len(LOG_EVENTS) == 27
	for key in ("anti_ping_spam", "anti_curse", "bot_filter", "gatekeeper", "reaction_roles", "custom_commands", "stat_counters"):
		assert key in technical


def test_example_ids_are_integers():
	for key in EXAMPLE_KEYS:
		parsed = yaml.safe_load((ROOT / "docs" / "examples" / f"{key}.yml").read_text(encoding="utf-8"))
		assert all(isinstance(uid, int) for uid in parsed["web"])
		assert all(isinstance(cid, int) for cid in parsed["logs"])
		assert isinstance(parsed["infractions"]["mute_role"], int)


def test_docs_example_downloads_and_assets():
	client = _client()
	for key in EXAMPLE_KEYS:
		response = client.get(f"/docs/examples/{key}.yml")
		assert response.status_code == 200
		assert isinstance(yaml.safe_load(response.get_data(as_text=True)), dict)
	assert client.get("/docs/examples/../../dashboard.py").status_code == 404
	assert client.get("/docs/examples/unknown.yml").status_code == 404
	assert client.get("/static/js/docs.js").status_code == 200
	assert client.get("/static/css/docs.css").status_code == 200


def test_docs_linked_from_login_page():
	body = _client().get("/").get_data(as_text=True)
	assert 'href="/docs"' in body
