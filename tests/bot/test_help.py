"""Unit tests for the polished interactive -help menu."""

from __future__ import annotations

import os
import sys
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

import core.constants as constants  # noqa: E402
from core import Core  # noqa: E402
from plugins import help as help_plugin  # noqa: E402

OWNER_ID = 1
MEMBER_ID = 2


@pytest.fixture
async def bot():
	os.environ["CAPTAIN_SKIP_CONNECT"] = "1"
	instance = Core(loaded_config={"token": "t", "owner_ids": [OWNER_ID], "emojis": {}, "actions": {}})
	await instance.setup_hook()
	yield instance
	await instance.close()


def make_ctx(bot, user_id):
	ctx = MagicMock()
	ctx.bot = bot
	ctx.author = SimpleNamespace(id=user_id)
	ctx.prefix = "-"
	ctx.guild = MagicMock()
	ctx.command = bot.get_command("help")
	ctx.send = AsyncMock(return_value=MagicMock())
	return ctx


async def run_help(bot, user_id=MEMBER_ID, query=None):
	ctx = make_ctx(bot, user_id)
	command = bot.get_command("help")
	await command.callback(command.cog, ctx, command_lookup=query)
	assert ctx.send.await_count == 1
	kwargs = ctx.send.await_args.kwargs
	return kwargs["embed"], kwargs["view"]


def select_of(view):
	return next(item for item in view.children if isinstance(item, discord.ui.Select))


def option_labels(view):
	return [option.label for option in select_of(view).options]


def make_interaction(user_id):
	interaction = MagicMock()
	interaction.user = SimpleNamespace(id=user_id)
	interaction.response.send_message = AsyncMock()
	interaction.response.edit_message = AsyncMock()
	interaction.response.send_modal = AsyncMock()
	return interaction


def all_visible(bot, owner):
	names = set()

	def walk(command):
		if command.hidden:
			return
		if help_plugin.is_owner_command(command) and not owner:
			return
		names.add(command.qualified_name)
		if isinstance(command, commands.Group):
			for sub in command.commands:
				walk(sub)

	for command in bot.commands:
		walk(command)
	return names


# ---------------------------------------------------------------- overview


async def test_overview_embed_and_dropdown(bot):
	embed, view = await run_help(bot)
	assert embed.title == "Pulse Help"
	assert embed.colour.value == constants.EMBED_COLOUR
	assert "`-setup`" in embed.description and "`-help <command>`" in embed.description
	assert "Prefix: -" not in embed.description and "prefix in this server is `-`" in embed.description
	field_names = [f.name for f in embed.fields]
	for name in ("Moderation", "Tickets", "Leveling", "Server & Utility", "Info", "Fun", "Roles & Starboard"):
		assert any(name in n for n in field_names), name
	assert all(f.inline for f in embed.fields)
	assert "commands" in embed.footer.text and "Prefix: -" in embed.footer.text

	assert type(view).__name__ == "HelpMenu"
	assert view.timeout == 180
	labels = option_labels(view)
	assert labels[0] == "Home / Overview"
	assert len(labels) <= 25
	assert "Owner" not in labels

	links = [item for item in view.children if isinstance(item, discord.ui.Button) and item.style == discord.ButtonStyle.link]
	assert [b.label for b in links][:2] == ["Dashboard", "Docs"]
	assert links[0].url == "https://pulse.oodvg.xyz"
	assert links[1].url == "https://pulse.oodvg.xyz/docs"
	assert all(b.row == 2 for b in links)



async def test_every_visible_command_is_in_a_category(bot):
	for owner in (False, True):
		categories = help_plugin.build_categories(bot, owner=owner)
		listed = set()
		for category in categories:
			embed = help_plugin.category_embed(bot, category, "-")
			for name in all_visible(bot, owner):
				if f"`-{name}" in embed.description:
					listed.add(name)
		missing = all_visible(bot, owner) - listed
		assert not missing, f"owner={owner} missing {missing}"
	# hidden commands stay hidden
	assert "bean" not in all_visible(bot, True)
	assert "help" not in all_visible(bot, True)


async def test_no_fallback_other_category_needed(bot):
	categories = help_plugin.build_categories(bot, owner=True)
	assert "Other" not in [c.name for c in categories]


