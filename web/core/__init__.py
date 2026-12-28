from collections import namedtuple

version_info = namedtuple("version_info", "name, major, minor, patch, release")
VERSION = version_info(
	name="webcore",
	major=2,
	minor=0,
	patch=0,
	release="stable",
)
