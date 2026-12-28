import os

import pytest

from core import Core, build_intents
from core.constants import PLUGINS


def test_intents_include_members_and_message_content():
	intents = build_intents()
	assert intents.members is True
	assert intents.message_content is True
	assert intents.guilds is True
	assert intents.reactions is True


@pytest.mark.asyncio
async def test_core_loads_all_plugins():
	os.environ["CAPTAIN_SKIP_CONNECT"] = "1"
	bot = Core(
		loaded_config={
			"token": "test-token",
			"owner_ids": [1],
			"emojis": {"tick": "✅", "cross": "❌"},
			"actions": {},
			"semi_public": {
				"gate_mode": "whitelist",
				"min_members": 50,
				"guild_allowlist": [],
				"guild_denylist": [],
				"check_on_startup": False,
			},
		}
	)

	await bot.setup_hook()

	assert bot.intents.members is True
	assert bot.intents.message_content is True
	assert len(bot.extensions) == len(PLUGINS)
	assert "Guild Gate" in bot.cogs
	assert "Tickets" in bot.cogs
	assert "Leveling" in bot.cogs
	assert bot.get_command("gate") is not None
	assert bot.get_command("gate allow") is not None
	assert bot.get_command("gate unallow") is not None
	assert bot.get_command("gate list") is not None
	assert bot.get_command("gate mode") is not None
	assert bot.get_command("ticket") is not None
	assert bot.get_command("guilds") is not None
	assert bot.get_command("leaveguild") is not None
	assert bot.get_command("load") is not None
	assert bot.get_command("unload") is not None
	assert bot.get_command("reload") is not None
	assert bot.get_command("status") is not None
	assert bot.get_command("botinfo") is not None
	assert bot.get_command("globaladmins") is not None
	assert bot.get_command("globaladmins add") is not None
	assert bot.get_command("globaladmins remove") is not None
	assert bot.get_command("rank") is not None
	assert bot.get_command("leaderboard") is not None
	assert bot.get_command("lb") is not None
	assert bot.get_command("addxp") is not None
	assert bot.get_command("setxp") is not None
	assert bot.get_command("resetxp") is not None
	assert bot.get_command("ban") is not None
	assert bot.get_command("help") is not None
	assert any(view.timeout is None for view in bot.persistent_views)
	assert callable(bot.get_config)

	await bot.close()


def test_all_python_modules_compile():
	import compileall
	from pathlib import Path

	bot_dir = Path(__file__).resolve().parents[2] / "bot"
	assert compileall.compile_dir(str(bot_dir), quiet=1, force=True)
