# Pulse documentation

The dashboard serves these docs at [`/docs`](https://pulse.oodvg.xyz/docs) (public, no login required).

## Example configs

| File | Use it for |
| --- | --- |
| [`examples/basic.yml`](examples/basic.yml) | Minimal starter: nickname, dashboard access, access control, infractions, core logs, anti-spam, anti-invite |
| [`examples/advanced.yml`](examples/advanced.yml) | Community server: split mod/server logs, strikes, ping mute, nickname requests, tickets, leveling, starboard, suggestions, self-role panels, honeypot, member reports, auto/persistent roles, lockdown |
| [`examples/technical.yml`](examples/technical.yml) | Every supported key, all 27 log events, numeric enums, command overwrites, custom commands, stat counters, suggestions, self-role panels, honeypot, member reports, YAML rules |

[`guild-config.example.yml`](guild-config.example.yml) is the same as the Technical example.

The dashboard reads its copies from `web/docs/examples/`; keep them identical to `docs/examples/` (the web test suite checks this).

## Getting started without YAML

Server administrators can run `-setup` (aliases `-wizard`, `-quickstart`) in Discord to configure Pulse with an interactive wizard instead of writing YAML by hand. It offers Basic and Advanced presets, role and channel pickers, feature toggles, an optional auto-create helper for a Muted role and `#mod-logs`, and a YAML preview. Saving writes straight to the `guild_configs` table the dashboard uses, so the config is live immediately. Existing configs can be merged or replaced, and the previous config is attached as a backup. The feature toggles include Suggestions Board, Honeypot Trap, Self-Role Panels and Member Reports (all in the Advanced preset); the suggestions, honeypot and reports channels are picked under **Extra Channels → More Channels**, and self-role panels are created afterwards with `-rolepanel create`.

## Quick reference

- Auto-mod `action`: `0` ban, `1` kick, `2` mute, `3` warn, `4` do nothing
- Gatekeeper `type`: `0` agree command, `1` captcha; `action`: `0` add role, `1` remove role
- `web` access: `0` view & edit, `1` view only
- Access control levels required by commands: `0` everyone, `10` trusted, `90` moderator, `100` admin
- Write Discord IDs unquoted so YAML parses them as integers

## Community features

- **Suggestions** (`suggestions`): set `channel` to enable `-suggest <text>` (`-suggestion`). Members vote with the Upvote / Downvote buttons; `staff_roles`, moderators (access level 90+), Manage Server and administrators can Approve / Consider / Deny with the buttons (optional reason) or `-suggeststatus <id> <approve|deny|consider|open> [reason]` (`-suggestionstatus`, `-sstatus`). `allow_threads` (default `false`) opens a discussion thread; `dm_author` (default `true`) DMs the author on status changes.
- **Self-role panels** (`self_roles.panels`): admins post a configured panel with `-rolepanel post <name>`, or create one in Discord with `-rolepanel create <buttons|dropdown> [--single] <title> | @role1 @role2`. `-rolepanel list` and `-rolepanel delete <id>` manage posted panels (`-rolepanel` aliases: `-selfroles`, `-sr`).
- **Reminders** (no config): `-remindme <duration> <message>` (`-remind`, `-reminder`, `-rm`), `-reminders` (`-myreminders`), `-delreminder <id>` (`-cancelreminder`, `-rmdel`). Durations look like `10m`, `2h30m`, `1d12h` or `1w` (10 seconds to 365 days); up to 25 pending reminders per user. Reminders are stored in Postgres, delivered by DM (or in the original channel if DMs are closed) and survive restarts.
- **Honeypot** (`honeypot`): set `channel` to a trap channel. Any non-exempt member who posts there has the message deleted and is `softban`ned (default: ban with `delete_message_seconds`, then unban, so recent spam is wiped and the user can rejoin), `ban`ned, `kick`ed or `mute`d (`mute_duration`, default 3600s). Other keys: `log_channel` (default: first mod-log channel), `ignored_roles`, `ignored_users`, `dm_user` (default `true`), `dm_message`, `reason`. Always exempt: bots, webhooks, the server owner, bot owners, administrators, moderators (access level 90+), and members at or above Pulse's highest role. Admins use `-honeypot status` (also the default; alias `-hp`) and `-honeypot setup [#channel]` to post the warning embed.
- **Member reports** (`reports`): set `channel` to a staff queue channel. Members use `-report <@member|user_id|message_link> <reason>` (`-rep`), or reply to a message with `-report <reason>`. The queue embed has persistent Claim / Resolve / Dismiss buttons (Resolve and Dismiss ask for an optional staff note). Other keys: `staff_roles`, `ping_staff` (default `false`), `dm_reporter` (default `true`), `delete_command` (default `true`), `cooldown_seconds` (default `60`). Staff (`staff_roles`, access level 90+, Manage Messages/Server, Administrator, server owner, bot owners) use `-reports [open|claimed|resolved|dismissed|all]` (`-reportqueue`) and `-reportinfo <id>` (`-repinfo`).

## Moderation action DMs

By default, Pulse DMs a member when a moderator warns (`-warn`, `-addstrike`), mutes (`-mute`, `-tempmute`), kicks (`-kick`) or bans (`-ban`, `-tempban`, including bans by ID) them, and when a strike threshold automatically mutes, kicks or bans them. The embed is colour-coded (yellow for warns, orange for mutes, red-orange for kicks, red for bans) and shows the server name (with its icon), the reason (`No reason provided` if none was given), the duration for mutes and bans (`Permanent`, or a human-readable length plus the expiry time), and the moderator. Kick and ban DMs are sent before the member is removed, and closed DMs never block the action. Bots are never DMed. Automated actions from auto-mod, `ping_mute` and `bot_filter` do not send these DMs, and the honeypot keeps sending only its own notice.

- `infractions.dm_on_action` (default `true`): set to `false` to turn moderation DMs off for a server.
- `infractions.dm_show_moderator` (default `true`): set to `false` to leave the moderator out of the DM.

## Case management

Moderators (access level 90+) can review and edit infraction cases:

- `-case <id>` (`-infinfo`, `-caseinfo`) shows one case: action, target, moderator, reason, time (`<t:unix:F>` and `<t:unix:R>`) and whether a temporary punishment is still scheduled.
- `-reason <id> <new reason>` (`-editreason`, `-casereason`) changes a case's reason (up to 1000 characters) and shows the old and new reason.
- `-inf search <member>` / `-infractions search <member>`, `-inf recent` and `-history [member]` (`-modhistory`, `-casehistory`) show a blurple embed with 6 cases per page and author-only **Previous / Page X of Y / Next** buttons (180s timeout). `-inf search <id>` shows that case in detail.

## Custom commands

Custom commands come from the YAML `custom_commands` list or can be managed in Discord by admins (Administrator, Manage Server, access level 100, server owner or bot owner) with `-customcmd` (`-cc`, `-customcmds`, `-customcommand`):

- `-customcmd add <name> <response>`, `-customcmd edit <name> <new response>`, `-customcmd remove <name>` (`delete`, `del`, `rm`)
- `-customcmd list` (also the default with no subcommand) and `-customcmd info <name>` (`show`)

Discord-managed commands are stored in the `custom_commands` Postgres table, are live immediately and survive restarts, and never rewrite hand-written YAML. They override YAML commands with the same name; removing a YAML command hides it without editing the YAML. Names must be lowercase letters, numbers, `-` or `_` (max 32) and cannot shadow built-in commands. Responses never ping `@everyone`, `@here` or roles.

## Owner & self-hosting

Owner commands are limited to configured `OWNER_IDS` bot owners. Global admins, server administrators and members cannot use them, and they only appear in `-help` for owners.

- `-eval <code>` (`-py`, `-ev`) evaluates Python inside an async function, so `await`, multi-line blocks and `return` work, and a bare final expression is returned. Markdown fences (```` ```py ````, ```` ```python ````, ```` ``` ````) and inline backticks are stripped. Names available: `bot`, `ctx`, `guild`, `channel`, `author`, `message`, `discord`, `commands`, `asyncio`, `db`/`postgres`, `redis`, and `_` (the previous result). stdout, the return value and tracebacks are shown with the execution time; no output reacts with ✅. Long output is attached as `eval-output.txt`.
- `-sql <query>` (`-query`) runs Postgres queries: `SELECT`/`WITH`/`SHOW`/`EXPLAIN` return a monospace table (up to 25 rows), other statements show the status tag. Long output is attached as `sql-output.txt`.
- `-debug` (`-sysinfo`, `-perf`) shows gateway ping, Python and discord.py versions, uptime, loaded plugin count, server and member counts, Postgres and Redis health, and process memory (RSS).
- `-reloadall` (`-rall`) reloads every loaded plugin and reports how many succeeded plus any that failed.
- Secret redaction: `-eval`, `-sql`, `-debug` and `-reloadall` output replaces the bot token and any environment value whose name contains `TOKEN`, `SECRET`, `PASSWORD`, `PASS`, `KEY` or `DSN` (including passwords inside connection URLs) with `[REDACTED]`.
- Other owner commands: `-guilds`, `-leaveguild <id>`, `-load|-unload|-reload <plugin>`, `-status`, `-botinfo`, `-control shutdown`, `-globaladmins [add|remove <user_id>]`, `-setupsupport [--force]`, and the guild gate.
