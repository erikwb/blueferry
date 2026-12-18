"""Bearer supervision tests; no Bluetooth or D-Bus access is permitted."""

from __future__ import annotations

import logging

import dbus
import pytest

from blueferry import bearer_supervisor
from blueferry.bearer_supervisor import BearerSupervisor


def test_connects_classic_before_le(caplog) -> None:
    state = {"bredr": False, "le": False}
    connections = []
    scheduled = []
    caplog.set_level(logging.DEBUG, logger="blueferry.bearer_supervisor")

    def connect(kind, on_success, _on_error):
        connections.append(kind)
        on_success()

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()
    assert connections == ["bredr"]

    state["bredr"] = True
    scheduled[0][1]()
    assert connections == ["bredr"]
    assert scheduled[1][0] == 3

    scheduled[1][1]()
    assert connections == ["bredr", "le"]

    state["le"] = True
    scheduled[0][1]()
    assert supervisor.snapshot() == {
        "bredr": True,
        "le": True,
        "last_le_error": "",
        "last_le_error_message": "",
        "le_bond_suspect": False,
        "le_flap_count": 0,
        "last_le_disconnect_reason": "",
    }
    assert "probing iPhone BR/EDR and LE bearer state" in caplog.text
    assert "iPhone BREDR bearer state: disconnected" in caplog.text
    assert "iPhone BREDR bearer state: connected" in caplog.text
    assert "iPhone LE bearer state: connected" in caplog.text


def test_snapshot_includes_the_last_le_connect_error() -> None:
    import dbus

    state = {"bredr": True, "le": False}

    def connect(kind, on_success, on_error):
        if kind == "le":
            on_error(
                dbus.exceptions.DBusException(
                    "le-connection-abort-by-local",
                    name="org.bluez.Error.Failed",
                )
            )
            return
        on_success()

    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    scheduled[0][1]()
    assert supervisor.snapshot() == {
        "bredr": True,
        "le": False,
        "last_le_error": "org.bluez.Error.Failed",
        "last_le_error_message": "connection-aborted",
        "le_bond_suspect": False,
        "le_flap_count": 0,
        "last_le_disconnect_reason": "",
    }


def test_snapshot_does_not_expose_device_paths_from_bluez_errors() -> None:
    supervisor = BearerSupervisor(
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF",
        read_connected=lambda _kind: False,
        connect=lambda *_args: None,
    )
    supervisor._last_errors["le"] = (
        "org.bluez.Error.Failed",
        "failure at /org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF",
    )

    snapshot = supervisor.snapshot()

    assert snapshot["last_le_error"] == "org.bluez.Error.Failed"
    assert snapshot["last_le_error_message"] == "connection-failed"
    assert "dev_AA" not in str(snapshot)


