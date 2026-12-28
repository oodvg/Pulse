from functools import wraps

from yaml import safe_load

from ext.admins import is_global_admin
from ext.exceptions import RequiresAuth
from ext.models import OAuth2Handler
import ext.state as state


class WebAccessEnum:
	EDITOR = 0
	VIEWER = 1


def guild_permissions(guild: dict) -> int:
	raw = guild.get("permissions", guild.get("permissions_new", 0))
	try:
		return int(raw)
	except (TypeError, ValueError):
		return 0


def require_auth(func):
	@wraps(func)
	def wrapper(*args, **kwargs):
		discord = OAuth2Handler.from_token()
		if discord is None:
			raise RequiresAuth

		return func(discord, *args, **kwargs)

	return wrapper


def _admin_guild(discord, gid):
	info = discord.get_guild(gid)
	if info is None or info.get("id") is None:
		return None
	return {
		"id": str(info.get("id") or gid),
		"name": info.get("name") or str(gid),
		"permissions": "8",
		"icon": info.get("icon"),
	}


def require_guild(discord, gid, require_edit=False):
	gid = str(gid)
	user_id = (discord.user or {}).get("id")
	if is_global_admin(user_id):
		matched = _admin_guild(discord, gid)
		if matched is not None:
			return matched
		# Fall through to membership checks if the bot lookup failed.

	for guild in discord.guilds:
		if str(guild.get("id")) != gid:
			continue

		perms = guild_permissions(guild)
		if (perms & 8 == 8) or (perms & 32 == 32):
			return guild

		if state.app is None or state.app.db is None:
			return None

		with state.app.db.cursor() as con:
			query = """SELECT config FROM guild_configs WHERE id = %(gid)s;"""
			con.execute(query, dict(gid=gid))
			result = con.fetchone()
			if result is None:
				return None

			try:
				web_config = (safe_load(result[0]) or {}).get("web", {})
			except Exception:
				web_config = {}

			web_access = web_config.get(int(discord.user.get("id")))
			if web_access is None:
				web_access = web_config.get(str(discord.user.get("id")))
			if web_access is None:
				return None

			if require_edit:
				return guild if web_access == WebAccessEnum.EDITOR else None

			return guild if web_access in (WebAccessEnum.EDITOR, WebAccessEnum.VIEWER) else None

	return None


def display_name(user: dict) -> str:
	return user.get("global_name") or user.get("username") or "Unknown"


def avatar_url(user: dict) -> str:
	user_id = user.get("id")
	avatar = user.get("avatar")
	if user_id and avatar:
		return f"https://cdn.discordapp.com/avatars/{user_id}/{avatar}.png?size=64"
	return "/static/img/logo.svg"