# ---------------------------------------------------------------- selection


async def test_category_selection_switches_embed(bot):
	_, view = await run_help(bot)
	select = select_of(view)
	select._values = ["fun"]
	interaction = make_interaction(MEMBER_ID)
	assert await view.interaction_check(interaction) is True
	await select.callback(interaction)
	embed = interaction.response.edit_message.await_args.kwargs["embed"]
	assert embed.title.endswith("Fun")
	assert "`-8ball" in embed.description
	assert "`-coinflip" in embed.description
	assert any(o.default for o in select.options if o.value == "fun")

	select._values = [help_plugin.HOME_VALUE]
	interaction = make_interaction(MEMBER_ID)
	await select.callback(interaction)
	embed = interaction.response.edit_message.await_args.kwargs["embed"]
	assert embed.title == "Pulse Help"


async def test_non_author_gets_ephemeral_guard(bot):
	_, view = await run_help(bot)
	interaction = make_interaction(999)
	assert await view.interaction_check(interaction) is False
	args, kwargs = interaction.response.send_message.await_args
	assert args[0] == "Run -help yourself to browse the menu."
	assert kwargs.get("ephemeral") is True


async def test_timeout_disables_select_and_survives_deleted_message(bot):
	_, view = await run_help(bot)
	view.message = MagicMock()
	view.message.edit = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone"))
	await view.on_timeout()
	assert select_of(view).disabled is True


# ---------------------------------------------------------------- lookups


async def test_help_command_detail(bot):
	embed, view = await run_help(bot, query="ticket panel")
	assert embed.title == "-ticket panel"
	fields = {f.name: f.value for f in embed.fields}
	assert fields["Usage"] == "`-ticket panel [channel]`"
	assert "Tickets" in fields["Category"]
	assert "`-ticket`" in fields["Parent"]
	assert type(view).__name__ == "HelpMenu"


async def test_help_group_lists_subcommands(bot):
	embed, _ = await run_help(bot, query="TICKET")
	assert embed.title == "-ticket"
	fields = {f.name: f.value for f in embed.fields}
	subs = next(v for k, v in fields.items() if k.startswith("Subcommands"))
	for sub in ("panel", "open", "claim", "close", "transcript"):
		assert f"`-ticket {sub}" in subs


async def test_help_alias(bot):
	embed, _ = await run_help(bot, query="whois")
	assert embed.title == "-userinfo"
	fields = {f.name: f.value for f in embed.fields}
	assert "`-whois`" in fields["Aliases"]
	assert "Info" in fields["Category"]


async def test_help_category(bot):
	embed, view = await run_help(bot, query="Moderation")
	assert embed.title.endswith("Moderation")
	assert "`-ban" in embed.description
	assert type(view).__name__ == "HelpMenu"
	assert any(o.default for o in select_of(view).options if o.value == "moderation")


async def test_unknown_command_suggests_close_match(bot):
	embed, view = await run_help(bot, query="bna")
	assert embed.title == "Nothing found"
	assert "Did you mean?" in embed.description
	assert "`-ban`" in embed.description
	assert type(view).__name__ == "HelpMenu"


async def test_hidden_command_lookup_is_not_found(bot):
	embed, _ = await run_help(bot, query="bean")
	assert embed.title == "Nothing found"


# ---------------------------------------------------------------- owner


async def test_owner_category_hidden_for_non_owners(bot):
	embed, view = await run_help(bot, MEMBER_ID)
	assert not any("Owner" in f.name for f in embed.fields)
	assert "Owner" not in option_labels(view)
	for query in ("guilds", "gate allow", "owner"):
		detail, _ = await run_help(bot, MEMBER_ID, query)
		assert detail.title == "Nothing found", query


async def test_owner_category_visible_for_owners(bot):
	embed, view = await run_help(bot, OWNER_ID)
	assert any("Owner" in f.name for f in embed.fields)
	assert "Owner" in option_labels(view)
	assert "Owner view" in embed.footer.text
	detail, _ = await run_help(bot, OWNER_ID, "gate allow")
	assert detail.title == "-gate allow"
	fields = {f.name: f.value for f in detail.fields}
	assert "Owner" in fields["Category"]
	category, _ = await run_help(bot, OWNER_ID, "owner")
	assert category.title.endswith("Owner")


