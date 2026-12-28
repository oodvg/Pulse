"""Global admin helpers shared by bot owner checks."""

from __future__ import annotations

from typing import Iterable


def parse_id_list(value) -> list[int]:
	if value is None:
		return []
	if isinstance(value, str):
		parts = [part.strip() for part in value.split(",") if part.strip()]
		return [int(part) for part in parts]
	return [int(item) for item in value]


def union_admin_ids(owner_ids: Iterable[int] | None, table_ids: Iterable[int] | None) -> set[int]:
	"""Env/config owners always count, even if they are missing from the table."""

	ids = {int(value) for value in owner_ids or []}
	ids.update(int(value) for value in table_ids or [])
	return ids


def is_global_admin(user_id: int, owner_ids: Iterable[int] | None, table_ids: Iterable[int] | None) -> bool:
	return int(user_id) in union_admin_ids(owner_ids, table_ids)



# Access level reported for configured bot owners. It sits above every
# configurable access_control level (ADMIN = 100), so comparisons such as
# `author_level > target_level` always pass for the bot owner.
BOT_OWNER_LEVEL = 1000


async def is_bot_owner(bot, user) -> bool:
	"""Return True only for configured bot owners (OWNER_IDS / owner_ids).

	Database global admins are intentionally NOT bot owners. This never raises:
	if the owner lookup fails it falls back to `bot.configured_owner_ids`.
	"""

	if bot is None or user is None:
		return False
	user_id = getattr(user, "id", None)
	if user_id is None:
		return False

	checker = getattr(bot, "is_owner", None)
	if checker is not None:
		try:
			if await checker(user):
				return True
		except Exception:
			pass

	try:
		return int(user_id) in {int(value) for value in (getattr(bot, "configured_owner_ids", None) or set())}
	except (TypeError, ValueError):
		return False
