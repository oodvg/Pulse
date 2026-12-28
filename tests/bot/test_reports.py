"""Tests for the member report system plugin."""

from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BOT_DIR = ROOT / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core import Core  # noqa: E402
from core.constants import PLUGINS  # noqa: E402
from plugins import reports as rp  # noqa: E402
from plugins import setup as setup_plugin  # noqa: E402
from community_fakes import (  # noqa: E402
	FakeGuild, FakeMember, FakeMessage, FakeRole, make_bot, make_ctx, make_interaction, make_pool, needs_pg, reply_texts,
)

QUEUE = 222222222222222231
GENERAL = 222222222222222220
STAFF_ROLE = 111111111111111140
MOD_ROLE = 111111111111111113
BOT_ID = 999999999999999999

CONFIG = {
	"reports": {"channel": QUEUE, "staff_roles": [STAFF_ROLE], "cooldown_seconds": 60},
	"access_control": {MOD_ROLE: {"level": 90}},
}


def test_plugin_registered_and_count():
	assert "plugins.reports" in PLUGINS
	assert len(PLUGINS) == 39


def test_settings_defaults_and_parsing():
	s = rp.ReportSettings({})
	assert not s.enabled and s.channel is None
	assert s.ping_staff is False and s.dm_reporter is True and s.delete_command is True
	assert s.cooldown_seconds == 60
	s = rp.ReportSettings({"reports": {
		"channel": str(QUEUE), "staff_roles": [str(STAFF_ROLE), STAFF_ROLE, "bad"],
		"ping_staff": "yes", "dm_reporter": "no", "delete_command": "false", "cooldown_seconds": "5",
	}})
	assert s.enabled and s.channel == QUEUE
	assert s.staff_roles == [STAFF_ROLE]
	assert s.ping_staff is True and s.dm_reporter is False and s.delete_command is False
	assert s.cooldown_seconds == 5
	assert rp.ReportSettings({"reports": {"channel": QUEUE, "cooldown_seconds": -3}}).cooldown_seconds == 0
	assert rp.ReportSettings({"reports": {"channel": QUEUE, "cooldown_seconds": "abc"}}).cooldown_seconds == 60
	assert not rp.ReportSettings({"reports": {"channel": QUEUE, "enabled": False}}).enabled
	assert not rp.ReportSettings({"reports": "nope"}).enabled


def test_parse_targets():
	assert rp.parse_message_link("https://discord.com/channels/1/2/3") == (1, 2, 3)
	assert rp.parse_message_link("<https://ptb.discordapp.com/channels/10/20/30>") == (10, 20, 30)
	assert rp.parse_message_link("https://canary.discord.com/channels/10/20/30/") == (10, 20, 30)
	assert rp.parse_message_link("https://discord.com/channels/@me/20/30") is None
	assert rp.parse_message_link("hello") is None
	assert rp.parse_user_token("<@123456789012345678>") == 123456789012345678
	assert rp.parse_user_token("<@!123456789012345678>") == 123456789012345678
	assert rp.parse_user_token("123456789012345678") == 123456789012345678
	assert rp.parse_user_token("bob") is None


def test_excerpt_truncation_and_attachments():
	msg = SimpleNamespace(content="hello there", attachments=[], embeds=[])
	assert rp.build_excerpt(msg) == "hello there"
	msg = SimpleNamespace(content="x" * 1000, attachments=[1, 2], embeds=[])
	excerpt = rp.build_excerpt(msg)
	assert len(excerpt) <= rp.MAX_EXCERPT + 20
	assert "\u2026" in excerpt and "[2 attachments]" in excerpt
	assert rp.build_excerpt(SimpleNamespace(content="", attachments=[1], embeds=[])) == "[1 attachment]"
	assert rp.build_excerpt(SimpleNamespace(content="", attachments=[], embeds=[])) == "[no text content]"
	assert rp.quote("a\nb") == "> a\n> b"


