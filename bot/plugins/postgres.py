import discord
from asyncpg import create_pool
from discord.ext import commands
from yaml import safe_load

import core.constants as constants

SCHEMA_STATEMENTS = (
	"""CREATE TABLE IF NOT EXISTS infractions (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT,
		actor_id BIGINT,
		target_id BIGINT,
		type_id BIGINT,
		reason TEXT,
		created_at TIMESTAMP
	);""",
	"""CREATE TABLE IF NOT EXISTS timers (
		id SERIAL PRIMARY KEY,
		event TEXT,
		expire_at TIMESTAMP,
		extras JSONB
	);""",
	"""CREATE TABLE IF NOT EXISTS persistent_roles (
		id SERIAL PRIMARY KEY,
		user_id BIGINT,
		guild_id BIGINT,
		role_ids TEXT,
		CONSTRAINT unique_user_guild UNIQUE (user_id, guild_id)
	);""",
	"""CREATE TABLE IF NOT EXISTS starboard_messages (
		id SERIAL PRIMARY KEY,
		guild_id BIGINT,
		starboard_id BIGINT,
		channel_id BIGINT,
		message_id BIGINT,
		created_at TIMESTAMP
	);""",
	"""CREATE TABLE IF NOT EXISTS message_archives (
		id SERIAL PRIMARY KEY,
		cdn_url TEXT,
		key TEXT
	);""",
	"""CREATE TABLE IF NOT EXISTS guild_configs (
		id BIGINT UNIQUE,
		config TEXT
	);""",
	"""CREATE TABLE IF NOT EXISTS guild_gate_allowlist (
		guild_id BIGINT PRIMARY KEY,
		added_by BIGINT,
		added_at TIMESTAMP DEFAULT NOW()
	);""",
	"""CREATE TABLE IF NOT EXISTS guild_gate_settings (
		key TEXT PRIMARY KEY,
		value TEXT NOT NULL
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
	"""CREATE TABLE IF NOT EXISTS bot_owner_log_settings (
		key TEXT PRIMARY KEY,
		channel_id BIGINT,
		updated_by BIGINT,
		updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
	);""",
	"""CREATE TABLE IF NOT EXISTS bot_guild_invite_cache (
		guild_id BIGINT PRIMARY KEY,
		invite_url TEXT,
		guild_name TEXT,
		updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
	);""",
)


SCHEMA_LOCK_KEY = 7_265_873_001


class Plugin(commands.Cog, name="Postgres"):
	def __init__(self, bot):
		self.bot = bot
		self.bot.get_config = self._get_config

	async def _get_config(self, guild_id):
		if self.bot.postgres is None:
			return {}

		async with self.bot.postgres.acquire() as con:
			query = """SELECT config FROM guild_configs WHERE id = $1;"""

			if isinstance(guild_id, discord.Guild):
				guild_id = guild_id.id

			result = await con.fetchval(query, guild_id)
			if result is None:
				return {}

			return safe_load(result) or {}

	async def ensure_schema(self):
		async with self.bot.postgres.acquire() as con:
			# Same key as web/ext/schema.py; serializes concurrent DDL at startup.
			await con.execute("SELECT pg_advisory_lock($1);", SCHEMA_LOCK_KEY)
			try:
				await self._create_schema(con)
			finally:
				await con.execute("SELECT pg_advisory_unlock($1);", SCHEMA_LOCK_KEY)

	async def _create_schema(self, con):
		for statement in SCHEMA_STATEMENTS:
			await con.execute(statement)
		owner_ids = set(constants.OWNER_IDS)
		owner_ids.update(int(value) for value in (self.bot.config or {}).get("owner_ids") or [])
		for user_id in owner_ids:
			await con.execute(
				"""INSERT INTO global_admins (user_id, added_by)
				   VALUES ($1, $1)
				   ON CONFLICT (user_id) DO NOTHING;""",
				int(user_id),
			)


async def setup(bot):
	async def _empty_config(_guild):
		return {}

	if not hasattr(bot, "get_config"):
		bot.get_config = _empty_config

	if constants.SKIP_EXTERNAL_SERVICES:
		bot.log.info("Skipping Postgres connection because CAPTAIN_SKIP_CONNECT is set.")
		await bot.add_cog(Plugin(bot))
		return

	dsn = (bot.config or {}).get("postgres")
	if not dsn:
		bot.log.warn("Can't connect to Postgres, reason: no connection string configured.")
		await bot.add_cog(Plugin(bot))
		return

	try:
		bot.postgres = await create_pool(dsn)
		bot.log.info("Successfully connected to Postgres server.")
		plugin = Plugin(bot)
		await plugin.ensure_schema()
		await bot.add_cog(plugin)
		bot.dispatch("postgres_connect")
	except Exception:
		bot.log.fatal("Can't connect to Postgres, reason: error occured when making connection.", exc_info=True)
		raise