# ---------------------------------------------------------------- dashboard url


def test_dashboard_url(monkeypatch):
	for name in ("DASHBOARD_URL", "PULSE_DASHBOARD_URL", "DISCORD_REDIRECT_URI"):
		monkeypatch.delenv(name, raising=False)
	assert help_plugin.dashboard_url() == "https://pulse.oodvg.xyz"
	monkeypatch.setenv("DISCORD_REDIRECT_URI", "http://localhost:6920")
	assert help_plugin.dashboard_url() == "https://pulse.oodvg.xyz"
	monkeypatch.setenv("DISCORD_REDIRECT_URI", "https://pulse.oodvg.xyz/callback")
	assert help_plugin.dashboard_url() == "https://pulse.oodvg.xyz"
	monkeypatch.setenv("DASHBOARD_URL", "https://dash.example.com")
	assert help_plugin.dashboard_url() == "https://dash.example.com"


# ================================================================ polished UI

GLOBAL_ADMIN_ID = 3

OWNER_COMMAND_NAMES = ("eval", "sql", "debug", "reloadall", "botlogs", "gate", "setupsupport")


def buttons_by_label(view):
	return {item.label: item for item in view.children if isinstance(item, discord.ui.Button)}


def embed_text(embed):
	parts = [embed.title or "", embed.description or "", embed.footer.text or ""]
	for f in embed.fields:
		parts.extend([f.name, f.value])
	return "\n".join(parts)


def last_edit_embed(interaction):
	return interaction.response.edit_message.await_args.kwargs["embed"]


async def press(view, label, user_id=MEMBER_ID):
	interaction = make_interaction(user_id)
	assert await view.interaction_check(interaction) is True
	await buttons_by_label(view)[label].callback(interaction)
	return last_edit_embed(interaction)


async def choose(view, value, user_id=MEMBER_ID):
	select = select_of(view)
	select._values = [value]
	interaction = make_interaction(user_id)
	assert await view.interaction_check(interaction) is True
	await select.callback(interaction)
	return last_edit_embed(interaction)


async def search(view, query, user_id=MEMBER_ID):
	interaction = make_interaction(user_id)
	assert await view.interaction_check(interaction) is True
	await buttons_by_label(view)["Search"].callback(interaction)
	modal = interaction.response.send_modal.await_args.args[0]
	assert type(modal).__name__ == "SearchModal"
	modal.query._value = query
	submit = make_interaction(user_id)
	await modal.on_submit(submit)
	return last_edit_embed(submit), modal


# ---------------------------------------------------------------- home & links


async def test_home_overview_is_rich(bot):
	embed, view = await run_help(bot)
	assert embed.colour.value == 0x5865F2
	assert embed.author.name == "Pulse Help"
	assert "🛠️ **Admins:**" in embed.description
	assert "commands**" in embed.description
	assert len(embed.fields) == 7
	for f in embed.fields:
		assert "command" in f.value
	labels = buttons_by_label(view)
	for label in ("Home", "Prev", "Next", "Search", "Dashboard", "Docs"):
		assert label in labels
	assert labels["Home"].disabled and labels["Prev"].disabled and labels["Next"].disabled
	assert not labels["Search"].disabled


async def test_invite_button_uses_bot_oauth_url(bot):
	bot._connection.user = SimpleNamespace(id=424242, display_avatar=None)
	try:
		_, view = await run_help(bot)
	finally:
		bot._connection.user = None
	links = buttons_by_label(view)
	assert "Invite" in links
	assert links["Invite"].url.startswith("https://discord.com/oauth2/authorize") or "oauth2/authorize" in links["Invite"].url
	assert "client_id=424242" in links["Invite"].url
	assert links["Invite"].style == discord.ButtonStyle.link