def test_staff_permissions():
	settings = rp.ReportSettings(CONFIG)
	guild = FakeGuild(owner_id=42)
	member = FakeMember(10)
	assert not rp.can_manage_reports(member, settings, CONFIG, guild=guild)
	assert rp.can_manage_reports(FakeMember(11, [FakeRole(STAFF_ROLE)]), settings, CONFIG, guild=guild)
	assert rp.can_manage_reports(FakeMember(12, [FakeRole(MOD_ROLE)]), settings, CONFIG, guild=guild)
	assert rp.can_manage_reports(FakeMember(13, manage_guild=True), settings, CONFIG, guild=guild)
	assert rp.can_manage_reports(FakeMember(14, administrator=True), settings, CONFIG, guild=guild)
	mm = FakeMember(16)
	mm.guild_permissions.manage_messages = True
	assert rp.can_manage_reports(mm, settings, CONFIG, guild=guild)
	assert rp.can_manage_reports(FakeMember(42), settings, CONFIG, guild=guild)
	assert rp.can_manage_reports(member, settings, CONFIG, guild=guild, bot_owner=True)
	low = {"access_control": {MOD_ROLE: {"level": 10}}}
	assert not rp.can_manage_reports(FakeMember(15, [FakeRole(MOD_ROLE)]), settings, low, guild=guild)


def test_view_uses_dynamic_items_and_disables_when_closed():
	view = rp.report_view(7)
	ids = [item.item.custom_id for item in view.children]
	assert ids == ["pulse:report:claim:7", "pulse:report:resolve:7", "pulse:report:dismiss:7"]
	assert all(isinstance(item, discord.ui.DynamicItem) for item in view.children)
	assert view.timeout is None
	claimed = rp.report_view(7, "claimed")
	assert claimed.children[0].item.label == "Unclaim"
	closed = rp.report_view(7, "resolved")
	assert all(item.item.disabled for item in closed.children)


def test_embed_colours_and_fields():
	row = {
		"id": 3, "status": "open", "reporter_id": 1, "target_id": 2, "channel_id": GENERAL, "reason": "spam",
		"target_message_url": "https://discord.com/channels/1/2/3", "target_message_excerpt": "bad words",
		"claimed_by": None, "resolved_by": None, "staff_note": None, "created_at": None,
	}
	embed = rp.build_report_embed(row)
	assert embed.title == "Report #3 \u2014 Open"
	assert embed.colour == discord.Colour.orange()
	names = [f.name for f in embed.fields]
	assert names[:4] == ["Reporter", "Reported User", "Channel", "Reason"]
	assert "Quoted Message" in names
	assert "Jump to Message" in embed.fields[names.index("Quoted Message")].value
	for status, colour in (("claimed", discord.Colour(0x5865F2)), ("resolved", discord.Colour.green()), ("dismissed", discord.Colour.light_grey())):
		e = rp.build_report_embed({**row, "status": status})
		assert e.colour == colour
		assert e.title.endswith(rp.STATUS_LABELS[status])


def test_cooldown_tracking():
	cog = rp.Plugin(make_bot())
	assert cog.cooldown_remaining(1, 2, 60, now=100.0) == 0
	cog.mark_cooldown(1, 2, now=100.0)
	assert cog.cooldown_remaining(1, 2, 60, now=130.0) == pytest.approx(30.0)
	assert cog.cooldown_remaining(1, 2, 60, now=200.0) == 0
	assert cog.cooldown_remaining(1, 3, 60, now=130.0) == 0
	assert cog.cooldown_remaining(1, 2, 0, now=101.0) == 0


def test_setup_wizard_includes_reports():
	assert "reports" in setup_plugin.FEATURE_KEYS
	assert "reports" in setup_plugin.PRESET_FEATURES[setup_plugin.PRESET_ADVANCED]
	state = setup_plugin.SetupState()
	state.apply_preset(setup_plugin.PRESET_ADVANCED)
	assert "reports" in state.features
	assert any("Member Reports" in n for n in setup_plugin.missing_requirements(state))
	state.reports_channel = QUEUE
	config = setup_plugin.build_generated_config(state, 1)
	assert config["reports"]["channel"] == QUEUE
	assert config["reports"]["cooldown_seconds"] == 60
	assert setup_plugin.validate_config(config) == []
	assert setup_plugin.validate_config({"reports": {"channel": "abc"}})

	existing = {"reports": {"channel": 5, "staff_roles": [7], "ping_staff": True}}
	prefilled = setup_plugin.SetupState()
	prefilled.prefill(existing)
	assert prefilled.reports_channel == 5 and "reports" in prefilled.features
	merged = setup_plugin.merge_configs(existing, config, state)
	assert merged["reports"]["channel"] == QUEUE
	assert merged["reports"]["staff_roles"] == [7] and merged["reports"]["ping_staff"] is True
	state.features.discard("reports")
	merged = setup_plugin.merge_configs(existing, config, state)
	assert merged["reports"]["enabled"] is False


