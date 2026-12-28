from ext.tickets import (
	CLAIM_ID,
	CLOSE_ID,
	PANEL_OPEN_ID,
	TRANSCRIPT_ID,
	MemoryTicketStore,
	TicketSettings,
	can_manage_ticket,
	can_open_ticket,
	format_transcript_html,
	format_transcript_text,
	is_ticket_staff,
	sanitize_channel_name,
	ticket_overwrite_spec,
)
from plugins.tickets import TicketControlView, TicketPanelView


def test_ticket_settings_defaults_and_aliases():
	settings = TicketSettings.from_mapping(
		{
			"enabled": "true",
			"category_id": "11",
			"staff_role": "22,33",
			"transcript_channel": "44",
			"panel_channel": "55",
			"max_open": "2",
		}
	)
	assert settings.enabled is True
	assert settings.category_id == 11
	assert settings.staff_role_ids == (22, 33)
	assert settings.log_channel_id == 44
	assert settings.panel_channel_id == 55
	assert settings.max_open_per_user == 2
	assert TicketSettings.from_mapping({}).max_open_per_user == 1
	assert TicketSettings.from_mapping({}).enabled is False


def test_open_ticket_limit_defaults_to_one():
	store = MemoryTicketStore()
	assert can_open_ticket(store.open_count(1, 9)) is True
	store.create(1, 9, channel_id=100)
	assert store.open_count(1, 9) == 1
	assert can_open_ticket(store.open_count(1, 9), 1) is False
	assert can_open_ticket(store.open_count(1, 9), 2) is True
	store.close(1, closed_by=9)
	assert can_open_ticket(store.open_count(1, 9), 1) is True


def test_staff_and_ticket_permissions():
	assert is_ticket_staff([1, 2], [2]) is True
	assert is_ticket_staff([1], [2]) is False
	assert is_ticket_staff([], [], administrator=True) is True
	assert is_ticket_staff([], [], global_admin=True) is True

	store = MemoryTicketStore()
	ticket = store.create(1, 50, channel_id=77)
	assert can_manage_ticket(50, ticket, staff=False, action="close") is True
	assert can_manage_ticket(50, ticket, staff=False, action="claim") is False
	assert can_manage_ticket(99, ticket, staff=True, action="claim") is True
	assert can_manage_ticket(99, ticket, staff=False, action="transcript") is False
	closed = store.close(ticket.id, closed_by=50)
	assert can_manage_ticket(50, closed, staff=False, action="close") is False
	assert can_manage_ticket(50, closed, staff=True, action="transcript") is True


def test_ticket_channel_privacy_overwrites():
	specs = ticket_overwrite_spec(everyone_id=1, opener_id=2, bot_id=3, staff_role_ids=[4, 5])
	by_id = {item["id"]: item for item in specs}
	assert by_id[1]["view_channel"] is False
	assert by_id[2]["view_channel"] is True
	assert by_id[2]["send_messages"] is True
	assert by_id[3]["manage_channels"] is True
	assert by_id[4]["view_channel"] is True
	assert by_id[5]["manage_messages"] is True
	assert sanitize_channel_name("Hello World!", 12) == "ticket-hello-world-12"


def test_transcript_export_formats_history():
	store = MemoryTicketStore()
	ticket = store.create(8, 9, channel_id=10)
	messages = [
		{"created_at": "2026-01-01 00:00:00", "author": "Ada (9)", "content": "Help <please>", "attachments": ["https://cdn.example/a.png"]},
	]
	text = format_transcript_text(ticket=ticket, guild_name="Guild", messages=messages)
	html = format_transcript_html(ticket=ticket, guild_name="Guild", messages=messages)
	assert "Ticket #1" in text
	assert "Help <please>" in text
	assert "attachment: https://cdn.example/a.png" in text
	assert "Help &lt;please&gt;" in html
	assert "<please>" not in html


def test_persistent_ticket_views_have_stable_custom_ids():
	panel = TicketPanelView()
	controls = TicketControlView()
	assert panel.timeout is None
	assert controls.timeout is None
	panel_ids = {item.custom_id for item in panel.children}
	control_ids = {item.custom_id for item in controls.children}
	assert PANEL_OPEN_ID in panel_ids
	assert {CLAIM_ID, CLOSE_ID, TRANSCRIPT_ID} <= control_ids
