from core import Core, version_info

VERSION = version_info(
	name="pulse",
	major=4,
	minor=0,
	patch=0,
	release="stable",
)


def main() -> None:
	bot = Core()
	bot.log.info(
		"Running %s v%s.%s.%s-%s",
		VERSION.name,
		VERSION.major,
		VERSION.minor,
		VERSION.patch,
		VERSION.release,
	)
	bot.boot()


if __name__ == "__main__":
	main()
