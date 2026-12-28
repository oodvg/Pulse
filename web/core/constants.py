import logging
import os

import core.enumerators as enums


def _env_bool(name: str, default: bool) -> bool:
	raw = os.getenv(name)
	if raw is None:
		return default
	return raw.strip().lower() in {"1", "true", "yes", "on"}


PORT: int = int(os.getenv("WEB_PORT", "6920"))
SECRET_KEY: str = os.getenv("FLASK_SECRET_KEY", "change-me-in-production")

CONFIG_PATH: str = os.getenv("CAPTAIN_WEB_CONFIG", "config.yml")
CONFIG_FORMAT: int = enums.ConfigFormatterEnum.YAML
CONFIG_ENABLED: bool = _env_bool("CONFIG_ENABLED", True)

LOGGING_LEVEL: int = getattr(logging, os.getenv("LOGGING_LEVEL", "INFO").upper(), enums.LoggingLevelEnum.INFO)
LOGGING_FORMAT: str = "%(asctime)s.%(msecs)03d %(levelname)-8.8s  [%(name)s]: %(message)s"
LOGGING_DATE_FORMAT: str = "%d-%m-%Y %H:%M:%S"
LOGGING_FORMATTER: type[logging.Formatter] = logging.Formatter
LOGGING_NAME: str = "pulse:web"
LOGGING_FILES: list[str] = []
LOGGING_CONSOLE_HANDLER: bool = True
