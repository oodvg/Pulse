import os

import requests
from flask import request, session
from requests_oauthlib import OAuth2Session

import ext.state as state

API_BASE_URL = "https://discord.com/api/v10"
AUTHORIZATION_BASE_URL = "https://discord.com/oauth2/authorize"
TOKEN_URL = "https://discord.com/api/oauth2/token"


def _oauth_settings():
	app = state.app
	settings = (app.settings or {}).get("oauth2", {}) if app is not None else {}
	redirect_uri = str(settings.get("redirect_uri") or "").rstrip("/")
	if redirect_uri and not redirect_uri.endswith("/api/callback"):
		redirect_uri = redirect_uri + "/api/callback"
	return {
		"client_id": settings.get("client_id"),
		"client_secret": settings.get("client_secret"),
		"redirect_uri": redirect_uri,
		"bot_token": settings.get("bot_token"),
	}


def _bot_headers():
	token = _oauth_settings()["bot_token"] or ""
	if token and not str(token).startswith("Bot "):
		token = "Bot " + token
	return {"Authorization": token}


class OAuth2Handler(OAuth2Session):
	def __init__(self, token=None, state_value=None, scope=None):
		settings = _oauth_settings()
		if settings["redirect_uri"].startswith("http://"):
			os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "true"

		super().__init__(
			client_id=settings["client_id"],
			token=token,
			state=state_value,
			scope=scope,
			redirect_uri=settings["redirect_uri"],
			auto_refresh_kwargs={
				"client_id": settings["client_id"],
				"client_secret": settings["client_secret"],
			},
			auto_refresh_url=TOKEN_URL,
			token_updater=self.updater,
		)

	@classmethod
	def from_token(cls):
		token = session.get("oauth2_token")
		if token is None:
			return None
		return cls(token=token)

	@classmethod
	def from_state(cls):
		state_value = session.get("oauth2_state")
		if state_value is None:
			return None
		return cls(state_value=state_value)

	def updater(self, token):
		session["oauth2_token"] = token
		return token

	@property
	def auth_url(self):
		url, state_value = self.authorization_url(AUTHORIZATION_BASE_URL)
		session["oauth2_state"] = state_value
		return url

	def handle_callback(self):
		settings = _oauth_settings()
		token = self.updater(
			self.fetch_token(
				TOKEN_URL,
				client_secret=settings["client_secret"],
				authorization_response=request.url,
			)
		)
		return token

	@property
	def user(self):
		if session.get("oauth2_user") is not None:
			return session["oauth2_user"]

		result = session["oauth2_user"] = self.get(API_BASE_URL + "/users/@me").json()
		return result

	@property
	def guilds(self):
		user_id = self.user.get("id")
		if user_id in state.oauth_cache:
			return state.oauth_cache[user_id]

		result = self.get(API_BASE_URL + "/users/@me/guilds").json()
		if not isinstance(result, list):
			result = []
		state.oauth_cache[user_id] = result
		return result

	def bot_guilds(self):
		result = requests.get(API_BASE_URL + "/users/@me/guilds", headers=_bot_headers(), timeout=15)
		payload = result.json()
		if not isinstance(payload, list):
			return []
		return payload

	def get_guild(self, guild_id, with_counts=True):
		guild_id = int(guild_id)

		if guild_id in state.guild_cache:
			return state.guild_cache[guild_id]

		url = API_BASE_URL + f"/guilds/{guild_id}"
		if with_counts:
			url += "?with_counts=true"

		result = requests.get(url, headers=_bot_headers(), timeout=15).json()
		if result.get("id") is not None:
			state.guild_cache[guild_id] = result
			return result

		return None


def client_id():
	return _oauth_settings()["client_id"]
