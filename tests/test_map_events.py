"""Inert MAP download tests; fake interfaces only write local temporary files."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from blueferry.obex import map_events, transfer


class _Message:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def Get(self, destination: str, _attachment: bool, **_kwargs):
        Path(destination).write_bytes(self.payload)
        return "/transfer/test", {"Status": "complete"}


def test_bmessage_download_path_uses_private_runtime_storage(
    tmp_path, monkeypatch
) -> None:
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))

    target = map_events._mkstemp_path("blueferry_msg_", ".bmsg")
    try:
        assert target.parent == runtime_dir / "blueferry"
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    finally:
        target.unlink(missing_ok=True)


def test_bmessage_download_requires_runtime_storage(monkeypatch) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)

    with pytest.raises(RuntimeError, match="requires XDG_RUNTIME_DIR"):
        map_events._mkstemp_path("blueferry_msg_", ".bmsg")


def test_fetch_rejects_oversized_bmessage_before_parsing(tmp_path, monkeypatch) -> None:
    target = tmp_path / "message.bmsg"
    monkeypatch.setattr(map_events, "MAX_BMESSAGE_BYTES", 16)
    monkeypatch.setattr(
        map_events, "obex", lambda _path, _interface: _Message(b"x" * 17),
    )
    cancelled = []

    class _Transfer:
        def Cancel(self, *, timeout):
            assert target.exists(), "cancel before unlinking the output"
            cancelled.append(timeout)

    monkeypatch.setattr(transfer, "obex", lambda *_args: _Transfer())

    with pytest.raises(RuntimeError, match="safety limit"):
        map_events._fetch_bmessage("/message/test", target)

    assert cancelled == [2.0]
    assert not target.exists()


def test_fetch_parses_a_completed_local_fixture(tmp_path, monkeypatch) -> None:
    target = tmp_path / "message.bmsg"
    payload = (
        b"BEGIN:BMSG\r\nSTATUS:UNREAD\r\nTYPE:SMS_GSM\r\n"
        b"BEGIN:VCARD\r\nTEL:+15551234567\r\nEND:VCARD\r\n"
        b"BEGIN:MSG\r\nhello\r\nEND:MSG\r\nEND:BMSG\r\n"
    )
    monkeypatch.setattr(
        map_events, "obex", lambda _path, _interface: _Message(payload),
    )
    monkeypatch.setattr(map_events, "wait_for_transfer", lambda *_args, **_kwargs: "complete")

    parsed = map_events._fetch_bmessage("/message/test", target)

    assert parsed.sender_address == "+15551234567"
    assert parsed.body == "hello"
    assert not target.exists()


def test_fetch_honors_custom_timeout(tmp_path, monkeypatch) -> None:
    target = tmp_path / "message.bmsg"
    payload = (
        b"BEGIN:BMSG\r\nSTATUS:UNREAD\r\nTYPE:SMS_GSM\r\n"
        b"BEGIN:VCARD\r\nTEL:+15551234567\r\nEND:VCARD\r\n"
        b"BEGIN:MSG\r\nhello\r\nEND:MSG\r\nEND:BMSG\r\n"
    )
    seen = {}

    class _TimedMessage:
        def Get(self, destination: str, _attachment: bool, *, timeout: float):
            seen["get_timeout"] = timeout
            Path(destination).write_bytes(payload)
            return "/transfer/test", {"Status": "complete"}

    def fake_wait(_path, **kwargs):
        seen["wait_timeout"] = kwargs["timeout_s"]
        seen["prop_timeout"] = kwargs["property_timeout_s"]
        return "complete"

    monkeypatch.setattr(map_events, "obex", lambda *_args: _TimedMessage())
    monkeypatch.setattr(map_events, "wait_for_transfer", fake_wait)

    parsed = map_events._fetch_bmessage("/message/test", target, timeout_s=15.0)

    assert parsed.body == "hello"
    assert seen["get_timeout"] == 15.0
    assert 0.0 < seen["wait_timeout"] <= 15.0
    assert 0.0 < seen["prop_timeout"] <= 10.0
    assert not target.exists()


def test_listener_rejects_messages_from_a_session_with_the_same_prefix() -> None:
    class _Sessions:
        map = type("Session", (), {"path": "/org/bluez/obex/client/session1"})()

    submitted = []
    listener = map_events.MapEventListener(
        _Sessions(),
        lambda _event: None,
        submit_obex=lambda operation, **callbacks: submitted.append(
            (operation, callbacks)
        ),
    )

    listener._on_interfaces_added(
        "/org/bluez/obex/client/session10/message42",
        {"org.bluez.obex.Message1": {}},
    )

    assert submitted == []


def test_failed_body_fetch_does_not_persist_an_unusable_event() -> None:
    class _Sessions:
        map = type("Session", (), {"path": "/session"})()

    received = []
    listener = map_events.MapEventListener(
        _Sessions(), received.append, submit_obex=lambda *_args, **_kwargs: None,
    )
    listener._running = True

    listener._fetch_failed("message42", RuntimeError("transfer failed"))

    assert received == []


def test_phone_read_updates_persist_without_notification_and_survive_fetch_race(
    make_daemon,
):
    from types import SimpleNamespace

    from blueferry.history import append_event, read_events

    changed = []
    service = make_daemon()
    # Settle local storage as unencrypted so history needs no desktop keyring.
    assert service.storage.set_policy("plaintext", allow_prompt=False).can_write
    storage = service.storage
    append_event(
        {"kind": "sms_received", "handle": "message1", "is_read": False},
        storage=storage,
    )
    service._dbus_service = SimpleNamespace(emit_history_changed=lambda: changed.append(True))
    received = []
    listener = map_events.MapEventListener(
        SimpleNamespace(map=SimpleNamespace(path="/session1")), received.append,
        submit_obex=lambda *_a, **_k: None, on_read=service._message_read,
    )
    listener._running = True
    for interface, props, path in [
        ("org.bluez.obex.Message1", {"Read": True}, "/session10/message1"),
        ("org.bluez.obex.Transfer1", {"Read": True}, "/session1/message1"),
        ("org.bluez.obex.Message1", {"Read": False}, "/session1/message1"),
    ]:
        listener._on_message_properties(interface, props, [], path=path)
    assert changed == []
    listener._on_message_properties(
        "org.bluez.obex.Message1", {"Read": True}, [], path="/session1/message1",
    )
    assert read_events(storage=storage)[0]["is_read"] is True
    assert changed == [True]
    listener._fetched("message1", "/session1/message1", {}, SimpleNamespace(
        sender_address="+15551234567", sender_name=None, body="hello", status="UNREAD",
    ))
    assert received[0].is_read is True
    listener.stop()
    listener._on_message_properties(
        "org.bluez.obex.Message1", {"Read": True}, [], path="/session1/message1",
    )
    assert changed == [True]


def test_listener_subscribes_to_read_updates_for_its_entire_lifetime(monkeypatch):
    from types import SimpleNamespace

    subscriptions = []
    removed = []

    def subscribe(*args, **kwargs):
        subscriptions.append((args, kwargs))
        return SimpleNamespace(remove=lambda: removed.append(True))

    bus = SimpleNamespace(get_object=lambda *_a: object(), add_signal_receiver=subscribe)
    monkeypatch.setattr(map_events, "get_session_bus", lambda: bus)
    monkeypatch.setattr(map_events.dbus, "Interface", lambda *_a: SimpleNamespace(
        connect_to_signal=subscribe,
    ))
    listener = map_events.MapEventListener(
        SimpleNamespace(map_path="/map"), lambda _e: None,
        submit_obex=lambda *_a, **_k: None,
    )
    listener.start()
    assert subscriptions[1][1]["signal_name"] == "PropertiesChanged"
    assert subscriptions[1][1]["path_keyword"] == "path"
    listener.stop()
    assert removed == [True, True]


def test_listener_fetches_mns_pushes_but_not_listed_messages(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(map_events, "_mkstemp_path", lambda *_a: Path("/nonexistent"))
    submitted = []
    listener = map_events.MapEventListener(
        SimpleNamespace(map=SimpleNamespace(path="/session1")),
        lambda _event: None,
        submit_obex=lambda operation, **callbacks: submitted.append(operation),
    )

    for handle, status in [("message1", "complete"), ("message2", "notification")]:
        listener._on_interfaces_added(
            f"/session1/{handle}",
            {"org.bluez.obex.Message1": {"Status": status}},
        )

    assert len(submitted) == 1


def test_keypad_spelled_originator_is_recorded_as_alphanumeric() -> None:
    from types import SimpleNamespace

    received = []
    listener = map_events.MapEventListener(
        SimpleNamespace(map=None), received.append, submit_obex=lambda *_a, **_k: None,
    )
    listener._running = True
    for address, name in [("6262", "mbna"), ("555", "555"), ("+15551234567", "Ann")]:
        listener._fetched(address, f"/session1/{address}", {}, SimpleNamespace(
            sender_address=address, sender_name=name, body="hello", status="UNREAD",
        ))

    assert [event.sender_alphanumeric for event in received] == ["mbna", None, None]
    assert received[0].to_dict()["sender_alphanumeric"] == "mbna"


def test_alphanumeric_sender_does_not_borrow_a_short_number_contact_name() -> None:
    from types import SimpleNamespace

    received = []
    looked_up = []
    listener = map_events.MapEventListener(
        SimpleNamespace(map=None), received.append, submit_obex=lambda *_a, **_k: None,
        resolve_contact=lambda address: looked_up.append(address) or "Person",
    )
    listener._running = True
    for address, name in [("7467", "Shop"), ("+6837467", "Person")]:
        listener._fetched(address, f"/session1/{address}", {}, SimpleNamespace(
            sender_address=address, sender_name=name, body="hello", status="UNREAD",
        ))
    assert looked_up == ["+6837467"]
    assert received[0].contact_name is None
    assert received[0].display_sender != "Person"
    assert received[1].contact_name == "Person"
