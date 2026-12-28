"""Tests for the owner-only dev commands: -eval, -sql, -debug, -reloadall."""

from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core import Core  # noqa: E402
from core.constants import PLUGINS  # noqa: E402
from ext import owner_eval  # noqa: E402
from plugins import help as help_plugin  # noqa: E402

OWNER_ID = 1
GLOBAL_ADMIN_ID = 4242
SERVER_ADMIN_ID = 777
MEMBER_ID = 99
FAKE_TOKEN = "FakeBotToken.abcdef.0123456789SECRET"
PG_DSN = os.environ.get("PULSE_TEST_PG") or os.environ.get("TEST_POSTGRES_DSN")


def make_ctx(bot, user_id, *, administrator=False):
	ctx = MagicMock()
	ctx.bot = bot
	ctx.author = SimpleNamespace(
		id=user_id,
		guild_permissions=SimpleNamespace(administrator=administrator),
	)
	ctx.guild = SimpleNamespace(id=5, owner_id=SERVER_ADMIN_ID, name="Guild")
	ctx.channel = SimpleNamespace(id=6)
	ctx.message = MagicMock()
	ctx.message.add_reaction = AsyncMock()
	ctx.prefix = "-"
	ctx.send = AsyncMock(return_value=MagicMock())
	ctx.error = AsyncMock()
	ctx.success = AsyncMock()
	return ctx


def sent(ctx):
	return ctx.send.await_args


def sent_embed(ctx):
	return ctx.send.await_args.kwargs.get("embed")


def sent_file(ctx):
	return ctx.send.await_args.kwargs.get("file")


def embed_text(embed):
	parts = [embed.title or "", embed.description or "", embed.footer.text or ""]
	for field in embed.fields:
		parts += [field.name, str(field.value)]
	return "\n".join(parts)


def file_text(file):
	file.fp.seek(0)
	return file.fp.read().decode("utf-8")


async def run(bot, name, ctx, *args, **kwargs):
	command = bot.get_command(name)
	await command.callback(command.cog, ctx, *args, **kwargs)


async def make_pool():
	asyncpg = pytest.importorskip("asyncpg")
	if not PG_DSN:
		pytest.skip("No test Postgres DSN configured")
	try:
		return await asyncpg.create_pool(PG_DSN)
	except Exception as exc:
		pytest.skip(f"Postgres is not available: {exc}")


@pytest.fixture
async def bot():
	instance = Core(loaded_config={"token": FAKE_TOKEN, "owner_ids": [OWNER_ID], "emojis": {}, "actions": {}})
	await instance.setup_hook()
	instance.http.token = FAKE_TOKEN
	yield instance
	await instance.close()


# ---------------------------------------------------------------- helpers

def test_strip_code_fences_variants():
	assert owner_eval.strip_code_fences("```py\n1 + 1\n```") == "1 + 1"
	assert owner_eval.strip_code_fences("```python\nx = 2\nx\n```") == "x = 2\nx"
	assert owner_eval.strip_code_fences("```\n3\n```") == "3"
	assert owner_eval.strip_code_fences("`4 + 4`") == "4 + 4"
	assert owner_eval.strip_code_fences("  5  ") == "5"


def test_redaction_covers_env_names_and_url_passwords(monkeypatch):
	monkeypatch.setenv("MY_API_KEY", "apikey-value-123")
	monkeypatch.setenv("SOME_DSN", "postgresql://svc:dsnpass99@db/app")
	monkeypatch.setenv("HARMLESS_SETTING", "visible-value")
	secrets = owner_eval.collect_secrets(None)
	out = owner_eval.redact("apikey-value-123 dsnpass99 visible-value redis://u:otherpw@host/0", secrets)
	assert "apikey-value-123" not in out
	assert "dsnpass99" not in out
	assert "otherpw" not in out
	assert "visible-value" in out
	assert out.count("[REDACTED]") >= 3


def test_read_query_detection():
	for query in ("SELECT 1", "  with x as (select 1) select * from x", "SHOW server_version", "EXPLAIN SELECT 1", "-- c\nselect 2"):
		assert owner_eval.is_read_query(query), query
	for query in ("UPDATE t SET a = 1", "DELETE FROM t", "CREATE TABLE t (a int)"):
		assert not owner_eval.is_read_query(query), query


# ---------------------------------------------------------------- permissions