def test_le_is_not_connected_if_classic_drops_during_settling() -> None:
    state = {"bredr": True, "le": False}
    connections = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, _on_error: (
            connections.append(kind),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()
    assert scheduled[0][0] == 3

    state["bredr"] = False
    scheduled[0][1]()

    assert connections == ["bredr"]
    assert "le" not in connections


def test_le_can_be_held_until_classic_profile_attempt_finishes() -> None:
    state = {"bredr": True, "le": False}
    connections = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=state.get,
        connect=lambda kind, on_success, _on_error: (
            connections.append(kind),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()
    assert connections == []
    assert [delay for delay, _callback in scheduled] == [5]

    supervisor.enable_le()
    assert [delay for delay, _callback in scheduled] == [5, 3]
    scheduled[-1][1]()
    assert connections == ["le"]


def test_enabling_le_hands_preference_back_before_any_le_dial() -> None:
    state = {"bredr": True, "le": False}
    calls = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=state.get,
        prefer=lambda kind: calls.append(("prefer", kind)),
        connect=lambda kind, on_success, _on_error: (
            calls.append(("connect", kind)),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()
    supervisor.enable_le()

    assert calls == [("prefer", "le")]
    scheduled[-1][1]()
    assert calls == [("prefer", "le"), ("connect", "le")]


def test_le_can_be_held_again_during_a_later_profile_reconnect() -> None:
    state = {"bredr": True, "le": False}
    connections = []
    scheduled = []
    cancelled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, _on_error: (
            connections.append(kind),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=cancelled.append,
    )

    supervisor.start()
    assert scheduled[0][0] == bearer_supervisor.CLASSIC_SETTLE_SECONDS

    supervisor.hold_le()
    assert cancelled == [7]
    scheduled[0][1]()
    assert connections == []

    supervisor.enable_le()
    assert scheduled[-1][0] == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    scheduled[-1][1]()
    assert connections == ["le"]


def test_hold_cancels_in_flight_le_once_but_keeps_a_late_connection() -> None:
    state = {"bredr": True, "le": False}
    connect_callbacks = []
    disconnect_callbacks = []
    observed = []
    preferences = []
    scheduled = []

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, _on_error: connect_callbacks.append(
            (kind, on_success)
        ),
        disconnect=lambda kind, on_success, on_error: disconnect_callbacks.append(
            (kind, on_success, on_error)
        ),
        prefer=preferences.append,
        on_le_state=observed.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    settle = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    )
    health_check = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.POLL_SECONDS
    )
    settle()
    assert [kind for kind, _callback in connect_callbacks] == ["le"]

    supervisor.hold_le()
    assert [kind for kind, _success, _error in disconnect_callbacks] == ["le"]

    # BlueZ reports that the best-effort cancellation found no live link, but
    # the original asynchronous Connect subsequently wins the race. Keep and
    # publish that observed link instead of issuing a second Disconnect.
    disconnect_callbacks[0][2](RuntimeError("not connected"))
    connect_callbacks[0][1]()
    state["le"] = True
    health_check()

    assert [kind for kind, _success, _error in disconnect_callbacks] == ["le"]
    assert observed == [False, True]

    supervisor.enable_le()
    assert preferences == []
    assert [kind for kind, _callback in connect_callbacks] == ["le"]


def test_untyped_classic_connect_restores_le_preference_before_le_dial() -> None:
    state = {"bredr": False, "le": False}
    calls = []
    scheduled = []
    now = 0.0
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        prefer=lambda kind: calls.append(("prefer", kind)),
        connect=lambda kind, on_success, _on_error: (
            calls.append(("connect", kind)),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )

    supervisor.start()
    assert calls == [
        ("prefer", "bredr"),
        ("connect", "bredr"),
        ("prefer", "le"),
    ]

    state["bredr"] = True
    scheduled[0][1]()
    scheduled[1][1]()
    assert calls == [
        ("prefer", "bredr"),
        ("connect", "bredr"),
        ("prefer", "le"),
        ("connect", "le"),
    ]

    # Hold the link past the dwell window so it counts as a real session and
    # its earlier penalty is forgiven. This tick issues no new calls.
    now = bearer_supervisor.STABLE_CONNECTION_SECONDS + 1.0
    scheduled[0][1]()
    assert supervisor._failures["bredr"] == 0
    assert supervisor._next_attempt["bredr"] == 0.0

    # A later out-of-range cycle repeats the handoff instead of leaving the
    # idle preference on BR/EDR after its untyped bootstrap.
    state["bredr"] = False
    scheduled[0][1]()
    assert calls[-3:] == [
        ("prefer", "bredr"),
        ("connect", "bredr"),
        ("prefer", "le"),
    ]


def test_enabling_le_waits_for_an_outstanding_classic_connect() -> None:
    state = {"bredr": False, "le": False}
    calls = []
    connect_callbacks = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=state.get,
        prefer=lambda kind: calls.append(("prefer", kind)),
        connect=lambda kind, on_success, _on_error: (
            calls.append(("connect", kind)),
            connect_callbacks.append(on_success),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()
    supervisor.enable_le()

    assert calls == [("prefer", "bredr"), ("connect", "bredr")]
    state["bredr"] = True
    supervisor.poke()
    assert [delay for delay, _callback in scheduled] == [
        bearer_supervisor.POLL_SECONDS
    ]

    connect_callbacks[0]()
    assert calls == [
        ("prefer", "bredr"),
        ("connect", "bredr"),
        ("prefer", "le"),
    ]

    supervisor.poke()
    assert [delay for delay, _callback in scheduled] == [
        bearer_supervisor.POLL_SECONDS,
        bearer_supervisor.CLASSIC_SETTLE_SECONDS,
    ]


def test_inbound_le_retargets_an_outstanding_untyped_classic_connect() -> None:
    state = {"bredr": False, "le": False}
    calls = []
    preferences = []
    observed = []
    supervisor = None

    def connect(kind, on_success, on_error):
        assert supervisor is not None
        calls.append(
            (
                kind,
                supervisor._connect_targeted[kind],
                on_success,
                on_error,
            )
        )

    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=state.get,
        connect=connect,
        prefer=preferences.append,
        on_le_state=observed.append,
        schedule=lambda _delay, _callback: 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()

    assert [(kind, targeted) for kind, targeted, *_callbacks in calls] == [
        ("bredr", False)
    ]
    assert preferences == ["bredr"]

    state["le"] = True
    supervisor.poke()

    assert observed == [False, True]
    assert [(kind, targeted) for kind, targeted, *_callbacks in calls] == [
        ("bredr", False),
        ("bredr", True),
    ]
    assert preferences == ["bredr"]
    assert supervisor._failures["bredr"] == 0
    assert supervisor._next_attempt["bredr"] == 0.0

    # The obsolete Device1.Connect callback cannot settle or delay the new
    # Bearer.BREDR1.Connect request.
    calls[0][2]()
    assert "bredr" in supervisor._connecting
    assert supervisor._failures["bredr"] == 0
    assert supervisor._next_attempt["bredr"] == 0.0


def test_untyped_classic_already_connected_rechecks_bearers_before_success() -> None:
    import dbus

    state = {"bredr": False, "le": False}
    calls = []
    preferences = []
    supervisor = None

    def connect(kind, on_success, on_error):
        assert supervisor is not None
        calls.append(
            (
                kind,
                supervisor._connect_targeted[kind],
                on_success,
                on_error,
            )
        )

    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=state.get,
        connect=connect,
        prefer=preferences.append,
        schedule=lambda _delay, _callback: 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()

    state["le"] = True
    calls[0][3](
        dbus.exceptions.DBusException(
            "Already connected",
            name="org.bluez.Error.AlreadyConnected",
        )
    )

    assert [(kind, targeted) for kind, targeted, *_callbacks in calls] == [
        ("bredr", False),
        ("bredr", True),
    ]
    assert preferences == ["bredr"]
    assert supervisor.bredr_connected is False
    assert supervisor.le_connected is True
    assert supervisor._failures["bredr"] == 0
    assert supervisor._next_attempt["bredr"] == 0.0


def test_le_settle_retries_failed_preference_handoff_without_blocking_dial() -> None:
    state = {"bredr": True, "le": False}
    calls = []
    scheduled = []

    def prefer(kind):
        calls.append(("prefer", kind))
        raise RuntimeError("temporary D-Bus failure")

    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=state.get,
        prefer=prefer,
        connect=lambda kind, _on_success, _on_error: calls.append(
            ("connect", kind)
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()
    supervisor.enable_le()
    settle = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    )
    settle()

    assert calls == [
        ("prefer", "le"),
        ("prefer", "le"),
        ("prefer", "le"),
        ("connect", "le"),
    ]
    assert supervisor._le_preference_restore_pending is True


def test_live_le_dials_classic_without_rewriting_preference() -> None:
    calls = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=lambda kind: {"bredr": False, "le": True}[kind],
        prefer=lambda kind: calls.append(("prefer", kind)),
        connect=lambda kind, *_args: calls.append(("connect", kind)),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()
    scheduled[0][1]()

    assert calls == [("connect", "bredr")]


def test_unknown_le_state_delays_classic_fallback_after_le_is_enabled() -> None:
    calls = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=lambda kind: {"bredr": False, "le": None}[kind],
        prefer=lambda kind: calls.append(("prefer", kind)),
        connect=lambda kind, *_args: calls.append(("connect", kind)),
        schedule=lambda _delay, _callback: 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()

    assert calls == []


def test_initial_profile_gate_allows_classic_with_no_le_interface() -> None:
    calls = []
    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=lambda kind: {"bredr": False, "le": None}[kind],
        prefer=lambda kind: calls.append(("prefer", kind)),
        connect=lambda kind, *_args: calls.append(("connect", kind)),
        schedule=lambda _delay, _callback: 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()

    assert calls == [("prefer", "bredr"), ("connect", "bredr")]


def test_bluez_preference_selects_requested_bearer(monkeypatch) -> None:
    calls = []

    class Properties:
        @staticmethod
        def Get(interface, name, *, signature, timeout):
            calls.append(("get", interface, name, timeout))
            return "bredr"

        @staticmethod
        def Set(interface, name, value, *, signature, timeout):
            calls.append((interface, name, str(value), timeout))

    class Bus:
        @staticmethod
        def get_object(service, path, *, introspect):
            assert introspect is False
            calls.append((service, path))
            return object()

    monkeypatch.setattr(bearer_supervisor, "get_system_bus", Bus)
    monkeypatch.setattr(
        bearer_supervisor.dbus,
        "Interface",
        lambda _object, interface: calls.append(("interface", interface)) or Properties(),
    )
    supervisor = BearerSupervisor("/device")

    supervisor._prefer_bluez("le")

    assert calls == [
        ("org.bluez", "/device"),
        ("interface", "org.freedesktop.DBus.Properties"),
        ("get", "org.bluez.Device1", "PreferredBearer", 5.0),
        ("org.bluez.Device1", "PreferredBearer", "le", 5.0),
    ]


def test_bluez_targets_classic_bearer_when_le_is_live(monkeypatch) -> None:
    calls = []

    class Bearer:
        @staticmethod
        def Connect(**kwargs):
            calls.append(("connect", kwargs["timeout"]))

    class Bus:
        @staticmethod
        def get_object(service, path, *, introspect):
            assert introspect is False
            calls.append((service, path))
            return object()

    monkeypatch.setattr(bearer_supervisor, "get_system_bus", Bus)
    monkeypatch.setattr(
        bearer_supervisor.dbus,
        "Interface",
        lambda _object, interface: calls.append(("interface", interface)) or Bearer(),
    )
    supervisor = BearerSupervisor("/device")
    supervisor._states["le"] = True

    supervisor._connect_bluez("bredr", lambda: None, lambda _error: None)

    assert calls == [
        ("org.bluez", "/device"),
        ("interface", "org.bluez.Bearer.BREDR1"),
        ("connect", 45.0),
    ]


def test_bluez_reads_classic_bearer_instead_of_aggregate_device_state(
    monkeypatch,
) -> None:
    calls = []

    class Properties:
        @staticmethod
        def Get(interface, name, *, timeout):
            calls.append((interface, name, timeout))
            if interface == "org.bluez.Bearer.BREDR1":
                return False
            if interface == "org.bluez.Device1":
                return True
            raise AssertionError(interface)

    class Bus:
        @staticmethod
        def get_object(service, path, *, introspect):
            assert introspect is False
            calls.append((service, path))
            return object()

    monkeypatch.setattr(bearer_supervisor, "get_system_bus", Bus)
    monkeypatch.setattr(
        bearer_supervisor.dbus,
        "Interface",
        lambda _object, interface: calls.append(("interface", interface))
        or Properties(),
    )

    connected = BearerSupervisor("/device")._read_bluez_connected("bredr")

    assert connected is False
    assert ("org.bluez.Device1", "Connected", 5.0) not in calls


def test_bluez_falls_back_when_classic_bearer_is_marker_only(monkeypatch) -> None:
    calls = []

    class Properties:
        @staticmethod
        def Get(interface, name, *, timeout):
            calls.append((interface, name, timeout))
            if interface == "org.bluez.Bearer.BREDR1":
                raise bearer_supervisor.dbus.exceptions.DBusException(
                    "No such property 'Connected'",
                    name="org.freedesktop.DBus.Error.UnknownProperty",
                )
            return True

    class Bus:
        @staticmethod
        def get_object(_service, _path, *, introspect):
            assert introspect is False
            return object()

    monkeypatch.setattr(bearer_supervisor, "get_system_bus", Bus)
    monkeypatch.setattr(
        bearer_supervisor.dbus,
        "Interface",
        lambda _object, _interface: Properties(),
    )

    connected = BearerSupervisor("/device")._read_bluez_connected("bredr")

    assert connected is True
    assert calls == [
        ("org.bluez.Bearer.BREDR1", "Connected", 5.0),
        ("org.bluez.Device1", "Connected", 5.0),
    ]


def test_bluez_preference_ignores_a_missing_preferred_bearer_property(monkeypatch) -> None:
    class Properties:
        @staticmethod
        def Get(_interface, _name, *, signature, timeout):
            raise bearer_supervisor.dbus.exceptions.DBusException(
                "No such property 'PreferredBearer'",
                name="org.bluez.Error.InvalidArguments",
            )

        @staticmethod
        def Set(_interface, _name, _value, *, signature, timeout):
            raise bearer_supervisor.dbus.exceptions.DBusException(
                "No such property 'PreferredBearer'",
                name="org.bluez.Error.InvalidArguments",
            )

    class Bus:
        @staticmethod
        def get_object(_service, _path, *, introspect):
            assert introspect is False
            return object()

    monkeypatch.setattr(bearer_supervisor, "get_system_bus", Bus)
    monkeypatch.setattr(
        bearer_supervisor.dbus,
        "Interface",
        lambda _object, _interface: Properties(),
    )

    BearerSupervisor("/device")._prefer_bluez("bredr")


def test_bluez_preference_skips_set_when_already_selected(monkeypatch) -> None:
    calls = []

    class Properties:
        @staticmethod
        def Get(_interface, _name, *, signature, timeout):
            calls.append("get")
            return "le"

        @staticmethod
        def Set(_interface, _name, _value, *, signature, timeout):
            calls.append("set")

    class Bus:
        @staticmethod
        def get_object(_service, _path, *, introspect):
            assert introspect is False
            return object()

    monkeypatch.setattr(bearer_supervisor, "get_system_bus", Bus)
    monkeypatch.setattr(
        bearer_supervisor.dbus,
        "Interface",
        lambda _object, _interface: Properties(),
    )

    BearerSupervisor("/device")._prefer_bluez("le")

    assert calls == ["get"]


def test_failed_connection_is_retried_after_backoff() -> None:
    attempts = []
    scheduled = []
    now = 0.0

    def connect(kind, _on_success, on_error):
        attempts.append(kind)
        on_error(RuntimeError("not ready"))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=lambda _kind: False,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )

    supervisor.start()
    assert attempts == ["bredr"]

    # A rejecting phone must not be hammered on every five-second poll.
    scheduled[0][1]()
    assert attempts == ["bredr"]

    now = 11.0
    scheduled[0][1]()
    assert attempts == ["bredr", "bredr"]

    # The second failure pushes the next attempt out further (20s), and the
    # delay stops growing at the configured ceiling.
    now = 21.0
    scheduled[0][1]()
    assert attempts == ["bredr", "bredr"]
    now = 32.0
    scheduled[0][1]()
    assert attempts == ["bredr", "bredr", "bredr"]


def test_accepted_connection_request_waits_for_observed_state_change() -> None:
    attempts = []
    scheduled = []
    now = 0.0

    supervisor = BearerSupervisor(
        "/device",
        read_connected=lambda _kind: False,
        connect=lambda kind, on_success, _on_error: (
            attempts.append(kind),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()
    assert attempts == ["bredr"]

    scheduled[0][1]()
    assert attempts == ["bredr"]

    now = 11.0
    scheduled[0][1]()
    assert attempts == ["bredr", "bredr"]


def test_backoff_resets_once_the_bearer_connects() -> None:
    state = {"bredr": False, "le": False}
    attempts = []
    scheduled = []
    now = 0.0

    def connect(kind, _on_success, on_error):
        attempts.append(kind)
        on_error(RuntimeError("not ready"))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer_id: None,
        clock=lambda: now,
    )

    supervisor.start()
    assert attempts == ["bredr"]

    # Leave a penalty that would still be blocking at the drop instant unless
    # the held link actually forgave it (the original 10s quiet window expires
    # during a 15s dwell).
    supervisor._failures["bredr"] = 6
    supervisor._next_attempt["bredr"] = 300.0

    now = 1.0
    state["bredr"] = True
    scheduled[0][1]()
    now = 1.0 + bearer_supervisor.STABLE_CONNECTION_SECONDS
    scheduled[0][1]()
    assert supervisor._failures["bredr"] == 0
    assert supervisor._next_attempt["bredr"] == 0.0
    state["bredr"] = False
    scheduled[0][1]()

    assert attempts == ["bredr", "bredr"]


def test_returning_le_link_retries_classic_without_rewriting_preference() -> None:
    state = {"bredr": False, "le": False}
    attempts = []
    preferences = []
    scheduled = []
    now = 0.0

    def connect(kind, _on_success, on_error):
        attempts.append(kind)
        on_error(RuntimeError("phone absent"))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        prefer=preferences.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()
    assert attempts == ["bredr"]

    # The old retry is ten seconds away. A brief LE appearance must not clear
    # that penalty; a held LE link does. The targeted Classic retry must not
    # change PreferredBearer underneath the working ANCS link.
    state["le"] = True
    scheduled[0][1]()
    assert attempts == ["bredr"]
    assert supervisor._failures["bredr"] == 1

    now = bearer_supervisor.STABLE_CONNECTION_SECONDS
    scheduled[0][1]()

    assert attempts == ["bredr", "bredr"]
    assert preferences == ["bredr"]


def test_live_le_keeps_targeted_classic_fallback_bounded() -> None:
    state = {"bredr": False, "le": True}
    attempts = []
    scheduled = []
    now = 0.0

    def connect(kind, _on_success, on_error):
        attempts.append(kind)
        on_error(RuntimeError("not now"))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()

    for instant in (10.0, 30.0, 60.0, 90.0):
        now = instant
        scheduled[0][1]()

    assert attempts == ["bredr"] * 5
    assert supervisor._next_attempt["bredr"] == 120.0


def test_le_dial_pauses_solicitation_until_async_reply() -> None:
    state = {"bredr": True, "le": False}
    connect_callbacks = []
    dial_states = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, on_error: connect_callbacks.append(
            (kind, on_success, on_error)
        ),
        on_le_dial=dial_states.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()

    scheduled[0][1]()
    assert [item[0] for item in connect_callbacks] == ["le"]
    assert dial_states == [True]

    connect_callbacks[0][1]()
    assert dial_states == [True, False]


def test_le_dial_restores_solicitation_after_failure() -> None:
    state = {"bredr": True, "le": False}
    connect_callbacks = []
    dial_states = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, on_error: connect_callbacks.append(
            (kind, on_success, on_error)
        ),
        on_le_dial=dial_states.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()

    scheduled[0][1]()
    connect_callbacks[0][2](RuntimeError("no route"))

    assert dial_states == [True, False]


@pytest.mark.parametrize("error_name", ["org.bluez.Error.InProgress", "org.bluez.Error.Failed"])
def test_le_in_progress_keeps_solicitation_paused_until_connected(error_name) -> None:
    import dbus

    state = {"bredr": True, "le": False}
    connect_callbacks = []
    dial_states = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, on_error: connect_callbacks.append(
            (kind, on_success, on_error)
        ),
        on_le_dial=dial_states.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    settle = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    )
    health_check = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.POLL_SECONDS
    )

    settle()
    connect_callbacks[0][2](
        dbus.exceptions.DBusException(
            "Operation already in progress",
            name=error_name,
        )
    )

    assert dial_states == [True]
    assert "le" in supervisor._connecting
    assert supervisor._le_dial_spent is True

    # Connected=false is expected while BlueZ still owns the operation. The
    # ordinary five-second health poll must not reopen solicitation.
    health_check()
    assert dial_states == [True]
    assert "le" in supervisor._connecting

    state["le"] = True
    health_check()

    assert dial_states == [True, False]
    assert "le" not in supervisor._connecting