async def test_module_indicators_follow_guild_config(bot):
	ctx = make_ctx(bot, MEMBER_ID)
	bot.get_config = AsyncMock(return_value={
		"tickets": {"enabled": True},
		"leveling": {"enabled": False},
		"honeypot": {"channel": 123},
	})
	try:
		command = bot.get_command("help")
		await command.callback(command.cog, ctx, command_lookup=None)
	finally:
		del bot.get_config
	embed = ctx.send.await_args.kwargs["embed"]
	names = {f.name.split(" ", 1)[1].rstrip(" ✅⚙️"): f.name for f in embed.fields}
	assert names["Tickets"].endswith("✅")
	assert names["Moderation"].endswith("✅")
	assert names["Leveling"].endswith("⚙️")
	assert names["Roles & Starboard"].endswith("⚙️")
	assert "✅" not in names["Fun"] and "⚙️" not in names["Fun"]
	assert "configured" in embed.footer.text


async def test_no_indicators_without_guild_config(bot):
	embed, _ = await run_help(bot)
	# The mocked guild has no readable config loader in tests.
	if getattr(bot, "get_config", None) is None:
		assert all("✅" not in f.name and "⚙️" not in f.name for f in embed.fields)


def test_module_states_parsing():
	states = help_plugin.module_states({
		"tickets": {"enabled": "true"},
		"starboard": {"enabled": True},
		"reports": {"channel": 5, "enabled": False},
		"suggestions": {"channel": 6},
		"gatekeeper": {"enabled": False},
	})
	assert states["tickets"] is True
	assert states["starboard"] is True
	assert states["reports"] is False
	assert states["suggestions"] is True
	assert states["gatekeeper"] is False
	assert states["leveling"] is False


# ---------------------------------------------------------------- navigation


async def test_category_pagination_next_prev_home(bot):
	_, view = await run_help(bot)
	embed = await choose(view, "moderation")
	assert embed.title.endswith("Moderation")
	assert embed.footer.text.startswith("Page 1/")
	pages = int(embed.footer.text.split("Page 1/")[1].split(" ")[0])
	assert pages >= 2
	labels = buttons_by_label(view)
	assert labels["Prev"].disabled and not labels["Next"].disabled and not labels["Home"].disabled
	assert any(o.default for o in select_of(view).options if o.value == "moderation")

	seen = [embed.description]
	for _ in range(pages - 1):
		page_embed = await press(view, "Next")
		seen.append(page_embed.description)
	assert page_embed.footer.text.startswith(f"Page {pages}/{pages}")
	assert buttons_by_label(view)["Next"].disabled
	assert not buttons_by_label(view)["Prev"].disabled

	# every moderation command appears on some page
	category = next(c for c in view.categories if c.key == "moderation")
	joined = "\n".join(seen)
	for command in category.commands:
		assert f"`-{command.name}" in joined, command.name
	# pages hold at most PAGE_SIZE top-level commands
	for description in seen:
		top = [line for line in description.splitlines() if line.startswith("`-")]
		assert len(top) <= help_plugin.PAGE_SIZE

	back = await press(view, "Prev")
	assert back.footer.text.startswith(f"Page {pages - 1}/{pages}")

	home = await press(view, "Home")
	assert home.title == "Pulse Help"
	assert view.mode == "home"
	assert buttons_by_label(view)["Home"].disabled
	assert any(o.default for o in select_of(view).options if o.value == help_plugin.HOME_VALUE)


async def test_short_category_has_single_page(bot):
	_, view = await run_help(bot)
	embed = await choose(view, "fun")
	assert embed.footer.text.startswith("Page 1/1")
	labels = buttons_by_label(view)
	assert labels["Prev"].disabled and labels["Next"].disabled


async def test_help_category_query_starts_on_first_page(bot):
	embed, view = await run_help(bot, query="mod")
	assert embed.title.endswith("Moderation")
	assert embed.footer.text.startswith("Page 1/")
	assert view.mode == "category"


async def test_switching_category_resets_page(bot):
	_, view = await run_help(bot)
	await choose(view, "moderation")
	await press(view, "Next")
	assert view.page == 1
	embed = await choose(view, "owner")  # not available to members -> ignored? owner category absent
	# members don't have the owner category, so the menu falls back home
	assert embed.title == "Pulse Help"
	embed = await choose(view, "utility")
	assert view.page == 0


# ---------------------------------------------------------------- search