def test_example_configs_valid_yaml_with_reports():
	for folder in (ROOT / "docs" / "examples", ROOT / "web" / "docs" / "examples"):
		assert "reports" not in yaml.safe_load((folder / "basic.yml").read_text())
		for name in ("advanced.yml", "technical.yml"):
			data = yaml.safe_load((folder / name).read_text())
			assert data["reports"]["channel"] == QUEUE
			assert data["reports"]["cooldown_seconds"] == 60
	assert yaml.safe_load((ROOT / "docs" / "guild-config.example.yml").read_text())["reports"]["channel"] == QUEUE
	assert 'id="reports"' in (ROOT / "web" / "templates" / "docs.html").read_text()
	assert "-reportinfo" in (ROOT / "docs" / "README.md").read_text()


def test_schema_registered_everywhere():
	from plugins import postgres
	assert any("CREATE TABLE IF NOT EXISTS reports" in s for s in postgres.SCHEMA_STATEMENTS)
	assert any("CREATE TABLE IF NOT EXISTS reports" in s for s in rp.SCHEMA_STATEMENTS)
	web_schema = (ROOT / "web" / "ext" / "schema.py").read_text()
	assert "CREATE TABLE IF NOT EXISTS reports" in web_schema
	assert rp.SCHEMA_LOCK_KEY == postgres.SCHEMA_LOCK_KEY == 7_265_873_001


async def test_no_command_or_alias_collisions():
	bot = Core(loaded_config={"token": "t", "owner_ids": [1], "emojis": {}, "actions": {}})
	await bot.setup_hook()
	try:
		assert bot.get_cog("Reports") is not None
		assert len(bot.extensions) == 39
		names = []
		for command in bot.walk_commands():
			if command.parent is None:
				names.append(command.name)
				names.extend(command.aliases)
		dupes = [name for name, count in Counter(names).items() if count > 1]
		assert dupes == []
		assert bot.get_command("rep").name == "report"
		assert bot.get_command("reportqueue").name == "reports"
		assert bot.get_command("repinfo").name == "reportinfo"
		from plugins import help as help_plugin
		categories = help_plugin.build_categories(bot, owner=True)
		mod = next(c for c in categories if c.key == "moderation")
		assert {"report", "reports", "reportinfo"} <= {cmd.name for cmd in mod.commands}
	finally:
		await bot.close()


# ------------------------------------------------------------ database tests

class ReportedMessage:
	def __init__(self, message_id, channel, author, content="", attachments=()):
		self.id = message_id
		self.channel = channel
		self.author = author
		self.content = content
		self.attachments = list(attachments)
		self.embeds = []
		self.deleted = False


def _setup_guild():
	guild = FakeGuild(owner_id=1)
	queue = guild.add_channel(QUEUE)
	general = guild.add_channel(GENERAL)
	general.bot_perms.manage_messages = True
	queue.bot_perms.manage_messages = True
	reporter = FakeMember(100000000000000100)
	target = FakeMember(200000000000000200)
	guild.members[reporter.id] = reporter
	guild.members[target.id] = target
	return guild, queue, general, reporter, target


def _ctx(bot, guild, author, channel, reference=None):
	ctx = make_ctx(bot, guild, author, channel)
	ctx.message = FakeMessage(channel)
	ctx.message.reference = reference
	ctx.message.channel = channel
	return ctx


async def _cog(pool, config=CONFIG):
	cog = rp.Plugin(make_bot(config, pool))
	cog.bot.user = SimpleNamespace(id=BOT_ID)
	cog.bot.cogs_by_name["Reports"] = cog
	await cog.ensure_schema()
	return cog


async def _pool():
	pool = await make_pool()
	async with pool.acquire() as con:
		await con.execute("DROP TABLE IF EXISTS reports CASCADE;")
	return pool


async def _rows(pool):
	async with pool.acquire() as con:
		return await con.fetch("SELECT * FROM reports ORDER BY id;")


