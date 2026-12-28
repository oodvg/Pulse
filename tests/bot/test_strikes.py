from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from ext.utils import utcnow
from plugins import infractions
from plugins.infractions import Handler, StrikeConfig, parse_strike_thresholds


GUILD = 1
USER = 42


class FakeConn:
	"""Tiny in-memory stand-in for the infractions + strike_resets tables."""

	def __init__(self):
		self.infractions = []
		self.resets = {}
		self.next_id = 1

	def add_warn(self, created_at, reason="r", target=USER, type_id=3):
		self.infractions.append({"id": self.next_id, "guild_id": GUILD, "target_id": target, "type_id": type_id, "reason": reason, "created_at": created_at})
		self.next_id += 1
		return self.next_id - 1

	async def fetchval(self, query, *args):
		if "INSERT INTO infractions" in query:
			guild_id, actor, target, type_id, reason, created = args
			self.infractions.append({"id": self.next_id, "guild_id": guild_id, "target_id": target, "type_id": type_id, "reason": reason, "created_at": created})
			self.next_id += 1
			return self.next_id - 1
		if "FROM strike_resets" in query:
			return self.resets.get((args[0], args[1]))
		raise AssertionError(query)

	async def fetch(self, query, *args):
		assert "FROM infractions" in query
		guild_id, target, type_id = args[:3]
		rows = [r for r in self.infractions if r["guild_id"] == guild_id and r["target_id"] == target and r["type_id"] == type_id]
		if "created_at > $4" in query:
			rows = [r for r in rows if r["created_at"] > args[3]]
		return sorted(rows, key=lambda r: r["id"], reverse=True)

	async def execute(self, query, *args):
		if "INSERT INTO strike_resets" in query:
			self.resets[(args[0], args[1])] = args[2]
			return
		raise AssertionError(query)


class Acquire:
	def __init__(self, conn):
		self.conn = conn

	async def __aenter__(self):
		return self.conn

	async def __aexit__(self, *a):
		return False


STRIKES = {
	"strikes": {
		"enabled": True,
		"window_days": 30,
		"thresholds": {
			3: {"action": "mute", "duration": 3600},
			"5": {"action": "kick"},
			7: {"action": "ban"},
		},
	}
}


def make_handler(conn, config=STRIKES):
	bot = MagicMock()
	bot.postgres = SimpleNamespace(acquire=lambda: Acquire(conn))
	bot.get_config = AsyncMock(return_value=config)
	bot.log = MagicMock()
	guild = SimpleNamespace(id=GUILD, me=SimpleNamespace(id=999), owner=None)
	h = Handler.__new__(Handler)
	h.bot = bot
	h.guild = guild
	h.mute_role = None
	h.ban_purge_days = 7
	h.mute = AsyncMock()
	h.kick = AsyncMock()
	h.ban = AsyncMock()
	return h


def member(uid=USER):
	m = MagicMock(spec=discord.Member)
	m.id = uid
	m.top_role = SimpleNamespace(position=1 if uid == USER else 50)
	m.__str__ = lambda self: f"user{uid}"
	return m


@pytest.fixture(autouse=True)
def no_logging(monkeypatch):
	log = MagicMock()
	log.dispatch = AsyncMock()

	async def new(bot, guild):
		return log

	monkeypatch.setattr(infractions.LoggingHandler, "new", new)


def test_threshold_parsing_accepts_int_and_str_keys():
	parsed = parse_strike_thresholds({"3": {"action": "mute", "duration": "3600"}, 5: "kick", 7: {"action": "BAN"}, 9: {"action": "explode"}, "x": "ban"})
	assert parsed == {3: ("mute", 3600), 5: ("kick", None), 7: ("ban", None)}


def test_strike_config_window():
	assert StrikeConfig({}).enabled is False
	assert StrikeConfig({}).window_days == 30
	assert StrikeConfig({"strikes": {"window_days": None}}).window_days is None
	assert StrikeConfig({"strikes": {"window_days": 0}}).window_days is None
	cfg = StrikeConfig(STRIKES)
	assert cfg.next_threshold(0) == 3
	assert cfg.next_threshold(3) == 5
	assert cfg.next_threshold(7) is None


async def test_warn_escalates_at_exact_threshold():
	conn = FakeConn()
	h = make_handler(conn)
	target = member()
	now = utcnow()
	conn.add_warn(now - timedelta(days=2))
	conn.add_warn(now - timedelta(days=1))

	await h.warn(member(7), target, "third")

	h.mute.assert_awaited_once()
	args = h.mute.await_args.args
	assert args[0] is h.guild.me and args[1] is target
	assert args[2] == "Reached 3 strikes (auto-escalation)"
	assert args[3] == 3600
	assert "3 strikes" in h.last_strike_escalation


