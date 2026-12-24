"""Inline quick-reply on 1:1 incoming message popups (KDE Plasma inline-reply)."""
from __future__ import annotations

from datetime import datetime, timezone

import blueferry.sinks.libnotify as libnotify_mod
from blueferry import config
from blueferry.events import SmsEvent
from blueferry.sinks.libnotify import LibnotifySink


class _FakeBus:
    def list_names(self) -> list[str]:
        return []

    def add_signal_receiver(self, *_args, **_kwargs):
        class _Sub:
            def remove(self) -> None:
                return None

        return _Sub()


class _FakeNotif:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self._next_id = 100

    def Notify(self, *args, **_kwargs):
        self.calls.append(args)
        self._next_id += 1
        return self._next_id

    def CloseNotification(self, *_args, **_kwargs):
        return None


def _sink(
    monkeypatch, *, inline: bool = True, replies: list[tuple] | None = None,
) -> tuple[LibnotifySink, list[tuple]]:
    monkeypatch.setattr(libnotify_mod, "get_session_bus", lambda: _FakeBus())
    recorded = replies if replies is not None else []
    sink = LibnotifySink.__new__(LibnotifySink)
    sink._notif = _FakeNotif()
    sink._pending = {}
    sink._msg_subs = {}
    sink._open_messages = {}
    sink._message_popups = {}
    sink._message_reply_targets = {}
    sink._call_notifications = {}
    sink._call_popups = {}
    sink._call_shown = {}
    sink._call_starts = {}
    sink._call_reply_texts = {}
    sink._activation_tokens = {}
    sink._open_apps = {}
    sink._click_ids = {}
    sink._dismissed_clicks = {}
    sink._ancs_actions = {}
    sink._ancs_retries = {}
    sink._ancs_popups = {}
    sink._plugin_popups = {}
    sink._notification_policy = None
    sink._contacts_only_notifications = None
    sink._contact_photo = None
    sink._on_open_message = None
    sink._on_message_reply = lambda *args: recorded.append(args)
    sink._on_call_action = None
    sink._defer_mark_read = lambda _path: None
    sink._server_actions = True
    sink._server_inline_reply = inline
    return sink, recorded


def _sms(**overrides) -> SmsEvent:
    fields = dict(
        kind="sms_received",
        handle="message1",
        sender_address="+15551234567",
        sender_phone_norm="15551234567",
        contact_name="Alice",
        body="Hey there",
        timestamp=datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc),
        is_read=False,
        message_path="/org/bluez/obex/client/session0/message1",
    )
    fields.update(overrides)
    return SmsEvent(**fields)


def test_direct_phone_message_offers_inline_reply_and_sends_text(monkeypatch) -> None:
    monkeypatch.setattr(config, "SHOW_NOTIFICATION_CONTENT", True)
    sink, recorded = _sink(monkeypatch, inline=True)

    sink.handle(_sms())

    notify = sink._notif.calls[0]
    assert list(notify[5]) == ["default", "Open conversation", "inline-reply", "Reply…"]
    assert notify[6]["x-kde-reply-placeholder-text"] == "Reply to Alice"

    sink._on_replied(101, "  On my way!  ")
    # One-shot per popup, blank and unknown ids ignored.
    sink._on_replied(101, "Duplicate")
    sink._on_replied(999, "Unknown")

    assert recorded == [
        ("+15551234567", "On my way!", "/org/bluez/obex/client/session0/message1"),
    ]


def test_direct_apple_id_email_message_offers_inline_reply(monkeypatch) -> None:
    monkeypatch.setattr(config, "SHOW_NOTIFICATION_CONTENT", True)
    sink, recorded = _sink(monkeypatch, inline=True)

    sink.handle(_sms(sender_address="alice@icloud.com", sender_phone_norm=None))
    sink._on_replied(101, "Sounds good")

    assert recorded == [
        ("alice@icloud.com", "Sounds good", "/org/bluez/obex/client/session0/message1"),
    ]


def test_inline_reply_skipped_for_groups_shortcodes_hidden_content_and_non_inline_servers(
    monkeypatch,
) -> None:
    monkeypatch.setattr(config, "SHOW_NOTIFICATION_CONTENT", True)

    group_sink, _ = _sink(monkeypatch, inline=True)
    group_sink.handle(_sms(group_key="named:Family", group_name="Family"))
    assert "inline-reply" not in list(group_sink._notif.calls[0][5])

    unnamed_group_sink, _ = _sink(monkeypatch, inline=True)
    unnamed_group_sink.handle(_sms(group_members=["Alice", "Bob"]))
    assert "inline-reply" not in list(unnamed_group_sink._notif.calls[0][5])

    shortcode_sink, _ = _sink(monkeypatch, inline=True)
    shortcode_sink.handle(_sms(sender_alphanumeric="BANKOTP"))
    assert "inline-reply" not in list(shortcode_sink._notif.calls[0][5])

    non_inline_sink, _ = _sink(monkeypatch, inline=False)
    non_inline_sink.handle(_sms())
    assert "inline-reply" not in list(non_inline_sink._notif.calls[0][5])

    monkeypatch.setattr(config, "SHOW_NOTIFICATION_CONTENT", False)
    private_sink, _ = _sink(monkeypatch, inline=True)
    private_sink.handle(_sms())
    assert "inline-reply" not in list(private_sink._notif.calls[0][5])


def test_closed_popup_drops_inline_reply_target(monkeypatch) -> None:
    monkeypatch.setattr(config, "SHOW_NOTIFICATION_CONTENT", True)
    sink, recorded = _sink(monkeypatch, inline=True)

    sink.handle(_sms())
    sink._on_closed(101, 1)
    sink._on_replied(101, "Too late")

    assert recorded == []


def test_overlong_and_failed_message_replies_show_content_free_notices(monkeypatch) -> None:
    monkeypatch.setattr(config, "SHOW_NOTIFICATION_CONTENT", True)
    sink, recorded = _sink(monkeypatch, inline=True)

    sink.handle(_sms())
    sink._on_replied(101, "x" * 1001)

    assert recorded == []
    notice = sink._notif.calls[-1]
    assert "1000" in notice[4]
    assert "+15551234567" not in notice[4]

    sink.handle_message_reply_failed(unknown_outcome=True)
    assert "Check Messages" in sink._notif.calls[-1][4]

    quiet, _ = _sink(monkeypatch, inline=True)
    quiet._notification_policy = lambda: "none"
    quiet.handle_message_reply_failed()
    assert quiet._notif.calls == []


def test_event_dispatcher_wires_on_message_reply_and_failure_notice() -> None:
    from blueferry.event_dispatcher import EventDispatcher

    captured: dict[str, object] = {}
    failed_calls: list[bool] = []

    class _FakeSink:
        name = "libnotify"

        def handle_message_reply_failed(self, *, unknown_outcome: bool = False) -> None:
            failed_calls.append(unknown_outcome)

    def _factory(**kwargs):
        captured.update(kwargs)
        return _FakeSink()

    def _reply_cb(recipient: str, text: str, path: str | None) -> None:
        return None

    dispatcher = EventDispatcher(
        contacts=object(),
        defer_mark_read=lambda _p: None,
        on_message_reply=_reply_cb,
        notification_sink_factory=_factory,
    )
    dispatcher._setup_complete = True
    assert dispatcher._ensure_libnotify_sink() is True
    assert captured["on_message_reply"] is _reply_cb

    dispatcher.message_reply_failed(unknown_outcome=True)
    assert failed_calls == [True]