async def test_owner_dev_commands_are_owner_only(bot):
	pool = await make_pool()
	from plugins.postgres import SCHEMA_STATEMENTS

	async with pool.acquire() as con:
		for statement in SCHEMA_STATEMENTS:
			await con.execute(statement)
		await con.execute(
			"INSERT INTO global_admins (user_id, added_by) VALUES ($1, 1) ON CONFLICT (user_id) DO NOTHING;",
			GLOBAL_ADMIN_ID,
		)
	bot.postgres = pool
	try:
		assert await bot.is_global_admin(SimpleNamespace(id=GLOBAL_ADMIN_ID)) is True
		for name in ("eval", "py", "ev", "sql", "query", "debug", "sysinfo", "perf", "reloadall", "rall"):
			command = bot.get_command(name)
			assert command is not None, name
			assert command.cog_name == "Owner", name
			assert await command.cog.cog_check(make_ctx(bot, OWNER_ID)) is True, name
			for user_id, admin in ((MEMBER_ID, False), (SERVER_ADMIN_ID, True), (GLOBAL_ADMIN_ID, True)):
				assert await command.cog.cog_check(make_ctx(bot, user_id, administrator=admin)) is False, (name, user_id)

		# Direct invocation is refused too (defence in depth).
		cog = bot.get_cog("Owner")
		for method, kwargs in ((cog.eval_code, {"code": "1+1"}), (cog.sql_query, {"query": "SELECT 1"}), (cog.debug_info, {}), (cog.reload_all, {})):
			ctx = make_ctx(bot, SERVER_ADMIN_ID, administrator=True)
			await method.callback(cog, ctx, **kwargs)
			assert ctx.error.await_count == 1
			assert ctx.send.await_count == 0
	except commands.CheckFailure:
		raise
	finally:
		async with pool.acquire() as con:
			await con.execute("DELETE FROM global_admins WHERE user_id = $1;", GLOBAL_ADMIN_ID)
		bot.postgres = None
		await pool.close()


async def test_help_hides_owner_dev_commands_from_members(bot):
	owners = help_plugin.build_categories(bot, owner=True)
	members = help_plugin.build_categories(bot, owner=False)
	owner_names = {c.name for cat in owners for c in cat.commands}
	member_names = {c.name for cat in members for c in cat.commands}
	for name in ("eval", "sql", "debug", "reloadall"):
		assert name in owner_names
		assert name not in member_names
		assert help_plugin.is_owner_command(bot.get_command(name))
	owner_cat = next(cat for cat in owners if cat.key == "owner")
	assert {"eval", "sql", "debug", "reloadall"} <= {c.name for c in owner_cat.commands}


def test_no_command_or_alias_collisions(bot):
	assert len(PLUGINS) == 39
	assert len(bot.extensions) == 39
	names = Counter()
	for command in bot.walk_commands():
		qualified = command.qualified_name
		parent = qualified[: -len(command.name)] if " " in qualified else ""
		names[qualified] += 1
		for alias in command.aliases:
			names[parent + alias] += 1
	duplicates = {name: count for name, count in names.items() if count > 1}
	assert duplicates == {}
	assert bot.get_command("ping").cog_name == "Utility Commands"


# ---------------------------------------------------------------- eval

async def test_eval_single_expression(bot):
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="1 + 2")
	embed = sent_embed(ctx)
	assert "3" in embed.description
	assert embed.colour.value == 0x5865F2
	assert "Executed in" in embed.footer.text


async def test_eval_multiline_await_and_stdout(bot):
	ctx = make_ctx(bot, OWNER_ID)
	code = "```py\nasync def double(x):\n    return x * 2\nprint('hello')\nvalue = await double(21)\nvalue\n```"
	await run(bot, "py", ctx, code=code)
	description = sent_embed(ctx).description
	assert "hello" in description
	assert "42" in description


async def test_eval_explicit_return_and_namespace(bot):
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "ev", ctx, code="return (guild.name, channel.id, author.id, discord.__name__, commands.__name__)")
	description = sent_embed(ctx).description
	assert "Guild" in description and "discord" in description


async def test_eval_last_result_persists(bot):
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="[1, 2, 3]")
	ctx2 = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx2, code="len(_)")
	assert "3" in sent_embed(ctx2).description


async def test_eval_no_output_reacts(bot):
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="x = 1")
	ctx.message.add_reaction.assert_awaited_once_with("✅")
	assert ctx.send.await_count == 0


async def test_eval_exception_is_reported(bot):
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="print('before')\n1 / 0")
	embed = sent_embed(ctx)
	assert embed.colour.value == 0xED4245
	assert "ZeroDivisionError" in embed.description
	assert "before" in embed.description
	assert "Failed in" in embed.footer.text


async def test_eval_syntax_error_is_reported(bot):
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="def (:")
	assert "SyntaxError" in sent_embed(ctx).description


async def test_eval_long_output_is_attached(bot):
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="'x' * 3000")
	file = sent_file(ctx)
	assert file is not None and file.filename == "eval-output.txt"
	assert len(file_text(file)) >= 3000