async def test_search_modal_matches_name_alias_and_description(bot):
	_, view = await run_help(bot)
	embed, modal = await search(view, "remind")
	assert embed.title == "🔍 Search: remind"
	assert "`-remindme <duration> <message>`" in embed.description
	assert "Server & Utility" in embed.description

	embed, _ = await search(view, "whois")  # alias
	assert "`-userinfo" in embed.description

	embed, _ = await search(view, "leaderboard")  # name / description
	assert "`-leaderboard" in embed.description

	embed, _ = await search(view, "coin")  # alias of coinflip
	assert "`-coinflip" in embed.description
	assert view.mode == "search"


async def test_search_no_results_suggests(bot):
	_, view = await run_help(bot)
	embed, _ = await search(view, "bna")
	assert "No commands match" in embed.description
	assert "`-ban`" in embed.description


async def test_search_results_paginate(bot):
	_, view = await run_help(bot)
	embed, _ = await search(view, "e")
	if view.page_count() > 1:
		assert embed.footer.text.startswith("Page 1/")
		assert not buttons_by_label(view)["Next"].disabled
		second = await press(view, "Next")
		assert second.footer.text.startswith("Page 2/")
		assert second.description != embed.description


async def test_search_modal_rejects_other_users(bot):
	_, view = await run_help(bot)
	modal = help_plugin.SearchModal(view)
	modal.query._value = "ban"
	interaction = make_interaction(999)
	await modal.on_submit(interaction)
	interaction.response.send_message.assert_awaited_once()
	assert interaction.response.send_message.await_args.kwargs.get("ephemeral") is True
	interaction.response.edit_message.assert_not_awaited()


# ---------------------------------------------------------------- details


async def test_permission_badges(bot):
	expected = {
		"ping": "Everyone",
		"ban": "Moderator (90)",
		"lockdown start": "Admin (100)",
		"setup": "Admin (100)",
		"customcmd": "Admin (100)",
		"rolepanel": "Admin (100)",
		"honeypot": "Admin (100)",
		"reports": "Staff",
		"eval": "Bot Owner",
		"botlogs status": "Bot Owner",
	}
	for query, badge in expected.items():
		embed, _ = await run_help(bot, OWNER_ID, query)
		fields = {f.name: f.value for f in embed.fields}
		assert fields["Permission"] == f"🔐 {badge}", (query, fields.get("Permission"))


async def test_detail_view_has_examples_and_usage_with_prefix(bot):
	ctx = make_ctx(bot, MEMBER_ID)
	ctx.prefix = "!"
	command = bot.get_command("help")
	await command.callback(command.cog, ctx, command_lookup="ban")
	embed = ctx.send.await_args.kwargs["embed"]
	assert embed.title == "!ban"
	fields = {f.name: f.value for f in embed.fields}
	assert fields["Usage"] == "`!ban <target:user> [reason:text]`"
	assert "`!ban @User spamming invites`" in fields["Examples"]
	assert "Moderation" in fields["Category"]


async def test_group_details_list_subcommands(bot):
	for group, subs in {
		"setup": (),
		"customcmd": ("add", "edit", "remove", "list", "info"),
		"rolepanel": ("create", "post", "list", "delete"),
		"honeypot": ("setup", "status"),
		"reports": (),
		"inf": ("clear", "recent", "search"),
		"ticket": ("panel", "open", "claim", "close", "transcript"),
	}.items():
		embed, _ = await run_help(bot, query=group)
		assert embed.title == f"-{group}"
		fields = {f.name: f.value for f in embed.fields}
		assert "Examples" in fields and "Permission" in fields
		if subs:
			value = next(v for k, v in fields.items() if k.startswith("Subcommands"))
			for sub in subs:
				assert f"`-{group} {sub}" in value, (group, sub)


async def test_owner_groups_list_subcommands_for_owner(bot):
	for group, subs in {"botlogs": ("guilds", "errors", "status", "test"), "gate": ("allow", "list", "mode", "status")}.items():
		embed, _ = await run_help(bot, OWNER_ID, group)
		fields = {f.name: f.value for f in embed.fields}
		value = next(v for k, v in fields.items() if k.startswith("Subcommands"))
		for sub in subs:
			assert f"`-{group} {sub}" in value


