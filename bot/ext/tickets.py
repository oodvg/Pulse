"""Pure ticket-system helpers used by the bot plugin and unit tests."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Sequence


DEFAULT_WELCOME = "Thanks for opening a ticket. Support will be with you shortly."
DEFAULT_PANEL_MESSAGE = "Need help? Click the button below to open a private ticket."
DEFAULT_MAX_OPEN = 1

PANEL_OPEN_ID = "pulse:ticket:open"
CLAIM_ID = "pulse:ticket:claim"
CLOSE_ID = "pulse:ticket:close"
TRANSCRIPT_ID = "pulse:ticket:transcript"
CLOSE_CONFIRM_ID = "pulse:ticket:close:confirm"
CLOSE_CANCEL_ID = "pulse:ticket:close:cancel"


def _as_bool(value, default: bool = False) -> bool:
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value, default: int | None = None) -> int | None:
	if value is None or value == "":
		return default
	return int(value)


def _as_id_list(value) -> list[int]:
	if value is None or value == "":
		return []
	if isinstance(value, (list, tuple, set)):
		return [int(item) for item in value if item not in (None, "")]
	return [int(part.strip()) for part in str(value).split(",") if part.strip()]


@dataclass(frozen=True)
class TicketSettings:
	enabled: bool = False
	category_id: int | None = None
	staff_role_ids: tuple[int, ...] = ()
	log_channel_id: int | None = None
	panel_channel_id: int | None = None
	welcome_message: str = DEFAULT_WELCOME
	panel_message: str = DEFAULT_PANEL_MESSAGE
	max_open_per_user: int = DEFAULT_MAX_OPEN

	@classmethod
	def from_mapping(cls, raw: dict | None) -> "TicketSettings":
		raw = raw or {}
		staff = raw.get("staff_roles", raw.get("support_roles", raw.get("staff_role")))
		limit = _as_int(raw.get("max_open_per_user", raw.get("max_open")), DEFAULT_MAX_OPEN) or DEFAULT_MAX_OPEN
		return cls(
			enabled=_as_bool(raw.get("enabled"), False),
			category_id=_as_int(raw.get("category", raw.get("category_id"))),
			staff_role_ids=tuple(_as_id_list(staff)),
			log_channel_id=_as_int(raw.get("log_channel", raw.get("transcript_channel"))),
			panel_channel_id=_as_int(raw.get("panel_channel")),
			welcome_message=str(raw.get("welcome_message") or DEFAULT_WELCOME),
			panel_message=str(raw.get("panel_message") or DEFAULT_PANEL_MESSAGE),
			max_open_per_user=max(1, int(limit)),
		)

	def to_mapping(self) -> dict:
		return {
			"enabled": self.enabled,
			"category": self.category_id,
			"staff_roles": list(self.staff_role_ids),
			"log_channel": self.log_channel_id,
			"panel_channel": self.panel_channel_id,
			"welcome_message": self.welcome_message,
			"panel_message": self.panel_message,
			"max_open_per_user": self.max_open_per_user,
		}


@dataclass(frozen=True)
class TicketRecord:
	id: int
	guild_id: int
	channel_id: int | None
	opener_id: int
	claimed_by: int | None = None
	status: str = "open"
	created_at: datetime | None = None
	closed_at: datetime | None = None
	closed_by: int | None = None


@dataclass
class MemoryTicketStore:
	"""In-memory ticket store used by unit tests."""

	tickets: list[TicketRecord] = field(default_factory=list)
	_next_id: int = 1

	def open_count(self, guild_id: int, opener_id: int) -> int:
		return sum(
			1
			for ticket in self.tickets
			if ticket.guild_id == int(guild_id) and ticket.opener_id == int(opener_id) and ticket.status == "open"
		)

	def get_by_channel(self, channel_id: int) -> TicketRecord | None:
		for ticket in self.tickets:
			if ticket.channel_id == int(channel_id):
				return ticket
		return None

	def create(self, guild_id: int, opener_id: int, channel_id: int | None = None) -> TicketRecord:
		record = TicketRecord(
			id=self._next_id,
			guild_id=int(guild_id),
			channel_id=channel_id,
			opener_id=int(opener_id),
		)
		self._next_id += 1
		self.tickets.append(record)
		return record

	def set_channel(self, ticket_id: int, channel_id: int) -> TicketRecord:
		return self._replace(ticket_id, channel_id=int(channel_id))

	def claim(self, ticket_id: int, staff_id: int) -> TicketRecord:
		return self._replace(ticket_id, claimed_by=int(staff_id))

	def close(self, ticket_id: int, closed_by: int, closed_at: datetime | None = None) -> TicketRecord:
		return self._replace(ticket_id, status="closed", closed_by=int(closed_by), closed_at=closed_at)

	def _replace(self, ticket_id: int, **changes) -> TicketRecord:
		for index, ticket in enumerate(self.tickets):
			if ticket.id == ticket_id:
				data = ticket.__dict__.copy()
				data.update(changes)
				updated = TicketRecord(**data)
				self.tickets[index] = updated
				return updated
		raise KeyError(ticket_id)


def can_open_ticket(open_count: int, limit: int = DEFAULT_MAX_OPEN) -> bool:
	return int(open_count) < max(1, int(limit))


def is_ticket_staff(
	member_role_ids: Iterable[int],
	staff_role_ids: Iterable[int],
	*,
	administrator: bool = False,
	manage_guild: bool = False,
	global_admin: bool = False,
) -> bool:
	if administrator or manage_guild or global_admin:
		return True
	return bool({int(value) for value in member_role_ids} & {int(value) for value in staff_role_ids})


def can_manage_ticket(
	user_id: int,
	ticket: TicketRecord,
	*,
	staff: bool,
	action: str,
) -> bool:
	if ticket.status != "open" and action != "transcript":
		return False
	if staff:
		return True
	if action in {"close", "transcript"} and int(user_id) == int(ticket.opener_id):
		return True
	return False


def sanitize_channel_name(username: str, ticket_id: int | None = None) -> str:
	slug = re.sub(r"[^a-z0-9-]+", "-", (username or "user").lower()).strip("-")
	slug = re.sub(r"-{2,}", "-", slug) or "user"
	name = f"ticket-{slug}"
	if ticket_id is not None:
		name = f"{name}-{ticket_id}"
	return name[:100]


def ticket_overwrite_spec(
	*,
	everyone_id: int,
	opener_id: int,
	bot_id: int,
	staff_role_ids: Sequence[int],
) -> list[dict]:
	"""Return overwrite specs for a private ticket channel."""

	specs = [
		{
			"id": int(everyone_id),
			"target": "role",
			"view_channel": False,
			"send_messages": False,
		},
		{
			"id": int(opener_id),
			"target": "member",
			"view_channel": True,
			"send_messages": True,
			"read_message_history": True,
			"attach_files": True,
			"embed_links": True,
		},
		{
			"id": int(bot_id),
			"target": "member",
			"view_channel": True,
			"send_messages": True,
			"read_message_history": True,
			"attach_files": True,
			"embed_links": True,
			"manage_channels": True,
			"manage_messages": True,
		},
	]
	for role_id in staff_role_ids:
		specs.append(
			{
				"id": int(role_id),
				"target": "role",
				"view_channel": True,
				"send_messages": True,
				"read_message_history": True,
				"attach_files": True,
				"embed_links": True,
				"manage_messages": True,
			}
		)
	return specs


def format_transcript_text(
	*,
	ticket: TicketRecord,
	guild_name: str,
	messages: Sequence[dict],
) -> str:
	lines = [
		f"Ticket #{ticket.id}",
		f"Guild: {guild_name} ({ticket.guild_id})",
		f"Opener: {ticket.opener_id}",
		f"Claimed by: {ticket.claimed_by or 'unclaimed'}",
		f"Status: {ticket.status}",
		"",
		"Messages",
		"--------",
	]
	for message in messages:
		stamp = message.get("created_at") or ""
		author = message.get("author") or "unknown"
		content = message.get("content") or ""
		lines.append(f"[{stamp}] {author}: {content}")
		for attachment in message.get("attachments") or []:
			lines.append(f"    attachment: {attachment}")
	return "\n".join(lines) + "\n"


def format_transcript_html(
	*,
	ticket: TicketRecord,
	guild_name: str,
	messages: Sequence[dict],
) -> str:
	rows = []
	for message in messages:
		stamp = html.escape(str(message.get("created_at") or ""))
		author = html.escape(str(message.get("author") or "unknown"))
		content = html.escape(str(message.get("content") or "")).replace("\n", "<br>")
		attachments = "".join(
			f'<div class="attachment">{html.escape(str(item))}</div>'
			for item in (message.get("attachments") or [])
		)
		rows.append(
			f'<article class="msg"><header><strong>{author}</strong> <time>{stamp}</time></header>'
			f"<p>{content}</p>{attachments}</article>"
		)
	body = "\n".join(rows) or "<p>No messages were captured.</p>"
	return (
		"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
		f"<title>Ticket #{ticket.id} transcript</title>"
		"<style>body{font-family:sans-serif;background:#1e1f22;color:#f2f3f5;padding:24px}"
		".msg{border-bottom:1px solid #3f4147;padding:12px 0} time{color:#b5bac1}</style>"
		"</head><body>"
		f"<h1>Ticket #{ticket.id}</h1>"
		f"<p>Guild: {html.escape(guild_name)} ({ticket.guild_id})</p>"
		f"<p>Opener: {ticket.opener_id}</p>"
		f"<p>Claimed by: {ticket.claimed_by or 'unclaimed'}</p>"
		f"{body}</body></html>"
	)
