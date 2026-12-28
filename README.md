# Pulse

**Pulse** is a continued, modernized version of **Captain** ([captain-discord/captain](https://github.com/captain-discord/captain)), originally licensed under the MIT License (Copyright (c) 2020 JackTEK).

Pulse is a self-hosted Discord moderation bot with a web dashboard. This version carries Captain forward onto Python 3.12, discord.py 2.4+, Flask 3, PostgreSQL, and Redis, and adds a large set of new moderation, community, setup, and owner features. The original Captain logo is not included; the dashboard uses an original Pulse waveform mark and keeps Discord blurple (`#5865F2` / `#7289DA`) as the color theme.

See [ATTRIBUTION.md](ATTRIBUTION.md) and [LICENSE](LICENSE).

## What changed from upstream

- discord.py 1.x APIs were migrated to 2.x, including explicit intents, async
  extension loading, `display_avatar`, modern user handles, and button paginators
- `claptcha` was replaced with a Pillow captcha generator
- Flask dashboard OAuth now uses Discord API v10 and the current `permissions`
- Original Captain logo, favicon, and Discord login image assets were removed (Due to copyright)
- User-facing bot and dashboard branding was renamed from Captain to Pulse
- Docker Compose now includes Postgres and Redis with healthchecks and `pulse_*` container names
- A guild gate was added and now defaults to strict whitelist-only mode
- A built-in ticket system and global admin CLI were added
- Owner-only utility commands, dev tools, and guild join/leave and error logs were added
- A bot-owner universal permission override was added
- Per-guild XP leveling, the `-setup` wizard, and the interactive `-help` menu were added
- Honeypot, member reports, suggestions, self-role panels, custom commands, reminders,
  nickname requests, strikes, ping-mute, case management, and moderation DMs were added
- A web dashboard with Discord OAuth2 and a YAML config editor, plus built-in `/docs`

## Should I Run Pulse Locally?

Probably not. Pulse has enough moving pieces that running a local version is painful. The main purpose of having the source released is to allow others to understand and audit the functionality. The code is by no means meant to be easy to setup or bootstrap, and I don't plan on supporting you trying to run locally.

## Self-hosting Agreement

- You may not use the Pulse logo or name within derivative bots.
- You may not host a public version of Pulse.
- You may not charge for the usage of your instance of Pulse.
- You may not provide support for Pulse.

## License

Pulse is released under the MIT License (see [LICENSE](LICENSE)), inherited from
[captain-discord/captain](https://github.com/captain-discord/captain)
(Copyright (c) 2020 JackTEK). Keep the upstream copyright notice when redistributing.
