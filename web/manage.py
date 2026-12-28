#!/usr/bin/env python3
"""Rowboat-style management commands for Pulse."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from psycopg2 import connect

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
	sys.path.insert(0, str(ROOT))

from core.config import load_config
from ext.admins import configured_owner_ids
from ext.gate import list_whitelisted_guilds, unwhitelist_guild, whitelist_guild
from ext.schema import ensure_schema, seed_owner_admins


def _dsn(explicit: str | None = None) -> str:
	if explicit:
		return explicit
	if os.getenv("POSTGRES_DSN"):
		return os.environ["POSTGRES_DSN"]
	config = load_config()
	dsn = (config or {}).get("postgres")
	if not dsn:
		raise SystemExit("No Postgres DSN configured. Set POSTGRES_DSN or postgres in config.yml.")
	return dsn


def connect_db(dsn: str | None = None):
	connection = connect(_dsn(dsn))
	connection.set_session(autocommit=True)
	ensure_schema(connection)
	seed_owner_admins(connection, configured_owner_ids(load_config()))
	return connection


def add_global_admin(user_id: int, *, dsn: str | None = None, added_by: int | None = None) -> str:
	connection = connect_db(dsn)
	try:
		with connection.cursor() as con:
			con.execute(
				"""INSERT INTO global_admins (user_id, added_by)
				   VALUES (%s, %s)
				   ON CONFLICT (user_id) DO NOTHING;""",
				(int(user_id), added_by),
			)
	finally:
		connection.close()
	return f"Ok, added {int(user_id)} as a global admin"


def remove_global_admin(user_id: int, *, dsn: str | None = None) -> str:
	connection = connect_db(dsn)
	try:
		with connection.cursor() as con:
			con.execute("DELETE FROM global_admins WHERE user_id = %s;", (int(user_id),))
			removed = con.rowcount
	finally:
		connection.close()
	message = f"Ok, removed {int(user_id)} from global admins"
	if int(user_id) in configured_owner_ids(load_config()):
		message += " (OWNER_IDS still grants access)"
	if removed == 0:
		return f"{int(user_id)} was not in the global_admins table"
	return message


def list_global_admins(*, dsn: str | None = None) -> list[tuple[int, str]]:
	connection = connect_db(dsn)
	try:
		with connection.cursor() as con:
			con.execute("SELECT user_id FROM global_admins ORDER BY user_id;")
			table_ids = [int(row[0]) for row in con.fetchall()]
	finally:
		connection.close()

	owners = set(configured_owner_ids(load_config()))
	rows = []
	for user_id in sorted(set(table_ids) | owners):
		sources = []
		if user_id in owners:
			sources.append("env")
		if user_id in table_ids:
			sources.append("db")
		rows.append((user_id, "+".join(sources)))
	return rows


def add_whitelisted_guild(guild_id: int, *, dsn: str | None = None, added_by: int | None = None) -> str:
	connection = connect_db(dsn)
	try:
		whitelist_guild(connection, guild_id, added_by)
	finally:
		connection.close()
	return f"Ok, whitelisted guild {int(guild_id)}"


def remove_whitelisted_guild(guild_id: int, *, dsn: str | None = None) -> str:
	connection = connect_db(dsn)
	try:
		removed = unwhitelist_guild(connection, guild_id)
	finally:
		connection.close()
	if not removed:
		return f"{int(guild_id)} was not in the guild allowlist"
	return f"Ok, removed guild {int(guild_id)} from the allowlist"


def list_allowlisted_guilds(*, dsn: str | None = None) -> list[int]:
	connection = connect_db(dsn)
	try:
		return list_whitelisted_guilds(connection)
	finally:
		connection.close()


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description="Pulse management commands")
	parser.add_argument("--dsn", help="Postgres DSN override")
	sub = parser.add_subparsers(dest="command", required=True)

	add_parser = sub.add_parser("add-global-admin", help="Grant global admin to a Discord user ID")
	add_parser.add_argument("user_id", type=int)

	remove_parser = sub.add_parser("remove-global-admin", help="Remove a global admin from the database")
	remove_parser.add_argument("user_id", type=int)

	sub.add_parser("list-global-admins", help="List global admins from the database and OWNER_IDS")

	whitelist_parser = sub.add_parser("whitelist-guild", help="Allow a guild ID to keep the bot")
	whitelist_parser.add_argument("guild_id", type=int)

	unwhitelist_parser = sub.add_parser("unwhitelist-guild", help="Remove a guild ID from the allowlist")
	unwhitelist_parser.add_argument("guild_id", type=int)

	sub.add_parser("list-whitelisted-guilds", help="List guild IDs stored in the allowlist")
	return parser


def main(argv: list[str] | None = None) -> int:
	parser = build_parser()
	args = parser.parse_args(argv)

	if args.command == "add-global-admin":
		print(add_global_admin(args.user_id, dsn=args.dsn))
		return 0
	if args.command == "remove-global-admin":
		print(remove_global_admin(args.user_id, dsn=args.dsn))
		return 0
	if args.command == "list-global-admins":
		rows = list_global_admins(dsn=args.dsn)
		if not rows:
			print("No global admins configured.")
			return 0
		print("USER_ID SOURCE")
		for user_id, source in rows:
			print(f"{user_id} {source}")
		return 0
	if args.command == "whitelist-guild":
		print(add_whitelisted_guild(args.guild_id, dsn=args.dsn))
		return 0
	if args.command == "unwhitelist-guild":
		print(remove_whitelisted_guild(args.guild_id, dsn=args.dsn))
		return 0
	if args.command == "list-whitelisted-guilds":
		guild_ids = list_allowlisted_guilds(dsn=args.dsn)
		if not guild_ids:
			print("No guilds are stored in the allowlist.")
			return 0
		print("GUILD_ID")
		for guild_id in guild_ids:
			print(guild_id)
		return 0

	parser.error(f"Unknown command {args.command}")
	return 2


if __name__ == "__main__":
	raise SystemExit(main())
