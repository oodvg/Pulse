import requests
from flask import jsonify, redirect, request, session
from yaml import safe_load

import ext.state as state
from ext.admins import is_owner
from ext.gate import gate_snapshot, set_gate_mode, unwhitelist_guild, whitelist_guild
from ext.models import API_BASE_URL, OAuth2Handler, _bot_headers, client_id
from ext.leveling import save_leveling_settings
from ext.tickets import save_ticket_settings
from ext.utils import require_auth, require_guild

BASE = "/api"
INVITE_BASE = "https://discord.com/oauth2/authorize?client_id={client_id}&permissions={perms}&scope=bot%20applications.commands"


def register(app):
	@app.route(BASE + "/login")
	def login():
		if not client_id():
			return (
				"Discord OAuth is not configured. Set DISCORD_CLIENT_ID, "
				"DISCORD_CLIENT_SECRET, and DISCORD_REDIRECT_URI.",
				503,
			)
		discord = OAuth2Handler(scope=["identify", "guilds"])
		return redirect(discord.auth_url)

	@app.route(BASE + "/logout")
	@require_auth
	def logout(discord):
		session.pop("oauth2_token", None)
		session.pop("oauth2_state", None)
		session.pop("oauth2_user", None)
		user_id = (discord.user or {}).get("id")
		if user_id:
			state.oauth_cache.pop(user_id, None)
		return redirect("/")

	@app.route(BASE + "/invite")
	def invite():
		gid = request.args.get("gid")
		perms = request.args.get("perms", 8)
		url = INVITE_BASE.format(client_id=client_id(), perms=perms)
		if gid is None:
			return redirect(url)
		return redirect(url + f"&guild_id={gid}")

	@app.route(BASE + "/<gid>/config", methods=["PUT", "POST"])
	@require_auth
	def update_config(discord, gid):
		if not request.is_json:
			return jsonify({
				"code": 415,
				"message": "Content-Type must be application/json",
			}), 415

		guild = require_guild(discord, gid, True)
		if guild is None:
			return jsonify({
				"code": 403,
				"message": "You don't have permission to change the guild's config or the guild doesn't exist.",
			}), 403

		updated_config = request.json.get("newConfig")

		try:
			safe_load(updated_config)
		except Exception:
			return jsonify({
				"code": 400,
				"message": "Malformed yaml config.",
			}), 400

		if app.db is None:
			return jsonify({"code": 503, "message": "Database is unavailable."}), 503

		with app.db.cursor() as con:
			query = """INSERT INTO guild_configs (id, config)
					   VALUES (%(id)s, %(config)s)
					   ON CONFLICT (id) DO UPDATE
					   SET config = %(config)s
					   WHERE guild_configs.id = %(id)s;"""
			con.execute(query, dict(id=gid, config=updated_config))

		return jsonify({
			"code": 200,
			"message": "Configuration successfully updated.",
		})

	@app.route(BASE + "/<gid>/leveling", methods=["PUT", "POST"])
	@require_auth
	def update_leveling(discord, gid):
		guild = require_guild(discord, gid, True)
		if guild is None:
			return jsonify({
				"code": 403,
				"message": "You don't have permission to change leveling settings for this guild.",
			}), 403
		if app.db is None:
			return jsonify({"code": 503, "message": "Database is unavailable."}), 503
		payload = request.json if request.is_json else request.form.to_dict()
		try:
			settings = save_leveling_settings(app.db, gid, payload or {})
		except (TypeError, ValueError):
			return jsonify({"code": 400, "message": "Leveling settings contain an invalid value."}), 400
		return jsonify({"code": 200, "message": "Leveling settings saved.", "settings": settings})

	@app.route(BASE + "/<gid>/tickets", methods=["PUT", "POST"])
	@require_auth
	def update_tickets(discord, gid):
		guild = require_guild(discord, gid, True)
		if guild is None:
			return jsonify({
				"code": 403,
				"message": "You don't have permission to change ticket settings for this guild.",
			}), 403
		if app.db is None:
			return jsonify({"code": 503, "message": "Database is unavailable."}), 503
		payload = request.json if request.is_json else request.form.to_dict()
		settings = save_ticket_settings(app.db, gid, payload or {})
		return jsonify({"code": 200, "message": "Ticket settings saved.", "settings": settings})

	@app.route(BASE + "/<gid>/tickets/panel", methods=["POST"])
	@require_auth
	def deploy_ticket_panel(discord, gid):
		guild = require_guild(discord, gid, True)
		if guild is None:
			return jsonify({
				"code": 403,
				"message": "You don't have permission to deploy a ticket panel for this guild.",
			}), 403
		if app.db is None:
			return jsonify({"code": 503, "message": "Database is unavailable."}), 503

		from ext.tickets import load_ticket_settings

		settings = load_ticket_settings(app.db, gid)
		channel_id = (request.json or {}).get("panel_channel") if request.is_json else request.form.get("panel_channel")
		channel_id = channel_id or settings.get("panel_channel")
		if not channel_id:
			return jsonify({"code": 400, "message": "Set a panel channel before deploying."}), 400
		if not settings.get("enabled"):
			return jsonify({"code": 400, "message": "Enable tickets before deploying a panel."}), 400

		payload = {
			"embeds": [
				{
					"title": "Support tickets",
					"description": settings.get("panel_message"),
					"color": 0x5865F2,
				}
			],
			"components": [
				{
					"type": 1,
					"components": [
						{
							"type": 2,
							"style": 1,
							"label": "Open Ticket",
							"custom_id": "pulse:ticket:open",
						}
					],
				}
			],
		}
		response = requests.post(
			f"{API_BASE_URL}/channels/{int(channel_id)}/messages",
			headers={**_bot_headers(), "Content-Type": "application/json"},
			json=payload,
			timeout=15,
		)
		if response.status_code >= 400:
			return jsonify({
				"code": response.status_code,
				"message": "Discord rejected the ticket panel post.",
				"details": response.text,
			}), 502

		message = response.json()
		with app.db.cursor() as con:
			con.execute(
				"""INSERT INTO ticket_panels (guild_id, channel_id, message_id)
				   VALUES (%s, %s, %s)
				   ON CONFLICT (guild_id, message_id) DO NOTHING;""",
				(int(gid), int(channel_id), int(message.get("id"))),
			)
		return jsonify({"code": 200, "message": "Ticket panel deployed.", "message_id": message.get("id")})

	def _require_owner(discord):
		if not is_owner((discord.user or {}).get("id"), app.settings):
			return jsonify({"code": 403, "message": "Owner access is required."}), 403
		if app.db is None:
			return jsonify({"code": 503, "message": "Database is unavailable."}), 503
		return None

	@app.route(BASE + "/admin/gate", methods=["GET"])
	@require_auth
	def get_gate(discord):
		denied = _require_owner(discord)
		if denied is not None:
			return denied
		return jsonify({"code": 200, "gate": gate_snapshot(app.db, app.settings)})

	@app.route(BASE + "/admin/gate/whitelist", methods=["POST"])
	@require_auth
	def add_whitelist(discord):
		denied = _require_owner(discord)
		if denied is not None:
			return denied
		payload = request.json if request.is_json else request.form.to_dict()
		try:
			guild_id = int((payload or {}).get("guild_id"))
		except (TypeError, ValueError):
			return jsonify({"code": 400, "message": "A numeric guild ID is required."}), 400
		whitelist_guild(app.db, guild_id, int((discord.user or {}).get("id") or 0) or None)
		return jsonify({"code": 200, "message": "Guild whitelisted.", "gate": gate_snapshot(app.db, app.settings)})

	@app.route(BASE + "/admin/gate/whitelist/<guild_id>", methods=["DELETE"])
	@require_auth
	def remove_whitelist(discord, guild_id):
		denied = _require_owner(discord)
		if denied is not None:
			return denied
		try:
			parsed = int(guild_id)
		except (TypeError, ValueError):
			return jsonify({"code": 400, "message": "A numeric guild ID is required."}), 400
		unwhitelist_guild(app.db, parsed)
		return jsonify({"code": 200, "message": "Guild removed from the allowlist.", "gate": gate_snapshot(app.db, app.settings)})

	@app.route(BASE + "/admin/gate/mode", methods=["PUT", "POST"])
	@require_auth
	def update_gate_mode(discord):
		denied = _require_owner(discord)
		if denied is not None:
			return denied
		payload = request.json if request.is_json else request.form.to_dict()
		try:
			set_gate_mode(app.db, (payload or {}).get("mode"))
		except ValueError as exc:
			return jsonify({"code": 400, "message": str(exc)}), 400
		return jsonify({"code": 200, "message": "Gate mode saved.", "gate": gate_snapshot(app.db, app.settings)})

	@app.route(BASE + "/callback")
	def callback():
		discord = OAuth2Handler.from_state()
		if discord is None:
			return redirect("/api/login")
		discord.handle_callback()
		return redirect("/dash")
