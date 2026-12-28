"""Global admin lookup for the dashboard and manage.py CLI."""

from __future__ import annotations

import os
from typing import Iterable

import ext.state as state


def parse_id_list(value) -> list[int]:
	if value is None:
		return []
	if isinstance(value, str):
		return [int(part.strip()) for part in value.split(",") if part.strip()]
	return [int(item) for item in value]


def configured_owner_ids(settings: dict | None = None) -> list[int]:
	ids = parse_id_list(os.getenv("OWNER_IDS", ""))
	source = settings
	if source is None and state.app is not None:
		source = state.app.settings or {}
	if source:
		ids.extend(parse_id_list(source.get("owner_ids")))
	# Preserve order while dropping duplicates.
	seen = set()
	unique = []
	for value in ids:
		if value not in seen:
			seen.add(value)
			unique.append(value)
	return unique


def union_admin_ids(owner_ids: Iterable[int] | None, table_ids: Iterable[int] | None) -> set[int]:
	ids = {int(value) for value in owner_ids or []}
	ids.update(int(value) for value in table_ids or [])
	return ids


def table_admin_ids(db=None) -> list[int]:
	connection = db
	if connection is None and state.app is not None:
		connection = state.app.db
	if connection is None:
		return []
	with connection.cursor() as con:
		con.execute("SELECT user_id FROM global_admins ORDER BY user_id;")
		return [int(row[0]) for row in con.fetchall()]


def is_owner(user_id, settings: dict | None = None) -> bool:
	"""Return True only for OWNER_IDS / config owner_ids."""

	if user_id is None:
		return False
	return int(user_id) in set(configured_owner_ids(settings))


def is_global_admin(user_id, db=None, settings: dict | None = None) -> bool:
	if user_id is None:
		return False
	return int(user_id) in union_admin_ids(configured_owner_ids(settings), table_admin_ids(db))