@pytest.mark.parametrize("error_name", ["org.bluez.Error.InProgress", "org.bluez.Error.Failed"])
def test_le_in_progress_times_out_to_solicitation_without_another_dial(error_name) -> None:
    import dbus

    state = {"bredr": True, "le": False}
    connect_callbacks = []
    dial_states = []
    scheduled = []
    now = 0.0
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, on_error: connect_callbacks.append(
            (kind, on_success, on_error)
        ),
        on_le_dial=dial_states.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()
    settle = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    )
    health_check = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.POLL_SECONDS
    )

    settle()
    connect_callbacks[0][2](
        dbus.exceptions.DBusException(
            "Operation already in progress",
            name=error_name,
        )
    )
    health_check()

    assert dial_states == [True]
    assert "le" in supervisor._connecting
    assert supervisor._le_dial_spent is True

    now = bearer_supervisor.CONNECT_TIMEOUT_SECONDS - 1
    health_check()
    assert dial_states == [True]
    assert "le" in supervisor._connecting

    now = bearer_supervisor.CONNECT_TIMEOUT_SECONDS
    health_check()
    assert dial_states == [True, False]
    assert "le" not in supervisor._connecting
    assert supervisor._le_dial_spent is True
    assert supervisor._failures["le"] == 1

    now = 600.0
    health_check()
    assert [item[0] for item in connect_callbacks] == ["le"]
    assert dial_states == [True, False]


@pytest.mark.parametrize("error_name", ["org.bluez.Error.InProgress", "org.bluez.Error.Failed"])
def test_classic_in_progress_times_out_with_exponential_backoff(error_name) -> None:
    import dbus

    state = {"bredr": False, "le": False}
    connect_callbacks = []
    scheduled = []
    now = 0.0
    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=state.get,
        connect=lambda kind, on_success, on_error: connect_callbacks.append(
            (kind, on_success, on_error)
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()
    health_check = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.POLL_SECONDS
    )
    connect_callbacks[0][2](
        dbus.exceptions.DBusException(
            "Operation already in progress",
            name=error_name,
        )
    )

    health_check()
    assert "bredr" in supervisor._connecting

    now = bearer_supervisor.CONNECT_TIMEOUT_SECONDS
    health_check()
    assert "bredr" not in supervisor._connecting
    assert supervisor._failures["bredr"] == 1
    assert supervisor._next_attempt["bredr"] == 55.0
    assert [item[0] for item in connect_callbacks] == ["bredr"]

    now = 54.0
    health_check()
    assert [item[0] for item in connect_callbacks] == ["bredr"]

    now = 55.0
    health_check()
    assert [item[0] for item in connect_callbacks] == ["bredr", "bredr"]


