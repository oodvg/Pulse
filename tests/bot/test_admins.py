import os
from types import SimpleNamespace

import pytest

from core import Core
from ext.admins import is_global_admin, union_admin_ids
from plugins.postgres import SCHEMA_STATEMENTS


def test_owner_ids_are_unioned_with_table_admins():
	assert union_admin_ids([1, 2], [2, 3]) == {1, 2, 3}
	assert is_global_admin(1, [1], []) is True
	assert is_global_admin(3, [1], [3]) is True
	assert is_global_admin(9, [1], [3]) is False


@pytest.mark.asyncio
async def test_bot_recognizes_database_global_admins():
	asyncpg = pytest.importorskip("asyncpg")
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
	try:
		assert await bot.is_owner(SimpleNamespace(id=1)) is True
		assert await bot.is_owner(SimpleNamespace(id=4242)) is False
		assert await bot.is_owner(SimpleNamespace(id=7)) is False
		assert await bot.is_global_admin(SimpleNamespace(id=1)) is True
		assert await bot.is_global_admin(SimpleNamespace(id=4242)) is True
		assert await bot.is_global_admin(SimpleNamespace(id=7)) is False
	finally:
		async with pool.acquire() as con:
			await con.execute("DELETE FROM global_admins WHERE user_id = 4242;")
		await pool.close()
		await bot.close()
