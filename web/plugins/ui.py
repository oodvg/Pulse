from pathlib import Path

from flask import abort, has_request_context, redirect, render_template, request, send_file, session

from ext.admins import is_global_admin, is_owner
from ext.exceptions import RequiresAuth
from ext.gate import gate_snapshot
from ext.models import OAuth2Handler
from ext.leveling import list_leaderboard, load_leveling_settings
from ext.tickets import list_open_tickets, load_ticket_settings
from ext.utils import avatar_url, display_name, require_auth, require_guild

DOCS_EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "docs" / "examples"
DOC_EXAMPLES = (
	("basic", "Basic", "Minimal starter config for a new server."),
	("advanced", "Advanced", "Full-featured community server config."),
	("technical", "Technical", "Every supported key, all 27 log events, enums and YAML rules."),
)


def load_doc_examples():
	"""Read the example guild configs shipped with the dashboard."""

	examples = []
	for key, title, description in DOC_EXAMPLES:
		path = DOCS_EXAMPLES_DIR / f"{key}.yml"
		try:
			text = path.read_text(encoding="utf-8")
		except OSError:
			text = ""
		examples.append({"key": key, "title": title, "description": description, "yaml": text})
	return examples


BASE = "/dash"


def _configured_guild_ids(db, guild_ids):
	"""Return the set of guild IDs (as strings) that already have a saved config."""

	ids = []
	for gid in guild_ids:
		try:
			ids.append(int(gid))
		except (TypeError, ValueError):
			continue
	if db is None or not ids:
		return set()
	try:
		with db.cursor() as con:
			con.execute(
				"SELECT id FROM guild_configs WHERE id = ANY(%s) AND config IS NOT NULL AND btrim(config) <> '';",
				(ids,),
			)
			return {str(row[0]) for row in con.fetchall()}
	except Exception:
		try:
			db.rollback()
		except Exception:
			pass
		return set()


def _guild_identity(discord, gid, guild):
	"""Best-effort server name and icon for dashboard headers."""

	name = (guild or {}).get("name")
	icon = (guild or {}).get("icon")
	if not name or not icon:
		try:
			info = discord.get_guild(gid, with_counts=False) or {}
		except Exception:
			info = {}
		name = name or info.get("name")
		icon = icon or info.get("icon")
	return name or str(gid), icon


def _viewer_context(discord):
	user = discord.user or {}
	user_id = user.get("id")
	return {
		"nav_logged_in": True,
		"user_name": display_name(user),
		"user_avatar": avatar_url(user),
		"is_global_admin": is_global_admin(user_id),
		"is_owner": is_owner(user_id),
	}


