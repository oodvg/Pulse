"""Helpers for the owner-only dev commands (-eval, -sql, -debug, -reloadall).

Everything that leaves the bot through these commands is passed through
:func:`redact` so tokens, passwords and connection strings never reach Discord.
"""

from __future__ import annotations

import ast
import os
import re
import traceback
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

REDACTED = "[REDACTED]"
SECRET_NAME_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "PASS", "KEY", "DSN")
KNOWN_SECRET_ENV = (
	"DATABASE_URL",
	"POSTGRES_PASSWORD",
	"DISCORD_TOKEN",
	"DISCORD_CLIENT_SECRET",
	"WEB_SECRET_KEY",
	"SESSION_SECRET",
)
MIN_SECRET_LENGTH = 4
INLINE_OUTPUT_LIMIT = 1850
FENCE = "`" * 3
_URL_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>]+")


def _is_secret_name(name: str) -> bool:
	upper = name.upper()
	return any(marker in upper for marker in SECRET_NAME_MARKERS)


def _url_password(value: str) -> str | None:
	try:
		parsed = urlparse(value)
	except Exception:
		return None
	if parsed.password:
		return unquote(parsed.password)
	return None


def collect_secrets(bot: Any = None, environ: dict | None = None) -> list[str]:
	"""Gather secret values that must never appear in owner command output."""

	environ = os.environ if environ is None else environ
	found: set[str] = set()

	def add(value: Any) -> None:
		if value is None:
			return
		text = str(value)
		if len(text) < MIN_SECRET_LENGTH:
			return
		found.add(text)
		password = _url_password(text)
		if password and len(password) >= MIN_SECRET_LENGTH:
			found.add(password)

	if bot is not None:
		add(getattr(getattr(bot, "http", None), "token", None))
		for attr in ("loaded_config", "config"):
			config = getattr(bot, attr, None)
			if isinstance(config, dict):
				add(config.get("token"))
				for key, value in config.items():
					if isinstance(key, str) and _is_secret_name(key) and isinstance(value, str):
						add(value)

	for name, value in environ.items():
		if name in KNOWN_SECRET_ENV or _is_secret_name(name):
			add(value)

	# Longest first so overlapping secrets are replaced completely.
	return sorted(found, key=len, reverse=True)


def redact(text: Any, secrets: Iterable[str]) -> str:
	"""Replace every known secret and any URL password with ``[REDACTED]``."""

	result = "" if text is None else str(text)
	for secret in secrets:
		if secret and len(secret) >= MIN_SECRET_LENGTH and secret in result:
			result = result.replace(secret, REDACTED)

	def scrub_url(match: re.Match) -> str:
		url = match.group(0)
		password = _url_password(url)
		if not password:
			return url
		return url.replace(":" + password + "@", ":" + REDACTED + "@", 1)

	return _URL_RE.sub(scrub_url, result)


def strip_code_fences(code: str) -> str:
	"""Remove Markdown code fences or inline backticks around eval/sql input."""

	text = (code or "").strip()
	if text.startswith(FENCE):
		text = text[3:]
		if text.endswith(FENCE):
			text = text[:-3]
		first, newline, rest = text.partition("\n")
		if newline and re.fullmatch(r"[A-Za-z0-9_+-]*", first.strip()):
			text = rest
		elif not newline:
			text = re.sub(r"^(?:python|py)\b\s*", "", text.strip(), flags=re.IGNORECASE)
		return text.strip("\n").strip()
	if len(text) >= 2 and text.startswith("`") and text.endswith("`") and "\n" not in text:
		return text.strip("`").strip()
	return text


def build_eval_function(code: str):
	"""Compile ``code`` into an async function.

	The body runs inside ``async def`` so ``await`` works anywhere. If the last
	statement is a bare expression it is returned automatically.
	"""

	tree = ast.parse(code, mode="exec")
	if tree.body and isinstance(tree.body[-1], ast.Expr):
		last = tree.body.pop()
		tree.body.append(ast.Return(value=last.value))
	wrapper = ast.parse("async def __pulse_eval__():\n    pass").body[0]
	wrapper.body = tree.body or [ast.Pass()]
	module = ast.Module(body=[wrapper], type_ignores=[])
	ast.fix_missing_locations(module)
	namespace: dict[str, Any] = {}
	exec(compile(module, "<pulse-eval>", "exec"), namespace)
	return namespace["__pulse_eval__"]


def format_exception(exc: BaseException) -> str:
	lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
	text = "".join(lines)
	return text.replace('  File "<pulse-eval>", line 1, in __pulse_eval__\n', "")


def safe_repr(value: Any) -> str:
	try:
		return repr(value)
	except Exception as exc:  # pragma: no cover - defensive
		return f"<repr failed: {type(exc).__name__}: {exc}>"


def escape_code_block(text: str) -> str:
	return text.replace(FENCE, "`\u200b``")


def format_table(columns: list[str], rows: list[list[Any]], max_col_width: int = 40) -> str:
	"""Render rows as a monospace ASCII table."""

	def cell(value: Any) -> str:
		text = "NULL" if value is None else str(value)
		text = text.replace("\n", "\\n")
		if len(text) > max_col_width:
			text = text[: max_col_width - 1] + "…"
		return text

	rendered = [[cell(value) for value in row] for row in rows]
	widths = [len(str(col)) for col in columns]
	for row in rendered:
		for index, value in enumerate(row):
			widths[index] = max(widths[index], len(value))

	def line(values: list[str]) -> str:
		return " | ".join(value.ljust(widths[index]) for index, value in enumerate(values)).rstrip()

	separator = "-+-".join("-" * width for width in widths)
	return "\n".join([line([str(col) for col in columns]), separator, *(line(row) for row in rendered)])


_READ_KEYWORDS = {"select", "with", "show", "explain", "values", "table"}


def is_read_query(query: str) -> bool:
	text = re.sub(r"^(?:\s|--[^\n]*\n|/\*.*?\*/)+", "", query or "", flags=re.DOTALL).lstrip("( \t\r\n")
	match = re.match(r"[A-Za-z]+", text)
	return bool(match) and match.group(0).lower() in _READ_KEYWORDS


def process_rss_mb() -> float | None:
	"""Current resident memory in MB from /proc, falling back to resource."""

	try:
		with open("/proc/self/status", encoding="utf-8") as handle:
			for line in handle:
				if line.startswith("VmRSS:"):
					return int(line.split()[1]) / 1024
	except Exception:
		pass
	try:
		import resource
		import sys

		rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
		return rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024
	except Exception:
		return None