def test_le_already_connected_restores_solicitation_immediately() -> None:
    import dbus

    connect_callbacks = []
    dial_states = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=lambda kind: {"bredr": True, "le": False}[kind],
        connect=lambda kind, on_success, on_error: connect_callbacks.append(
            (kind, on_success, on_error)
        ),
        on_le_dial=dial_states.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    scheduled[0][1]()

    connect_callbacks[0][2](
        dbus.exceptions.DBusException(
            "Already connected",
            name="org.bluez.Error.AlreadyConnected",
        )
    )

    assert dial_states == [True, False]
    assert "le" not in supervisor._connecting
    assert supervisor._le_dial_spent is True


def test_le_outbound_dial_is_spent_once_then_solicitation_takes_over() -> None:
    state = {"bredr": True, "le": False}
    connections = []
    scheduled = []
    now = 0.0

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, _on_error: (
            connections.append(kind),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()
    settle = scheduled[0][1]
    health_check = scheduled[1][1]

    settle()
    assert connections == ["le"]

    # Even after the old exponential delay has elapsed, a missing LE bearer
    # does not spend another outbound dial.  The ANCS solicitation remains the
    # durable reconnect mechanism.
    now = 600.0
    health_check()
    assert connections == ["le"]


def test_real_le_disconnect_refunds_one_outbound_dial() -> None:
    state = {"bredr": True, "le": False}
    connections = []
    scheduled = []
    now = 0.0

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        clock=lambda: now,
        connect=lambda kind, on_success, _on_error: (
            connections.append(kind),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    initial_settle = scheduled[0][1]
    health_check = scheduled[1][1]
    initial_settle()
    assert connections == ["le"]

    state["le"] = True
    health_check()
    state["le"] = False
    health_check()
    settle = next(
        callback
        for delay, callback in reversed(scheduled)
        if delay == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    )
    settle()

    assert connections == ["le"]
    now = 30.0
    health_check()
    scheduled[-1][1]()
    assert connections == ["le", "le"]

    # The lifecycle event grants exactly one attempt. A phone that remains
    # absent is still left to solicitation instead of being dialled forever.
    health_check()
    assert connections == ["le", "le"]


def test_classic_return_refunds_le_dial_spent_while_phone_was_absent() -> None:
    state = {"bredr": True, "le": True}
    le_connections = []
    scheduled = []
    now = 0.0

    def connect(kind, on_success, _on_error):
        if kind == "le":
            le_connections.append(kind)
        on_success()

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        clock=lambda: now,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    health_check = scheduled[0][1]

    state["le"] = False
    health_check()
    first_settle = next(
        callback
        for delay, callback in reversed(scheduled)
        if delay == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    )
    first_settle()
    assert le_connections == ["le"]

    state["bredr"] = False
    health_check()
    state["bredr"] = True
    health_check()
    return_settle = next(
        callback
        for delay, callback in reversed(scheduled)
        if delay == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    )
    return_settle()

    assert le_connections == ["le"]
    now = 30.0
    health_check()
    scheduled[-1][1]()
    assert le_connections == ["le", "le"]


def test_le_outbound_dial_retries_when_solicitation_is_unavailable() -> None:
    state = {"bredr": True, "le": False}
    connections = []
    scheduled = []
    now = 0.0

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, _on_error: (
            connections.append(kind),
            on_success(),
        ),
        inbound_le_primed=lambda: False,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()
    settle = scheduled[0][1]
    health_check = scheduled[1][1]

    settle()
    assert connections == ["le"]

    # If BlueZ cannot keep the solicitation advertisement registered, retain
    # the ordinary bounded outbound fallback instead of stranding ANCS.
    now = 30.0
    health_check()
    scheduled[-1][1]()
    assert connections == ["le", "le"]


def test_ancs_transport_reset_refunds_one_le_dial() -> None:
    state = {"bredr": True, "le": False}
    connections = []
    disconnects = []
    scheduled = []
    now = 0.0

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        clock=lambda: now,
        connect=lambda kind, on_success, _on_error: (
            connections.append(kind),
            on_success(),
        ),
        disconnect=lambda kind, on_success, _on_error: (
            disconnects.append(kind),
            on_success(),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    scheduled[0][1]()
    assert connections == ["le"]

    state["le"] = True
    scheduled[1][1]()
    supervisor.recover_le_transport()
    assert disconnects == []  # The preceding dial still owns the cooldown.
    now = 30.0
    supervisor.recover_le_transport()
    assert disconnects == ["le"]

    state["le"] = False
    scheduled[1][1]()
    next_settle = next(
        callback
        for delay, callback in reversed(scheduled)
        if delay == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    )
    next_settle()

    assert connections == ["le"]
    now = 90.0
    scheduled[1][1]()
    scheduled[-1][1]()
    assert connections == ["le", "le"]


def test_le_observer_receives_only_lifecycle_transitions() -> None:
    state = {"bredr": True, "le": True}
    observed = []
    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda *_args: None,
        on_le_state=observed.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )

    supervisor.start()
    assert supervisor.le_state is True
    assert observed == [True]

    # A stale true must not make ANCS resubscribe after a failed GATT request.
    scheduled[0][1]()
    assert observed == [True]

    state["le"] = False
    scheduled[0][1]()
    assert supervisor.le_state is False
    assert observed[-1] is False


def test_le_signals_preserve_a_disconnect_and_return_between_polls() -> None:
    state = {"bredr": True, "le": True}
    observed = []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, connect=lambda *_args: None,
        on_le_state=observed.append,
        schedule=lambda *_args: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    for connected in (False, True, True):
        state["le"] = connected
        supervisor._on_le_properties_changed(
            "org.bluez.Bearer.LE1", {"Connected": connected}, [],
        )
    assert observed == [True, False, True]
    supervisor.poke()
    assert observed == [True, False, True]


def test_disconnected_signal_retires_le_even_without_a_property_signal() -> None:
    observed = []
    supervisor = BearerSupervisor(
        "/device", read_connected=lambda _kind: True, connect=lambda *_args: None,
        on_le_state=observed.append,
        schedule=lambda *_args: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    supervisor._on_le_disconnected_signal("org.bluez.Reason.Timeout", "")
    assert observed == [True, False]
    supervisor._on_le_properties_changed(
        "org.bluez.Bearer.LE1", {"Connected": False}, [],
    )
    assert observed == [True, False]


def test_le_signal_defers_presence_status_until_both_bearers_are_sampled() -> None:
    state = {"bredr": True, "le": True}
    observed = []
    statuses = []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, connect=lambda *_args: None,
        on_le_state=observed.append,
        on_status=lambda: statuses.append((supervisor.bredr_state, supervisor.le_state)),
        schedule=lambda *_args: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    for connected in (False, True):
        state["le"] = connected
        supervisor._on_le_properties_changed(
            "org.bluez.Bearer.LE1", {"Connected": connected}, [],
        )
    assert observed == [True, False, True]
    assert statuses == [(True, True)]
    # Even when the latest state is unchanged, consumers receive the next
    # complete observation. They never act on stale Classic presence in the
    # middle of a burst of LE signals.
    supervisor.poke()
    assert statuses == [(True, True), (True, True)]
    supervisor.poke()
    assert len(statuses) == 2


def test_gatt_transport_failure_cycles_le_once_before_reconnecting() -> None:
    state = {"bredr": True, "le": True}
    disconnects = []
    disconnect_callbacks = []
    connections = []
    observed = []
    scheduled = []
    now = 0.0

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda kind, on_success, _on_error: (
            connections.append(kind),
            on_success(),
        ),
        disconnect=lambda kind, on_success, _on_error: (
            disconnects.append(kind),
            disconnect_callbacks.append(on_success),
        ),
        on_le_state=observed.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()

    supervisor.recover_le_transport()
    supervisor.recover_le_transport()
    assert disconnects == ["le"]

    state["le"] = False
    disconnect_callbacks[0]()
    scheduled[0][1]()
    assert disconnects == ["le"]
    assert observed == [True, False]
    # The recovery budget spaces the next LE operation by 30 s; a settle
    # timer armed now could only find it refused.
    assert all(
        delay != bearer_supervisor.CLASSIC_SETTLE_SECONDS for delay, _ in scheduled
    )
    assert connections == []
    now = 30.0
    scheduled[0][1]()
    assert scheduled[-1][0] == bearer_supervisor.CLASSIC_SETTLE_SECONDS
    scheduled[-1][1]()
    assert connections == ["le"]


def test_gatt_transport_reset_preserves_a_reconnect_between_polls() -> None:
    state = {"bredr": True, "le": True}
    disconnects = []
    observed = []
    scheduled = []

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda *_args: None,
        disconnect=lambda kind, on_success, _on_error: (
            disconnects.append(kind),
            on_success(),
        ),
        on_le_state=observed.append,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer_id: None,
    )
    supervisor.start()

    # The iPhone can reconnect before the five-second health poll. The
    # successful reset reply must still publish the generation boundary so
    # ANCS can discard its blocked transport and rebuild on the live bearer.
    supervisor.recover_le_transport()
    supervisor.recover_le_transport()
    assert disconnects == ["le"]
    assert observed == [True, False]

    health_check = next(
        callback
        for delay, callback in scheduled
        if delay == bearer_supervisor.POLL_SECONDS
    )
    health_check()

    assert observed == [True, False, True]
    assert disconnects == ["le"]
    assert supervisor._le_reset_pending is False


@pytest.mark.parametrize("failed_reply", [False, True])
@pytest.mark.parametrize("poll_while_down", [False, True])
def test_late_reset_reply_preserves_a_reconnect_already_reported_by_signals(
    failed_reply, poll_while_down,
) -> None:
    state = {"bredr": True, "le": True}
    observed = []
    replies = []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, connect=lambda *_args: None,
        disconnect=lambda _kind, success, error: replies.append(
            (lambda: error(RuntimeError("not connected"))) if failed_reply else success,
        ),
        on_le_state=observed.append,
        schedule=lambda *_args: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    supervisor.recover_le_transport()
    for connected in (False, True):
        state["le"] = connected
        supervisor._on_le_properties_changed(
            "org.bluez.Bearer.LE1", {"Connected": connected}, [],
        )
        if not connected and poll_while_down:
            supervisor._tick()
    assert observed == [True, False, True]
    settle_before_reply = supervisor._le_settle_id
    replies.pop()()
    assert observed == [True, False, True]
    assert supervisor.le_connected
    assert not supervisor._le_reset_pending
    assert supervisor._le_settle_id == settle_before_reply


def test_gatt_transport_recovery_waits_for_profile_gate_to_reopen() -> None:
    state = {"bredr": True, "le": True}
    disconnects = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        disconnect=lambda kind, on_success, _on_error: (
            disconnects.append(kind),
            on_success(),
        ),
        schedule=lambda _delay, _callback: 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()

    supervisor.hold_le()
    supervisor.recover_le_transport()
    assert disconnects == []

    supervisor.enable_le()
    assert disconnects == ["le"]


def test_bluez_restart_accepts_new_le_link_while_profile_gate_is_closed() -> None:
    state = {"bredr": True, "le": True}
    connections = []
    disconnects = []
    observed = []
    preferences = []
    now = 0.0
    supervisor = None

    def connect(kind, _on_success, on_error):
        assert supervisor is not None
        connections.append((kind, supervisor._connect_targeted[kind], on_error))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        disconnect=lambda kind, _on_success, _on_error: disconnects.append(kind),
        prefer=preferences.append,
        on_le_state=observed.append,
        schedule=lambda _delay, _callback: 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()
    supervisor.hold_le()
    state["bredr"] = False

    supervisor.reset_after_bluez_restart()

    assert disconnects == []
    assert [(kind, targeted) for kind, targeted, _error in connections] == [
        ("bredr", True)
    ]
    assert preferences == []
    assert observed == [True, None, True]
    assert supervisor.le_connected is True

    # A transient read failure is published normally; no teardown or untyped
    # Classic fallback is introduced while the targeted request is in flight.
    state["le"] = None
    supervisor.poke()
    assert preferences == []
    assert disconnects == []
    assert observed == [True, None, True, None]

    supervisor._failures["bredr"] = 9
    connections[0][2](RuntimeError("not now"))
    assert supervisor._next_attempt["bredr"] == (
        bearer_supervisor.LE_CONNECTED_CLASSIC_BACKOFF_CAP_SECONDS
    )

    now = bearer_supervisor.LE_CONNECTED_CLASSIC_BACKOFF_CAP_SECONDS
    supervisor.poke()
    assert [(kind, targeted) for kind, targeted, _error in connections] == [
        ("bredr", True),
        ("bredr", True),
    ]
    assert preferences == []


def test_inbound_le_during_hold_resets_and_caps_classic_backoff() -> None:
    state = {"bredr": True, "le": False}
    connect_callbacks = []
    scheduled = []
    now = 0.0
    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=state.get,
        connect=lambda kind, _on_success, on_error: connect_callbacks.append(
            (kind, on_error)
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
        clock=lambda: now,
    )
    supervisor.start()
    supervisor._failures["bredr"] = 6
    supervisor._next_attempt["bredr"] = 300.0

    state.update(bredr=False, le=True)
    scheduled[0][1]()

    assert supervisor.le_connected is True
    assert supervisor._failures["bredr"] == 6
    assert supervisor._next_attempt["bredr"] == 300.0
    assert connect_callbacks == []

    now = bearer_supervisor.STABLE_CONNECTION_SECONDS
    scheduled[0][1]()

    assert supervisor._failures["bredr"] == 0
    assert supervisor._next_attempt["bredr"] == 0.0
    assert [kind for kind, _on_error in connect_callbacks] == ["bredr"]

    supervisor._failures["bredr"] = 9
    connect_callbacks[0][1](RuntimeError("not now"))
    assert supervisor._next_attempt["bredr"] == (
        now + bearer_supervisor.LE_CONNECTED_CLASSIC_BACKOFF_CAP_SECONDS
    )


def test_bluez_restart_discards_callbacks_from_the_previous_owner() -> None:
    callbacks = []
    statuses = []
    observed = []

    def connect(_kind, on_success, on_error):
        callbacks.append((on_success, on_error))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=lambda _kind: False,
        connect=connect,
        on_status=lambda: statuses.append(True),
        on_le_state=observed.append,
        schedule=lambda _delay, _callback: 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    assert len(callbacks) == 1

    supervisor.reset_after_bluez_restart()
    callbacks[0][1](RuntimeError("stale failure"))

    assert supervisor.snapshot()["last_le_error"] == ""
    assert observed[-1] is False
    assert statuses


def test_stop_cancels_health_check() -> None:
    cancelled = []
    supervisor = BearerSupervisor(
        "/device",
        read_connected=lambda _kind: None,
        connect=lambda *_args: None,
        schedule=lambda _delay, _callback: 7,
        cancel=cancelled.append,
    )

    supervisor.start()
    supervisor.stop()

    assert cancelled == [7]


def test_flapping_bearer_does_not_clear_backoff() -> None:
    """A phone that connects then drops at once must not pin the retry delay.

    Connected=true is observed on every poll, not just on genuine transitions,
    so clearing the failure counter on each observation let a flapping device
    reset the backoff before it could ever grow. The retry interval stayed
    pinned at POLL_SECONDS * 2**1 (10s) forever.
    """
    state = {"bredr": False, "le": False}
    attempts = []
    scheduled = []
    now = 0.0

    def connect(kind, _on_success, on_error):
        attempts.append(kind)
        on_error(RuntimeError("not ready"))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer_id: None,
        clock=lambda: now,
    )

    supervisor.start()
    assert attempts == ["bredr"]

    # The bearer appears and drops again well inside the dwell window.
    now = 1.0
    state["bredr"] = True
    scheduled[0][1]()
    now = 2.0
    state["bredr"] = False
    scheduled[0][1]()

    # The 10s penalty earned by the first failure must still be in force.
    assert attempts == ["bredr"]

    # ...and once it genuinely expires, the retry proceeds as normal.
    now = 11.0
    scheduled[0][1]()
    assert attempts == ["bredr", "bredr"]


def test_backoff_grows_across_repeated_flaps() -> None:
    """Repeated connect/drop cycles must escalate the retry delay.

    Reproduces an observed field failure: a phone whose bearer flapped
    continuously kept every retry pinned at ten seconds -- POLL_SECONDS * 2**1
    -- because each Connected=true observation zeroed the failure counter
    before it could ever grow past one. The five-minute ceiling was therefore
    unreachable and the phone was re-dialled every ten seconds indefinitely.
    """
    state = {"bredr": False, "le": False}
    attempts = []
    scheduled = []
    now = 0.0

    def connect(_kind, _on_success, on_error):
        attempts.append(now)
        on_error(RuntimeError("not ready"))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer_id: None,
        clock=lambda: now,
    )

    def flap(at: float) -> None:
        """A bearer that appears and drops again inside the dwell window."""
        nonlocal now
        now = at
        state["bredr"] = True
        scheduled[0][1]()
        now = at + 1.0
        state["bredr"] = False
        scheduled[0][1]()

    supervisor.start()
    assert attempts == [0.0]

    # First failure earns a 10s penalty; a flap must not forgive it.
    flap(1.0)
    now = 11.0
    scheduled[0][1]()
    assert attempts == [0.0, 11.0]

    # The second failure escalates to 20s. Another flap must not reset that
    # either -- under the old behaviour the delay collapsed back to 10s here.
    flap(12.0)
    now = 25.0
    scheduled[0][1]()
    assert attempts == [0.0, 11.0]

    now = 32.0
    scheduled[0][1]()
    assert attempts == [0.0, 11.0, 32.0]


