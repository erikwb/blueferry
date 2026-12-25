"""Event fan-out policy without desktop or device access."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from blueferry import event_dispatcher
from blueferry.event_dispatcher import EventDispatcher
from blueferry.events import sms_sent_event


class _Sink:
    name = "fake"

    def __init__(self) -> None:
        self.events = []

    def handle_ancs(self, event) -> None:
        self.events.append(event)


class _Service:
    def __init__(self) -> None:
        self.events = []

    def emit_history_changed(self) -> None:
        self.events.append("changed")

    def emit_open_message(self, handle: str) -> None:
        self.events.append(("open", handle))


class _Match:
    def __init__(self) -> None:
        self.removed = False

    def remove(self) -> None:
        self.removed = True


class _Bus:
    def __init__(self, *, owner: bool = False) -> None:
        self.owner = owner
        self.callback = None
        self.match = _Match()

    def add_signal_receiver(self, callback, **kwargs):
        assert kwargs == {
            "dbus_interface": "org.freedesktop.DBus",
            "signal_name": "NameOwnerChanged",
            "bus_name": "org.freedesktop.DBus",
            "arg0": "org.freedesktop.Notifications",
        }
        self.callback = callback
        return self.match

    def name_has_owner(self, name: str) -> bool:
        assert name == "org.freedesktop.Notifications"
        return self.owner

    def change_owner(self, old_owner: str, new_owner: str) -> None:
        self.owner = bool(new_owner)
        assert self.callback is not None
        self.callback("org.freedesktop.Notifications", old_owner, new_owner)


class _SqliteSink:
    name = "sqlite"

    def __init__(self, *, storage=None) -> None:
        self.storage = storage

    def handle(self, _event) -> None:
        pass


class _NotificationSink:
    name = "libnotify"

    def __init__(self) -> None:
        self.closed = False

    def handle(self, _event) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _event(body: str = "hello"):
    return SimpleNamespace(
        notification_id=42,
        device_path="/org/bluez/hci0/dev_TEST",
        app_id="com.apple.MobileSMS",
        app_name="Messages",
        title="Alice",
        subtitle="",
        body=body,
        category="Social",
        is_silent=False,
        is_preexisting=False,
        positive_action=None,
        negative_action=None,
    )


def test_repeated_ancs_event_is_delivered_once():
    event = _event()
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    sink = _Sink()
    service = _Service()
    dispatcher.sinks = [sink]
    dispatcher.set_dbus_service(service)

    dispatcher.ancs(event)
    dispatcher.ancs(event)

    assert sink.events == [event]
    assert service.events == ["changed"]


def test_modified_notification_with_same_id_is_delivered():
    previous = _event("old body")
    current = _event("new body")
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    sink = _Sink()
    dispatcher.sinks = [sink]

    dispatcher.ancs(previous)
    dispatcher.ancs(current)
    dispatcher.ancs(current)

    assert sink.events == [previous, current]


def test_reused_uid_after_session_reset_is_delivered_again():
    # iOS reuses UIDs across ANCS sessions; an identical new notification
    # must still reach history so its group correlation is not lost.
    first = _event("ok")
    second = _event("ok")
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    sink = _Sink()
    dispatcher.sinks = [sink]

    dispatcher.ancs(first)
    dispatcher.ancs(first)
    dispatcher.ancs_session_reset()
    dispatcher.ancs(second)

    assert sink.events == [first, second]


@pytest.mark.parametrize(("age_at_reset", "delay"), [
    (290, 20),  # recent at reset, older than five minutes on arrival
    (300, 1),   # exactly five minutes at reset
    (8 * 86400, 1),  # expired during an idle period without any inserts
])
def test_recent_or_expired_content_survives_reset(monkeypatch, age_at_reset, delay):
    now = 1000.0
    monkeypatch.setattr(event_dispatcher.time, "monotonic", lambda: now)
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    sink = _Sink()
    dispatcher.sinks = [sink]
    original = _event()
    dispatcher.ancs(original)
    now += age_at_reset
    dispatcher.ancs_session_reset()
    now += delay
    repeat = _event()
    repeat.notification_id = 7
    dispatcher.ancs(repeat)
    assert sink.events == [original, repeat]


def test_unflagged_replay_after_session_reset_is_suppressed(monkeypatch):
    # iOS re-delivers the Notification Center as live events when the ANCS
    # session is rebuilt, under new UIDs and without the PreExisting flag.
    clock = [1000.0]
    monkeypatch.setattr(event_dispatcher.time, "monotonic", lambda: clock[0])
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    sink = _Sink()
    dispatcher.sinks = [sink]

    original = _event("replayed body")
    dispatcher.ancs(original)

    clock[0] += 3600
    dispatcher.ancs_session_reset()
    replay = _event("replayed body")
    replay.notification_id = 7
    dispatcher.ancs(replay)

    assert sink.events == [original]

    fresh = _event("fresh body")
    fresh.notification_id = 8
    dispatcher.ancs(fresh)

    assert sink.events == [original, fresh]


def test_repeated_content_moments_after_session_reset_is_delivered(monkeypatch):
    # A new notification may repeat text delivered moments ago; only content
    # that predates the post-reset replay window counts as a replay.
    clock = [1000.0]
    monkeypatch.setattr(event_dispatcher.time, "monotonic", lambda: clock[0])
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    sink = _Sink()
    dispatcher.sinks = [sink]

    first = _event("ok")
    dispatcher.ancs(first)

    clock[0] += 5
    dispatcher.ancs_session_reset()
    second = _event("ok")
    second.notification_id = 8
    dispatcher.ancs(second)

    assert sink.events == [first, second]


def test_replay_moments_after_delivery_is_known_by_its_time(monkeypatch):
    # The iPhone announces a notification younger than 30 seconds as new again
    # when LE drops and returns. Its time tells it from a new one.
    clock = [1000.0]
    monkeypatch.setattr(event_dispatcher.time, "monotonic", lambda: clock[0])
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    sink = _Sink()
    dispatcher.sinks = [sink]

    def announce(uid, date):
        event = _event("Lunch?")
        event.notification_id, event.date = uid, date
        dispatcher.ancs(event)
        return event

    first = announce(1, "20261222T093000")
    second = announce(2, "20261222T093004")
    clock[0] += 5
    dispatcher.ancs_session_reset()
    announce(1, "20261222T093000")
    announce(2, "20261222T093004")
    repeated = announce(3, "20261222T093009")

    assert sink.events == [first, second, repeated]


def test_replay_window_expires(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(event_dispatcher.time, "monotonic", lambda: clock[0])
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    sink = _Sink()
    dispatcher.sinks = [sink]

    original = _event("replayed body")
    dispatcher.ancs(original)

    clock[0] += 3600
    dispatcher.ancs_session_reset()
    clock[0] += event_dispatcher._ANCS_REPLAY_WINDOW_SECONDS + 1
    later = _event("replayed body")
    later.notification_id = 9
    dispatcher.ancs(later)

    assert sink.events == [original, later]


def test_system_notification_only_reaches_explicit_ephemeral_sink():
    event = _event()
    event.app_id = "com.example.App"
    durable = _Sink()
    ephemeral = _Sink()
    ephemeral.accepts_system_ancs = True
    service = _Service()
    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
    )
    dispatcher.sinks = [durable, ephemeral]
    dispatcher.set_dbus_service(service)

    dispatcher.ancs(event)

    assert durable.events == []
    assert ephemeral.events == [event]
    assert service.events == []


def test_only_an_incoming_map_message_verifies_message_notifications():
    verified = []
    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        on_incoming_message=lambda: verified.append(True),
    )

    dispatcher.message(sms_sent_event("+15551234567", "sent"))
    dispatcher.message(SimpleNamespace(kind="sms_received", handle="received"))

    assert verified == [True]


def test_notification_action_routes_to_one_client_even_without_backend_service(monkeypatch):
    opened = []
    monkeypatch.setattr(
        event_dispatcher, "request_message_activation",
        lambda handle, token: opened.append((handle, token)),
    )
    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
    )
    service = _Service()
    dispatcher._open_message("message-opaque-42", "focus-token")

    assert service.events == []
    assert opened == [("message-opaque-42", "focus-token")]


def test_notification_click_rule_is_handed_to_the_launcher_helper(monkeypatch):
    from blueferry.notification_open_map import OpenTarget

    launched = []
    monkeypatch.setattr(
        event_dispatcher, "request_open_target",
        lambda target, token: launched.append((target, token)),
    )
    monkeypatch.setattr(event_dispatcher, "SqliteSink", _SqliteSink)
    received = {}

    def create_sink(**kwargs):
        received.update(kwargs)
        return _NotificationSink()

    def rule(app_id):
        return OpenTarget("url", "https://web.whatsapp.com") if app_id == "net.whatsapp.WhatsApp" else None

    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        notification_open_target=rule,
        notification_sink_factory=create_sink,
        session_bus=_Bus(owner=True),
    )
    dispatcher.setup()

    assert received["open_target"] is rule
    received["on_open_target"](rule("net.whatsapp.WhatsApp"), "focus-token")
    assert launched == [(OpenTarget("url", "https://web.whatsapp.com"), "focus-token")]


def test_shell_notification_clicks_reach_only_the_libnotify_sink(monkeypatch):
    monkeypatch.setattr(event_dispatcher, "SqliteSink", _SqliteSink)
    clicks = []

    class _ClickableSink(_NotificationSink):
        def open_click(self, click_id, token):
            clicks.append((click_id, token))
            return True

    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        notification_sink_factory=lambda **_kwargs: _ClickableSink(),
        session_bus=_Bus(owner=True),
    )
    assert dispatcher.open_notification_click("abc", "tok") is False
    dispatcher.setup()

    assert dispatcher.open_notification_click("abc", "tok") is True
    assert clicks == [("abc", "tok")]


def test_libnotify_is_added_when_notification_server_appears(monkeypatch):
    monkeypatch.setattr(event_dispatcher, "SqliteSink", _SqliteSink)
    bus = _Bus()
    attempts = []

    def create_sink(**_kwargs):
        # Install the owner watch before the fallible construction so the
        # server cannot appear in an unobserved gap.
        assert bus.callback is not None
        assert _kwargs["contacts_only_notifications"]() is True
        attempts.append(bus.owner)
        if not bus.owner:
            raise RuntimeError("notification server is not ready")
        return _NotificationSink()

    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        contacts_only_notifications=lambda: True,
        notification_sink_factory=create_sink,
        session_bus=bus,
    )

    dispatcher.setup()
    assert dispatcher.names == ["sqlite"]

    bus.change_owner("", ":1.42")

    assert attempts == [False, True]
    assert dispatcher.names == ["sqlite", "libnotify"]


def test_owned_but_not_ready_notification_server_is_retried(monkeypatch):
    monkeypatch.setattr(event_dispatcher, "SqliteSink", _SqliteSink)
    bus = _Bus(owner=True)
    scheduled = []
    attempts = []

    def create_sink(**_kwargs):
        attempts.append(True)
        if len(attempts) < 3:
            raise RuntimeError("object has not been exported yet")
        return _NotificationSink()

    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        notification_sink_factory=create_sink,
        session_bus=bus,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or len(scheduled),
        cancel=lambda _timer: None,
    )

    dispatcher.setup()
    assert dispatcher.names == ["sqlite"]
    assert scheduled[-1][0] == event_dispatcher._LIBNOTIFY_RETRY_SECONDS

    scheduled[-1][1]()
    assert dispatcher.names == ["sqlite"]
    scheduled[-1][1]()

    assert len(attempts) == 3
    assert dispatcher.names == ["sqlite", "libnotify"]


def test_notification_owner_replacement_rebuilds_sink(monkeypatch):
    monkeypatch.setattr(event_dispatcher, "SqliteSink", _SqliteSink)
    bus = _Bus(owner=True)
    sinks = []

    def create_sink(**_kwargs):
        sink = _NotificationSink()
        sinks.append(sink)
        return sink

    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        notification_sink_factory=create_sink,
        session_bus=bus,
    )
    dispatcher.setup()

    bus.change_owner(":1.42", ":1.84")

    assert len(sinks) == 2
    assert sinks[0].closed is True
    assert sinks[1].closed is False
    assert dispatcher.names == ["sqlite", "libnotify"]


def test_dispatcher_stop_removes_owner_watch_and_retry(monkeypatch):
    monkeypatch.setattr(event_dispatcher, "SqliteSink", _SqliteSink)
    bus = _Bus(owner=True)
    cancelled = []

    def unavailable_sink(**_kwargs):
        raise RuntimeError("not ready")

    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        notification_sink_factory=unavailable_sink,
        session_bus=bus,
        schedule=lambda _delay, _callback: 9,
        cancel=cancelled.append,
    )
    dispatcher.setup()

    dispatcher.stop()

    assert bus.match.removed is True
    assert cancelled == [9]


def test_ancs_action_callback_and_removal_reach_the_notification_sink(monkeypatch):
    monkeypatch.setattr(event_dispatcher, "SqliteSink", _SqliteSink)
    bus = _Bus(owner=True)
    received = {}
    closed = []

    class _ActionSink(_NotificationSink):
        def close_ancs_notification(self, uid):
            closed.append(uid)

        def close_all_ancs_notifications(self):
            closed.append("all")

    def create_sink(**kwargs):
        received.update(kwargs)
        return _ActionSink()

    def perform(_uid, _positive, _done):
        return True

    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        perform_ancs_action=perform,
        notification_sink_factory=create_sink,
        session_bus=bus,
    )
    dispatcher.setup()

    dispatcher.ancs_removed(42)
    dispatcher.ancs_actions_reset()

    assert received["on_ancs_action"] is perform
    assert closed == [42, "all"]


def test_ancs_actions_default_to_disabled_in_the_sink_factory(monkeypatch):
    monkeypatch.setattr(event_dispatcher, "SqliteSink", _SqliteSink)
    received = {}

    def create_sink(**kwargs):
        received.update(kwargs)
        return _NotificationSink()

    dispatcher = EventDispatcher(
        object(),
        defer_mark_read=lambda _path: None,
        notification_sink_factory=create_sink,
        session_bus=_Bus(owner=True),
    )
    dispatcher.setup()
    dispatcher.ancs_removed(42)  # sinks without the hooks are skipped
    dispatcher.ancs_actions_reset()

    assert received["on_ancs_action"] is None


def test_mirrored_removal_and_session_reset_reach_popup_sinks() -> None:
    calls = []
    good = SimpleNamespace(
        name="popups",
        close_removed_ancs_popup=lambda uid: calls.append(("close", uid)),
        forget_ancs_popups=lambda: calls.append(("forget",)),
    )

    def broken(*_args):
        raise RuntimeError("sink broke")

    bad = SimpleNamespace(
        name="bad", close_removed_ancs_popup=broken, forget_ancs_popups=broken,
    )
    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    dispatcher.sinks = [bad, SimpleNamespace(name="plain"), good]
    dispatcher.ancs_mirror_removed(42)
    dispatcher.ancs_session_reset()
    assert calls == [("close", 42), ("forget",)]


def test_a_message_already_in_history_still_notifies_without_a_new_row():
    class Named:
        def __init__(self, name):
            self.name = name
            self.handled = []

        def handle(self, event):
            self.handled.append(event)

    dispatcher = EventDispatcher(object(), defer_mark_read=lambda _path: None)
    history, popups = Named("sqlite"), Named("libnotify")
    service = _Service()
    dispatcher.sinks = [history, popups]
    dispatcher.set_dbus_service(service)
    event = SimpleNamespace(kind="sms_received", handle="message1")

    dispatcher.message(event, persist=False)

    assert history.handled == []
    assert popups.handled == [event]
    assert service.events == ["changed"]
