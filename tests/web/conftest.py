import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "web"

os.environ.setdefault("CONFIG_ENABLED", "false")
os.environ.setdefault("FLASK_SECRET_KEY", "test-secret")
os.environ.setdefault("DISCORD_CLIENT_ID", "1234567890")
os.environ.setdefault("DISCORD_CLIENT_SECRET", "secret")
os.environ.setdefault("DISCORD_REDIRECT_URI", "http://localhost:6920")
os.environ.setdefault("DISCORD_BOT_TOKEN", "bot-token")

if str(WEB_DIR) not in sys.path:
	sys.path.insert(0, str(WEB_DIR))
