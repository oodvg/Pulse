import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOT_DIR = ROOT / "bot"

os.environ.setdefault("CAPTAIN_SKIP_CONNECT", "1")
os.environ.setdefault("CONFIG_ENABLED", "false")
os.environ.setdefault("CAPTAIN_READY_FILE", "/tmp/captain-bot-ready-test")

if str(BOT_DIR) not in sys.path:
	sys.path.insert(0, str(BOT_DIR))