def register(app):
	@app.context_processor
	def inject_admin_flag():
		anonymous = {
			"is_global_admin": False,
			"is_owner": False,
			"nav_logged_in": False,
			"nav_user_name": None,
			"nav_user_avatar": None,
			"nav_path": "",
		}
		if not has_request_context():
			return anonymous
		anonymous["nav_path"] = request.path
		if session.get("oauth2_token") is None:
			return anonymous
		try:
			discord = OAuth2Handler.from_token()
			if discord is None:
				return anonymous
			user = discord.user or {}
			user_id = user.get("id")
			return {
				"is_global_admin": is_global_admin(user_id),
				"is_owner": is_owner(user_id),
				"nav_logged_in": True,
				"nav_user_name": display_name(user),
				"nav_user_avatar": avatar_url(user),
				"nav_path": request.path,
			}
		except Exception:
			anonymous["nav_path"] = request.path
			# Never let the shared navigation break a public page (docs, errors).
			return anonymous

	@app.route("/")
	def index():
		discord = OAuth2Handler.from_token()
		if discord is not None:
			return redirect("/dash")
		return render_template("index.html")

	@app.route("/docs")
	@app.route("/docs/")
	def docs():
		return render_template("docs.html", examples=load_doc_examples())

	@app.route("/docs/examples/<name>.yml")
	def docs_example(name):
		if name not in {key for key, _, _ in DOC_EXAMPLES}:
			return abort(404)
		path = DOCS_EXAMPLES_DIR / f"{name}.yml"
		if not path.is_file():
			return abort(404)
		return send_file(path, mimetype="text/yaml; charset=utf-8", download_name=f"pulse-{name}.yml")

	@app.route("/health")
	def health():
		return {"status": "ok"}

	@app.route(BASE)
	@require_auth
	def dash(discord):
		available_guilds = []
		admin = is_global_admin((discord.user or {}).get("id"))
		if admin:
			try:
				bot_guilds = discord.bot_guilds()
			except Exception:
				bot_guilds = []
			for guild in bot_guilds:
				available_guilds.append(
					{
						"id": str(guild.get("id")),
						"name": guild.get("name") or str(guild.get("id")),
						"permissions": "8",
					}
				)
		else:
			for guild in discord.guilds:
				matched = require_guild(discord, guild.get("id"))
				if matched is not None:
					available_guilds.append(matched)

		configured = _configured_guild_ids(app.db, [guild.get("id") for guild in available_guilds])

		return render_template(
			"dash/guilds.html",
			discord=discord,
			guilds=available_guilds,
			configured_guilds=configured,
			**_viewer_context(discord),
		)

	@app.route(BASE + "/admin")
	@app.route(BASE + "/gate")
	@require_auth
	def admin_gate(discord):
		if not is_owner((discord.user or {}).get("id")):
			return abort(403)
		snapshot = gate_snapshot(app.db, app.settings)
		return render_template(
			"dash/admin.html",
			gate=snapshot,
			**_viewer_context(discord),
		)

	@app.route(BASE + "/<gid>")
	@require_auth
	def guild_overview(discord, gid):
		guild = require_guild(discord, gid)
		if guild is None:
			return abort(403)

		info = discord.get_guild(gid)
		if info is None:
			return redirect(f"/api/invite?gid={gid}")

		return render_template(
			"dash/overview.html",
			info=info,
			id=gid,
			**_viewer_context(discord),
		)

	@app.route(BASE + "/<gid>/config")
	@require_auth
	def edit_config(discord, gid):
		guild = require_guild(discord, gid)
		if guild is None:
			return abort(403)

		config_text = ""
		if app.db is not None:
			with app.db.cursor() as con:
				query = """SELECT config FROM guild_configs WHERE id = %(guild_id)s;"""
				con.execute(query, dict(guild_id=guild.get("id")))
				result = con.fetchone()
				if result is not None:
					config_text = result[0]

		guild_name, guild_icon = _guild_identity(discord, gid, guild)

		return render_template(
			"dash/config.html",
			id=gid,
			config=config_text,
			guild_name=guild_name,
			guild_icon=guild_icon,
			**_viewer_context(discord),
		)

	@app.route(BASE + "/<gid>/leveling")
	@require_auth
	def leveling(discord, gid):
		guild = require_guild(discord, gid)
		if guild is None:
			return abort(403)

		settings = load_leveling_settings(app.db, gid)
		rewards = settings.get("role_rewards") or {}
		announce = str(settings.get("announce_channel") or "current")
		if announce in {"none", "current"}:
			announce_mode = announce
			announce_channel_id = ""
		else:
			announce_mode = "channel"
			announce_channel_id = announce
		return render_template(
			"dash/leveling.html",
			id=gid,
			settings=settings,
			announce_mode=announce_mode,
			announce_channel_id=announce_channel_id,
			ignored_channels=", ".join(str(channel_id) for channel_id in settings.get("ignored_channels") or []),
			ignored_roles=", ".join(str(role_id) for role_id in settings.get("ignored_roles") or []),
			role_rewards=", ".join(
				f"{level}:{role_id}" for level, role_id in sorted(rewards.items(), key=lambda item: int(item[0]))
			),
			**_viewer_context(discord),
		)

	@app.route(BASE + "/<gid>/tickets")
	@require_auth
	def tickets(discord, gid):
		guild = require_guild(discord, gid)
		if guild is None:
			return abort(403)

		settings = load_ticket_settings(app.db, gid)
		open_tickets = list_open_tickets(app.db, gid)
		return render_template(
			"dash/tickets.html",
			id=gid,
			settings=settings,
			open_tickets=open_tickets,
			staff_roles=", ".join(str(role_id) for role_id in settings.get("staff_roles") or []),
			**_viewer_context(discord),
		)

	@app.route(BASE + "/<gid>/infractions")
	@require_auth
	def infractions(discord, gid):
		guild = require_guild(discord, gid)
		if guild is None:
			return abort(403)

		rows = []
		if app.db is not None:
			with app.db.cursor() as con:
				query = """SELECT id, actor_id, target_id, type_id, created_at, reason FROM infractions
						   WHERE guild_id = %(guild_id)s
						   ORDER BY id DESC;"""
				con.execute(query, dict(guild_id=guild.get("id")))
				rows = con.fetchall()

		return render_template(
			"dash/infractions.html",
			id=gid,
			infractions=rows,
			**_viewer_context(discord),
		)

	@app.route(BASE + "/<gid>/leaderboard")
	@require_auth
	def leaderboard(discord, gid):
		guild = require_guild(discord, gid)
		if guild is None:
			return abort(403)

		return render_template(
			"dash/leaderboard.html",
			id=gid,
			entries=list_leaderboard(app.db, gid),
			**_viewer_context(discord),
		)

	@app.errorhandler(RequiresAuth)
	def handle_unauthorised(_error):
		return redirect("/api/login")

	def _wants_json():
		return request.path.startswith("/api/")

	@app.errorhandler(403)
	def handle_forbidden(_error):
		if _wants_json():
			return {"code": 403, "message": "Forbidden."}, 403
		return render_template(
			"errors/error.html",
			code=403,
			title="Access denied",
			message="You don't have permission to view this page. Pick a server you manage from the dashboard.",
		), 403

	@app.errorhandler(404)
	def handle_not_found(_error):
		if _wants_json():
			return {"code": 404, "message": "Not found."}, 404
		return render_template(
			"errors/error.html",
			code=404,
			title="Page not found",
			message="The page you're looking for doesn't exist or may have moved.",
		), 404

	@app.errorhandler(500)
	def handle_server_error(_error):
		if _wants_json():
			return {"code": 500, "message": "Internal server error."}, 500
		return render_template(
			"errors/error.html",
			code=500,
			title="Something went wrong",
			message="Pulse hit an unexpected error. Please try again in a moment.",
		), 500