def test_unavailable_connected_read_does_not_restart_dwell() -> None:
    """A None Connected read must not restart the 15s timer.

    _read() maps D-Bus errors to None, and only a concrete False is a
    disconnect. Restarting the dwell on blips would keep a live session from
    ever forgiving its penalty.
    """
    state: dict[str, bool | None] = {"bredr": False, "le": False}
    scheduled = []
    now = 0.0

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=lambda _kind, _on_success, on_error: on_error(RuntimeError("not ready")),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer_id: None,
        clock=lambda: now,
    )
    supervisor.start()
    supervisor._failures["bredr"] = 6
    supervisor._next_attempt["bredr"] = 300.0

    now = 1.0
    state["bredr"] = True
    scheduled[0][1]()
    now = 2.0
    state["bredr"] = None
    scheduled[0][1]()
    now = 1.0 + bearer_supervisor.STABLE_CONNECTION_SECONDS
    state["bredr"] = True
    scheduled[0][1]()

    assert supervisor._failures["bredr"] == 0
    assert supervisor._next_attempt["bredr"] == 0.0


def test_brief_le_link_does_not_clear_classic_backoff() -> None:
    """An LE blip is not evidence the phone is stably in range for Classic."""
    state = {"bredr": False, "le": False}
    attempts = []
    scheduled = []
    now = 0.0

    def connect(kind, _on_success, on_error):
        attempts.append(kind)
        on_error(RuntimeError("not ready"))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer_id: None,
        clock=lambda: now,
    )
    supervisor.start()
    assert attempts == ["bredr"]
    supervisor._failures["bredr"] = 6
    supervisor._next_attempt["bredr"] = 300.0

    now = 1.0
    state["le"] = True
    scheduled[0][1]()
    now = 2.0
    state["le"] = False
    scheduled[0][1]()

    assert attempts == ["bredr"]
    assert supervisor._failures["bredr"] == 6
    assert supervisor._next_attempt["bredr"] == 300.0


