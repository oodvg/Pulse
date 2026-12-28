"""Unit tests for the info and fun plugins."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

BOT_DIR = Path(__file__).resolve().parents[1]
if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")

import core.constants as constants  # noqa: E402
from plugins import fun, info  # noqa: E402


CREATED = datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
JOINED = datetime(2021, 6, 7, 8, 9, 10, tzinfo=timezone.utc)


def make_role(rid, name, position, default=False, **kw):
	role = MagicMock()
	role.id = rid
	role.name = name
	role.position = position
	role.mention = f"<@&{rid}>"
	role.is_default.return_value = default
	for k, v in kw.items():
		setattr(role, k, v)
	return role


def make_member(roles=(), bot=False, premium_since=None, joined=True):
	m = MagicMock(spec=discord.Member)
	m.id = 123456789
	m.name = "devon"
	m.display_name = "Devon"
	m.mention = "<@123456789>"
	m.bot = bot
	m.created_at = CREATED
	m.joined_at = JOINED if joined else None
	m.premium_since = premium_since
	m.display_avatar = SimpleNamespace(url="https://cdn.example/avatar.png")
	m.roles = list(roles)
	m.top_role = max(roles, key=lambda r: r.position) if roles else make_role(1, "@everyone", 0, True)
	m.__str__ = lambda self: "devon"
	return m


def fields(embed):
	return {f.name: f.value for f in embed.fields}


# ---------------------------------------------------------------- info


def test_userinfo_embed_contents():
	everyone = make_role(1, "@everyone", 0, True)
	member_role = make_role(2, "Member", 1)
	owner_role = make_role(3, "Owner", 5)
	m = make_member([everyone, member_role, owner_role], premium_since=JOINED)

	embed = info.build_userinfo(m)
	f = fields(embed)
	assert embed.title == "Devon"
	assert embed.colour.value == constants.EMBED_COLOUR
	assert embed.thumbnail.url == "https://cdn.example/avatar.png"
	assert "123456789" in f["ID"]
	assert f["Bot"] == "No"
	assert f"<t:{int(CREATED.timestamp())}:R>" in f["Account created"]
	assert f"<t:{int(JOINED.timestamp())}:R>" in f["Joined server"]
	assert "Boosting since" in f
	assert f["Top role"] == owner_role.mention
	assert f["Roles [2]"] == f"{owner_role.mention}, {member_role.mention}"


def test_userinfo_not_boosting_and_bot_flag():
	m = make_member([make_role(1, "@everyone", 0, True)], bot=True)
	f = fields(info.build_userinfo(m))
	assert "Boosting since" not in f
	assert f["Bot"] == "Yes"
	assert f["Roles [0]"] == "None"
	assert f["Top role"] == "None"


def test_format_roles_truncates_huge_lists():
	roles = [make_role(1, "@everyone", 0, True)] + [make_role(1000 + i, f"role{i}", i + 1) for i in range(300)]
	m = make_member(roles)
	text = info.format_roles(m)
	assert len(text) <= 1024
	assert "more" in text
	assert text.startswith("<@&1299>")  # highest role first


def make_guild(cached=True):
	g = MagicMock()
	g.id = 42
	g.name = "GLSN"
	g.icon = SimpleNamespace(url="https://cdn.example/icon.png")
	g.owner = SimpleNamespace(mention="<@7>")
	g.owner_id = 7
	g.created_at = CREATED
	g.member_count = 4
	g.members = [SimpleNamespace(bot=False)] * 3 + [SimpleNamespace(bot=True)] if cached else []
	g.text_channels = [1, 2, 3]
	g.voice_channels = [1]
	g.stage_channels = []
	g.forums = []
	g.categories = [1, 2]
	g.roles = [1, 2, 3, 4, 5]
	g.emojis = [1, 2]
	g.stickers = []
	g.premium_tier = 2
	g.premium_subscription_count = 7
	g.verification_level = discord.VerificationLevel.high
	return g


def test_serverinfo_embed_contents():
	f = fields(info.build_serverinfo(make_guild()))
	assert f["Owner"] == "<@7>"
	assert f["ID"] == "42"
	assert f["Members"] == "Total: 4\nHumans: 3\nBots: 1"
	assert "Text: 3" in f["Channels"] and "Voice: 1" in f["Channels"] and "Categories: 2" in f["Channels"]
	assert "Roles: 5" in f["Other"] and "Emojis: 2" in f["Other"]
	assert f["Boosts"] == "Tier 2\n7 boosts"
	assert f["Verification level"] == "High"


def test_serverinfo_uncached_members_falls_back_to_total():
	f = fields(info.build_serverinfo(make_guild(cached=False)))
	assert f["Members"] == "Total: 4"


def test_avatar_embed():
	u = SimpleNamespace(
		id=5,
		display_name="Devon",
		display_avatar=SimpleNamespace(url="https://cdn.example/a.png?size=1024"),
		guild_avatar=None,
		avatar=None,
	)
	embed = info.build_avatar(u)
	assert embed.image.url == "https://cdn.example/a.png?size=1024"
	assert "[Open original](https://cdn.example/a.png?size=1024)" in embed.description


def test_roleinfo_embed():
	perms = discord.Permissions(manage_messages=True, kick_members=True)
	role = make_role(
		9, "Mods", 3,
		colour=discord.Colour(0xFF0000),
		members=[1, 2],
		created_at=CREATED,
		hoist=True,
		mentionable=False,
		managed=False,
		permissions=perms,
		tags=None,
	)
	embed = info.build_roleinfo(role)
	f = fields(embed)
	assert embed.colour.value == 0xFF0000
	assert f["Colour"] == "#FF0000"
	assert f["Members"] == "2"
	assert f["Hoisted"] == "Yes"
	assert f["Mentionable"] == "No"
	assert f["Managed"] == "No"
	assert "Manage Messages" in f["Key permissions"] and "Kick Members" in f["Key permissions"]


def test_key_permissions_administrator():
	assert info.key_permissions(discord.Permissions(administrator=True)).startswith("Administrator")
	assert info.key_permissions(discord.Permissions.none()) == "None"


def test_channelinfo_embed():
	ch = MagicMock(spec=discord.TextChannel)
	ch.id = 77
	ch.name = "general"
	ch.type = discord.ChannelType.text
	ch.category = SimpleNamespace(name="Chat")
	ch.topic = "Talk here"
	ch.slowmode_delay = 5
	ch.is_nsfw.return_value = False
	ch.created_at = CREATED
	f = fields(info.build_channelinfo(ch))
	assert f["ID"] == "77"
	assert f["Type"] == "Text"
	assert f["Category"] == "Chat"
	assert f["Topic"] == "Talk here"
	assert f["Slowmode"] == "5s"
	assert f["NSFW"] == "No"
	assert "Created" in f


def test_channelinfo_voice_channel_without_topic():
	ch = MagicMock(spec=discord.VoiceChannel)
	ch.id = 78
	ch.name = "Voice"
	ch.type = discord.ChannelType.voice
	ch.category = None
	ch.created_at = CREATED
	del ch.topic
	del ch.slowmode_delay
	f = fields(info.build_channelinfo(ch))
	assert f["Category"] == "None"
	assert "Topic" not in f and "Slowmode" not in f


# ---------------------------------------------------------------- fun


@pytest.mark.parametrize(
	"spec,expected",
	[
		(None, (1, 6)),
		("", (1, 6)),
		("d20", (1, 20)),
		("D20", (1, 20)),
		("2d6", (2, 6)),
		("100", (1, 100)),
		("20d10000", (20, 10000)),
		("3 d 8", (3, 8)),
	],
)
def test_parse_roll_valid(spec, expected):
	assert fun.parse_roll(spec) == expected


@pytest.mark.parametrize("spec", ["abc", "2d", "d", "0d6", "21d6", "1d1", "1d10001", "10001", "-1", "2d6+1", "d0"])
def test_parse_roll_invalid(spec):
	with pytest.raises(fun.FunInputError):
		fun.parse_roll(spec)


def test_split_options():
	assert fun.split_options("a | b | c") == ["a", "b", "c"]
	assert fun.split_options("a, b, c") == ["a", "b", "c"]
	assert fun.split_options("a, b | c, d") == ["a, b", "c, d"]
	assert fun.split_options("only") == ["only"]
	assert fun.split_options("a | | b") == ["a", "b"]


def test_parse_poll():
	assert fun.parse_poll("Pizza tonight?") == ("Pizza tonight?", None)
	assert fun.parse_poll("Best? | A | B | C") == ("Best?", ["A", "B", "C"])
	ten = " | ".join(str(i) for i in range(10))
	assert len(fun.parse_poll(f"Q | {ten}")[1]) == 10


@pytest.mark.parametrize("spec", ["", "   ", "Q | only", "| A | B", "Q | " + " | ".join(str(i) for i in range(11))])
def test_parse_poll_invalid(spec):
	with pytest.raises(fun.FunInputError):
		fun.parse_poll(spec)


def test_rps():
	assert fun.normalize_rps("R") == "rock"
	assert fun.normalize_rps(" Paper ") == "paper"
	assert fun.normalize_rps("lizard") is None
	assert fun.rps_result("rock", "scissors") == "win"
	assert fun.rps_result("rock", "paper") == "lose"
	assert fun.rps_result("paper", "paper") == "tie"


def test_rate_is_deterministic_and_bounded():
	values = [fun.rate_value(t) for t in ("pizza", "Pizza", "  pizza ", "cats", "Pulse")]
	assert values[0] == values[1] == values[2]
	for t in range(200):
		v = fun.rate_value(f"thing {t}")
		assert 0 <= v <= 10
	assert fun.rate_comment(10) == "Perfect. No notes."
	assert fun.rate_comment(0) == "Absolutely not."


def test_eight_ball_answer_distribution():
	moods = {mood for _, mood in fun.EIGHT_BALL_ANSWERS}
	assert moods == {"positive", "neutral", "negative"}
	assert len(fun.EIGHT_BALL_ANSWERS) == 20


# ---------------------------------------------------------------- registration


def make_bot():
	bot = commands.Bot(command_prefix="-", intents=discord.Intents.none())
	return bot


async def test_plugins_register_expected_commands_without_collisions():
	bot = make_bot()
	for ext in constants.PLUGINS:
		if ext in ("plugins.postgres", "plugins.redis", "plugins.info", "plugins.fun"):
			continue
		try:
			await bot.load_extension(ext)
		except Exception as exc:  # plugins needing DB connections etc.
			print("skip", ext, exc)
	await info.setup(bot)
	await fun.setup(bot)

	expected = {
		"userinfo": ["ui", "user", "whois"],
		"serverinfo": ["si", "server", "guildinfo"],
		"avatar": ["av", "pfp"],
		"roleinfo": ["ri"],
		"channelinfo": ["ci"],
		"8ball": ["eightball", "magic8ball"],
		"coinflip": ["flip", "coin"],
		"roll": ["dice"],
		"choose": ["pick"],
		"rps": [],
		"rate": [],
		"poll": [],
	}
	for name, aliases in expected.items():
		cmd = bot.get_command(name)
		assert cmd is not None, name
		assert cmd.cog_name in ("Info", "Fun"), (name, cmd.cog_name)
		assert sorted(cmd.aliases) == sorted(aliases)
		for alias in aliases:
			assert bot.get_command(alias) is cmd, alias
		assert cmd.checks, name


async def test_fun_commands_send_embeds():
	bot = make_bot()
	await fun.setup(bot)
	cog = bot.get_cog("Fun")

	def ctx():
		c = MagicMock()
		c.send = AsyncMock()
		c.error = AsyncMock()
		c.author = SimpleNamespace(display_name="Devon")
		return c

	c = ctx()
	await cog.eightball.callback(cog, c, question="Will it rain?")
	assert c.send.await_args.kwargs["embed"].title == "🎱 Magic 8-Ball"

	c = ctx()
	await cog.roll.callback(cog, c, spec="21d6")
	c.error.assert_awaited_once()
	c.send.assert_not_awaited()

	c = ctx()
	await cog.roll.callback(cog, c, spec="3d6")
	assert "Total" in c.send.await_args.kwargs["embed"].description

	c = ctx()
	await cog.choose.callback(cog, c, options="solo")
	c.error.assert_awaited_once()

	c = ctx()
	await cog.choose.callback(cog, c, options="pizza | tacos")
	desc = c.send.await_args.kwargs["embed"].description
	assert "pizza" in desc or "tacos" in desc

	c = ctx()
	await cog.rps.callback(cog, c, choice="rock")
	assert fields(c.send.await_args.kwargs["embed"])["You"].endswith("Rock")

	c = ctx()
	await cog.rate.callback(cog, c, thing="Pulse")
	assert "/10" in c.send.await_args.kwargs["embed"].description

	c = ctx()
	msg = MagicMock()
	msg.add_reaction = AsyncMock()
	c.send = AsyncMock(return_value=msg)
	await cog.poll.callback(cog, c, spec="Lunch? | Pizza | Tacos | Sushi")
	assert [call.args[0] for call in msg.add_reaction.await_args_list] == list(fun.NUMBER_EMOJIS[:3])

	c = ctx()
	msg = MagicMock()
	msg.add_reaction = AsyncMock()
	c.send = AsyncMock(return_value=msg)
	await cog.poll.callback(cog, c, spec="Lunch?")
	assert [call.args[0] for call in msg.add_reaction.await_args_list] == ["👍", "👎"]


async def test_info_commands_send_embeds():
	bot = make_bot()
	await info.setup(bot)
	cog = bot.get_cog("Info")
	c = MagicMock()
	c.send = AsyncMock()
	c.author = make_member([make_role(1, "@everyone", 0, True)])
	c.guild = make_guild()
	await cog.userinfo.callback(cog, c, member=None)
	assert c.send.await_args.kwargs["embed"].title == "Devon"
	await cog.serverinfo.callback(cog, c)
	assert c.send.await_args.kwargs["embed"].title == "GLSN"
	await cog.avatar.callback(cog, c, user=None)
	assert c.send.await_args.kwargs["embed"].image.url


# ---------------------------------------------------------------- invite

from urllib.parse import parse_qs, urlparse  # noqa: E402

BOT_ID = 987654321098765432


def test_invite_url_is_admin_oauth_url():
	url = info.build_invite_url(BOT_ID)
	expected = discord.utils.oauth_url(
		BOT_ID,
		permissions=discord.Permissions(administrator=True),
		scopes=("bot", "applications.commands"),
	)
	assert url == expected
	parsed = urlparse(url)
	assert parsed.netloc == "discord.com"
	assert parsed.path == "/oauth2/authorize"
	q = parse_qs(parsed.query)
	assert q["client_id"] == [str(BOT_ID)]
	assert q["permissions"] == ["8"]
	assert set(q["scope"][0].split()) == {"bot", "applications.commands"}


def test_invite_embed_contents():
	url = info.build_invite_url(BOT_ID)
	user = SimpleNamespace(display_avatar=SimpleNamespace(url="https://cdn.example/pulse.png"))
	embed = info.build_invite_embed(url, user, whitelist_active=True)
	assert embed.title == "Invite Pulse"
	assert embed.colour.value == constants.EMBED_COLOUR
	assert f"[Invite Pulse]({url})" in embed.description
	assert embed.thumbnail.url == "https://cdn.example/pulse.png"
	assert embed.footer.text == info.WHITELIST_GATE_NOTE

	plain = info.build_invite_embed(url, None, whitelist_active=False)
	assert plain.thumbnail.url is None
	assert plain.footer.text is None


def test_invite_view_buttons():
	url = info.build_invite_url(BOT_ID)
	view = info.InviteView(url, "https://pulse.oodvg.xyz")
	buttons = [(b.label, b.url, b.style) for b in view.children]
	assert buttons == [
		("Invite Pulse", url, discord.ButtonStyle.link),
		("Dashboard", "https://pulse.oodvg.xyz", discord.ButtonStyle.link),
	]


def test_invite_dashboard_url_matches_help(monkeypatch):
	from plugins import help as help_plugin

	for name in ("DASHBOARD_URL", "PULSE_DASHBOARD_URL", "DISCORD_REDIRECT_URI"):
		monkeypatch.delenv(name, raising=False)
	assert info.dashboard_url() == help_plugin.dashboard_url() == "https://pulse.oodvg.xyz"
	monkeypatch.setenv("DASHBOARD_URL", "https://dash.example")
	assert info.dashboard_url() == help_plugin.dashboard_url() == "https://dash.example"


def test_whitelist_gate_detection():
	bot = make_bot()
	assert info.whitelist_gate_active(bot) is True  # default gate mode is whitelist

	bot.config = {"semi_public": {"gate_mode": "open"}}
	assert info.whitelist_gate_active(bot) is False

	gate = SimpleNamespace(settings=lambda: SimpleNamespace(gate_mode="whitelist"))
	bot.get_cog = lambda name: gate if name == "Guild Gate" else None
	assert info.whitelist_gate_active(bot) is True
	gate.settings = lambda: SimpleNamespace(gate_mode="member_count")
	assert info.whitelist_gate_active(bot) is False

	def boom(name):
		raise RuntimeError("gate unavailable")

	bot.get_cog = boom
	assert info.whitelist_gate_active(bot) is False


async def test_invite_command_sends_embed_and_buttons(monkeypatch):
	monkeypatch.delenv("DASHBOARD_URL", raising=False)
	monkeypatch.delenv("PULSE_DASHBOARD_URL", raising=False)
	monkeypatch.delenv("DISCORD_REDIRECT_URI", raising=False)
	bot = make_bot()
	await info.setup(bot)
	cog = bot.get_cog("Info")
	bot._connection.user = SimpleNamespace(
		id=BOT_ID, display_avatar=SimpleNamespace(url="https://cdn.example/pulse.png")
	)
	assert bot.user.id == BOT_ID

	c = MagicMock()
	c.send = AsyncMock()
	await cog.invite.callback(cog, c)
	kwargs = c.send.await_args.kwargs
	embed, view = kwargs["embed"], kwargs["view"]
	url = info.build_invite_url(BOT_ID)
	assert embed.title == "Invite Pulse"
	assert url in embed.description
	assert embed.thumbnail.url == "https://cdn.example/pulse.png"
	assert embed.footer.text == info.WHITELIST_GATE_NOTE
	assert [(b.label, b.url) for b in view.children] == [
		("Invite Pulse", url),
		("Dashboard", "https://pulse.oodvg.xyz"),
	]

	bot.config = {"semi_public": {"gate_mode": "open"}}
	c = MagicMock()
	c.send = AsyncMock()
	await cog.invite.callback(cog, c)
	assert c.send.await_args.kwargs["embed"].footer.text is None


async def test_invite_has_no_collisions_across_all_plugins():
	from core import Core

	bot = Core(
		loaded_config={
			"token": "test-token",
			"owner_ids": [1],
			"emojis": {"tick": "✅", "cross": "❌"},
			"actions": {},
			"semi_public": {"gate_mode": "whitelist", "check_on_startup": False},
		}
	)
	await bot.setup_hook()
	try:
		assert len(bot.extensions) == len(constants.PLUGINS)
		cmd = bot.get_command("invite")
		assert cmd is not None and cmd.cog_name == "Info"
		assert sorted(cmd.aliases) == ["addbot", "inv"]
		for alias in ("inv", "addbot"):
			assert bot.get_command(alias) is cmd, alias

		seen: dict[str, str] = {}
		dupes = []
		for command in bot.walk_commands():
			for name in (command.qualified_name, *[f"{command.full_parent_name} {a}".strip() for a in command.aliases]):
				key = name.lower()
				if key in seen and seen[key] != command.qualified_name:
					dupes.append((key, seen[key], command.qualified_name))
				seen.setdefault(key, command.qualified_name)
		assert dupes == []
		assert cmd.checks
	finally:
		await bot.close()
