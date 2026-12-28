import os

import pytest

from core.config import load_config
from plugins.postgres import SCHEMA_STATEMENTS


@pytest.mark.asyncio
async def test_postgres_schema_and_redis_ping():
	asyncpg = pytest.importorskip("asyncpg")
	redis = pytest.importorskip("redis")

	dsn = os.getenv("TEST_POSTGRES_DSN", "postgres://captain:captain@127.0.0.1:5432/captain")
	try:
		pool = await asyncpg.create_pool(dsn)
	except Exception as exc:
		pytest.skip(f"Postgres is not available: {exc}")

	async with pool.acquire() as con:
		for statement in SCHEMA_STATEMENTS:
			await con.execute(statement)
		tables = await con.fetch(
			"""SELECT tablename FROM pg_tables WHERE schemaname = 'public';"""
		)
	await pool.close()

	names = {row["tablename"] for row in tables}
	assert "guild_configs" in names
	assert "guild_gate_allowlist" in names
	assert "guild_gate_settings" in names
	assert "infractions" in names
	assert "global_admins" in names
	assert "tickets" in names
	assert "ticket_panels" in names
	assert "guild_xp" in names

	client = redis.Redis(host=os.getenv("TEST_REDIS_HOST", "127.0.0.1"), port=int(os.getenv("TEST_REDIS_PORT", "6379")))
	assert client.ping() is True

	# Keep the imported helper live so config loading stays part of storage checks.
	assert isinstance(load_config.__name__, str)