def test_stable_le_clears_classic_backoff_once() -> None:
    """A held LE link forgives Classic absence backoff once, not every poll."""
    state = {"bredr": False, "le": False}
    attempts = []
    scheduled = []
    now = 0.0

    def connect(kind, _on_success, on_error):
        attempts.append((kind, now))
        on_error(RuntimeError("not ready"))

    supervisor = BearerSupervisor(
        "/device",
        read_connected=state.get,
        connect=connect,
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer_id: None,
        clock=lambda: now,
    )
    supervisor.start()
    supervisor._failures["bredr"] = 6
    supervisor._next_attempt["bredr"] = 300.0

    now = 1.0
    state["le"] = True
    scheduled[0][1]()
    assert attempts == [("bredr", 0.0)]
    assert supervisor._failures["bredr"] == 6

    retry_at = 1.0 + bearer_supervisor.STABLE_CONNECTION_SECONDS
    now = retry_at
    scheduled[0][1]()
    assert supervisor._failures["bredr"] == 1
    assert attempts == [("bredr", 0.0), ("bredr", retry_at)]
    quiet_until = supervisor._next_attempt["bredr"]
    assert quiet_until > retry_at

    now = retry_at + 1.0
    scheduled[0][1]()
    assert attempts == [("bredr", 0.0), ("bredr", retry_at)]

    now = quiet_until
    scheduled[0][1]()
    assert attempts == [("bredr", 0.0), ("bredr", retry_at), ("bredr", quiet_until)]


def _legacy_bluez(monkeypatch, device: dict) -> list:
    """Fake a bluetoothd without bearer interfaces, as before BlueZ 5.84."""
    calls = []

    class Properties:
        @staticmethod
        def Get(interface, name, *, timeout):
            calls.append((interface, name))
            if interface != "org.bluez.Device1":
                raise bearer_supervisor.dbus.exceptions.DBusException(
                    f"No such interface '{interface}'",
                    name="org.freedesktop.DBus.Error.InvalidArgs",
                )
            value = device[name]
            if isinstance(value, Exception):
                raise value
            return value

    class Bus:
        @staticmethod
        def get_object(_service, _path, *, introspect):
            assert introspect is False
            return object()

    monkeypatch.setattr(bearer_supervisor, "get_system_bus", Bus)
    monkeypatch.setattr(
        bearer_supervisor.dbus, "Interface", lambda _object, _interface: Properties(),
    )
    return calls


def _legacy_supervisor(**overrides):
    scheduled, connections, disconnections, observed = [], [], [], []
    supervisor = BearerSupervisor(
        "/device",
        connect=lambda kind, on_success, _on_error: connections.append(kind),
        disconnect=lambda kind, *_callbacks: disconnections.append(kind),
        on_le_state=lambda value: observed.append(
            (value, supervisor.legacy_connected)
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        **overrides,
    )
    # Exercise legacy decoding directly; asynchronous transport has its own tests.
    supervisor._read_connected = supervisor._read_bluez_connected
    return supervisor, scheduled, connections, disconnections, observed


def test_missing_bearer_api_reads_the_aggregate_device_state(monkeypatch) -> None:
    device = {"Connected": False, "ServicesResolved": False}
    _legacy_bluez(monkeypatch, device)
    supervisor, scheduled, connections, _disconnections, observed = _legacy_supervisor()

    supervisor.start()

    # Aggregate false rules LE out.
    assert supervisor.le_state is False and not supervisor.legacy_connected
    assert observed == [(False, False)]

    device["Connected"] = True
    scheduled[0][1]()

    # Aggregate true may be Classic alone: LE is unknown, not connected.
    assert supervisor.le_state is None and supervisor.legacy_connected
    assert supervisor.snapshot()["le"] is False
    assert observed[-1] == (None, True)
    # Classic is left as before: unknown, and opened by the OBEX profiles.
    # An untyped Device1.Connect could make this BlueZ dial LE instead.
    assert not supervisor.bredr_connected and connections == []


def test_missing_bearer_api_is_published_when_le_was_already_unknown(
    monkeypatch,
) -> None:
    _legacy_bluez(monkeypatch, {"Connected": True, "ServicesResolved": True})
    supervisor, _scheduled, connections, _disconnections, observed = _legacy_supervisor()

    supervisor.start()

    # Unknown to unknown is not a bearer transition, but ANCS must still
    # learn that it may probe GATT over the aggregate connection.
    assert observed == [(None, True)]
    assert connections == []


def test_missing_bearer_api_never_dials_or_resets_le(monkeypatch) -> None:
    _legacy_bluez(monkeypatch, {"Connected": True, "ServicesResolved": True})
    supervisor, scheduled, connections, disconnections, _observed = _legacy_supervisor()
    supervisor.start()
    supervisor.enable_le()

    supervisor.recover_le_transport()
    supervisor.recover_le_transport(allow_disconnected=True)
    for _delay, callback in list(scheduled):
        callback()

    assert connections == [] and disconnections == []
    assert not supervisor.busy


def test_aggregate_changes_are_republished_while_le_stays_unknown(
    monkeypatch,
) -> None:
    device = {"Connected": True, "ServicesResolved": True}
    _legacy_bluez(monkeypatch, device)
    supervisor, scheduled, _connections, _disconnections, observed = _legacy_supervisor()
    supervisor.start()
    assert observed == [(None, True)]

    scheduled[0][1]()
    assert observed == [(None, True)]  # Nothing changed: no repeat.

    # BlueZ clears ServicesResolved when either bearer drops.
    device["ServicesResolved"] = False
    scheduled[0][1]()
    assert observed == [(None, True), (None, True)]


def test_failed_aggregate_read_keeps_the_last_legacy_observation(
    monkeypatch,
) -> None:
    device = {"Connected": True, "ServicesResolved": True}
    _legacy_bluez(monkeypatch, device)
    supervisor, scheduled, _connections, _disconnections, observed = _legacy_supervisor()
    supervisor.start()

    device["Connected"] = bearer_supervisor.dbus.exceptions.DBusException(
        "timed out", name="org.freedesktop.DBus.Error.NoReply",
    )
    scheduled[0][1]()

    # One slow reply must not make ANCS tear down a working subscription.
    assert supervisor.legacy_connected
    assert observed == [(None, True)]


def test_bluez_restart_rechecks_for_the_le_bearer_api(monkeypatch) -> None:
    _legacy_bluez(monkeypatch, {"Connected": True, "ServicesResolved": True})
    supervisor, _scheduled, _connections, _disconnections, observed = _legacy_supervisor()
    supervisor.start()
    assert supervisor.legacy_connected

    class Properties:
        @staticmethod
        def Get(interface, name, *, timeout):
            return interface != "org.bluez.Bearer.LE1"

    monkeypatch.setattr(
        bearer_supervisor.dbus, "Interface", lambda _object, _interface: Properties(),
    )
    supervisor.reset_after_bluez_restart()

    assert not supervisor.legacy_connected
    assert supervisor.le_state is False
    assert observed[-1] == (False, False)


def test_bearer_interface_without_properties_is_not_treated_as_legacy(
    monkeypatch,
) -> None:
    # BlueZ 5.84 and later without -E: the interface exists but is empty.
    class Properties:
        @staticmethod
        def Get(interface, name, *, timeout):
            if interface == "org.bluez.Device1":
                return True
            raise bearer_supervisor.dbus.exceptions.DBusException(
                f"No such property '{name}'",
                name="org.freedesktop.DBus.Error.InvalidArgs",
            )

    class Bus:
        @staticmethod
        def get_object(_service, _path, *, introspect):
            assert introspect is False
            return object()

    monkeypatch.setattr(bearer_supervisor, "get_system_bus", Bus)
    monkeypatch.setattr(
        bearer_supervisor.dbus, "Interface", lambda _object, _interface: Properties(),
    )
    supervisor, _scheduled, _connections, _disconnections, observed = _legacy_supervisor()

    supervisor.start()

    assert supervisor.le_state is None and not supervisor.legacy_connected
    assert observed == []


def test_flapping_cannot_refund_the_shared_dial_and_reset_budget():
    state = {"bredr": True, "le": True}
    now = 0.0
    calls = []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, clock=lambda: now,
        connect=lambda kind, success, _error: (calls.append(("connect", kind)), success()),
        disconnect=lambda kind, success, _error: (calls.append(("disconnect", kind)), success()),
        schedule=lambda _delay, _callback: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    # Both callers (ANCS's short recovery and the longer recovery watchdog)
    # converge here; neither can get a separate allowance.
    for now in range(600):  # noqa: B007 - read through the injected clock
        state["le"] = True
        supervisor.poke()
        supervisor.recover_le_transport()
        supervisor.recover_le_transport(allow_disconnected=True)
        state["le"] = False
        supervisor.poke()
        supervisor._request_connect("le")
    assert len(calls) == 4
    now = 600
    supervisor._request_connect("le")
    assert len(calls) == 5


def test_a_reset_refused_by_the_budget_runs_once_it_allows():
    state = {"bredr": True, "le": True}
    now = 0.0
    disconnects = []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, clock=lambda: now,
        connect=lambda _kind, success, _error: success(),
        disconnect=lambda kind, success, _error: (disconnects.append(kind), success()),
        schedule=lambda _delay, _callback: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    supervisor.recover_le_transport()
    assert disconnects == ["le"]
    now = 10.0
    supervisor.poke()
    # ANCS asks once more on the replacement link, inside the cooldown.
    supervisor.recover_le_transport()
    supervisor.poke()
    assert disconnects == ["le"]
    now = 30.0
    supervisor.poke()
    assert disconnects == ["le", "le"]

    # A refused request belongs to its link and does not outlive it.
    now = 40.0
    supervisor.poke()
    supervisor.recover_le_transport()
    state["le"] = False
    supervisor.poke()
    state["le"] = True
    now = 1000.0
    supervisor.poke()
    assert disconnects == ["le", "le"]


def test_a_postponed_reset_that_ran_answers_the_next_refused_request():
    state = {"bredr": True, "le": True}
    now = 0.0
    disconnects = []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, clock=lambda: now,
        connect=lambda _kind, success, _error: success(),
        disconnect=lambda kind, success, _error: (disconnects.append(kind), success()),
        schedule=lambda _delay, _callback: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    supervisor.recover_le_transport()
    now = 10.0
    supervisor.poke()
    # The adapter watchdog asks during the cooldown; the poll runs it later.
    assert not supervisor.recover_le_transport(allow_disconnected=True, since=5.0)
    now = 30.0
    supervisor.poke()
    assert disconnects == ["le", "le"]
    now = 40.0
    assert supervisor.recover_le_transport(allow_disconnected=True, since=5.0)
    now = 1000.0
    supervisor.poke()
    assert disconnects == ["le", "le"]


def test_a_postponed_reset_waits_for_its_disconnect_reply():
    state = {"bredr": True, "le": True}
    now = 0.0
    replies, published = [], []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, clock=lambda: now,
        on_le_state=published.append,
        connect=lambda _kind, success, _error: success(),
        disconnect=lambda _kind, success, _error: replies.append(success),
        schedule=lambda _delay, _callback: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    supervisor.recover_le_transport()
    replies.pop()()
    state["le"] = False
    now = 10.0
    supervisor.poke()
    supervisor.recover_le_transport(allow_disconnected=True)
    now = 30.0
    supervisor.poke()
    assert len(replies) == 1
    # The phone is back before the reply; the reply still ends that link.
    state["le"] = True
    supervisor.poke()
    published.clear()
    replies.pop()()
    assert published == [False]


def test_a_profile_reset_retires_a_postponed_le_reset():
    state = {"bredr": True, "le": True}
    now = 0.0
    disconnects, scheduled = [], []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, clock=lambda: now,
        connect=lambda _kind, success, _error: success(),
        disconnect=lambda kind, success, _error: (disconnects.append(kind), success()),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer: None,
    )
    supervisor.start()
    supervisor.recover_le_transport()
    now = 10.0
    supervisor.poke()
    supervisor.recover_le_transport()
    assert supervisor.reset_profiles() == "started"
    # The phone is back on both bearers before any poll saw LE go down.
    scheduled[-1][1]()
    now = 1000.0
    supervisor.poke()
    assert disconnects == ["le", "device"]


