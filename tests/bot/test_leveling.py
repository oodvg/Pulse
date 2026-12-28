import os
from datetime import datetime, timedelta

import pytest

from ext.leveling import (
	LevelingSettings,
	cooldown_ready,
	level_from_xp,
	progress_bar,
	progress_in_level,
	rank_position,
	should_award_xp,
	total_xp_for_level,
	xp_to_next_level,
)
from plugins.leveling import render_rank_card


def test_level_curve_and_progress():
	assert xp_to_next_level(0) == 100
	assert level_from_xp(0) == 0
	assert level_from_xp(99) == 0
	assert level_from_xp(100) == 1
	assert total_xp_for_level(1) == 100
	level, current, needed = progress_in_level(130)
	assert level == 1
	assert current == 30
	assert needed == xp_to_next_level(1)
	assert progress_bar(0, 100) == "▱" * 10
	assert progress_bar(100, 100) == "▰" * 10


def test_leveling_settings_defaults_and_rewards():
	settings = LevelingSettings.from_mapping({})
	assert settings.enabled is False
	assert settings.cooldown == 60
	assert settings.xp_min == 15
	assert settings.announce_mode == "current"

	custom = LevelingSettings.from_mapping(
		{
			"enabled": "true",
			"xp_min": 10,
			"xp_max": 12,
			"cooldown": 30,
			"ignored_channels": "1,2",
			"ignored_roles": [3],
			"announce_channel": "none",
			"role_rewards": "5:99, 10:100",
		}
	)
	assert custom.enabled is True
	assert custom.ignored_channels == (1, 2)
	assert custom.announce_mode == "none"
	assert custom.rewards_for_level(5) == [99]
	assert custom.rewards_for_level(10) == [99, 100]


def test_xp_award_respects_cooldown_and_ignores():
	settings = LevelingSettings.from_mapping({"enabled": True, "cooldown": 60, "ignored_channels": [5], "ignored_roles": [9]})
	now = datetime(2026, 12, 27, 12, 0, 0)
	assert should_award_xp(
		enabled=True,
		author_is_bot=False,
		channel_id=1,
		role_ids=[2],
		settings=settings,
		last_xp_at=None,
		now=now,
	)
	assert not should_award_xp(
		enabled=True,
		author_is_bot=False,
		channel_id=1,
		role_ids=[2],
		settings=settings,
		last_xp_at=now - timedelta(seconds=10),
		now=now,
	)
	assert cooldown_ready(now - timedelta(seconds=60), 60, now)
	assert not should_award_xp(
		enabled=True,
		author_is_bot=False,
		channel_id=5,
		role_ids=[],
		settings=settings,
		last_xp_at=None,
		now=now,
	)
	assert not should_award_xp(
		enabled=True,
		author_is_bot=False,
		channel_id=1,
		role_ids=[9],
		settings=settings,
		last_xp_at=None,
		now=now,
	)
	assert not should_award_xp(
		enabled=True,
		author_is_bot=True,
		channel_id=1,
		role_ids=[],
		settings=settings,
		last_xp_at=None,
		now=now,
	)


def test_rank_position_and_card_render():
	assert rank_position([(1, 50), (2, 80), (3, 80)], 2) == 1
	assert rank_position([(1, 50), (2, 80), (3, 80)], 3) == 2
	assert rank_position([(1, 50), (2, 80)], 1) == 2
	card = render_rank_card(display_name="Ada", level=2, current=10, needed=100, rank=1, xp=210)
	assert card.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.asyncio
async def test_guild_xp_rows_round_trip_in_postgres():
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
		await con.execute("DELETE FROM guild_xp WHERE guild_id = 9001;")
		await con.execute(
			"""INSERT INTO guild_xp (guild_id, user_id, xp, level, last_xp_at)
			   VALUES (9001, 11, 250, 2, NOW()), (9001, 12, 80, 0, NOW());"""
		)
		rows = await con.fetch(
			"""SELECT user_id, xp, level FROM guild_xp
			   WHERE guild_id = 9001
			   ORDER BY xp DESC, user_id ASC;"""
		)
		rank = await con.fetchval(
			"""SELECT 1 + COUNT(*) FROM guild_xp AS other
			   WHERE other.guild_id = 9001
			     AND (
			       other.xp > COALESCE((SELECT xp FROM guild_xp WHERE guild_id = 9001 AND user_id = 12), 0)
			       OR (
			         other.xp = COALESCE((SELECT xp FROM guild_xp WHERE guild_id = 9001 AND user_id = 12), 0)
			         AND other.user_id < 12
			       )
			     );"""
		)
		await con.execute("DELETE FROM guild_xp WHERE guild_id = 9001;")
	await pool.close()

	assert [row["user_id"] for row in rows] == [11, 12]
	assert rank == 2
