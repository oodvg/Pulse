from discord.ext import commands
from redis import Redis

import core.constants as constants


class _MemoryRedis:
	"""Tiny in-memory stand-in used when external services are skipped in tests."""

	def __init__(self):
		self._store = {}

	def ping(self):
		return True

	def incr(self, key):
		self._store[key] = int(self._store.get(key, 0)) + 1
		return self._store[key]

	def expire(self, key, _seconds):
		return True

	def get(self, key):
		return self._store.get(key)

	def set(self, key, value):
		self._store[key] = value
		return True

	def sadd(self, key, *values):
		bucket = self._store.setdefault(key, set())
		before = len(bucket)
		bucket.update(str(value) for value in values)
		return len(bucket) - before

	def srem(self, key, *values):
		bucket = self._store.setdefault(key, set())
		removed = 0
		for value in values:
			if str(value) in bucket:
				bucket.remove(str(value))
				removed += 1
		return removed

	def smembers(self, key):
		return set(self._store.get(key, set()))


async def setup(bot: commands.Bot):
	if constants.SKIP_EXTERNAL_SERVICES:
		bot.redis = _MemoryRedis()
		bot.log.info("Using in-memory Redis stand-in because CAPTAIN_SKIP_CONNECT is set.")
		return

	config = (bot.config or {}).get("redis", {}) or {}

	try:
		bot.redis = Redis(
			host=config.get("host", "127.0.0.1"),
			port=int(config.get("port", 6379)),
			password=config.get("password") or None,
			db=int(config.get("database", 0)),
			decode_responses=True,
		)
		bot.redis.ping()
		bot.log.info("Successfully connected to Redis server.")
	except Exception:
		bot.log.fatal("Can't connect to Redis, reason: error occured when making connection.", exc_info=True)
		raise