def test_transport_reset_waits_for_pending_connect_to_finish():
    state = {"bredr": True, "le": False}
    now = 0.0
    connects, disconnects = [], []
    supervisor = BearerSupervisor(
        "/device", read_connected=state.get, clock=lambda: now,
        connect=lambda _kind, success, _error: connects.append(success),
        disconnect=lambda _kind, success, _error: disconnects.append(success),
        schedule=lambda _delay, _callback: 7, cancel=lambda _timer: None,
    )
    supervisor.start()
    supervisor._request_connect("le")
    now = 30
    state["le"] = True
    supervisor.poke()
    supervisor.recover_le_transport()
    assert not disconnects
    connects[0]()
    supervisor.poke()
    assert len(disconnects) == 1
    supervisor.recover_le_transport()
    assert len(disconnects) == 1


@pytest.mark.parametrize("reject_valid_set", [False, True])
def test_preference_write_uses_variant_on_the_wire_and_surfaces_method_errors(monkeypatch, reject_valid_set):
    import dbus
    from dbus.lowlevel import MethodCallMessage
    from dbus.proxies import ProxyObject

    class Bus:
        def __init__(self):
            self.preference = "bredr"
            self.signatures = []

        def activate_name_owner(self, _name):
            return ":1.42"

        def get_object(self, name, path, **kwargs):
            return ProxyObject(self, name, path, **kwargs)

        def call_blocking(self, name, path, interface, method, signature, args, **kwargs):
            message = MethodCallMessage(name, path, interface, method)
            message.append(*args, **({"signature": signature} if signature else {}))
            wire_signature = str(message.get_signature())
            self.signatures.append((method, wire_signature))
            if wire_signature != {"Get": "ss", "Set": "ssv"}[method] or (method == "Set" and reject_valid_set):
                raise dbus.exceptions.DBusException("No matching method", name="org.freedesktop.DBus.Error.UnknownMethod")
            if method == "Get":
                return self.preference
            self.preference = str(message.get_args_list()[2])

    bus = Bus()
    monkeypatch.setattr(bearer_supervisor, "get_system_bus", lambda: bus)
    supervisor = BearerSupervisor("/device")
    if reject_valid_set:
        with pytest.raises(dbus.exceptions.DBusException):
            supervisor._prefer_bluez("le")
        assert bus.preference == "bredr"
    else:
        supervisor._prefer_bluez("le")
        assert bus.preference == "le"
    assert bus.signatures == [("Get", "ss"), ("Set", "ssv")]


# ---- reconnect damping ------------------------------------------------------


def _damped(state, attempts, now_ref, watchers, *, le_enabled=False):
    def connect(kind, _on_success, on_error):
        attempts.append((kind, now_ref[0]))
        on_error(RuntimeError("page timeout"))

    scheduled = []
    supervisor = BearerSupervisor(
        "/device",
        le_enabled=le_enabled,
        read_connected=state.get,
        connect=connect,
        watch_le=lambda on_disc, on_props: watchers.update(le=on_props) or (lambda: None),
        watch_bredr=lambda on_disc: watchers.update(bredr=on_disc) or (lambda: None),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _timer_id: None,
        clock=lambda: now_ref[0],
    )
    supervisor.start()
    supervisor.scheduled = scheduled
    return supervisor, scheduled[0][1]


def test_absent_phone_rests_after_repeated_classic_failures() -> None:
    state = {"bredr": False, "le": False}
    attempts: list = []
    now = [0.0]
    supervisor, tick = _damped(state, attempts, now, {})
    # 10s, 20s, then the third failure parks Classic at the ten-minute probe.
    for instant in (10.0, 30.0):
        now[0] = instant
        tick()
    assert [at for _kind, at in attempts] == [0.0, 10.0, 30.0]
    assert supervisor.reconnect_snapshot()["paused"] is True
    for instant in (100.0, 300.0, 600.0, 629.0):
        now[0] = instant
        tick()
    assert len(attempts) == 3
    now[0] = 630.0
    tick()
    assert len(attempts) == 4
    supervisor.stop()