async def test_no_escalation_between_thresholds():
	conn = FakeConn()
	h = make_handler(conn)
	now = utcnow()
	for d in (3, 2, 1):
		conn.add_warn(now - timedelta(days=d))
	await h.warn(member(7), member(), "fourth")
	h.mute.assert_not_awaited()
	h.kick.assert_not_awaited()
	assert h.last_strike_escalation is None

	await h.warn(member(7), member(), "fifth")
	h.kick.assert_awaited_once()
	assert h.kick.await_args.args[2] == "Reached 5 strikes (auto-escalation)"


async def test_window_days_excludes_old_warnings():
	conn = FakeConn()
	h = make_handler(conn)
	now = utcnow()
	conn.add_warn(now - timedelta(days=60))
	conn.add_warn(now - timedelta(days=45))
	conn.add_warn(now - timedelta(days=1))
	await h.warn(member(7), member(), "recent")
	# Only 2 active (1 old recent + this one); the two 45/60-day-old ones are outside the window.
	h.mute.assert_not_awaited()

	rows = await h.active_strikes(USER, StrikeConfig(STRIKES))
	assert len(rows) == 2


async def test_all_time_window_counts_old_warnings():
	conn = FakeConn()
	cfg = {"strikes": dict(STRIKES["strikes"], window_days=None)}
	h = make_handler(conn, cfg)
	now = utcnow()
	conn.add_warn(now - timedelta(days=400))
	conn.add_warn(now - timedelta(days=300))
	await h.warn(member(7), member(), "third all time")
	h.mute.assert_awaited_once()


async def test_reset_clears_active_count_but_keeps_history():
	conn = FakeConn()
	h = make_handler(conn)
	now = utcnow()
	conn.add_warn(now - timedelta(days=3))
	conn.add_warn(now - timedelta(days=2))
	conn.add_warn(now - timedelta(days=1))

	await h.reset_strikes(USER)
	assert len(conn.infractions) == 3  # history untouched

	await h.warn(member(7), member(), "after reset")
	h.mute.assert_not_awaited()
	rows = await h.active_strikes(USER, StrikeConfig(STRIKES))
	assert len(rows) == 1
	assert len(conn.infractions) == 4

	conn.resets[(GUILD, USER)] = utcnow() - timedelta(days=5)
	rows = await h.active_strikes(USER, StrikeConfig(STRIKES))
	assert len(rows) == 4


async def test_disabled_strikes_do_nothing():
	conn = FakeConn()
	h = make_handler(conn, {"strikes": dict(STRIKES["strikes"], enabled=False)})
	now = utcnow()
	conn.add_warn(now)
	conn.add_warn(now)
	await h.warn(member(7), member(), "third")
	h.mute.assert_not_awaited()


async def test_escalation_failure_does_not_break_warn():
	conn = FakeConn()
	h = make_handler(conn)
	h.mute.side_effect = infractions.AlreadyMuted()
	now = utcnow()
	conn.add_warn(now)
	conn.add_warn(now)
	case = await h.warn(member(7), member(), "third")
	assert case == 3
	assert "already muted" in h.last_strike_escalation

	h.mute.side_effect = discord.Forbidden(MagicMock(status=403), "nope")
	conn2 = FakeConn()
	h2 = make_handler(conn2)
	h2.mute.side_effect = RuntimeError("boom")
	conn2.add_warn(now)
	conn2.add_warn(now)
	case = await h2.warn(member(7), member(), "third")
	assert case == 3
	assert "could not be applied" in h2.last_strike_escalation


async def test_non_warn_infractions_are_not_strikes():
	conn = FakeConn()
	h = make_handler(conn)
	now = utcnow()
	conn.add_warn(now, type_id=2)
	conn.add_warn(now, type_id=0)
	conn.add_warn(now)
	await h.warn(member(7), member(), "second warn")
	h.mute.assert_not_awaited()


def test_commands_registered():
	plugin = infractions.Plugin(MagicMock())
	names = {c.name: c for c in plugin.get_commands()}
	assert "strikes" in names and "strike" in names["strikes"].aliases
	assert "clearstrikes" in names and "resetstrikes" in names["clearstrikes"].aliases
	assert "addstrike" in names["warn"].aliases and "strikeadd" in names["warn"].aliases