async def test_eval_redacts_token_and_env_secrets(bot, monkeypatch):
	monkeypatch.setenv("DISCORD_CLIENT_SECRET", "client-secret-xyz")
	monkeypatch.setenv("POSTGRES_PASSWORD", "pg-password-xyz")
	monkeypatch.setenv("WEB_SECRET_KEY", "web-secret-xyz")

	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="print(bot.http.token)\nimport os\nprint(os.environ['POSTGRES_PASSWORD'])\nbot.loaded_config['token'] + ' ' + os.environ['DISCORD_CLIENT_SECRET']")
	text = embed_text(sent_embed(ctx))
	for secret in (FAKE_TOKEN, "pg-password-xyz", "client-secret-xyz"):
		assert secret not in text
	assert "[REDACTED]" in text

	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="import os\nraise RuntimeError(bot.http.token + os.environ['WEB_SECRET_KEY'])")
	text = embed_text(sent_embed(ctx))
	assert FAKE_TOKEN not in text and "web-secret-xyz" not in text
	assert "RuntimeError" in text and "[REDACTED]" in text

	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "eval", ctx, code="print(bot.http.token * 200)")
	file = sent_file(ctx)
	assert file is not None
	content = file_text(file)
	assert FAKE_TOKEN not in content and "[REDACTED]" in content


# ---------------------------------------------------------------- sql

async def test_sql_select_table_execute_errors_and_redaction(bot, monkeypatch):
	pool = await make_pool()
	bot.postgres = pool
	try:
		async with pool.acquire() as con:
			await con.execute("DROP TABLE IF EXISTS owner_eval_test;")
			await con.execute("CREATE TABLE owner_eval_test (id int, name text);")

		ctx = make_ctx(bot, OWNER_ID)
		await run(bot, "sql", ctx, query="INSERT INTO owner_eval_test VALUES (1, 'alice'), (2, NULL)")
		embed = sent_embed(ctx)
		assert "INSERT 0 2" in embed.description
		assert "Executed in" in embed.footer.text

		ctx = make_ctx(bot, OWNER_ID)
		await run(bot, "query", ctx, query="```sql\nSELECT id, name FROM owner_eval_test ORDER BY id\n```")
		embed = sent_embed(ctx)
		assert "id | name" in embed.description
		assert "alice" in embed.description and "NULL" in embed.description
		assert "2 rows" in embed.footer.text

		ctx = make_ctx(bot, OWNER_ID)
		await run(bot, "sql", ctx, query="SELECT g FROM generate_series(1, 40) g")
		embed = sent_embed(ctx)
		assert "40 rows (showing first 25)" in embed.description

		ctx = make_ctx(bot, OWNER_ID)
		await run(bot, "sql", ctx, query="SELECT * FROM does_not_exist_table")
		embed = sent_embed(ctx)
		assert embed.colour.value == 0xED4245
		assert "does_not_exist_table" in embed.description

		monkeypatch.setenv("SESSION_SECRET", "session-secret-xyz")
		ctx = make_ctx(bot, OWNER_ID)
		await run(bot, "sql", ctx, query="SELECT 'session-secret-xyz' AS s, '" + FAKE_TOKEN + "' AS t")
		text = embed_text(sent_embed(ctx))
		assert "session-secret-xyz" not in text and FAKE_TOKEN not in text
		assert "[REDACTED]" in text

		ctx = make_ctx(bot, OWNER_ID)
		await run(bot, "sql", ctx, query="SELECT repeat('session-secret-xyz ' || 'padding-', 400) AS s")
		file = sent_file(ctx)
		assert file is not None and file.filename == "sql-output.txt"
		assert "session-secret-xyz" not in file_text(file)

		async with pool.acquire() as con:
			await con.execute("DROP TABLE IF EXISTS owner_eval_test;")
	except AssertionError:
		raise
	finally:
		bot.postgres = None
		await pool.close()


async def test_sql_without_postgres(bot):
	bot.postgres = None
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "sql", ctx, query="SELECT 1")
	assert ctx.error.await_count == 1


# ---------------------------------------------------------------- debug / reloadall

async def test_debug_embed_fields(bot):
	bot.postgres = None
	bot.redis = None
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "debug", ctx)
	embed = sent_embed(ctx)
	fields = {field.name: str(field.value) for field in embed.fields}
	for name in ("Gateway ping", "Uptime", "Memory (RSS)", "Python", "discord.py", "Plugins", "Servers", "Members", "Postgres", "Redis"):
		assert name in fields, name
	assert fields["Plugins"] == "39"
	assert "MB" in fields["Memory (RSS)"]
	assert FAKE_TOKEN not in embed_text(embed)


async def test_reloadall_success_and_partial_failure(bot):
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "reloadall", ctx)
	embed = sent_embed(ctx)
	assert "Reloaded **39/39** plugins." in embed.description
	assert len(bot.extensions) == 39

	original = bot.reload_extension

	async def flaky(name, *args, **kwargs):
		if name == "plugins.fun":
			raise RuntimeError("boom")
		return await original(name, *args, **kwargs)

	bot.reload_extension = flaky
	ctx = make_ctx(bot, OWNER_ID)
	await run(bot, "rall", ctx)
	embed = sent_embed(ctx)
	assert "Reloaded **38/39** plugins." in embed.description
	assert "plugins.fun" in embed.description and "boom" in embed.description
	assert embed.colour.value == 0xED4245