def test_discovery_sighting_ends_resting_and_keeps_counting() -> None:
    state = {"bredr": False, "le": False}
    attempts: list = []
    now = [0.0]
    watchers: dict = {}
    supervisor, tick = _damped(state, attempts, now, watchers)
    for instant in (10.0, 30.0):
        now[0] = instant
        tick()
    assert supervisor.reconnect_snapshot()["paused"] is True
    now[0] = 40.0
    watchers["le"]("org.bluez.Device1", {"RSSI": -60}, [])
    assert supervisor.reconnect_snapshot()["paused"] is False
    tick()
    assert attempts[-1] == ("bredr", 40.0)
    # Nearby but refusing: exponential, not parked, because the sighting is fresh.
    assert supervisor.reconnect_snapshot()["paused"] is False
    assert supervisor._next_attempt["bredr"] == 40.0 + 80
    supervisor.stop()


def test_remote_close_is_not_paged_back_until_the_phone_returns() -> None:
    state = {"bredr": True, "le": False}
    attempts: list = []
    now = [0.0]
    watchers: dict = {}
    supervisor, tick = _damped(state, attempts, now, watchers, le_enabled=True)
    assert attempts == []
    # The iPhone's user switches Bluetooth off.
    watchers["bredr"]("org.bluez.Reason.Remote", "")
    state["bredr"] = False
    now[0] = 5.0
    tick()
    assert attempts == []
    assert supervisor.reconnect_snapshot()["paused"] is True
    # An inbound LE link proves the phone is back.
    state["le"] = True
    now[0] = 50.0
    tick()
    tick()
    assert attempts == [("bredr", 50.0)]
    supervisor.stop()


def test_remote_close_on_classic_only_allows_one_attempt_then_rests() -> None:
    state = {"bredr": True, "le": False}
    attempts: list = []
    now = [0.0]
    watchers: dict = {}
    supervisor, tick = _damped(state, attempts, now, watchers)
    watchers["bredr"]("org.bluez.Reason.Remote", "")
    state["bredr"] = False
    now[0] = 5.0
    tick()
    assert attempts == [("bredr", 5.0)]
    assert supervisor.reconnect_snapshot()["paused"] is True
    now[0] = 100.0
    tick()
    assert len(attempts) == 1
    supervisor.stop()


def test_link_loss_timeout_still_reconnects_immediately() -> None:
    state = {"bredr": True, "le": False}
    attempts: list = []
    now = [0.0]
    watchers: dict = {}
    supervisor, tick = _damped(state, attempts, now, watchers)
    watchers["bredr"]("org.bluez.Reason.Timeout", "")
    state["bredr"] = False
    now[0] = 5.0
    tick()
    assert attempts == [("bredr", 5.0)]
    supervisor.stop()


def test_absent_classic_backoff_is_capped_at_ten_minutes() -> None:
    supervisor = BearerSupervisor(
        "/device", read_connected=lambda _kind: False, connect=lambda *_a: None,
        schedule=lambda *_a: 7, cancel=lambda _source: None, clock=lambda: 0.0,
    )
    supervisor._presence_seen_at = 0.0  # nearby, so not parked
    supervisor._failures["bredr"] = 20
    assert supervisor._record_failure("bredr") == bearer_supervisor.CLASSIC_BACKOFF_CAP_SECONDS == 600


def test_manual_reconnect_clears_resting_and_pages_once() -> None:
    state = {"bredr": False, "le": False}
    attempts: list = []
    now = [0.0]
    published: list = []
    supervisor, tick = _damped(state, attempts, now, {})
    supervisor._on_reconnect_state = lambda: published.append(
        supervisor.reconnect_snapshot()["state"]
    )
    for instant in (10.0, 30.0):
        now[0] = instant
        tick()
    assert supervisor.reconnect_snapshot() == {
        "state": "unreachable", "paused": True, "next_in_sec": 600,
    }
    now[0] = 40.0
    assert supervisor.reconnect_now() == "started"
    assert supervisor.reconnect_now() == "in-progress"  # already queued
    delay, dial = supervisor.scheduled[-1]
    assert delay == 0
    dial()
    assert attempts[-1] == ("bredr", 40.0)
    snapshot = supervisor.reconnect_snapshot()
    assert snapshot["state"] == "unreachable" and snapshot["paused"] is False
    assert published  # GetStatus listeners were told
    supervisor.stop()


def test_manual_reconnect_does_not_start_a_second_attempt() -> None:
    pending = []
    scheduled: list = []
    supervisor = BearerSupervisor(
        "/device",
        le_enabled=False,
        read_connected=lambda _kind: False,
        connect=lambda kind, ok, err: pending.append((kind, ok, err)),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or 7,
        cancel=lambda _id: None,
        clock=lambda: 100.0,
    )
    supervisor.start()
    assert len(pending) == 1
    assert supervisor.reconnect_snapshot()["state"] == "connecting"
    assert supervisor.reconnect_now() == "in-progress"
    assert len(pending) == 1
    # BlueZ accepted the request: waiting, not unreachable.
    pending[0][1]()
    assert supervisor.reconnect_snapshot()["state"] == "waiting"
    assert supervisor.reconnect_now() == "started"
    assert supervisor.reconnect_snapshot()["state"] == "connecting"
    scheduled[-1][1]()
    assert len(pending) == 2
    supervisor.stop()


def test_manual_reconnect_reports_connected_and_unavailable() -> None:
    supervisor = BearerSupervisor(
        "/device", read_connected=lambda _kind: True, connect=lambda *_a: None,
        schedule=lambda *_a: 7, cancel=lambda _id: None, clock=lambda: 0.0,
    )
    assert supervisor.reconnect_now() == "unavailable"
    supervisor.start()
    assert supervisor.reconnect_now() == "connected"
    assert supervisor.reconnect_snapshot() == {
        "state": "connected", "paused": False, "next_in_sec": 0,
    }
    supervisor.stop()


@pytest.mark.parametrize("next_le", [False, True])
@pytest.mark.parametrize("read_error", [False, True])
def test_manual_reconnect_waits_for_known_le_before_selecting_transport(next_le, read_error):
    state = {"bredr": False, "le": None}
    calls = []
    scheduled = []

    def read(kind):
        if kind == "le" and state[kind] is None and read_error:
            raise bearer_supervisor.dbus.exceptions.DBusException(
                "not answered yet", name="org.freedesktop.DBus.Error.NoReply",
            )
        return state[kind]

    supervisor = BearerSupervisor(
        "/device", read_connected=read,
        prefer=lambda kind: calls.append(("prefer", kind)),
        connect=lambda kind, *_callbacks: calls.append(
            ("connect", kind, supervisor._connect_targeted[kind]),
        ),
        schedule=lambda delay, callback: scheduled.append((delay, callback)) or len(scheduled),
        cancel=lambda _source: None,
    )
    supervisor.start()
    assert calls == []
    assert supervisor.reconnect_now() == "started"
    delay, dial = scheduled[-1]
    assert delay == 0
    dial()
    assert calls == []

    state["le"] = next_le
    supervisor.poke()
    expected = [] if next_le else [("prefer", "bredr")]
    assert calls == [*expected, ("connect", "bredr", next_le)]
    supervisor.stop()


class _SettleClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _SettleTimers:
    def __init__(self) -> None:
        self.entries: dict[int, tuple[int, object]] = {}
        self._next = 1

    def schedule(self, delay, callback) -> int:
        source = self._next
        self._next += 1
        self.entries[source] = (delay, callback)
        return source

    def cancel(self, source) -> None:
        self.entries.pop(source, None)

    def count(self, delay) -> int:
        return sum(1 for wanted, _callback in self.entries.values() if wanted == delay)

    def fire(self, delay) -> None:
        for source, (wanted, callback) in list(self.entries.items()):
            if wanted == delay:
                self.entries.pop(source, None)
                if callback() and delay == 5:
                    self.entries[source] = (wanted, callback)


def test_settle_timer_is_not_rearmed_while_le_cannot_dial(caplog) -> None:
    caplog.set_level(logging.INFO, logger="blueferry.bearer_supervisor")
    held: list = []
    clock = _SettleClock()
    timers = _SettleTimers()
    state = {"bredr": True, "le": False}

    def connect(kind, ok, err) -> None:
        held.append((ok, err))

    supervisor = BearerSupervisor(
        "/device", le_enabled=True, read_connected=state.get, connect=connect,
        inbound_le_primed=lambda: False,
        schedule=timers.schedule, cancel=timers.cancel, clock=clock,
    )
    supervisor.start()
    timers.fire(3)
    assert len(held) == 1  # the LE dial is in flight for its 45 s timeout
    for _ in range(8):
        clock.now += 5
        timers.fire(5)
        assert timers.count(3) == 0
    held.pop()[1](
        dbus.exceptions.DBusException("abort", name="org.bluez.Error.Failed"),
    )
    clock.now += 5  # within the 10 s backoff after the failure
    timers.fire(5)
    settles = [
        r for r in caplog.records if "allowing 3s to settle" in r.getMessage()
    ]
    assert len(settles) == 1
