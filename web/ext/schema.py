"""Postgres schema used by the dashboard and manage.py."""

SCHEMA = (
	"""CREATE TABLE IF NOT EXISTS guild_configs (id BIGINT UNIQUE, config TEXT);""",
	"""CREATE TABLE IF NOT EXISTS guild_gate_allowlist (
		guild_id BIGINT PRIMARY KEY,
		added_by BIGINT,
		added_at TIMESTAMP DEFAULT NOW()
	);""",
	"""CREATE TABLE IF NOT EXISTS guild_gate_settings (
		key TEXT PRIMARY KEY,
		value TEXT NOT NULL
	);""",
	"""CREATE TABLE IF NOT EXISTS infractions (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT,
		actor_id BIGINT,
		target_id BIGINT,
		type_id BIGINT,
		reason TEXT,
		created_at TIMESTAMP
	);""",
	"""CREATE TABLE IF NOT EXISTS global_admins (
		user_id BIGINT PRIMARY KEY,
		added_by BIGINT,
		added_at TIMESTAMP DEFAULT NOW()
	);""",
	"""CREATE TABLE IF NOT EXISTS tickets (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT NOT NULL,
		channel_id BIGINT UNIQUE,
		opener_id BIGINT NOT NULL,
		claimed_by BIGINT,
		status TEXT NOT NULL DEFAULT 'open',
		created_at TIMESTAMP DEFAULT NOW(),
		closed_at TIMESTAMP,
		closed_by BIGINT
	);""",
	"""CREATE TABLE IF NOT EXISTS ticket_panels (
		guild_id BIGINT NOT NULL,
		channel_id BIGINT NOT NULL,
		message_id BIGINT NOT NULL,
		PRIMARY KEY (guild_id, message_id)
	);""",
	"""CREATE INDEX IF NOT EXISTS tickets_guild_opener_status
		ON tickets (guild_id, opener_id, status);""",
	"""CREATE TABLE IF NOT EXISTS guild_xp (
		guild_id BIGINT NOT NULL,
		user_id BIGINT NOT NULL,
		xp BIGINT NOT NULL DEFAULT 0,
		level INTEGER NOT NULL DEFAULT 0,
		last_xp_at TIMESTAMP,
		PRIMARY KEY (guild_id, user_id)
	);""",
	"""CREATE TABLE IF NOT EXISTS strike_resets (
		guild_id BIGINT NOT NULL,
		user_id BIGINT NOT NULL,
		reset_at TIMESTAMP NOT NULL,
		PRIMARY KEY (guild_id, user_id)
	);""",
	"""CREATE TABLE IF NOT EXISTS suggestions (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT,
		channel_id BIGINT,
		message_id BIGINT,
		author_id BIGINT,
		content TEXT,
		status TEXT DEFAULT 'open',
		staff_id BIGINT,
		staff_reason TEXT,
		created_at TIMESTAMPTZ DEFAULT NOW(),
		updated_at TIMESTAMPTZ DEFAULT NOW()
	);""",
	"""CREATE INDEX IF NOT EXISTS suggestions_guild_message
		ON suggestions (guild_id, message_id);""",
	"""CREATE INDEX IF NOT EXISTS suggestions_guild_author
		ON suggestions (guild_id, author_id);""",
	"""CREATE TABLE IF NOT EXISTS suggestion_votes (
		suggestion_id INTEGER NOT NULL REFERENCES suggestions (id) ON DELETE CASCADE,
		user_id BIGINT NOT NULL,
		vote SMALLINT NOT NULL,
		PRIMARY KEY (suggestion_id, user_id)
	);""",
	"""CREATE TABLE IF NOT EXISTS self_role_panels (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT NOT NULL,
		channel_id BIGINT,
		message_id BIGINT,
		title TEXT,
		description TEXT,
		mode TEXT NOT NULL DEFAULT 'buttons',
		single_select BOOLEAN NOT NULL DEFAULT FALSE,
		roles_json JSONB NOT NULL DEFAULT '[]'::jsonb,
		created_by BIGINT,
		created_at TIMESTAMPTZ DEFAULT NOW()
	);""",
	"""CREATE INDEX IF NOT EXISTS self_role_panels_guild
		ON self_role_panels (guild_id, id);""",
	"""CREATE TABLE IF NOT EXISTS reminders (
		id SERIAL PRIMARY KEY,
		user_id BIGINT NOT NULL,
		guild_id BIGINT,
		channel_id BIGINT,
		message TEXT NOT NULL,
		remind_at TIMESTAMPTZ NOT NULL,
		created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
		delivered BOOLEAN NOT NULL DEFAULT FALSE
	);""",
	"""CREATE INDEX IF NOT EXISTS reminders_due
		ON reminders (delivered, remind_at);""",
	"""CREATE INDEX IF NOT EXISTS reminders_user
		ON reminders (user_id, delivered);""",
	"""CREATE TABLE IF NOT EXISTS custom_commands (
		guild_id BIGINT NOT NULL,
		name TEXT NOT NULL,
		response TEXT,
		deleted BOOLEAN NOT NULL DEFAULT FALSE,
		created_by BIGINT,
		updated_by BIGINT,
		created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
		updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
		PRIMARY KEY (guild_id, name)
	);""",
	"""CREATE TABLE IF NOT EXISTS reports (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT,
		channel_id BIGINT,
		queue_channel_id BIGINT,
		queue_message_id BIGINT,
		reporter_id BIGINT,
		target_id BIGINT,
		target_message_id BIGINT,
		target_message_url TEXT,
		target_message_excerpt TEXT,
		reason TEXT,
		status TEXT DEFAULT 'open',
		claimed_by BIGINT,
		resolved_by BIGINT,
		staff_note TEXT,
		created_at TIMESTAMPTZ DEFAULT NOW(),
		updated_at TIMESTAMPTZ DEFAULT NOW()
	);""",
	"""CREATE INDEX IF NOT EXISTS reports_guild_status
		ON reports (guild_id, status, id);""",
	"""CREATE INDEX IF NOT EXISTS reports_guild_reporter
		ON reports (guild_id, reporter_id);""",
)


# Shared with the bot (bot/plugins/postgres.py) so every process that creates
# the schema serializes its DDL. "CREATE TABLE IF NOT EXISTS" is not safe when
# two sessions run it at the same moment on a fresh database.
SCHEMA_LOCK_KEY = 7_265_873_001


def ensure_schema(connection) -> None:
	with connection.cursor() as con:
		con.execute("SELECT pg_advisory_lock(%s);", (SCHEMA_LOCK_KEY,))
		try:
			for statement in SCHEMA:
				con.execute(statement)
		finally:
			con.execute("SELECT pg_advisory_unlock(%s);", (SCHEMA_LOCK_KEY,))


def seed_owner_admins(connection, owner_ids) -> None:
	if not owner_ids:
		return
	with connection.cursor() as con:
		for user_id in owner_ids:
			con.execute(
				"""INSERT INTO global_admins (user_id, added_by)
				   VALUES (%s, %s)
				   ON CONFLICT (user_id) DO NOTHING;""",
				(int(user_id), int(user_id)),
			)