@needs_pg
async def test_report_by_mention_and_user_id():
	pool = await _pool()
	try:
		cog = await _cog(pool)
		guild, queue, general, reporter, target = _setup_guild()
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, "<@200000000000000200>", reason="being rude")
		rows = await _rows(pool)
		assert len(rows) == 1
		row = rows[0]
		assert row["target_id"] == 200000000000000200 and row["reporter_id"] == 100000000000000100 and row["reason"] == "being rude"
		assert row["status"] == "open" and row["channel_id"] == GENERAL
		assert row["queue_channel_id"] == QUEUE and row["queue_message_id"] == queue.messages[0].id
		assert row["target_message_id"] is None
		embed = queue.sent[0][1]["embed"]
		assert embed.title == f"Report #{row['id']} \u2014 Open"
		assert ctx.message.deleted  # delete_command default true
		assert reporter.sent and "Report #" in reporter.sent[0][0]

		reporter2 = FakeMember(100000000000000101)
		ctx2 = _ctx(cog.bot, guild, reporter2, general)
		await rp.Plugin.report.callback(cog, ctx2, "200000000000000200", reason="spam links")
		rows = await _rows(pool)
		assert len(rows) == 2 and rows[1]["target_id"] == 200000000000000200
	finally:
		await pool.close()


@needs_pg
async def test_report_by_message_link_and_reply():
	pool = await _pool()
	try:
		cog = await _cog(pool)
		guild, queue, general, reporter, target = _setup_guild()
		bad = ReportedMessage(777, general, target, "buy cheap stuff", attachments=[object()])
		general.messages.append(bad)

		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, f"https://discord.com/channels/{guild.id}/{GENERAL}/777", reason="advertising")
		rows = await _rows(pool)
		assert len(rows) == 1
		row = rows[0]
		assert row["target_id"] == 200000000000000200 and row["target_message_id"] == 777
		assert row["target_message_url"] == f"https://discord.com/channels/{guild.id}/{GENERAL}/777"
		assert "buy cheap stuff" in row["target_message_excerpt"] and "[1 attachment]" in row["target_message_excerpt"]

		# other server link rejected
		other = FakeMember(100000000000000102)
		ctx = _ctx(cog.bot, guild, other, general)
		await rp.Plugin.report.callback(cog, ctx, f"https://discord.com/channels/5/{GENERAL}/777", reason="x")
		assert any(t[0].startswith("ERROR") for t in ctx.sent)
		# missing message
		ctx = _ctx(cog.bot, guild, other, general)
		await rp.Plugin.report.callback(cog, ctx, f"https://discord.com/channels/{guild.id}/{GENERAL}/12345", reason="x")
		assert any("couldn't find" in t[0] for t in ctx.sent)

		# reply
		replied = ReportedMessage(778, general, target, "mean words")
		ref = SimpleNamespace(resolved=replied, message_id=778, channel_id=GENERAL, guild_id=guild.id)
		ctx = _ctx(cog.bot, guild, other, general, reference=ref)
		await rp.Plugin.report.callback(cog, ctx, "harassment", reason="in chat")
		rows = await _rows(pool)
		assert len(rows) == 2
		assert rows[1]["target_message_id"] == 778 and rows[1]["reason"] == "harassment in chat"
		assert rows[1]["target_id"] == 200000000000000200
	finally:
		await pool.close()


@needs_pg
async def test_self_and_bot_reports_rejected_and_validation():
	pool = await _pool()
	try:
		cog = await _cog(pool)
		guild, queue, general, reporter, target = _setup_guild()
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, "100000000000000100", reason="me")
		assert any("yourself" in t[0] for t in ctx.sent)
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, str(BOT_ID), reason="bot")
		assert any("report me" in t[0] for t in ctx.sent)
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, "200000000000000200", reason="")
		assert any("reason" in t[0] for t in ctx.sent)
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, "", reason="")
		assert any("Usage" in t[0] for t in ctx.sent)
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, "somebody", reason="x")
		assert any(t[0].startswith("ERROR") for t in ctx.sent)
		assert await _rows(pool) == []
		assert queue.messages == []

		off = await _cog(pool, {"reports": {}})
		ctx = _ctx(off.bot, guild, reporter, general)
		await rp.Plugin.report.callback(off, ctx, "200000000000000200", reason="x")
		assert any("not set up" in t[0] for t in ctx.sent)
	finally:
		await pool.close()


