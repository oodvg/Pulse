"""Tests for button & dropdown self-role panels."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

BOT_DIR = Path(__file__).resolve().parents[2] / "bot"
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

from core.constants import PLUGINS  # noqa: E402
from plugins import self_roles as sr  # noqa: E402
from community_fakes import (  # noqa: E402
	FakeGuild, FakeMember, FakeRole, make_bot, make_ctx, make_interaction, make_pool, needs_pg, reply_texts,
)

RED, GREEN, BLUE = 111111111111111129, 111111111111111130, 111111111111111131
ADMIN_ROLE = 111111111111111112

CONFIG = {
	"access_control": {ADMIN_ROLE: {"level": 100}},
	"self_roles": {
		"panels": {
			"colors": {
				"title": "Pick your color",
				"mode": "buttons",
				"roles": [
					{"role_id": RED, "label": "Red", "emoji": "\U0001F534", "style": "danger"},
					{"role_id": GREEN, "label": "Green"},
				],
			},
			"region": {
				"mode": "dropdown",
				"max_values": 1,
				"roles": [BLUE, {"id": RED}],
			},
		},
	},
}


def guild_with_roles():
	guild = FakeGuild()
	for rid, name in ((RED, "Red"), (GREEN, "Green"), (BLUE, "Blue")):
		guild.roles_by_id[rid] = FakeRole(rid, name, position=5)
	channel = guild.add_channel(555)
	return guild, channel


def test_plugin_registered():
	assert "plugins.self_roles" in PLUGINS


def test_parse_create_args():
	panel, err = sr.parse_create_args(f"buttons Colors | <@&{RED}> <@&{GREEN}>")
	assert err is None
	assert panel["mode"] == "buttons" and panel["title"] == "Colors" and not panel["single_select"]
	assert [r["role_id"] for r in panel["roles"]] == [RED, GREEN]

	panel, err = sr.parse_create_args(f"dropdown --single Pick a region | {BLUE} <@&{RED}>")
	assert err is None and panel["mode"] == "dropdown" and panel["single_select"]
	assert panel["title"] == "Pick a region"

	panel, err = sr.parse_create_args(f"button Game night roles <@&{RED}> <@&{GREEN}>")
	assert err is None and panel["title"] == "Game night roles"

	panel, err = sr.parse_create_args(f"buttons Colors | <@&{RED}> <@&{RED}>")
	assert len(panel["roles"]) == 1


@__import__("pytest").mark.parametrize("text", [
	"",
	"banana Colors | <@&111111111111111129>",
	"buttons Colors |",
	"buttons Colors | @Red",
])
def test_parse_create_args_errors(text):
	panel, err = sr.parse_create_args(text)
	assert panel is None and err


def test_yaml_panel_parsing():
	key, definition = sr.find_yaml_panel(CONFIG, "Colors")
	assert key == "colors"
	panel, err = sr.panel_from_yaml(definition)
	assert err is None and panel["mode"] == "buttons" and panel["title"] == "Pick your color"
	assert panel["roles"][0]["style"] == "danger" and panel["roles"][0]["emoji"] == "\U0001F534"
	_, definition = sr.find_yaml_panel(CONFIG, "region")
	panel, err = sr.panel_from_yaml(definition)
	assert panel["mode"] == "dropdown" and panel["single_select"] is True
	assert [r["role_id"] for r in panel["roles"]] == [BLUE, RED]
	assert sr.find_yaml_panel(CONFIG, "missing") == (None, None)
	assert sr.panel_from_yaml({"mode": "weird", "roles": [RED]})[0] is None
	assert sr.panel_from_yaml({"roles": []})[0] is None


def test_roles_json_string_from_db():
	raw = json.dumps([{"role_id": RED, "label": "Red"}])
	assert sr.normalize_roles(raw)[0]["role_id"] == RED


def test_button_changes():
	assert sr.compute_button_changes([], [RED, GREEN], RED, False) == ([RED], [])
	assert sr.compute_button_changes([RED], [RED, GREEN], RED, False) == ([], [RED])
	assert sr.compute_button_changes([GREEN], [RED, GREEN], RED, False) == ([RED], [])
	assert sr.compute_button_changes([GREEN], [RED, GREEN], RED, True) == ([RED], [GREEN])
	assert sr.compute_button_changes([GREEN], [RED, GREEN], GREEN, True) == ([], [GREEN])


def test_select_changes():
	assert sr.compute_select_changes([], [RED, GREEN, BLUE], [RED, BLUE]) == ([RED, BLUE], [])
	assert sr.compute_select_changes([RED, GREEN], [RED, GREEN, BLUE], [GREEN, BLUE]) == ([BLUE], [RED])
	assert sr.compute_select_changes([RED], [RED, GREEN], []) == ([], [RED])
	# roles outside the panel are ignored
	assert sr.compute_select_changes([999], [RED], [999]) == ([], [])


def test_role_safety_checks():
	guild, _ = guild_with_roles()
	me = guild.me
	assert sr.role_problem(guild.get_role(RED), me) is None
	assert "not found" in sr.role_problem(None, me)
	assert "managed" in sr.role_problem(FakeRole(1, managed=True), me)
	assert "Administrator" in sr.role_problem(FakeRole(2, administrator=True), me)
	assert "highest role" in sr.role_problem(FakeRole(3, position=50), me)
	assert "@everyone" in sr.role_problem(FakeRole(4, default=True), me)
	me.guild_permissions.manage_roles = False
	assert "Manage Roles" in sr.role_problem(guild.get_role(RED), me)


def test_admin_permissions():
	guild = FakeGuild(owner_id=77)
	assert not sr.can_manage_panels(FakeMember(1), guild, CONFIG)
	assert sr.can_manage_panels(FakeMember(2, administrator=True), guild, CONFIG)
	assert sr.can_manage_panels(FakeMember(3, manage_roles=True), guild, CONFIG)
	assert sr.can_manage_panels(FakeMember(4, [FakeRole(ADMIN_ROLE)]), guild, CONFIG)
	assert sr.can_manage_panels(FakeMember(77), guild, CONFIG)
	assert sr.can_manage_panels(FakeMember(5), guild, CONFIG, bot_owner=True)
	assert not sr.can_manage_panels(FakeMember(6, [FakeRole(ADMIN_ROLE)]), guild, {"access_control": {ADMIN_ROLE: {"level": 90}}})


def test_views_use_dynamic_custom_ids():
	guild, _ = guild_with_roles()
	roles = sr.normalize_roles([RED, GREEN])
	view = sr.panel_view(9, "buttons", False, roles, guild)
	assert view.timeout is None
	ids = [child.item.custom_id for child in view.children]
	assert ids == [f"pulse:selfroles:btn:9:{RED}", f"pulse:selfroles:btn:9:{GREEN}"]
	assert view.children[0].item.label == "Red"
	assert sr.RoleButton.__discord_ui_compiled_template__.fullmatch(ids[0])

	view = sr.panel_view(10, "dropdown", True, roles, guild)
	select = view.children[0].item
	assert select.custom_id == "pulse:selfroles:sel:10"
	assert select.max_values == 1 and select.min_values == 0
	assert [o.value for o in select.options] == [str(RED), str(GREEN)]
	assert sr.RoleSelect.__discord_ui_compiled_template__.fullmatch(select.custom_id)
	assert sr.panel_view(11, "dropdown", False, roles, guild).children[0].item.max_values == 2


def test_group_and_aliases():
	cog = sr.Plugin(make_bot())
	group = cog.get_commands()[0] if isinstance(cog.get_commands(), list) else list(cog.get_commands())[0]
	assert group.name == "rolepanel"
	assert set(group.aliases) == {"selfroles", "sr"}
	assert {c.name for c in group.commands} == {"create", "post", "list", "delete"}


# ------------------------------------------------------------ database tests

async def _setup(config=CONFIG):
	pool = await make_pool()
	bot = make_bot(config, pool)
	guild, channel = guild_with_roles()
	admin = FakeMember(50, administrator=True)
	cog = sr.Plugin(bot)
	bot.cogs_by_name["Self Roles"] = cog
	await cog.cog_load()
	return pool, bot, guild, channel, admin, cog


@needs_pg
async def test_create_button_panel_and_toggle():
	pool, bot, guild, channel, admin, cog = await _setup()
	try:
		ctx = make_ctx(bot, guild, admin, channel)
		await sr.Plugin.rolepanel_create.callback(cog, ctx, args=f"buttons Colors | <@&{RED}> <@&{GREEN}>")
		assert ctx.sent[-1][0].startswith("SUCCESS"), ctx.sent
		message = channel.messages[0]
		assert message.embed.colour.value == 0x5865F2
		row = await pool.fetchrow("SELECT * FROM self_role_panels WHERE id = 1")
		assert row["message_id"] == message.id and row["mode"] == "buttons"

		member = FakeMember(60)
		interaction = make_interaction(bot, guild, member, message)
		await cog.handle_button(interaction, 1, RED)
		assert [r.id for r in member.roles] == [RED]
		assert "Added" in reply_texts(interaction)[-1]
		assert interaction.responses[-1][1]["ephemeral"] is True

		interaction = make_interaction(bot, guild, member, message)
		await cog.handle_button(interaction, 1, RED)
		assert member.roles == [] and "Removed" in reply_texts(interaction)[-1]

		interaction = make_interaction(bot, guild, member, message)
		await cog.handle_button(interaction, 1, 12345)
		assert "no longer part" in reply_texts(interaction)[-1]

		interaction = make_interaction(bot, guild, member, message)
		await cog.handle_button(interaction, 42, RED)
		assert "no longer exists" in reply_texts(interaction)[-1]
	finally:
		await pool.close()


@needs_pg
async def test_single_select_buttons_swap_roles():
	pool, bot, guild, channel, admin, cog = await _setup()
	try:
		await sr.Plugin.rolepanel_create.callback(cog, make_ctx(bot, guild, admin, channel), args=f"buttons --single Color | <@&{RED}> <@&{GREEN}>")
		member = FakeMember(61, [guild.get_role(RED)])
		await cog.handle_button(make_interaction(bot, guild, member), 1, GREEN)
		assert [r.id for r in member.roles] == [GREEN]
	finally:
		await pool.close()


@needs_pg
async def test_dropdown_syncs_roles():
	pool, bot, guild, channel, admin, cog = await _setup()
	try:
		await sr.Plugin.rolepanel_create.callback(cog, make_ctx(bot, guild, admin, channel), args=f"dropdown Pings | <@&{RED}> <@&{GREEN}> <@&{BLUE}>")
		member = FakeMember(62, [guild.get_role(RED)])
		interaction = make_interaction(bot, guild, member)
		await cog.handle_select(interaction, 1, [str(GREEN), str(BLUE)])
		assert sorted(r.id for r in member.roles) == sorted([GREEN, BLUE])
		text = reply_texts(interaction)[-1]
		assert "Added" in text and "Removed" in text

		interaction = make_interaction(bot, guild, member)
		await cog.handle_select(interaction, 1, [])
		assert member.roles == []
	finally:
		await pool.close()


@needs_pg
async def test_unsafe_roles_refused_on_create_and_click():
	pool, bot, guild, channel, admin, cog = await _setup()
	try:
		high = 111111111111111199
		guild.roles_by_id[high] = FakeRole(high, "High", position=80)
		ctx = make_ctx(bot, guild, admin, channel)
		await sr.Plugin.rolepanel_create.callback(cog, ctx, args=f"buttons Bad | <@&{high}>")
		assert ctx.sent[-1][0].startswith("ERROR") and "highest role" in ctx.sent[-1][0]
		assert channel.messages == []
		assert await pool.fetchval("SELECT COUNT(*) FROM self_role_panels") == 0

		await sr.Plugin.rolepanel_create.callback(cog, make_ctx(bot, guild, admin, channel), args=f"buttons Ok | <@&{RED}>")
		guild.roles_by_id[RED].managed = True  # became unsafe after posting
		member = FakeMember(63)
		interaction = make_interaction(bot, guild, member)
		await cog.handle_button(interaction, 1, RED)
		assert member.roles == [] and "managed" in reply_texts(interaction)[-1]
	finally:
		await pool.close()


@needs_pg
async def test_permissions_post_list_delete():
	pool, bot, guild, channel, admin, cog = await _setup()
	try:
		member = FakeMember(64)
		ctx = make_ctx(bot, guild, member, channel)
		await sr.Plugin.rolepanel_create.callback(cog, ctx, args=f"buttons Colors | <@&{RED}>")
		assert "Only admins" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, admin, channel)
		await sr.Plugin.rolepanel_post.callback(cog, ctx, name="colors")
		assert ctx.sent[-1][0].startswith("SUCCESS"), ctx.sent
		row = await pool.fetchrow("SELECT * FROM self_role_panels WHERE id = 1")
		assert row["title"] == "Pick your color"
		assert channel.messages[0].view.children[0].item.emoji.name == "\U0001F534"

		ctx = make_ctx(bot, guild, admin, channel)
		await sr.Plugin.rolepanel_post.callback(cog, ctx, name="region")
		row = await pool.fetchrow("SELECT * FROM self_role_panels WHERE id = 2")
		assert row["mode"] == "dropdown" and row["single_select"] is True and row["title"] == "region"

		ctx = make_ctx(bot, guild, admin, channel)
		await sr.Plugin.rolepanel_post.callback(cog, ctx, name="nope")
		assert "No panel named" in ctx.sent[-1][0]

		ctx = make_ctx(bot, guild, admin, channel)
		await sr.Plugin.rolepanel_list.callback(cog, ctx)
		description = ctx.sent[-1][1]["embed"].description
		assert "**#1**" in description and "**#2**" in description and "jump" in description
		assert "`colors`" in description

		ctx = make_ctx(bot, guild, admin, channel)
		await sr.Plugin.rolepanel_delete.callback(cog, ctx, panel_id="1")
		assert ctx.sent[-1][0].startswith("SUCCESS")
		assert channel.messages[0].deleted
		assert await pool.fetchval("SELECT COUNT(*) FROM self_role_panels") == 1

		ctx = make_ctx(bot, guild, admin, channel)
		await sr.Plugin.rolepanel_delete.callback(cog, ctx, panel_id="1")
		assert "not found" in ctx.sent[-1][0]
	finally:
		await pool.close()
