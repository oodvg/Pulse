from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from flask import Flask
from psycopg2 import connect
from werkzeug.middleware.proxy_fix import ProxyFix

import core.config as config_module
import core.constants as constants
import core.logger as logger
import ext.state as state
from core import VERSION
from ext.admins import configured_owner_ids
from ext.schema import ensure_schema, seed_owner_admins
from plugins import api as api_plugin
from plugins import ui as ui_plugin

ROOT = Path(__file__).resolve().parent


def connect_database(dsn: str):
	db = connect(dsn)
	db.set_session(autocommit=True)
	ensure_schema(db)
	seed_owner_admins(db, configured_owner_ids(config_module.load_config()))
	return db


def create_app(
	settings: dict[str, Any] | None = None,
	*,
	connect_db: bool = True,
	db=None,
) -> Flask:
	"""Application factory used by gunicorn, local runs, and tests."""

	app = Flask(
		__name__,
		root_path=str(ROOT),
		template_folder="templates",
		static_folder="static",
	)
	app.log = logger.logger
	app.settings = settings if settings is not None else config_module.load_config()
	app.secret_key = constants.SECRET_KEY
	app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
	app.db = db

	if connect_db and app.db is None:
		dsn = (app.settings or {}).get("postgres")
		if not dsn:
			raise RuntimeError("No Postgres DSN configured. Set POSTGRES_DSN or postgres in config.yml.")
		app.db = connect_database(dsn)
		app.log.info("Connected to PostgreSQL server.")
	elif app.db is not None:
		ensure_schema(app.db)
		seed_owner_admins(app.db, configured_owner_ids(app.settings))

	app.db_reconnect_enabled = False

	@app.before_request
	def reconnect_database():
		_reconnect_database(app)

	state.app = app
	api_plugin.register(app)
	ui_plugin.register(app)

	app.log.info(
		"Running %s v%s.%s.%s-%s",
		VERSION.name,
		VERSION.major,
		VERSION.minor,
		VERSION.patch,
		VERSION.release,
	)
	return app


STARTUP_DB_ATTEMPTS = 5
STARTUP_DB_RETRY_SECONDS = 1.0
RECONNECT_INTERVAL_SECONDS = 5.0


def _build_default_app():
	for attempt in range(1, STARTUP_DB_ATTEMPTS + 1):
		try:
			return create_app()
		except Exception:
			logger.logger.warning(
				"Dashboard database connection failed (attempt %s/%s).",
				attempt,
				STARTUP_DB_ATTEMPTS,
				exc_info=True,
			)
			if attempt < STARTUP_DB_ATTEMPTS:
				time.sleep(STARTUP_DB_RETRY_SECONDS)
	logger.logger.warning("Starting dashboard without a database connection.")
	app = create_app(connect_db=False)
	app.db_reconnect_enabled = True
	return app


def _reconnect_database(app: Flask) -> None:
	"""Retry the database connection for a worker that started without one."""

	if app.db is not None or not getattr(app, "db_reconnect_enabled", False):
		return
	now = time.monotonic()
	if now - getattr(app, "db_reconnect_last_attempt", 0.0) < RECONNECT_INTERVAL_SECONDS:
		return
	app.db_reconnect_last_attempt = now
	dsn = (app.settings or {}).get("postgres")
	if not dsn:
		return
	try:
		app.db = connect_database(dsn)
		app.log.info("Connected to PostgreSQL server.")
	except Exception:
		app.log.debug("Database is still unavailable.", exc_info=True)


app = _build_default_app()


if __name__ == "__main__":
	app.run(port=constants.PORT, host="0.0.0.0")
