from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from core import Core
from ext.owner_ops import (
	can_unload_plugin,
	format_guild_line,
	format_uptime,
	health_label,
	paginate_guilds,
	parse_activity,
	resolve_plugin_name,
)


def test_plugin_names_are_normalized_and_core_plugins_stay_loaded():
	assert resolve_plugin_name("tickets") == "plugins.tickets"
	assert resolve_plugin_name("plugins.leveling") == "plugins.leveling"
	assert can_unload_plugin("tickets") is True
	assert can_unload_plugin("postgres") is False
	with pytest.raises(ValueError):
		resolve_plugin_name("  ")


def test_presence_activity_parsing():
	assert parse_activity("watching", "the server") == {"type": "watching", "name": "the server"}
	assert parse_activity("CLEAR") == {"type": "clear", "name": None}
	with pytest.raises(ValueError):
		parse_activity("dancing", "nope")
	with pytest.raises(ValueError):
		parse_activity("playing", "")


def test_uptime_guild_pages_and_health_labels():
	started = datetime(2026, 12, 27, 1, 0, 0)
	now = started + timedelta(hours=2, minutes=3, seconds=4)
	assert format_uptime(started, now) == "2h 3m 4s"
	assert format_uptime(None) == "unknown"

	guilds = [{"id": index, "name": f"G{index}", "member_count": index} for index in range(1, 13)]
	pages = paginate_guilds(guilds, 10)
	assert len(pages) == 2
	assert len(pages[0]) == 10
	assert format_guild_line(guilds[0]) == "`1` **G1** — 1 members"
	assert health_label(True) == "ok"
	assert health_label(False) == "unavailable"
	assert health_label(None) == "not connected"


@pytest.mark.asyncio
async def test_owner_commands_require_owner_ids_only():
	import os

	asyncpg = pytest.importorskip("asyncpg")
	from plugins.postgres import SCHEMA_STATEMENTS

	dsn = os.getenv("TEST_POSTGRES_DSN", "postgres://captain:captain@127.0.0.1:5432/captain")
	try:
		pool = await asyncpg.create_pool(dsn)
	except Exception as exc:
		pytest.skip(f"Postgres is not available: {exc}")

	async with pool.acquire() as con:
		for statement in SCHEMA_STATEMENTS:
			await con.execute(statement)
		await con.execute(
			"""INSERT INTO global_admins (user_id, added_by)
			   VALUES (4242, 1)
			   ON CONFLICT (user_id) DO NOTHING;"""
		)

	bot = Core(loaded_config={"token": "t", "owner_ids": [1], "emojis": {}, "actions": {}})
	bot.postgres = pool
	await bot.setup_hook()
	try:
		owner_cog = bot.get_cog("Owner")
		gate_cog = bot.get_cog("Guild Gate")
		owner_ctx = SimpleNamespace(author=SimpleNamespace(id=1))
		admin_ctx = SimpleNamespace(author=SimpleNamespace(id=4242))
		stranger_ctx = SimpleNamespace(author=SimpleNamespace(id=99))

		assert await owner_cog.cog_check(owner_ctx) is True
		assert await gate_cog.cog_check(owner_ctx) is True
		assert await owner_cog.cog_check(admin_ctx) is False
		assert await gate_cog.cog_check(admin_ctx) is False
		assert await owner_cog.cog_check(stranger_ctx) is False
		assert await gate_cog.cog_check(stranger_ctx) is False
		assert await bot.is_global_admin(admin_ctx.author) is True
	finally:
		async with pool.acquire() as con:
			await con.execute("DELETE FROM global_admins WHERE user_id = 4242;")
		await pool.close()
		await bot.close()