@needs_pg
async def test_cooldown_and_delete_command_disabled_and_ping():
	pool = await _pool()
	try:
		cog = await _cog(pool)
		guild, queue, general, reporter, target = _setup_guild()
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, "200000000000000200", reason="one")
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, "200000000000000200", reason="two")
		assert any("wait" in t[0] for t in ctx.sent)
		assert len(await _rows(pool)) == 1

		config = {"reports": {"channel": QUEUE, "staff_roles": [STAFF_ROLE], "delete_command": False, "ping_staff": True, "cooldown_seconds": 0}}
		cog2 = await _cog(pool, config)
		ctx = _ctx(cog2.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog2, ctx, "200000000000000200", reason="three")
		assert not ctx.message.deleted
		assert any(t[0].startswith("SUCCESS") for t in ctx.sent)
		assert queue.sent[-1][0] == f"<@&{STAFF_ROLE}>"
		assert len(await _rows(pool)) == 2
	finally:
		await pool.close()


@needs_pg
async def test_claim_resolve_dismiss_and_dm():
	pool = await _pool()
	try:
		cog = await _cog(pool)
		guild, queue, general, reporter, target = _setup_guild()
		ctx = _ctx(cog.bot, guild, reporter, general)
		await rp.Plugin.report.callback(cog, ctx, "200000000000000200", reason="spam")
		ctx = _ctx(cog.bot, guild, FakeMember(100000000000000101), general)
		await rp.Plugin.report.callback(cog, ctx, "200000000000000200", reason="spam again")
		rows = await _rows(pool)
		first, second = rows[0]["id"], rows[1]["id"]
		staff = FakeMember(300, [FakeRole(STAFF_ROLE)])
		posted = queue.messages[0]

		# non-staff cannot claim
		intr = make_interaction(cog.bot, guild, FakeMember(400), posted)
		await cog.handle_claim(intr, first)
		assert any("Only report staff" in t for t in reply_texts(intr))
		assert (await _rows(pool))[0]["status"] == "open"

		intr = make_interaction(cog.bot, guild, staff, posted)
		await cog.handle_claim(intr, first)
		row = (await _rows(pool))[0]
		assert row["status"] == "claimed" and row["claimed_by"] == 300
		assert posted.edits[-1]["embed"].title.endswith("Claimed")
		assert posted.edits[-1]["embed"].colour == discord.Colour(0x5865F2)

		# another staff member can't steal the claim
		intr = make_interaction(cog.bot, guild, FakeMember(301, [FakeRole(STAFF_ROLE)]), posted)
		await cog.handle_claim(intr, first)
		assert any("already claimed" in t for t in reply_texts(intr))

		# unclaim
		intr = make_interaction(cog.bot, guild, staff, posted)
		await cog.handle_claim(intr, first)
		assert (await _rows(pool))[0]["status"] == "open"

		# resolve opens modal
		intr = make_interaction(cog.bot, guild, staff, posted)
		await cog.handle_close_button(intr, first, "resolved")
		assert len(intr.modals) == 1
		modal_intr = make_interaction(cog.bot, guild, staff, None)
		await cog.apply_close(modal_intr, first, "resolved", "Warned the user")
		row = (await _rows(pool))[0]
		assert row["status"] == "resolved" and row["resolved_by"] == 300 and row["staff_note"] == "Warned the user"
		assert posted.edits[-1]["embed"].colour == discord.Colour.green()
		assert all(item.item.disabled for item in posted.edits[-1]["view"].children)
		assert reporter.sent and reporter.sent[-1][1]["embed"].title.endswith("Resolved")

		# closed reports can't be changed
		intr = make_interaction(cog.bot, guild, staff, posted)
		await cog.handle_claim(intr, first)
		assert any("already resolved" in t for t in reply_texts(intr))

		# dismiss second, reporter with closed DMs
		reporter2 = guild.members.get(100000000000000101)
		posted2 = queue.messages[1]
		intr = make_interaction(cog.bot, guild, staff, posted2)
		await cog.handle_close_button(intr, second, "dismissed")
		assert len(intr.modals) == 1
		modal_intr = make_interaction(cog.bot, guild, staff, None)
		await cog.apply_close(modal_intr, second, "dismissed", None)
		row = (await _rows(pool))[1]
		assert row["status"] == "dismissed" and row["staff_note"] is None
		assert posted2.edits[-1]["embed"].colour == discord.Colour.light_grey()

		# non-staff modal submit rejected
		intr = make_interaction(cog.bot, guild, FakeMember(400), None)
		await cog.apply_close(intr, second, "resolved", None)
		assert any("Only report staff" in t for t in reply_texts(intr))
	finally:
		await pool.close()