async def test_fuzzy_suggestions_for_typos(bot):
	for typo, expected in (("custmcmd", "`-customcmd`"), ("repot", "`-report`"), ("rolpanel", "`-rolepanel`")):
		embed, _ = await run_help(bot, query=typo)
		assert embed.title == "Nothing found"
		assert "Did you mean?" in embed.description
		assert expected in embed.description, typo


# ---------------------------------------------------------------- coverage


async def test_recent_commands_are_categorised(bot):
	categories = help_plugin.build_categories(bot, owner=True)
	where = {c.name: cat.key for cat in categories for c in cat.commands}
	expected = {
		"setup": "utility", "suggest": "utility", "remindme": "utility", "customcmd": "utility",
		"rolepanel": "roles", "honeypot": "moderation", "case": "moderation", "reason": "moderation",
		"history": "moderation", "report": "moderation", "reports": "moderation", "reportinfo": "moderation",
		"eval": "owner", "sql": "owner", "debug": "owner", "reloadall": "owner", "botlogs": "owner",
		"gate": "owner", "setupsupport": "owner", "invite": "info",
	}
	for name, key in expected.items():
		assert where.get(name) == key, (name, where.get(name))
	assert "other" not in {c.key for c in categories}
	assert len(bot.extensions) == 39


# ---------------------------------------------------------------- owner hiding


async def test_non_owner_never_sees_owner_commands_anywhere(bot):
	for uid in (MEMBER_ID, GLOBAL_ADMIN_ID):
		embed, view = await run_help(bot, uid)
		assert "Owner" not in option_labels(view)
		assert not any("Owner" in f.name for f in embed.fields)
		for name in OWNER_COMMAND_NAMES:
			detail, _ = await run_help(bot, uid, name)
			assert detail.title == "Nothing found", (uid, name)
			for typo in (name[:-1], name + "x"):
				miss, _ = await run_help(bot, uid, typo)
				text = embed_text(miss)
				assert f"`-{name}`" not in text and f"`-{name} " not in text, (uid, typo)
			found, _ = await search(view, name, uid)
			text = embed_text(found)
			assert f"`-{name}" not in text, (uid, name, text)
			assert "Bot Owner" not in text


async def test_global_admin_is_not_treated_as_owner(bot):
	async def fake_global_admin(user):
		return True

	original = getattr(bot, "is_global_admin", None)
	bot.is_global_admin = fake_global_admin
	try:
		embed, view = await run_help(bot, GLOBAL_ADMIN_ID)
	finally:
		if original is not None:
			bot.is_global_admin = original
	assert "Owner" not in option_labels(view)
	assert "Owner view" not in embed.footer.text


async def test_owner_sees_owner_commands_in_search_and_suggestions(bot):
	_, view = await run_help(bot, OWNER_ID)
	assert "Owner" in option_labels(view)
	embed, _ = await search(view, "eval", OWNER_ID)
	assert "`-eval" in embed.description
	miss, _ = await run_help(bot, OWNER_ID, "relaodall")
	assert "`-reloadall`" in miss.description


# ---------------------------------------------------------------- author lock & timeout


async def test_author_lock_on_every_control(bot):
	_, view = await run_help(bot)
	for item in view.children:
		if isinstance(item, discord.ui.Button) and item.style == discord.ButtonStyle.link:
			continue
		interaction = make_interaction(999)
		assert await view.interaction_check(interaction) is False
		assert interaction.response.send_message.await_args.kwargs.get("ephemeral") is True


async def test_timeout_disables_controls_but_keeps_links(bot):
	bot._connection.user = SimpleNamespace(id=424242, display_avatar=None)
	try:
		_, view = await run_help(bot)
	finally:
		bot._connection.user = None
	view.message = MagicMock()
	view.message.edit = AsyncMock()
	await view.on_timeout()
	assert view.timeout == 180
	for item in view.children:
		if isinstance(item, discord.ui.Button) and item.style == discord.ButtonStyle.link:
			assert item.disabled is False, item.label
		else:
			assert item.disabled is True, getattr(item, "label", "select")
	assert {b.label for b in view.link_buttons} == {"Dashboard", "Docs", "Invite"}
	view.message.edit.assert_awaited_once()