@needs_pg
async def test_dm_forbidden_is_ignored():
	pool = await _pool()
	try:
		cog = await _cog(pool)
		guild, queue, general, reporter, target = _setup_guild()
		reporter.dm_forbidden = True
		ctx = _ctx(cog.bot, guild, reporter, general)
		notices = []
		original_send = ctx.send

		async def send(content=None, *args, **kwargs):
			notices.append((content, kwargs))
			return await original_send(content, *args, **kwargs)

		ctx.send = send
		await rp.Plugin.report.callback(cog, ctx, "200000000000000200", reason="spam")
		assert notices and notices[0][1].get("delete_after")
		rid = (await _rows(pool))[0]["id"]
		staff = FakeMember(300, administrator=True)
		intr = make_interaction(cog.bot, guild, staff, None)
		await cog.apply_close(intr, rid, "resolved", "done")
		assert any("couldn't DM" in t for t in reply_texts(intr))
		assert (await _rows(pool))[0]["status"] == "resolved"
	finally:
		await pool.close()


@needs_pg
async def test_reports_list_and_reportinfo_permissions():
	pool = await _pool()
	try:
		cog = await _cog(pool)
		guild, queue, general, reporter, target = _setup_guild()
		for i, uid in enumerate((100000000000000100, 100000000000000101, 100000000000000102)):
			ctx = _ctx(cog.bot, guild, FakeMember(uid), general)
			await rp.Plugin.report.callback(cog, ctx, "200000000000000200", reason=f"reason {i}")
		rows = await _rows(pool)
		staff = FakeMember(300, [FakeRole(MOD_ROLE)])
		intr = make_interaction(cog.bot, guild, staff, None)
		await cog.apply_close(intr, rows[0]["id"], "dismissed", None)

		member = FakeMember(500)
		ctx = _ctx(cog.bot, guild, member, general)
		await rp.Plugin.reports.callback(cog, ctx, "")
		assert any("Only report staff" in t[0] for t in ctx.sent)
		ctx = _ctx(cog.bot, guild, member, general)
		await rp.Plugin.reportinfo.callback(cog, ctx, str(rows[1]["id"]))
		assert any("Only report staff" in t[0] for t in ctx.sent)

		ctx = _ctx(cog.bot, guild, staff, general)
		await rp.Plugin.reports.callback(cog, ctx, "")
		embed = ctx.sent[-1][1]["embed"]
		assert f"#{rows[1]['id']}" in embed.description and f"#{rows[2]['id']}" in embed.description
		assert f"#{rows[0]['id']}**" not in embed.description
		assert "Jump" in embed.description

		ctx = _ctx(cog.bot, guild, staff, general)
		await rp.Plugin.reports.callback(cog, ctx, "all")
		assert f"#{rows[0]['id']}" in ctx.sent[-1][1]["embed"].description

		ctx = _ctx(cog.bot, guild, staff, general)
		await rp.Plugin.reports.callback(cog, ctx, "dismissed")
		desc = ctx.sent[-1][1]["embed"].description
		assert f"#{rows[0]['id']}" in desc and f"#{rows[1]['id']}" not in desc

		ctx = _ctx(cog.bot, guild, staff, general)
		await rp.Plugin.reports.callback(cog, ctx, "bogus")
		assert any("Usage" in t[0] for t in ctx.sent)

		ctx = _ctx(cog.bot, guild, staff, general)
		await rp.Plugin.reportinfo.callback(cog, ctx, f"#{rows[1]['id']}")
		embed = ctx.sent[-1][1]["embed"]
		assert embed.title.startswith(f"Report #{rows[1]['id']}")
		assert "Queue message" in [f.name for f in embed.fields]

		ctx = _ctx(cog.bot, guild, staff, general)
		await rp.Plugin.reportinfo.callback(cog, ctx, "99999")
		assert any("not found" in t[0] for t in ctx.sent)

		other_guild = FakeGuild(guild_id=2000)
		ctx = _ctx(cog.bot, other_guild, staff, general)
		await rp.Plugin.reportinfo.callback(cog, ctx, str(rows[1]["id"]))
		assert any("not found" in t[0] for t in ctx.sent)
	finally:
		await pool.close()
