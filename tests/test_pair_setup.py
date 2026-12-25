"""Shared graphical pairing workflow regressions."""

from __future__ import annotations

import json
import re
import stat
import uuid
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest

from blueferry import bluez_setup, config, pair_setup
from blueferry.bluetooth_devices import iphone_candidates

_BLUEZ_DEVICE_SNAPSHOT = pair_setup._bluez_device_snapshot
_REAL_REMOVE_PHONE_AUDIO_POLICY = pair_setup._remove_legacy_phone_audio_policy
_REAL_WAIT_AUDIO_PROFILES = pair_setup._wait_for_pairing_audio_profiles
_REAL_CHECK_MNS = pair_setup._check_mns_registration


@pytest.fixture(autouse=True)
def _pairing_reports_in_tmp(tmp_path, monkeypatch):
    state = tmp_path / "blueferry-state"
    monkeypatch.setattr(config, "STATE_DIR", state)
    monkeypatch.setattr(config, "EVENTS_DB", state / "events.sqlite")
    monkeypatch.setattr(config, "CONTACTS_DB", state / "contacts.sqlite")
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", tmp_path / "local.env")
    monkeypatch.setattr(pair_setup, "_adapter_identity", lambda adapter, *_args, **_kwargs: {"name": adapter})
    monkeypatch.setattr(
        pair_setup,
        "_le_bearer_snapshot",
        lambda _path: {
            "present": False, "paired": False, "bonded": False, "connected": False,
        },
    )
    pair_setup._pending_teardown_traces.clear()
    monkeypatch.setattr(
        pair_setup,
        "_bluez_device_snapshot",
        lambda _path: {"device_present": False},
    )
    monkeypatch.setattr(pair_setup, "_remove_legacy_phone_audio_policy", lambda _attempt: None)
    monkeypatch.setattr(pair_setup, "_wait_for_pairing_audio_profiles", lambda _adapter: None)
    monkeypatch.setattr(pair_setup, "_check_mns_registration", lambda *_args: None)


def _device(*, paired: bool) -> pair_setup.PairedDevice:
    return pair_setup.PairedDevice(
        mac="02:00:00:00:00:01",
        name="Test iPhone",
        icon="phone",
        trusted=paired,
        connected=paired,
        paired=paired,
        adapter_path="/org/bluez/hci0",
        device_path="/org/bluez/hci0/dev_02_00_00_00_00_01",
        uuids=frozenset({config.ANCS_SOLICIT_UUID}) if paired else frozenset(),
        services_resolved=paired,
    )


def test_discovery_stops_as_soon_as_an_iphone_appears(monkeypatch):
    phone = _device(paired=False)
    scans = [[], [], [phone]]
    sleeps = []
    elapsed = 0.0

    class Adapter:
        def Set(self, *_args):
            pass

        def StartDiscovery(self):
            pass

        def StopDiscovery(self):
            pass

    class ObjectManager:
        def GetManagedObjects(self):
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    class Bus:
        def get_object(self, *_args):
            return Adapter()

    def sleep(seconds):
        nonlocal elapsed
        sleeps.append(seconds)
        elapsed += seconds

    monkeypatch.setattr(pair_setup, "_object_manager", ObjectManager)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda value, _iface: value)
    monkeypatch.setattr(pair_setup, "list_devices", lambda: scans.pop(0))
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(pair_setup.time, "sleep", sleep)

    assert pair_setup.discover_devices(8) == [phone]
    assert sleeps == [0.25, 0.25]
    assert elapsed < 8


def test_discover_devices_keeps_scanning_past_already_paired_iphone(monkeypatch):
    paired_phone = _device(paired=True)
    unpaired_phone = pair_setup.PairedDevice(
        mac="02:00:00:00:00:02",
        name="Second iPhone",
        icon="phone",
        trusted=False,
        connected=False,
        paired=False,
        adapter_path="/org/bluez/hci0",
        device_path="/org/bluez/hci0/dev_02_00_00_00_00_02",
        uuids=frozenset(),
        services_resolved=False,
    )
    scans = [[paired_phone], [paired_phone], [paired_phone, unpaired_phone]]
    sleeps = []
    elapsed = 0.0

    class Adapter:
        def Set(self, *_args):
            pass

        def StartDiscovery(self):
            pass

        def StopDiscovery(self):
            pass

    class ObjectManager:
        def GetManagedObjects(self):
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    class Bus:
        def get_object(self, *_args):
            return Adapter()

    def sleep(seconds):
        nonlocal elapsed
        sleeps.append(seconds)
        elapsed += seconds

    monkeypatch.setattr(pair_setup, "_object_manager", ObjectManager)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda value, _iface: value)
    monkeypatch.setattr(pair_setup, "list_devices", lambda: scans.pop(0))
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(pair_setup.time, "sleep", sleep)

    assert pair_setup.discover_devices(8) == [paired_phone, unpaired_phone]
    assert sleeps == [0.25, 0.25]
    assert elapsed < 8


def test_discover_devices_scans_until_deadline_when_only_paired_iphone_exists(
    monkeypatch,
):
    paired_phone = _device(paired=True)
    sleeps = []
    elapsed = 0.0

    class Adapter:
        def Set(self, *_args):
            pass

        def StartDiscovery(self):
            pass

        def StopDiscovery(self):
            pass

    class ObjectManager:
        def GetManagedObjects(self):
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    class Bus:
        def get_object(self, *_args):
            return Adapter()

    def sleep(seconds):
        nonlocal elapsed
        sleeps.append(seconds)
        elapsed += seconds

    monkeypatch.setattr(pair_setup, "_object_manager", ObjectManager)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda value, _iface: value)
    monkeypatch.setattr(pair_setup, "list_devices", lambda: [paired_phone])
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(pair_setup.time, "sleep", sleep)

    assert pair_setup.discover_devices(1) == [paired_phone]
    assert elapsed == pytest.approx(1.0)
    assert len(sleeps) == 4


def test_discover_devices_starts_on_the_requested_adapter(monkeypatch):
    started = []
    stopped = []

    class Adapter:
        def __init__(self, path):
            self.path = path

        def Set(self, *_args):
            pass

        def StartDiscovery(self):
            started.append(self.path)

        def StopDiscovery(self):
            stopped.append(self.path)

    class ObjectManager:
        def GetManagedObjects(self):
            return {
                "/org/bluez/hci0": {"org.bluez.Adapter1": {}},
                "/org/bluez/hci1": {"org.bluez.Adapter1": {}},
            }

    class Bus:
        def get_object(self, _service, path):
            return Adapter(path)

    monkeypatch.setattr(pair_setup, "_object_manager", ObjectManager)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda value, _iface: value)
    monkeypatch.setattr(pair_setup, "list_devices", lambda: [])
    now = iter([0.0, 2.0])
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: next(now, 2.0))

    pair_setup.discover_devices(1, adapter="hci1")

    assert started == ["/org/bluez/hci1"]
    assert "/org/bluez/hci0" in stopped
    assert "/org/bluez/hci1" in stopped


def test_discover_devices_waits_for_an_iphone_on_the_requested_adapter(monkeypatch):
    leftover = _device(paired=False)
    phone = pair_setup.PairedDevice(
        mac="02:00:00:00:00:02",
        name="Test iPhone",
        icon="phone",
        trusted=False,
        connected=False,
        paired=False,
        adapter_path="/org/bluez/hci1",
        device_path="/org/bluez/hci1/dev_02_00_00_00_00_02",
        uuids=frozenset(),
        services_resolved=False,
    )
    scans = [[leftover], [leftover], [leftover, phone]]
    sleeps = []
    elapsed = 0.0

    class Adapter:
        def Set(self, *_args):
            pass

        def StartDiscovery(self):
            pass

        def StopDiscovery(self):
            pass

    class ObjectManager:
        def GetManagedObjects(self):
            return {
                "/org/bluez/hci0": {"org.bluez.Adapter1": {}},
                "/org/bluez/hci1": {"org.bluez.Adapter1": {}},
            }

    class Bus:
        def get_object(self, *_args):
            return Adapter()

    def sleep(seconds):
        nonlocal elapsed
        sleeps.append(seconds)
        elapsed += seconds

    monkeypatch.setattr(pair_setup, "_object_manager", ObjectManager)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda value, _iface: value)
    monkeypatch.setattr(pair_setup, "list_devices", lambda: scans.pop(0))
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(pair_setup.time, "sleep", sleep)

    assert pair_setup.discover_devices(8, adapter="hci1") == [phone]
    assert sleeps == [0.25, 0.25]
    assert elapsed < 8


def test_discover_devices_rejects_a_missing_requested_adapter(monkeypatch):
    class ObjectManager:
        def GetManagedObjects(self):
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    monkeypatch.setattr(pair_setup, "_object_manager", ObjectManager)

    with pytest.raises(pair_setup.PairingError, match="hci1"):
        pair_setup.discover_devices(1, adapter="hci1")


def test_discover_devices_rejects_an_invalid_adapter_name():
    with pytest.raises(pair_setup.PairingError, match="invalid Bluetooth adapter"):
        pair_setup.discover_devices(1, adapter="not an adapter")


def test_write_local_env_preserves_settings_and_is_private(tmp_path, monkeypatch):
    destination = tmp_path / "blueferry" / "local.env"
    destination.parent.mkdir()
    destination.write_text(
        "BLUEFERRY_MAC=00:00:00:00:00:00\n"
        "BLUEFERRY_ANCS_APP_BLOCKLIST=com.example.Chat\n"
        "BLUEFERRY_SHOW_NOTIFICATION_CONTENT=false\n"
        "LD_PRELOAD=/tmp/not-allowed.so\n"
    )
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)

    pair_setup.write_local_env("02:00:00:00:00:01", "hci7")

    lines = destination.read_text().splitlines()
    assert lines[0] == "BLUEFERRY_MAC=02:00:00:00:00:01"
    assert lines[1].startswith("BLUEFERRY_PROFILE_ID=")
    assert uuid.UUID(lines[1].partition("=")[2]).version == 4
    assert lines[2:] == [
        "BLUEFERRY_ADAPTER=hci7",
        "BLUEFERRY_ANCS_ENABLED=true",
        "BLUEFERRY_ANCS_APP_BLOCKLIST=com.example.Chat",
        "BLUEFERRY_SHOW_NOTIFICATION_CONTENT=false",
    ]
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_write_local_env_rejects_environment_injection(tmp_path, monkeypatch):
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", tmp_path / "local.env")

    with pytest.raises(pair_setup.PairingError):
        pair_setup.write_local_env("02:00:00:00:00:01\nEVIL=1", "hci0")
    with pytest.raises(pair_setup.PairingError):
        pair_setup.write_local_env("02:00:00:00:00:01", "hci0\nEVIL=1")


def test_write_local_env_persists_compatibility_ancs_policy(tmp_path, monkeypatch):
    destination = tmp_path / "local.env"
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)

    pair_setup.write_local_env(
        "02:00:00:00:00:01",
        "hci0",
        False,
    )

    lines = destination.read_text().splitlines()
    assert lines[0] == "BLUEFERRY_MAC=02:00:00:00:00:01"
    assert lines[1].startswith("BLUEFERRY_PROFILE_ID=")
    assert uuid.UUID(lines[1].partition("=")[2]).version == 4
    assert lines[2:] == [
        "BLUEFERRY_ADAPTER=hci0",
        "BLUEFERRY_ANCS_ENABLED=false",
    ]


def test_write_local_env_keeps_same_profile_and_rotates_for_a_new_phone(tmp_path, monkeypatch):
    destination = tmp_path / "local.env"
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)

    pair_setup.write_local_env("02:00:00:00:00:01", "hci0")
    initial = config.read_local_env(destination)[config.PROFILE_ID_KEY]
    pair_setup.write_local_env("02:00:00:00:00:01", "hci1")
    assert config.read_local_env(destination)[config.PROFILE_ID_KEY] == initial

    pair_setup.write_local_env("02:00:00:00:00:02", "hci1")
    replacement = config.read_local_env(destination)[config.PROFILE_ID_KEY]
    assert uuid.UUID(replacement).version == 4
    assert replacement != initial


def test_clear_local_target_preserves_unrelated_preferences(tmp_path, monkeypatch):
    destination = tmp_path / "local.env"
    destination.write_text(
        "BLUEFERRY_MAC=02:00:00:00:00:01\n"
        "BLUEFERRY_PROFILE_ID=01234567-89ab-4cde-8fab-0123456789ab\n"
        "BLUEFERRY_ADAPTER=hci7\n"
        "BLUEFERRY_ANCS_ENABLED=false\n"
        "BLUEFERRY_HISTORY_RETENTION_DAYS=14\n"
        "BLUEFERRY_SHOW_NOTIFICATION_CONTENT=false\n"
    )
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)
    cleared = []
    monkeypatch.setattr(pair_setup, "clear_setup_verification", lambda: cleared.append(True))

    pair_setup.clear_local_target()

    assert destination.read_text() == (
        "BLUEFERRY_HISTORY_RETENTION_DAYS=14\nBLUEFERRY_SHOW_NOTIFICATION_CONTENT=false\n"
    )
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert cleared == [True]


def test_replacing_stale_target_keeps_selected_unpaired_scan_result(monkeypatch):
    device = _device(paired=False)
    calls = []
    monkeypatch.setattr(pair_setup, "_find_device", lambda _mac, **_kwargs: device)
    monkeypatch.setattr(
        pair_setup, "forget_device", lambda _mac, **_kwargs: calls.append("forget")
    )
    monkeypatch.setattr(
        pair_setup, "_stop_user_service", lambda: calls.append("stop")
    )
    monkeypatch.setattr(
        pair_setup, "clear_local_target", lambda: calls.append("clear")
    )

    pair_setup.prepare_target_replacement(device.mac, device.mac)

    assert calls == ["stop", "clear"]
    assert pair_setup._pending_teardown_traces["hci0"] == {
        "reason": "same_unpaired_scan_result_retained",
        "remove_requested": False,
        "before_clear": {"device_present": False},
    }


def test_complete_pairing_refuses_an_implicit_headless_call() -> None:
    with pytest.raises(
        pair_setup.PairingError,
        match="requires an interactive confirmation callback",
    ):
        pair_setup.complete_pairing("02:00:00:00:00:01")


def test_replacing_a_different_target_removes_its_bluez_device(monkeypatch):
    calls = []
    monkeypatch.setattr(pair_setup, "_find_device", lambda _mac, **_kwargs: None)
    monkeypatch.setattr(
        pair_setup, "forget_device", lambda mac, **_kwargs: calls.append(mac)
    )

    pair_setup.prepare_target_replacement(
        "02:00:00:00:00:01", "02:00:00:00:00:02"
    )

    assert calls == ["02:00:00:00:00:01"]


def test_find_device_stays_on_the_requested_adapter(monkeypatch):
    leftover = _device(paired=True)
    phone = pair_setup.PairedDevice(
        mac=leftover.mac,
        name=leftover.name,
        icon=leftover.icon,
        trusted=True,
        connected=True,
        paired=True,
        adapter_path="/org/bluez/hci1",
        device_path="/org/bluez/hci1/dev_02_00_00_00_00_01",
        uuids=leftover.uuids,
        services_resolved=True,
    )
    monkeypatch.setattr(pair_setup, "list_devices", lambda: [leftover, phone])

    with pytest.raises(pair_setup.PairingError, match="more than one"):
        pair_setup._find_device(leftover.mac)
    assert pair_setup._find_device(leftover.mac, adapter="hci0") == leftover
    assert pair_setup._find_device(leftover.mac, adapter="hci1") == phone
    assert pair_setup._find_device(leftover.mac, adapter="hci2") is None
    assert pair_setup._device(leftover.mac, adapter="hci1") == phone


def test_trust_device_maps_bluez_failure_to_pairing_error(monkeypatch):
    class Bus:
        @staticmethod
        def get_object(*_args):
            return object()

    class Properties:
        @staticmethod
        def Set(*_args):
            raise pair_setup.dbus.exceptions.DBusException(
                "Permission denied",
                name="org.bluez.Error.NotPermitted",
            )

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Properties())

    with pytest.raises(
        pair_setup.PairingError,
        match=r"Could not trust.*Permission denied",
    ):
        pair_setup.trust_device("02:00:00:00:00:01", "/org/bluez/hci0")


def test_bluez_device_snapshot_captures_bearers_battery_and_ancs(monkeypatch):
    device = _device(paired=True)
    objects = {
        device.device_path: {
            "org.bluez.Device1": {
                "Paired": True,
                "Trusted": True,
                "Connected": True,
                "ServicesResolved": False,
                "UUIDs": [config.ANCS_SOLICIT_UUID, "0000180f-0000-1000-8000-00805f9b34fb"],
            },
            "org.bluez.Bearer.BREDR1": {"Connected": True},
            "org.bluez.Bearer.LE1": {
                "Paired": True, "Bonded": True, "Connected": True,
            },
        },
        f"{device.device_path}/service0010": {
            "org.bluez.GattService1": {"UUID": config.ANCS_SOLICIT_UUID},
        },
        f"{device.device_path}/service0010/char0011": {
            "org.bluez.GattCharacteristic1": {
                "UUID": "69d1d8f3-45e1-49a8-9821-9bbdfdaad9d9",
            },
        },
        f"{device.device_path}/battery": {
            "org.bluez.Battery1": {"Percentage": 75},
        },
        "/org/bluez/hci0/dev_FF_FF_FF_FF_FF_FF": {
            "org.bluez.Device1": {"Paired": False},
        },
    }

    class Manager:
        @staticmethod
        def GetManagedObjects(*, timeout):
            assert timeout == pair_setup.BLUEZ_SNAPSHOT_TIMEOUT_SECONDS
            return objects

    monkeypatch.setattr(pair_setup, "_object_manager", lambda: Manager())

    snapshot = _BLUEZ_DEVICE_SNAPSHOT(device.device_path)

    assert snapshot["object_present"] is True
    assert snapshot["device"]["ancs_uuid"] is True
    assert snapshot["bearers"]["bredr"] == {
        "present": True, "connected": True,
    }
    assert snapshot["bearers"]["le"] == {
        "present": True, "paired": True, "bonded": True, "connected": True,
    }
    assert snapshot["battery_objects"] == 1
    assert snapshot["gatt"]["services"] == 1
    assert snapshot["gatt"]["characteristics"] == 1
    assert snapshot["gatt"]["ancs_service"] is True
    assert snapshot["gatt"]["ancs_characteristics"] == [
        "69d1d8f3-45e1-49a8-9821-9bbdfdaad9d9",
    ]


def test_empty_le_bearer_interface_is_treated_as_absent() -> None:
    from blueferry import pairing_diagnostics

    objects = {
        "/org/bluez/hci0/dev_02_00_00_00_00_01": {
            "org.bluez.Device1": {"Paired": True},
            "org.bluez.Bearer.LE1": {},
        },
    }

    snapshot = pairing_diagnostics.bluez_device_snapshot(
        "/org/bluez/hci0/dev_02_00_00_00_00_01",
        load_objects=lambda _timeout: objects,
    )
    assert snapshot["bearers"]["le"] == {"present": False}

    le = pairing_diagnostics.le_bearer_snapshot(
        "/org/bluez/hci0/dev_02_00_00_00_00_01",
        load_objects=lambda: objects,
    )
    assert le == {
        "present": False,
        "paired": False,
        "bonded": False,
        "connected": False,
    }


def test_forget_records_bluez_state_before_and_after_remove(monkeypatch):
    device = _device(paired=True)
    snapshots = iter([
        {"device_present": True, "battery_objects": 1},
        {"device_present": False, "battery_objects": 0},
    ])

    class Bus:
        @staticmethod
        def get_object(_service, _path):
            return object()

    class Adapter:
        @staticmethod
        def RemoveDevice(_path, *, timeout):
            assert timeout == pair_setup.REMOVE_DEVICE_TIMEOUTS_SECONDS[0]

    pair_setup.LOCAL_ENV_PATH.write_text(f"BLUEFERRY_MAC={device.mac}\n")
    monkeypatch.setattr(pair_setup, "_find_device", lambda _mac, **_kwargs: device)
    monkeypatch.setattr(pair_setup, "_stop_user_service", lambda: None)
    monkeypatch.setattr(pair_setup, "clear_local_target", lambda: None)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Adapter())
    monkeypatch.setattr(pair_setup, "_bluez_device_snapshot", lambda _path: next(snapshots))

    pair_setup.forget_device(device.mac, adapter="hci0")

    trace = pair_setup._pending_teardown_traces["hci0"]
    assert trace["reason"] == "forget_device"
    assert trace["remove_requested"] is True
    assert trace["remove_result"] == "replied"
    assert trace["before_remove"] == {"device_present": True, "battery_objects": 1}
    assert trace["after_remove_reply"] == {
        "device_present": False, "battery_objects": 0,
    }
    assert trace["remove_elapsed_s"] >= 0


def test_bluez_trace_records_only_state_transitions(monkeypatch):
    states = iter([
        {"device_present": True, "device": {"ancs_uuid": False}},
        {"device_present": True, "device": {"ancs_uuid": False}},
        {"device_present": True, "device": {"ancs_uuid": True}},
    ])
    monkeypatch.setattr(pair_setup, "_bluez_device_snapshot", lambda _path: next(states))
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: 12.5)
    attempt = {"_t0": 10.0}

    pair_setup._record_bluez_state(attempt, "/device", "waiting")
    pair_setup._record_bluez_state(attempt, "/device", "waiting")
    pair_setup._record_bluez_state(attempt, "/device", "waiting")

    assert attempt["bluez_trace"] == [
        {
            "t": 2.5,
            "phase": "waiting",
            "state": {"device_present": True, "device": {"ancs_uuid": False}},
        },
        {
            "t": 2.5,
            "phase": "waiting",
            "state": {"device_present": True, "device": {"ancs_uuid": True}},
        },
    ]


def test_transport_wait_samples_bluez_at_a_bounded_rate(monkeypatch):
    from blueferry.models import BackendStatus

    now = [0.0]
    statuses = [
        BackendStatus(map=True, pbap=True, ancs=False)
        for _index in range(5)
    ] + [BackendStatus(map=True, pbap=True, ancs=True)]
    snapshots = []
    clients = []
    progress = []

    class FakeClient:
        def __init__(self):
            clients.append(self)

        def status(self):
            return statuses.pop(0)

    monkeypatch.setattr("blueferry.client.BackendClient", FakeClient)
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(pair_setup.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(
        pair_setup,
        "_record_bluez_state",
        lambda _attempt, _path, _phase: snapshots.append(now[0]),
    )

    result = pair_setup._wait_for_daemon_transports(
        timeout=10,
        attempt={},
        device_path="/device",
        transports_changed=lambda current: progress.append((now[0], current.as_tuple())),
    )

    assert result.as_tuple() == (True, True, True)
    assert snapshots == [0.0, 2.0]
    assert len(clients) == 1
    # MAP/PBAP must reach the client before the helper finishes waiting for ANCS.
    assert progress == [(0.0, (True, True, False)), (2.5, (True, True, True))]


@pytest.mark.parametrize("backend_error", [False, True])
def test_transport_progress_clears_lost_connections(monkeypatch, backend_error):
    from blueferry.client import BackendError
    from blueferry.models import BackendStatus

    now = [0.0]
    progress = []

    def read_status():
        if now[0] < 1:
            return BackendStatus(map=True, pbap=True)
        if backend_error:
            raise BackendError("Daemon stopped")
        return BackendStatus()

    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(pair_setup.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(pair_setup, "_record_bluez_state", lambda *_args: None)

    result = pair_setup._wait_for_daemon_transports(
        timeout=2,
        status_reader=read_status,
        transports_changed=lambda current: progress.append((now[0], current.as_tuple())),
    )

    assert result == pair_setup.PairingTransports()
    assert progress == [(0.0, (True, True, False)), (1.0, (False, False, False))]


def test_teardown_trace_survives_quickshell_helper_processes(monkeypatch):
    now = iter([100.0, 105.25])
    monkeypatch.setattr(pair_setup.time, "time", lambda: next(now))
    trace = {
        "reason": "forget_device",
        "after_remove_reply": {"device_present": False},
    }

    pair_setup._save_pending_teardown("hci0", trace)
    pair_setup._pending_teardown_traces.clear()
    restored = pair_setup._take_pending_teardown("hci0")

    assert restored == {
        **trace,
        "capture_age_s": 5.25,
    }
    assert not pair_setup._teardown_trace_path().exists()


def test_forget_stops_backend_removes_bond_and_clears_target(monkeypatch, caplog):
    device = _device(paired=True)
    calls = []

    class Bus:
        def get_object(self, _service, _path):
            return object()

    class Adapter:
        def RemoveDevice(self, path, *, timeout):
            calls.append(("remove", str(path), timeout))

    pair_setup.LOCAL_ENV_PATH.write_text(f"BLUEFERRY_MAC={device.mac}\n")
    monkeypatch.setattr(pair_setup, "_find_device", lambda _mac, **_kwargs: device)
    monkeypatch.setattr(pair_setup, "_stop_user_service", lambda: calls.append("stop"))
    monkeypatch.setattr(pair_setup, "clear_local_target", lambda: calls.append("clear"))
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Adapter())

    with caplog.at_level("WARNING", logger="blueferry.pair_setup"):
        pair_setup.forget_device(device.mac, adapter="hci0")

    assert calls == [
        "stop",
        ("remove", device.device_path, pair_setup.REMOVE_DEVICE_TIMEOUTS_SECONDS[0]),
        "clear",
    ]
    assert f"sending Adapter1.RemoveDevice for {device.device_path}" in caplog.text


@pytest.mark.parametrize("saved_mac", ["", "02:00:00:00:00:99"])
def test_forget_refuses_device_not_saved_for_this_account(
    monkeypatch, caplog, saved_mac,
):
    device = _device(paired=True)
    calls = []
    if saved_mac:
        pair_setup.LOCAL_ENV_PATH.write_text(f"BLUEFERRY_MAC={saved_mac}\n")

    class Adapter:
        def RemoveDevice(self, path, *, timeout):
            calls.append(("remove", str(path), timeout))

    monkeypatch.setattr(pair_setup, "_find_device", lambda _mac, **_kwargs: device)
    monkeypatch.setattr(pair_setup, "_stop_user_service", lambda: calls.append("stop"))
    monkeypatch.setattr(pair_setup, "clear_local_target", lambda: calls.append("clear"))
    monkeypatch.setattr(
        pair_setup, "get_system_bus",
        lambda: SimpleNamespace(get_object=lambda *_args: object()),
    )
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Adapter())

    with (
        caplog.at_level("WARNING", logger="blueferry.pair_setup"),
        pytest.raises(pair_setup.PairingError, match="not configured in this account"),
    ):
        pair_setup.forget_device(device.mac, adapter="hci0")

    assert calls == []
    assert f"refusing to unpair {device.mac}" in caplog.text
    if saved_mac:
        assert pair_setup.LOCAL_ENV_PATH.read_text() == f"BLUEFERRY_MAC={saved_mac}\n"
    else:
        assert not pair_setup.LOCAL_ENV_PATH.exists()


def test_forget_removes_the_bond_on_the_saved_adapter(monkeypatch):
    leftover = _device(paired=True)
    phone = pair_setup.PairedDevice(
        mac=leftover.mac,
        name=leftover.name,
        icon=leftover.icon,
        trusted=True,
        connected=True,
        paired=True,
        adapter_path="/org/bluez/hci1",
        device_path="/org/bluez/hci1/dev_02_00_00_00_00_01",
        uuids=leftover.uuids,
        services_resolved=True,
    )
    calls = []

    class Bus:
        def get_object(self, _service, path):
            calls.append(("object", path))
            return object()

    class Adapter:
        def RemoveDevice(self, path, *, timeout):
            calls.append(("remove", str(path), timeout))

    pair_setup.LOCAL_ENV_PATH.write_text(f"BLUEFERRY_MAC={leftover.mac}\n")
    monkeypatch.setattr(pair_setup, "list_devices", lambda: [leftover, phone])
    monkeypatch.setattr(pair_setup, "_stop_user_service", lambda: calls.append("stop"))
    monkeypatch.setattr(pair_setup, "clear_local_target", lambda: calls.append("clear"))
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Adapter())

    pair_setup.forget_device(leftover.mac, adapter="hci1")

    assert calls == [
        "stop",
        ("object", phone.adapter_path),
        ("remove", phone.device_path, pair_setup.REMOVE_DEVICE_TIMEOUTS_SECONDS[0]),
        "clear",
    ]


def test_forget_clears_target_when_another_bluetooth_ui_removed_bond(monkeypatch):
    calls = []
    pair_setup.LOCAL_ENV_PATH.write_text("BLUEFERRY_MAC=02:00:00:00:00:01\n")
    monkeypatch.setattr(pair_setup, "_find_device", lambda _mac, **_kwargs: None)
    monkeypatch.setattr(pair_setup, "_stop_user_service", lambda: calls.append("stop"))
    monkeypatch.setattr(pair_setup, "clear_local_target", lambda: calls.append("clear"))

    pair_setup.forget_device("02:00:00:00:00:01")

    assert calls == ["stop", "clear"]


def test_forget_treats_bluez_race_as_already_removed(monkeypatch):
    device = _device(paired=True)
    calls = []

    class Bus:
        def get_object(self, _service, _path):
            return object()

    class Adapter:
        def RemoveDevice(self, _path, *, timeout):
            raise pair_setup.dbus.exceptions.DBusException(
                "Already removed",
                name="org.bluez.Error.DoesNotExist",
            )

    pair_setup.LOCAL_ENV_PATH.write_text(f"BLUEFERRY_MAC={device.mac}\n")
    monkeypatch.setattr(pair_setup, "_find_device", lambda _mac, **_kwargs: device)
    monkeypatch.setattr(pair_setup, "_stop_user_service", lambda: calls.append("stop"))
    monkeypatch.setattr(pair_setup, "clear_local_target", lambda: calls.append("clear"))
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Adapter())

    pair_setup.forget_device(device.mac)

    assert calls == ["stop", "clear"]


@pytest.mark.parametrize("answers", [2, None])
def test_forget_asks_again_when_bluez_does_not_answer(monkeypatch, answers):
    # BlueZ 5.88 waits forever for LE when the Classic link closes by itself
    # just before its own timer would have closed both.
    device = _device(paired=True)
    calls = []

    class Adapter:
        def RemoveDevice(self, _path, *, timeout):
            calls.append(timeout)
            if len(calls) != answers:
                raise pair_setup.dbus.exceptions.DBusException(
                    "Did not receive a reply", name="org.freedesktop.DBus.Error.NoReply",
                )

    pair_setup.LOCAL_ENV_PATH.write_text(f"BLUEFERRY_MAC={device.mac}\n")
    monkeypatch.setattr(pair_setup, "_find_device", lambda _mac, **_kwargs: device)
    monkeypatch.setattr(pair_setup, "_stop_user_service", lambda: None)
    monkeypatch.setattr(pair_setup, "clear_local_target", lambda: calls.append("clear"))
    monkeypatch.setattr(
        pair_setup, "get_system_bus",
        lambda: SimpleNamespace(get_object=lambda *_args: object()),
    )
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Adapter())

    if answers:
        pair_setup.forget_device(device.mac)
        assert calls == [*pair_setup.REMOVE_DEVICE_TIMEOUTS_SECONDS, "clear"]
    else:
        with pytest.raises(pair_setup.PairingError):
            pair_setup.forget_device(device.mac)
        assert calls == list(pair_setup.REMOVE_DEVICE_TIMEOUTS_SECONDS)


def test_saved_mac_without_a_bluez_bond_returns_to_first_run(tmp_path, monkeypatch):
    destination = tmp_path / "local.env"
    destination.write_text("BLUEFERRY_MAC=02:00:00:00:00:01\nBLUEFERRY_ADAPTER=hci7\n")
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)
    monkeypatch.setattr(pair_setup, "bond_status", lambda *_args: False)

    status = pair_setup.configuration_status()

    assert status["saved"] is True
    assert status["bonded"] is False
    assert status["configured"] is False
    assert status["mac"] == "02:00:00:00:00:01"


def test_temporary_bluez_failure_does_not_discard_saved_configuration(
    tmp_path,
    monkeypatch,
):
    destination = tmp_path / "local.env"
    destination.write_text("BLUEFERRY_MAC=02:00:00:00:00:01\n")
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)
    monkeypatch.setattr(pair_setup, "bond_status", lambda *_args: None)

    status = pair_setup.configuration_status()

    assert status["configured"] is True
    assert status["bonded"] is None


def test_list_devices_includes_unpaired_and_prefers_iphones(monkeypatch):
    class Manager:
        def GetManagedObjects(self):
            return {
                "/org/bluez/hci0/dev_11": {
                    "org.bluez.Device1": {
                        "Address": "00:00:00:00:00:11",
                        "Alias": "Keyboard",
                        "Icon": "input-keyboard",
                        "Paired": True,
                    }
                },
                "/org/bluez/hci0/dev_22": {
                    "org.bluez.Device1": {
                        "Address": "00:00:00:00:00:22",
                        "Name": "iPhone",
                        "Icon": "phone",
                        "Paired": False,
                    }
                },
            }

    monkeypatch.setattr(pair_setup, "_object_manager", lambda: Manager())

    devices = pair_setup.list_devices()

    assert [device.name for device in devices] == ["iPhone", "Keyboard"]
    assert devices[0].paired is False
    assert [device.name for device in pair_setup.list_devices(paired_only=True)] == ["Keyboard"]


def test_headphones_are_not_misclassified_as_an_iphone():
    airpods = _device(paired=True)
    airpods.name = "Test Headphones"
    airpods.icon = "audio-headphones"

    assert airpods.likely_iphone is False


def test_initial_iphone_candidates_exclude_headphones_and_unpaired_devices():
    paired_phone = _device(paired=True)
    headphones = _device(paired=True)
    headphones.name = "Test Headphones"
    headphones.icon = "audio-headphones"
    discovered_phone = _device(paired=False)
    discovered_phone.mac = "02:00:00:00:00:02"

    assert iphone_candidates(
        [
            headphones,
            discovered_phone,
            paired_phone,
        ]
    ) == [paired_phone]


def test_explicit_scan_includes_unpaired_iphones_and_saved_sparse_target():
    discovered_phone = _device(paired=False)
    sparse_target = _device(paired=True)
    sparse_target.mac = "02:00:00:00:00:03"
    sparse_target.name = "Erik's device"
    sparse_target.icon = ""

    assert iphone_candidates(
        [discovered_phone, sparse_target],
        configured_mac=sparse_target.mac,
        include_unpaired=True,
    ) == [discovered_phone, sparse_target]


def test_early_service_resolution_does_not_claim_ancs_is_bonded():
    device = _device(paired=True)
    device.uuids = frozenset()

    assert device.services_resolved is True
    assert device.ancs_bonded is False


def test_bluez_support_status_detects_experimental_running_daemon(
    monkeypatch, tmp_path,
):
    daemon = tmp_path / "812"
    daemon.mkdir()
    daemon.joinpath("cmdline").write_bytes(
        b"/usr/lib/bluetooth/bluetoothd\0-E\0",
    )

    def service_status(argv, **_kwargs):
        stdout = (
            "812\n" if "--property=MainPID" in argv
            else "{ argv[]=/usr/lib/bluetooth/bluetoothd -E ; }\n"
        )
        return type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": stdout,
            },
        )()

    monkeypatch.setattr(pair_setup, "run_command", service_status)

    assert pair_setup.bluez_support_status(proc_root=tmp_path)["active"] is True


def test_bluez_support_status_rejects_configured_but_unrestarted_daemon(
    monkeypatch, tmp_path,
):
    daemon = tmp_path / "812"
    daemon.mkdir()
    daemon.joinpath("cmdline").write_bytes(
        b"/usr/lib/bluetooth/bluetoothd\0",
    )

    def service_status(argv, **_kwargs):
        stdout = (
            "812\n" if "--property=MainPID" in argv
            else "{ argv[]=/usr/lib/bluetooth/bluetoothd -E ; }\n"
        )
        return type("Result", (), {"returncode": 0, "stdout": stdout})()

    monkeypatch.setattr(pair_setup, "run_command", service_status)

    class Manager:
        def GetManagedObjects(self, **_kwargs):
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    monkeypatch.setattr(pair_setup, "_object_manager", Manager)
    assert pair_setup.bluez_support_status(proc_root=tmp_path)["active"] is False


@pytest.mark.parametrize("experimental", [False, True])
def test_bluez_support_status_probes_running_api_without_command_line_flag(
    monkeypatch, tmp_path, experimental,
):
    monkeypatch.setattr(
        pair_setup.capabilities, "bluez_support_status",
        lambda **_kwargs: {"active": False, "activation_hint": "restart BlueZ"},
    )

    class Manager:
        def GetManagedObjects(self, **_kwargs):
            interfaces = {"org.bluez.Adapter1": {}, "org.bluez.LEAdvertisingManager1": {}}
            if experimental:
                interfaces["org.bluez.AdvertisementMonitorManager1"] = {}
            return {"/org/bluez/hci0": interfaces}

    monkeypatch.setattr(pair_setup, "_object_manager", Manager)
    status = pair_setup.bluez_support_status(proc_root=tmp_path)

    assert status["active"] is experimental
    assert ("activation_hint" not in status) is experimental


def test_bluez_support_status_keeps_inactive_result_when_api_is_unreachable(monkeypatch):
    status = {"active": False, "packaged_drop_in": False}
    monkeypatch.setattr(
        pair_setup.capabilities, "bluez_support_status", lambda **_kwargs: status.copy(),
    )

    class Manager:
        def GetManagedObjects(self, **_kwargs):
            raise pair_setup.dbus.exceptions.DBusException("BlueZ unavailable")

    monkeypatch.setattr(pair_setup, "_object_manager", Manager)
    assert pair_setup.bluez_support_status() == status


def test_compatibility_is_based_on_controller_features_not_vendor(monkeypatch):
    class Manager:
        def GetManagedObjects(self):
            return {"/org/bluez/hci7": {"org.bluez.Adapter1": {}}}

    monkeypatch.setattr(pair_setup, "_object_manager", lambda: Manager())

    def controller_info(command, **_kwargs):
        if command[0] == "bluetoothctl":
            return type("Result", (), {"returncode": 0, "stdout": "5.87\n"})()
        if command[2] == "0":
            return type("Result", (), {"returncode": 1, "stdout": ""})()
        return type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": (
                    "hci7: Primary controller\n"
                    "supported settings: powered ssp br/edr le advertising secure-conn\n"
                    "current settings: powered br/edr le advertising\n"
                ),
            },
        )()

    monkeypatch.setattr(pair_setup, "run_command", controller_info)
    monkeypatch.setattr(
        pair_setup,
        "bluez_support_status",
        lambda: {"active": True},
    )

    status = pair_setup.bluetooth_compatibility()

    assert status["adapter"] == "hci7"
    assert status["hardware_supported"] is True
    assert status["pairing_ready"] is True
    assert status["secure_conn"] is False
    assert "secure-conn" in status["supported_settings"]
    assert status["current_settings"] == [
        "advertising", "br/edr", "le", "powered",
    ]
    assert [item["name"] for item in status["adapters"]] == ["hci7"]


def test_bluez_5_87_without_experimental_api_stays_map_pbap_only(monkeypatch):
    class Manager:
        def GetManagedObjects(self):
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    def controller_info(command, **_kwargs):
        if command[0] == "bluetoothctl":
            return type(
                "Result",
                (),
                {"returncode": 0, "stdout": "bluetoothctl: 5.87\n", "stderr": ""},
            )()
        return type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": (
                    "hci0: Primary controller\n"
                    "supported settings: powered ssp br/edr le advertising secure-conn\n"
                    "current settings: powered br/edr le advertising\n"
                ),
            },
        )()

    monkeypatch.setattr(pair_setup, "_object_manager", lambda: Manager())
    monkeypatch.setattr(pair_setup, "run_command", controller_info)
    monkeypatch.setattr(
        pair_setup,
        "bluez_support_status",
        lambda: {"active": False, "packaged_drop_in": False},
    )

    status = pair_setup.bluetooth_compatibility()

    assert status["bluez_version"] == "5.87"
    assert status["messages_supported"] is True
    assert status["notifications_supported"] is False
    assert status["bearer_api_supported"] is False
    assert status["bearer_api_active"] is False
    assert status["pairing_ready"] is True


def test_compatibility_ignores_a_configured_adapter_bluez_does_not_have(
    monkeypatch,
):
    probed = []

    class Manager:
        def GetManagedObjects(self):
            return {"/org/bluez/hci7": {"org.bluez.Adapter1": {}}}

    def controller_info(command, **_kwargs):
        if command[0] == "bluetoothctl":
            return type("Result", (), {"returncode": 0, "stdout": "5.87\n"})()
        index = command[2]
        probed.append(index)
        if index != "7":
            return type("Result", (), {"returncode": 0, "stdout": (
                f"hci{index}: Primary controller\n"
                "supported settings: powered ssp br/edr le advertising secure-conn\n"
            )})()
        return type("Result", (), {"returncode": 0, "stdout": (
            "hci7: Primary controller\n"
            "supported settings: powered ssp br/edr le advertising secure-conn\n"
        )})()

    monkeypatch.setattr(pair_setup, "_object_manager", lambda: Manager())
    monkeypatch.setattr(pair_setup, "run_command", controller_info)
    monkeypatch.setattr(pair_setup, "bluez_support_status", lambda: {"active": True})
    monkeypatch.setattr(pair_setup.config, "ADAPTER", "hci1")

    status = pair_setup.bluetooth_compatibility()

    assert probed == ["7"]
    assert status["adapter"] == "hci7"
    assert [item["name"] for item in status["adapters"]] == ["hci7"]


def test_compatibility_lists_every_adapter_and_honors_an_explicit_choice(monkeypatch):
    monkeypatch.setattr(pair_setup.config, "ADAPTER", "hci0")

    class Manager:
        def GetManagedObjects(self):
            return {
                "/org/bluez/hci0": {"org.bluez.Adapter1": {}},
                "/org/bluez/hci1": {"org.bluez.Adapter1": {}},
            }

    monkeypatch.setattr(pair_setup, "_object_manager", lambda: Manager())

    def controller_info(command, **_kwargs):
        if command[0] == "bluetoothctl":
            return type("Result", (), {"returncode": 0, "stdout": "5.87\n"})()
        index = command[2]
        settings = (
            "powered ssp br/edr le advertising secure-conn"
            if index in {"0", "1"}
            else ""
        )
        return type(
            "Result",
            (),
            {
                "returncode": 0 if settings else 1,
                "stdout": f"hci{index}: Primary controller\nsupported settings: {settings}\n",
            },
        )()

    monkeypatch.setattr(pair_setup, "run_command", controller_info)
    monkeypatch.setattr(pair_setup, "bluez_support_status", lambda: {"active": True})

    automatic = pair_setup.bluetooth_compatibility()
    assert automatic["adapter"] == "hci0"
    assert [item["name"] for item in automatic["adapters"]] == ["hci0", "hci1"]

    selected = pair_setup.bluetooth_compatibility("hci1")
    assert selected["adapter"] == "hci1"
    assert selected["hardware_supported"] is True
    assert [item["name"] for item in selected["adapters"]] == ["hci0", "hci1"]

    monkeypatch.setattr(pair_setup.config, "ADAPTER", "hci1")
    remembered = pair_setup.bluetooth_compatibility()
    assert remembered["adapter"] == "hci1"


def test_compatibility_explains_missing_classic_transport(monkeypatch):
    monkeypatch.setattr(
        pair_setup,
        "_object_manager",
        lambda: (_ for _ in ()).throw(pair_setup.dbus.exceptions.DBusException()),
    )
    monkeypatch.setattr(
        pair_setup,
        "run_command",
        lambda *_args, **_kwargs: type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": "supported settings: powered le advertising secure-conn\n",
            },
        )(),
    )
    monkeypatch.setattr(
        pair_setup,
        "bluez_support_status",
        lambda: {"active": True},
    )

    status = pair_setup.bluetooth_compatibility("hci0")

    assert status["hardware_supported"] is False
    assert status["pairing_ready"] is False
    assert status["notifications_supported"] is False
    assert "BR/EDR" in status["issue"]


def test_btmgmt_timeout_is_advisory_and_keeps_pairing_available(monkeypatch):
    class Manager:
        @staticmethod
        def GetManagedObjects():
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    def controller_info(command, **_kwargs):
        if command[0] == "bluetoothctl":
            return type(
                "Result",
                (),
                {"returncode": 0, "stdout": "bluetoothctl: 5.87\n", "stderr": ""},
            )()
        raise pair_setup.CommandError(tuple(command), "btmgmt timed out")

    monkeypatch.setattr(pair_setup, "_object_manager", Manager)
    monkeypatch.setattr(pair_setup, "run_command", controller_info)
    monkeypatch.setattr(pair_setup, "bluez_support_status", lambda: {"active": True})

    status = pair_setup.bluetooth_compatibility("hci0")

    assert status["available"] is False
    assert status["hardware_supported"] is False
    assert status["notifications_supported"] is False
    assert status["pairing_ready"] is True
    assert status["issue"] == "btmgmt timed out"
    assert status["adapters"][0]["pairing_ready"] is True


@pytest.mark.parametrize("version,settings,missing", [
    (5, "powered ssp br/edr", "Bluetooth LE"),
    (6, "powered ssp br/edr le", "LE advertising"),
])
def test_controller_without_le_advertising_is_incompatible(monkeypatch, version, settings, missing):
    monkeypatch.setattr(
        pair_setup,
        "_object_manager",
        lambda: (_ for _ in ()).throw(pair_setup.dbus.exceptions.DBusException()),
    )
    monkeypatch.setattr(
        pair_setup,
        "run_command",
        lambda *_args, **_kwargs: type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": (
                    f"addr 02:00:00:00:00:01 version {version} manufacturer 15\n"
                    f"supported settings: {settings}\n"
                    "current settings: powered ssp br/edr\n"
                ),
            },
        )(),
    )
    monkeypatch.setattr(
        pair_setup,
        "bluez_support_status",
        lambda: {"active": False},
    )

    status = pair_setup.bluetooth_compatibility("hci0")

    assert status["hci_version"] == version
    assert status["hardware_supported"] is False
    assert status["messages_supported"] is False
    assert status["notifications_supported"] is False
    assert status["pairing_ready"] is False
    assert "Incompatible Bluetooth adapter" in status["issue"]
    assert missing in status["issue"]
    assert "Bluetooth 4.0 or newer" in status["issue"]
    assert status["adapters"][0]["pairing_ready"] is False


def test_adapter_selection_prefers_le_advertising_but_honors_explicit_choice(monkeypatch):
    monkeypatch.setattr(pair_setup.config, "ADAPTER", "hci0")

    class Manager:
        def GetManagedObjects(self):
            return {
                "/org/bluez/hci0": {"org.bluez.Adapter1": {}},
                "/org/bluez/hci1": {"org.bluez.Adapter1": {}},
            }

    def controller_info(command, **_kwargs):
        if command[0] == "bluetoothctl":
            stdout = "bluetoothctl: 5.72\n"
        else:
            # hci0 matches #143; hci1 matches the Bluetooth 4.0 MAP success in
            # #113, with LE supported but currently switched off.
            version, extra = (5, "") if command[2] == "0" else (6, "le advertising")
            stdout = (
                f"addr 02:00:00:00:00:01 version {version} manufacturer 15\n"
                f"supported settings: powered ssp br/edr {extra}\n"
                "current settings: powered ssp br/edr\n"
            )
        return type("Result", (), {"returncode": 0, "stdout": stdout})()

    monkeypatch.setattr(pair_setup, "_object_manager", Manager)
    monkeypatch.setattr(pair_setup, "run_command", controller_info)
    monkeypatch.setattr(pair_setup, "bluez_support_status", lambda: {"active": False})

    automatic = pair_setup.bluetooth_compatibility()
    assert automatic["adapter"] == "hci1"
    assert automatic["hci_version"] == 6
    assert automatic["messages_supported"] is True
    assert automatic["pairing_ready"] is True
    # BlueZ 5.72 has no bearer API to activate; ANCS is proven over GATT.
    assert automatic["notifications_supported"] is True
    assert automatic["notifications_active"] is True
    assert automatic["bearer_api_supported"] is False
    assert automatic["bearer_api_active"] is False
    # ANCS still needs LE, and this controller has it switched off (#192).
    assert automatic["le_disabled"] is True
    assert "Bluetooth Low Energy is switched off" in automatic["issue"]
    assert "le" not in automatic["current_settings"]
    assert automatic["adapters"][0]["hardware_supported"] is False

    explicit = pair_setup.bluetooth_compatibility("hci0")
    assert explicit["adapter"] == "hci0"
    assert explicit["pairing_ready"] is False


@pytest.mark.parametrize("states,requested,expected", [
    (("incompatible", "unverified"), "hci0", "hci1"),
    (("unverified", "supported"), "hci0", "hci1"),
    (("supported", "unverified"), "hci1", "hci0"),
    (("unverified", "unverified"), "hci1", "hci1"),
    (("incompatible", "incompatible"), "hci0", "hci0"),
])
def test_adapter_selection_ranks_verified_then_unverified_then_incompatible(
    monkeypatch, states, requested, expected,
):
    class Manager:
        def GetManagedObjects(self):
            return {f"/org/bluez/hci{n}": {"org.bluez.Adapter1": {}} for n in range(2)}

    def controller_info(command, **_kwargs):
        if command[0] == "bluetoothctl":
            stdout = "bluetoothctl: 5.87\n"
        else:
            state = states[int(command[2])]
            if state == "unverified":
                raise pair_setup.CommandError(tuple(command), "btmgmt timed out")
            extra = "le advertising" if state == "supported" else ""
            stdout = f"supported settings: powered ssp br/edr {extra}\n"
        return type("Result", (), {"returncode": 0, "stdout": stdout})()

    monkeypatch.setattr(pair_setup.config, "ADAPTER", requested)
    monkeypatch.setattr(pair_setup, "_object_manager", Manager)
    monkeypatch.setattr(pair_setup, "run_command", controller_info)
    monkeypatch.setattr(pair_setup, "bluez_support_status", lambda: {"active": True})
    monkeypatch.setattr(pair_setup.capabilities, "controller_hardware", lambda *_a, **_kw: {})

    automatic = pair_setup.bluetooth_compatibility()
    assert automatic["adapter"] == expected
    expected_state = states[int(expected[-1])]
    assert automatic["pairing_ready"] is (expected_state != "incompatible")
    assert automatic["hardware_supported"] is (expected_state == "supported")
    if expected_state == "unverified":
        assert automatic["issue"] == "btmgmt timed out"

    # An explicit selection must still be checked and reported as selected.
    assert pair_setup.bluetooth_compatibility(requested)["adapter"] == requested


@pytest.mark.parametrize(
    "explicit_usb_id", ["0BDA:8771", "2357:0604", "13D3:3586", "0bda:8922"],
)
def test_explicit_pairing_default_matches_only_the_selected_listed_adapter(
    monkeypatch, explicit_usb_id,
):
    class Manager:
        def GetManagedObjects(self):
            return {f"/org/bluez/hci{n}": {"org.bluez.Adapter1": {}} for n in range(3)}

    def controller_info(command, **_kwargs):
        stdout = "bluetoothctl: 5.87\n" if command[0] == "bluetoothctl" else (
            "supported settings: powered ssp br/edr le advertising secure-conn\n"
        )
        return type("Result", (), {"returncode": 0, "stdout": stdout})()

    usb_ids = {"hci0": "8087:0029", "hci1": explicit_usb_id, "hci2": "0bda:c85b"}
    monkeypatch.setattr(pair_setup, "_object_manager", Manager)
    monkeypatch.setattr(pair_setup, "run_command", controller_info)
    monkeypatch.setattr(pair_setup, "bluez_support_status", lambda: {"active": True})
    monkeypatch.setattr(
        pair_setup.capabilities, "controller_hardware",
        lambda adapter, **_kwargs: {"usb_id": usb_ids[adapter]},
    )
    for adapter, expected in (("hci0", False), ("hci1", True), ("hci2", False)):
        compatibility = pair_setup.bluetooth_compatibility(adapter)
        assert compatibility["explicit_pairing_default"] is expected
        assert compatibility["messages_supported"] is True
        assert compatibility["notifications_supported"] is True


def test_controller_snapshot_does_not_repeat_btmgmt_or_systemctl(monkeypatch):
    calls = []

    def run_command(argv, **_kwargs):
        calls.append(list(argv))
        return type(
            "Result",
            (),
            {"returncode": 0, "stdout": "bluetoothctl: 5.87\n", "stderr": ""},
        )()

    monkeypatch.setattr(pair_setup, "run_command", run_command)
    monkeypatch.setattr(pair_setup, "_adapter_dbus_fields", lambda _adapter: {})
    snapshot = pair_setup._controller_snapshot(
        "hci0",
        {
            "available": True,
            "powered": True,
            "classic": True,
            "low_energy": True,
            "advertising": True,
            "secure_pairing": True,
            "secure_conn": True,
            "hardware_supported": True,
            "messages_supported": True,
            "notifications_supported": True,
            "bearer_api_active": True,
            "manufacturer_id": 93,
            "hci_version": 11,
            "supported_settings": ["advertising", "br/edr", "le", "powered", "secure-conn"],
            "current_settings": ["br/edr", "le", "powered", "secure-conn"],
        },
    )

    assert calls == [["bluetoothctl", "--version"]]
    assert snapshot["secure_conn"] is True
    assert snapshot["current_settings"] == ["br/edr", "le", "powered", "secure-conn"]
    assert snapshot["manufacturer_id"] == 93
    assert snapshot["hci_version"] == 11
    assert snapshot["experimental"] is True
    assert snapshot["bluez_version"] == "5.87"
    assert "cod" not in snapshot
    assert "uuids" not in snapshot
    assert "experimental_features" not in snapshot


def test_adapter_dbus_fields_record_cod_uuids_and_experimental_features(
    monkeypatch,
):
    class Properties:
        @staticmethod
        def GetAll(_interface, *, timeout):
            assert timeout == 5.0
            return {
                "Class": 0x7C0408,
                "UUIDs": [
                    "00001133-0000-1000-8000-00805F9B34FB",
                    "0000111E-0000-1000-8000-00805f9b34fb",
                    "00005005-0000-1000-8000-0002ee000001",
                ],
                "ExperimentalFeatures": [
                    "d4992530-b9ec-469f-ab01-6c481c47da1c",
                    "15c0a148-c273-11ea-b3de-0242ac130004",
                    "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                ],
                "Address": "AA:BB:CC:DD:EE:FF",
                "Alias": "erik-laptop",
            }

    class Bus:
        @staticmethod
        def get_object(_service, path):
            assert path == "/org/bluez/hci1"
            return object()

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Properties())

    fields = pair_setup._adapter_dbus_fields("hci1")

    assert fields["cod"] == "0x7c0408"
    assert fields["cod_handsfree"] is True
    assert fields["uuids"] == [
        "00005005-0000-1000-8000-0002ee000001",
        "handsfree",
        "message-notification-server",
    ]
    assert fields["experimental_features"] == [
        "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "debug",
        "ll-privacy",
    ]
    assert "Address" not in fields
    assert "Alias" not in fields


def test_adapter_dbus_fields_omit_missing_experimental_features(monkeypatch):
    class Properties:
        @staticmethod
        def GetAll(_interface, *, timeout):
            return {"Class": 0x000000, "UUIDs": []}

    monkeypatch.setattr(
        pair_setup, "get_system_bus",
        lambda: type("Bus", (), {"get_object": staticmethod(lambda *_args: object())})(),
    )
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Properties())

    fields = pair_setup._adapter_dbus_fields("hci0")

    assert fields["cod"] == "0x000000"
    assert fields["cod_handsfree"] is False
    assert fields["uuids"] == []
    assert "experimental_features" not in fields


def test_adapter_dbus_fields_are_empty_when_bluez_is_unavailable(monkeypatch):
    monkeypatch.setattr(
        pair_setup,
        "get_system_bus",
        lambda: (_ for _ in ()).throw(pair_setup.dbus.exceptions.DBusException()),
    )

    assert pair_setup._adapter_dbus_fields("hci0") == {}


def test_controller_snapshot_includes_adapter_dbus_fields(monkeypatch):
    monkeypatch.setattr(
        pair_setup,
        "run_command",
        lambda *_args, **_kwargs: type(
            "Result", (), {"returncode": 0, "stdout": "bluetoothctl: 5.87\n", "stderr": ""},
        )(),
    )
    monkeypatch.setattr(
        pair_setup,
        "_adapter_dbus_fields",
        lambda adapter: {
            "cod": "0x240408",
            "cod_handsfree": True,
            "uuids": ["message-notification-server"],
            "experimental_features": ["debug"],
        } if adapter == "hci0" else {},
    )

    snapshot = pair_setup._controller_snapshot(
        "hci0",
        {
            "available": True,
            "powered": True,
            "classic": True,
            "low_energy": True,
            "advertising": True,
            "secure_pairing": True,
            "hardware_supported": True,
            "bearer_api_active": True,
        },
    )

    assert snapshot["cod"] == "0x240408"
    assert snapshot["cod_handsfree"] is True
    assert snapshot["uuids"] == ["message-notification-server"]
    assert snapshot["experimental_features"] == ["debug"]


def test_backend_restart_does_not_create_per_user_enablement(monkeypatch):
    calls = []
    monkeypatch.setattr(
        pair_setup,
        "run_command",
        lambda command, **_kwargs: calls.append(command),
    )

    pair_setup._restart_user_service()

    assert calls == [
        ["/usr/bin/systemctl", "--user", "daemon-reload"],
        ["/usr/bin/systemctl", "--user", "restart", "blueferry.service"],
    ]


def _compatible(
    monkeypatch,
    *,
    notifications: bool = True,
    hardware: bool = True,
    issue: str = "",
) -> None:
    monkeypatch.setattr(
        pair_setup,
        "bluetooth_compatibility",
        lambda _adapter: {
            "hardware_supported": hardware,
            "notifications_supported": notifications,
            "bearer_api_active": True,
            "low_energy": True,
            "advertising": True,
            "issue": issue,
        },
    )
    monkeypatch.setattr(pair_setup, "_prefer_bearer", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "_prefer_bredr", lambda _path: None)
    monkeypatch.setattr(
        pair_setup,
        "_pairable_window",
        lambda *_args, **_kwargs: nullcontext(),
    )
    monkeypatch.setattr(pair_setup, "_activate_obex_mns", lambda: None)
    monkeypatch.setattr(pair_setup, "_wait_for_classic_settled", lambda _path, **_kwargs: None)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_daemon_transports",
        lambda **_kwargs: pair_setup.PairingTransports(True, True, True),
    )


def test_complete_pairing_starts_profiles_while_pairing_advert_is_active(monkeypatch):
    device = _device(paired=True)
    calls = []
    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: device)
    _compatible(monkeypatch)
    monkeypatch.setattr(
        bluez_setup,
        "prepare_classic",
        lambda **kwargs: calls.append(("prepare_classic", kwargs["adapter"])) or True,
    )
    monkeypatch.setattr(
        bluez_setup,
        "register_advert",
        lambda adapter, **_kwargs: calls.append(("advert", adapter)) or True,
    )
    monkeypatch.setattr(
        bluez_setup,
        "unregister_advert",
        lambda adapter: calls.append(("unregister", adapter)),
    )
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: calls.append("trust"))
    monkeypatch.setattr(
        pair_setup,
        "_prefer_bearer",
        lambda path, kind: calls.append((f"prefer-{kind}", path)),
    )
    monkeypatch.setattr(pair_setup, "write_local_env", lambda *_args: calls.append("config"))
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_classic_settled",
        lambda path, **_kwargs: calls.append(("classic-settled", path)),
    )
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: calls.append("restart"))

    def wait_for_transports(*, transports_changed, **_kwargs):
        state = pair_setup.PairingTransports(True, True, True)
        transports_changed(state)
        return state

    monkeypatch.setattr(pair_setup, "_wait_for_daemon_transports", wait_for_transports)
    result = pair_setup.complete_pairing(
        device.mac,
        _allow_headless=True,
        transports_changed=lambda state: calls.append(("transports", state.as_tuple())),
    )

    assert result.device.mac == device.mac
    assert result.ancs == "connected"
    assert result.ancs_ready is True
    assert calls == [
        ("prepare_classic", "hci0"),
        "trust",
        ("prefer-bredr", device.device_path),
        ("classic-settled", device.device_path),
        ("prefer-le", device.device_path),
        ("advert", "hci0"),
        "config",
        "restart",
        ("transports", (True, True, True)),
        ("unregister", "hci0"),
    ]


@pytest.mark.parametrize(
    "compatibility,ancs_ready",
    [(True, False), (False, False), (False, True)],
)
def test_pairing_continues_when_solicitation_is_unavailable(
    monkeypatch,
    caplog,
    compatibility,
    ancs_ready,
):
    device = _device(paired=True)
    policy = pair_setup.resolve_pairing_policy(
        {
            "notifications_supported": True,
            "low_energy": True,
            "advertising": True,
        },
        force_compatibility=compatibility,
        interactive=False,
    )
    attempt = pair_setup.quirks_report.start_attempt(interactive=False)
    calls = []

    monkeypatch.setattr(
        pair_setup,
        "_prepare_pairing",
        lambda *_args, **_kwargs: pair_setup._PairingPreparation(
            device=device,
            adapter="hci0",
            policy=policy,
        ),
    )
    monkeypatch.setattr(
        pair_setup,
        "_prepare_classic_transport",
        lambda adapter, _attempt: calls.append(("prepare", adapter)),
    )
    monkeypatch.setattr(
        pair_setup,
        "_run_pairing_transaction",
        lambda *_args, **_kwargs: calls.append(("pair", device.mac)) or device,
    )
    monkeypatch.setattr(
        pair_setup,
        "_trust_and_settle",
        lambda selected, _attempt, **_kwargs: calls.append(("settle", selected.mac)),
    )
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        bluez_setup, "unregister_advert",
        lambda *_args: pytest.fail("a failed advertisement must not be unregistered"),
    )
    monkeypatch.setattr(
        pair_setup,
        "write_local_env",
        lambda mac, adapter, ancs_enabled=True: calls.append(
            ("config", mac, adapter, ancs_enabled)
        ),
    )
    monkeypatch.setattr(
        pair_setup, "_restart_user_service", lambda: calls.append("restart"),
    )
    monkeypatch.setattr(
        pair_setup, "_wait_for_daemon_transports",
        lambda *, notifications_supported, **_kwargs: calls.append(
            ("transports", notifications_supported)
        ) or pair_setup.PairingTransports(map=True, pbap=True, ancs=ancs_ready),
    )
    monkeypatch.setattr(pair_setup, "_device", lambda *_args, **_kwargs: device)

    outcome = pair_setup._execute_pairing(
        device.mac,
        compatibility_mode=compatibility,
        attempt=attempt,
    )

    assert outcome.transports == pair_setup.PairingTransports(
        map=True,
        pbap=True,
        ancs=ancs_ready,
    )
    assert outcome.ancs_enabled is not compatibility
    assert outcome.ancs == (
        "disabled" if compatibility else "connected" if ancs_ready else "daemon connecting"
    )
    assert calls == [
        ("prepare", "hci0"),
        ("pair", device.mac),
        ("settle", device.mac),
        ("config", device.mac, "hci0", not compatibility),
        "restart",
        ("transports", not compatibility),
    ]
    assert "ANCS solicitation is unavailable; continuing with MAP/PBAP" in caplog.text
    assert [entry["event"] for entry in attempt["timeline"]] == [
        "start",
        "advert_register_sent",
        "advert_unavailable",
        "daemon_restart_sent",
        "daemon_restarted",
    ]


def _stub_execute_pairing_body(monkeypatch, device, *, pair=None, prepare=None):
    policy = pair_setup.resolve_pairing_policy(
        {
            "notifications_supported": True,
            "low_energy": True,
            "advertising": True,
        }
    )
    monkeypatch.setattr(
        pair_setup,
        "_prepare_pairing",
        lambda *_args, **_kwargs: pair_setup._PairingPreparation(
            device=device,
            adapter="hci0",
            policy=policy,
        ),
    )
    monkeypatch.setattr(
        pair_setup,
        "_prepare_classic_transport",
        prepare or (lambda *_args, **_kwargs: None),
    )
    monkeypatch.setattr(
        pair_setup,
        "_run_pairing_transaction",
        pair or (lambda *_args, **_kwargs: device),
    )
    monkeypatch.setattr(pair_setup, "_trust_and_settle", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "unregister_advert", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        pair_setup,
        "_handoff_to_daemon",
        lambda *_args, **_kwargs: pair_setup.PairingTransports(True, True, True),
    )
    monkeypatch.setattr(pair_setup, "_device", lambda *_args, **_kwargs: device)


@pytest.mark.parametrize("fail", [False, True])
def test_pairing_removes_old_audio_restrictions_before_connect(tmp_path, monkeypatch, fail):
    from blueferry.wireplumber_policy import LegacyPhoneAudioPolicy

    path = tmp_path / "99-blueferry-keep-phone-audio.conf"
    path.write_text("monitor.bluez.properties = { bluez5.roles = [ a2dp_source ] }")
    calls = []
    monkeypatch.setattr(
        pair_setup, "_wait_for_pairing_audio_profiles",
        lambda adapter: calls.append(("profiles", adapter)),
    )
    policy = LegacyPhoneAudioPolicy(
        path=path, active=lambda: True, restart=lambda: calls.append("restart"),
    )
    monkeypatch.setattr(pair_setup, "LegacyPhoneAudioPolicy", lambda **kw: policy)
    monkeypatch.setattr(
        pair_setup, "_remove_legacy_phone_audio_policy", _REAL_REMOVE_PHONE_AUDIO_POLICY,
    )
    # An old saved opt-in must not reinstall the restriction.
    monkeypatch.setenv("BLUEFERRY_KEEP_PHONE_AUDIO_ON_PHONE", "true")
    device = _device(paired=False)

    def prepare(*_args, **_kwargs):
        assert not path.exists()
        assert calls == ["restart"]
        calls.append("classic")

    def pair(*_args, **_kwargs):
        assert not path.exists()
        calls.append("connect")
        if fail:
            raise pair_setup.PairingError("confirmation cancelled")
        return _device(paired=True)

    _stub_execute_pairing_body(monkeypatch, device, prepare=prepare, pair=pair)
    attempt = pair_setup.quirks_report.start_attempt(interactive=True)
    if fail:
        with pytest.raises(pair_setup.PairingError, match="confirmation cancelled"):
            pair_setup._execute_pairing(device.mac, attempt=attempt)
    else:
        pair_setup._execute_pairing(device.mac, attempt=attempt)
    assert calls == ["restart", "classic", ("profiles", "hci0"), "connect"]
    assert not path.exists()
    assert attempt["timeline"][1]["event"] == "phone_audio_policy_removed"


def test_pairing_cleanup_waits_for_wireplumber(monkeypatch):
    constructed = []

    class Policy:
        def __init__(self, **kwargs):
            constructed.append(kwargs)

        def remove(self):
            return True

    monkeypatch.setattr(pair_setup, "LegacyPhoneAudioPolicy", Policy)
    attempt = pair_setup.quirks_report.start_attempt(interactive=False)
    _REAL_REMOVE_PHONE_AUDIO_POLICY(attempt)
    assert constructed == [{"wait_for_restart": True}]
    assert attempt["timeline"][-1]["event"] == "phone_audio_policy_removed"
    assert attempt["timeline"][-1]["changed"] is True


def test_pairing_holds_audio_guard_for_the_transaction_and_releases_on_error(monkeypatch):
    from blueferry.audio_activity import audio_activity

    def execute(*_args, **_kwargs):
        with pytest.raises(BlockingIOError), audio_activity(blocking=False):
            pass
        raise pair_setup.PairingError("test cancellation")

    monkeypatch.setattr(pair_setup, "_execute_pairing", execute)
    monkeypatch.setattr(pair_setup, "_record_pairing_report", lambda *_a, **_k: None)
    with pytest.raises(pair_setup.PairingError, match="test cancellation"):
        pair_setup.complete_pairing("AA:BB:CC:DD:EE:FF", confirmation=lambda _code: True)
    with audio_activity(blocking=False):
        pass


@pytest.mark.parametrize("ready", [True, False])
def test_pairing_waits_for_an_actual_audio_role(monkeypatch, ready):
    from types import SimpleNamespace

    path = []
    source_only = ["0000110a-0000-1000-8000-00805f9b34fb"]
    roles = source_only.copy()
    props = SimpleNamespace(Get=lambda *_args, **_kwargs: roles)
    bus = SimpleNamespace(get_object=lambda _service, adapter: path.append(adapter) or props)
    monkeypatch.setattr(pair_setup, "get_system_bus", lambda: bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda obj, _iface: obj)

    def dispatch(_deadline, done):
        assert done() is False  # A source alone cannot connect to the iPhone's source.
        if ready:
            roles.append("0000110b-0000-1000-8000-00805f9b34fb")
        return done()

    monkeypatch.setattr(pair_setup, "_dispatching_wait", dispatch)
    if ready:
        _REAL_WAIT_AUDIO_PROFILES("hci1")
    else:
        with pytest.raises(pair_setup.PairingError, match="audio profiles are unavailable"):
            _REAL_WAIT_AUDIO_PROFILES("hci1")
    assert path == ["/org/bluez/hci1"]


@pytest.mark.parametrize("paired,explicit", [(True, False), (False, True), (False, False)])
def test_audio_readiness_only_gates_new_connect_first_bonds(monkeypatch, paired, explicit):
    device = _device(paired=paired)
    _stub_execute_pairing_body(monkeypatch, device)
    policy = pair_setup.resolve_pairing_policy(
        {"notifications_supported": True}, force_explicit_pairing=explicit,
    )
    monkeypatch.setattr(
        pair_setup, "_prepare_pairing",
        lambda *_args, **_kwargs: pair_setup._PairingPreparation(device, "hci0", policy),
    )
    waited = []
    monkeypatch.setattr(pair_setup, "_wait_for_pairing_audio_profiles", waited.append)
    pair_setup._execute_pairing(
        device.mac, attempt=pair_setup.quirks_report.start_attempt(interactive=True),
    )
    assert waited == (["hci0"] if not paired and not explicit else [])


def test_failed_solicitation_is_recorded_without_claiming_an_active_advert(monkeypatch):
    device = _device(paired=True)
    policy = pair_setup.resolve_pairing_policy(
        {
            "notifications_supported": True,
            "low_energy": True,
            "advertising": True,
        }
    )
    attempt = pair_setup.quirks_report.start_attempt(interactive=False)
    resources = pair_setup._PairingResources()
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: False)

    pair_setup._register_solicitation(
        device,
        "hci0",
        policy,
        attempt,
        resources,
    )

    assert resources.advert_registered is False
    assert attempt["timeline"][-1]["event"] == "advert_unavailable"


def test_unverified_controller_reaches_the_real_pairing_transaction(
    monkeypatch,
    caplog,
):
    device = _device(paired=True)
    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: device)
    _compatible(
        monkeypatch,
        notifications=False,
        hardware=False,
        issue="btmgmt timed out",
    )
    monkeypatch.setattr(
        bluez_setup,
        "prepare_classic",
        lambda **_kwargs: (_ for _ in ()).throw(
            pair_setup.PairingError("real Bluetooth operation failed")
        ),
    )

    with pytest.raises(pair_setup.PairingError, match="real Bluetooth operation failed"):
        pair_setup.complete_pairing(device.mac, _allow_headless=True)

    assert "continuing with pairing" in caplog.text


@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("compatibility_mode", [False, True])
def test_incompatible_adapter_stops_before_setup_changes(monkeypatch, paired, compatibility_mode):
    device = _device(paired=paired)
    monkeypatch.setattr(pair_setup, "_device", lambda *_args, **_kwargs: device)
    compatibility = {
        "available": True, "hardware_supported": False, "pairing_ready": False,
        "notifications_supported": False, "low_energy": False, "advertising": False,
        "issue": "Incompatible Bluetooth adapter: missing Bluetooth LE and LE advertising",
    }
    monkeypatch.setattr(pair_setup, "bluetooth_compatibility", lambda *_args: compatibility)
    monkeypatch.setattr(pair_setup, "_controller_snapshot", lambda *_args: compatibility)
    monkeypatch.setattr(
        pair_setup, "_remove_legacy_phone_audio_policy",
        lambda *_args: pytest.fail("incompatible adapter changed system configuration"),
    )
    with pytest.raises(pair_setup.PairingError, match="Incompatible Bluetooth adapter"):
        pair_setup._execute_pairing(
            device.mac, compatibility_mode=compatibility_mode,
            attempt=pair_setup.quirks_report.start_attempt(interactive=False),
        )


def test_complete_pairing_prepares_the_selected_adapter_not_a_leftover_bond(
    monkeypatch,
):
    leftover = _device(paired=True)
    phone = pair_setup.PairedDevice(
        mac=leftover.mac,
        name=leftover.name,
        icon=leftover.icon,
        trusted=True,
        connected=False,
        paired=True,
        adapter_path="/org/bluez/hci1",
        device_path="/org/bluez/hci1/dev_02_00_00_00_00_01",
        uuids=leftover.uuids,
        services_resolved=True,
    )
    prepared = []
    saved = []
    monkeypatch.setattr(pair_setup, "list_devices", lambda: [leftover, phone])
    _compatible(monkeypatch)
    monkeypatch.setattr(
        bluez_setup,
        "prepare_classic",
        lambda **kwargs: prepared.append(kwargs["adapter"]) or True,
    )
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "unregister_advert", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "_prefer_bredr", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "_activate_obex_mns", lambda: None)
    monkeypatch.setattr(pair_setup, "_wait_for_classic_settled", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        pair_setup, "write_local_env",
        lambda mac, adapter=None: saved.append((mac, adapter)),
    )
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: None)
    monkeypatch.setattr(
        pair_setup, "_wait_for_daemon_transports",
        lambda **_kwargs: pair_setup.PairingTransports(True, True, True),
    )
    monkeypatch.setattr(pair_setup, "_adapter_dbus_fields", lambda _adapter: {})
    monkeypatch.setattr(pair_setup, "_le_bearer_snapshot", lambda _path: {
        "present": False, "paired": False, "bonded": False, "connected": False,
    })
    monkeypatch.setattr(pair_setup, "_bluetooth_session_owners", lambda: [])

    result = pair_setup.complete_pairing(
        phone.mac, adapter="hci1", _allow_headless=True
    )

    assert result.device.mac == phone.mac
    assert prepared == ["hci1"]
    assert saved == [(phone.mac, "hci1")]


def test_busy_adapter_during_pairing_reports_retry_hint(monkeypatch):
    """btmgmt Busy reaches the user as a retry hint, not a traceback."""
    activated = []
    monkeypatch.setattr(
        bluez_setup,
        "prepare_classic",
        lambda **_kwargs: (_ for _ in ()).throw(
            bluez_setup.CodAdapterBusy(bluez_setup.COD_ADAPTER_BUSY_MESSAGE)
        ),
    )
    monkeypatch.setattr(pair_setup, "_activate_obex_mns", lambda: activated.append(True))

    with pytest.raises(pair_setup.PairingError) as failure:
        pair_setup._prepare_classic_transport(
            "hci0", pair_setup.quirks_report.start_attempt(interactive=False),
        )

    assert "try again in a few seconds" in str(failure.value)
    assert activated == []


def test_classic_connect_requires_observable_settled_connection(monkeypatch):
    calls = []

    class Interface:
        def Connect(self, *, reply_handler, **_kwargs):
            calls.append("connect")
            reply_handler()

    class Bus:
        @staticmethod
        def get_object(*_args):
            return object()

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Interface())
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_classic_settled",
        lambda path, **kwargs: calls.append(("settled", path, kwargs["timeout"])),
    )

    pair_setup._connect_classic(
        "/org/bluez/hci0/dev_02_00_00_00_00_01",
        settle=True,
        timeout=1.0,
    )

    assert calls == [
        "connect",
        ("settled", "/org/bluez/hci0/dev_02_00_00_00_00_01", 1.0),
    ]


def test_classic_connect_distinguishes_a_missing_bluez_device(monkeypatch):
    class Interface:
        @staticmethod
        def Connect(*, error_handler, **_kwargs):
            error_handler(
                pair_setup.dbus.exceptions.DBusException(
                    'Method "Connect" does not exist',
                    name="org.freedesktop.DBus.Error.UnknownObject",
                )
            )

    class Bus:
        @staticmethod
        def get_object(*_args):
            return object()

    attempt = {"timeline": []}
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Interface())
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_classic_settled",
        lambda *_args, **_kwargs: pytest.fail("non-settling connect settled"),
    )

    with pytest.raises(pair_setup._ConnectDeviceMissing, match="does not exist"):
        pair_setup._connect_classic(
            "/org/bluez/hci0/dev_02_00_00_00_00_01",
            settle=False,
            timeout=1.0,
            attempt=attempt,
        )

    assert [event["event"] for event in attempt["timeline"]] == [
        "classic_connect_sent",
        "classic_connect_failed",
    ]
    assert attempt["timeline"][-1]["error"] == (
        "org.freedesktop.DBus.Error.UnknownObject"
    )


def test_classic_connect_treats_late_paired_as_success(monkeypatch):
    calls = []

    class Interface:
        @staticmethod
        def Connect(*, error_handler, **_kwargs):
            error_handler(
                pair_setup.dbus.exceptions.DBusException(
                    "br-connection-unknown",
                    name="org.bluez.Error.Failed",
                )
            )

        @staticmethod
        def Get(_interface, name, *, timeout):
            calls.append(("get", name, timeout))
            return name == "Paired"

    class Bus:
        @staticmethod
        def get_object(*_args):
            return object()

    attempt = {"timeline": []}
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Interface())
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_classic_settled",
        lambda path, **kwargs: calls.append(("settled", path)),
    )

    pair_setup._connect_classic(
        "/org/bluez/hci0/dev_02_00_00_00_00_01",
        settle=True,
        timeout=1.0,
        attempt=attempt,
    )

    assert ("get", "Paired", 1.0) in calls
    assert calls[-1] == (
        "settled",
        "/org/bluez/hci0/dev_02_00_00_00_00_01",
    )
    assert [event["event"] for event in attempt["timeline"]] == [
        "classic_connect_sent",
        "classic_connect_failed",
        "classic_connect_paired_after_error",
        "classic_connect_replied",
    ]
    assert attempt["timeline"][2]["message"] == "br-connection-unknown"


def test_classic_connect_still_fails_when_pairing_does_not_finish(monkeypatch):
    class Interface:
        @staticmethod
        def Connect(*, error_handler, **_kwargs):
            error_handler(
                pair_setup.dbus.exceptions.DBusException(
                    "br-connection-unknown",
                    name="org.bluez.Error.Failed",
                )
            )

        @staticmethod
        def Get(_interface, _name, *, timeout):
            return False

    class Bus:
        @staticmethod
        def get_object(*_args):
            return object()

    monkeypatch.setattr(pair_setup, "CONNECT_REFUSED_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Interface())

    with pytest.raises(pair_setup.PairingError, match="br-connection-unknown"):
        pair_setup._connect_classic(
            "/org/bluez/hci0/dev_02_00_00_00_00_01",
            settle=False,
            timeout=1.0,
        )


@pytest.mark.parametrize(("name", "message", "expected"), [
    ("org.bluez.Error.Failed", "br-connection-key-missing", "did not accept the pairing"),
    ("org.bluez.Error.Failed", "br-connection-timeout", "connection to the iPhone was lost"),
    ("org.bluez.Error.Failed", "br-connection-busy", r"\(br-connection-busy\)"),
    ("org.freedesktop.DBus.Error.NoReply", "Did not receive a reply", "did not accept"),
])
def test_connect_failures_are_explained(name, message, expected):
    assert re.search(expected, pair_setup._connect_problem(name, message))


@pytest.mark.parametrize("vanishes", [False, True])
def test_classic_connect_gives_up_when_the_link_is_gone(monkeypatch, vanishes):
    # BlueZ never answers Connect when the iPhone refuses to pair early on.
    now = [0.0]

    class Interface:
        @staticmethod
        def Connect(**_kwargs):
            pass

        @staticmethod
        def Get(_interface, name, *, timeout):
            if name != "Connected" or now[0] < 2:
                return False
            if now[0] < 4:
                return True
            if vanishes:
                raise pair_setup.dbus.exceptions.DBusException(
                    "gone", name="org.freedesktop.DBus.Error.UnknownObject",
                )
            return False

    attempt = {"timeline": []}
    monkeypatch.setattr(
        pair_setup, "get_system_bus",
        lambda: SimpleNamespace(get_object=lambda *_args: object()),
    )
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Interface())
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        pair_setup.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds),
    )

    with pytest.raises(pair_setup.PairingError, match="did not accept the pairing"):
        pair_setup._connect_classic("/device", settle=False, timeout=60.0, attempt=attempt)

    assert 4 + pair_setup.CONNECT_LINK_LOST_SECONDS <= now[0] < 12
    assert attempt["timeline"][-1]["event"] == "classic_connect_unanswered"


def test_classic_settling_reconnects_once_when_the_iphone_hangs_up(monkeypatch):
    # An iPhone closes a link without services after about a second (#270).
    now = [0.0]
    connects = []

    class Interface:
        @staticmethod
        def Connect(**_kwargs):
            connects.append(now[0])

        @staticmethod
        def Get(_interface, _name, *, timeout):
            return now[0] < 1 or (bool(connects) and now[0] > connects[0] + 2)

    attempt = {"timeline": []}
    monkeypatch.setattr(
        pair_setup, "get_system_bus",
        lambda: SimpleNamespace(get_object=lambda *_args: object()),
    )
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Interface())
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        pair_setup.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds),
    )

    pair_setup._wait_for_classic_settled("/device", attempt=attempt)

    assert len(connects) == 1
    assert [event["event"] for event in attempt["timeline"]] == [
        "classic_connected", "classic_reconnect_sent", "classic_connected",
        "classic_settled",
    ]


@pytest.mark.parametrize("refused", [True, False])
@pytest.mark.parametrize("new_bond", [True, False])
def test_a_new_bond_settles_when_nothing_here_keeps_the_link_open(
    monkeypatch, refused, new_bond,
):
    # Without a Bluetooth audio service, BlueZ refuses to connect or the iPhone
    # hangs up again (#270).
    now = [0.0]
    connects = []

    class Interface:
        @staticmethod
        def Connect(*, error_handler, **_kwargs):
            connects.append(now[0])
            if refused:
                error_handler(pair_setup.dbus.exceptions.DBusException(
                    "br-connection-profile-unavailable",
                    name="org.bluez.Error.NotAvailable",
                ))

        @staticmethod
        def Get(_interface, _name, *, timeout):
            return now[0] < 1 or (
                not refused and bool(connects) and 1 < now[0] - connects[0] < 3)

    attempt = {"timeline": []}
    monkeypatch.setattr(
        pair_setup, "get_system_bus",
        lambda: SimpleNamespace(get_object=lambda *_args: object()),
    )
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Interface())
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        pair_setup.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds),
    )

    if new_bond:
        pair_setup._wait_for_classic_settled("/device", attempt=attempt, new_bond=True)
        assert now[0] < 6
        assert attempt["timeline"][-1]["event"] == "classic_idle"
    else:
        with pytest.raises(pair_setup.PairingError, match="did not settle"):
            pair_setup._wait_for_classic_settled("/device", attempt=attempt)
    assert len(connects) == 1


def test_a_saved_pairing_that_does_not_connect_says_how_to_start_over(monkeypatch):
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "_prefer_bearer", lambda *_args: None)

    def not_settled(*_args, **_kwargs):
        raise pair_setup.PairingError("did not settle")

    monkeypatch.setattr(pair_setup, "_wait_for_classic_settled", not_settled)
    device = _device(paired=True)

    with pytest.raises(pair_setup.PairingError, match="unpair the iPhone here"):
        pair_setup._trust_and_settle(device, {}, already_paired=True)
    with pytest.raises(pair_setup.PairingError, match="did not settle"):
        pair_setup._trust_and_settle(device, {})


def test_classic_connect_does_not_wait_on_access_denied(monkeypatch):
    gets = []

    class Interface:
        @staticmethod
        def Connect(*, error_handler, **_kwargs):
            error_handler(
                pair_setup.dbus.exceptions.DBusException(
                    "Permission denied",
                    name="org.freedesktop.DBus.Error.AccessDenied",
                )
            )

        @staticmethod
        def Get(_interface, _name, *, timeout):
            gets.append(True)
            return False

    class Bus:
        @staticmethod
        def get_object(*_args):
            return object()

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Interface())

    with pytest.raises(pair_setup.PairingError, match="Permission denied"):
        pair_setup._connect_classic(
            "/org/bluez/hci0/dev_02_00_00_00_00_01",
            settle=False,
            timeout=1.0,
        )
    assert gets == []


def test_pairing_rediscovery_waits_for_exact_device_on_selected_adapter(
    monkeypatch,
):
    same_phone_other_adapter = _device(paired=False)
    other_phone = _device(paired=False)
    other_phone.mac = "02:00:00:00:00:02"
    other_phone.adapter_path = "/org/bluez/hci1"
    other_phone.device_path = "/org/bluez/hci1/dev_02_00_00_00_00_02"
    target = _device(paired=False)
    target.adapter_path = "/org/bluez/hci1"
    target.device_path = "/org/bluez/hci1/dev_02_00_00_00_00_01"
    snapshots = [
        [same_phone_other_adapter, other_phone],
        [same_phone_other_adapter, other_phone],
        [same_phone_other_adapter, other_phone, target],
    ]
    calls = []
    elapsed = 0.0

    class Adapter:
        @staticmethod
        def StartDiscovery():
            calls.append("start")

        @staticmethod
        def StopDiscovery():
            calls.append("stop")

    class Bus:
        @staticmethod
        def get_object(service, path):
            calls.append((service, path))
            return Adapter()

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    attempt = {"timeline": []}
    monkeypatch.setattr(pair_setup, "list_devices", lambda: snapshots.pop(0))
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda value, _iface: value)
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(pair_setup.time, "sleep", sleep)

    with pair_setup._rediscover_pairing_device(
        target.mac,
        adapter="hci1",
        timeout=1.0,
        attempt=attempt,
    ) as result:
        assert calls == [
            ("org.bluez", "/org/bluez/hci1"),
            "start",
        ]

    assert result == target
    assert calls == [
        ("org.bluez", "/org/bluez/hci1"),
        "start",
        "stop",
    ]
    assert [event["event"] for event in attempt["timeline"]] == [
        "pairing_device_rediscovery_started",
        "pairing_device_rediscovered",
    ]


def test_pairing_rediscovery_leaves_an_existing_scan_running(monkeypatch):
    target = _device(paired=False)
    devices = iter([None, target])

    class Adapter:
        @staticmethod
        def StartDiscovery():
            raise pair_setup.dbus.exceptions.DBusException(
                "Discovery already in progress",
                name="org.bluez.Error.InProgress",
            )

        @staticmethod
        def StopDiscovery():
            pytest.fail("BlueFerry did not start this discovery session")

    class Bus:
        @staticmethod
        def get_object(_service, _path):
            return Adapter()

    monkeypatch.setattr(
        pair_setup,
        "_find_device",
        lambda _mac, **_kwargs: next(devices),
    )
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda value, _iface: value)

    with pair_setup._rediscover_pairing_device(
        target.mac,
        adapter="hci0",
        timeout=1.0,
    ) as result:
        assert result == target


def test_post_pair_bearer_preference_is_forced_to_bredr(monkeypatch):
    calls = []

    class Properties:
        @staticmethod
        def Set(interface, name, value):
            calls.append((interface, name, str(value)))

    class Bus:
        @staticmethod
        def get_object(service, path):
            calls.append((service, path))
            return object()

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(
        pair_setup.dbus,
        "Interface",
        lambda _obj, interface: (
            calls.append(("interface", interface)) or Properties()
        ),
    )

    pair_setup._prefer_bredr("/org/bluez/hci0/dev_02_00_00_00_00_01")

    assert calls == [
        ("org.bluez", "/org/bluez/hci0/dev_02_00_00_00_00_01"),
        ("interface", "org.freedesktop.DBus.Properties"),
        ("org.bluez.Device1", "PreferredBearer", "bredr"),
    ]


def test_post_pair_bearer_preference_can_select_le(monkeypatch):
    calls = []

    class Properties:
        @staticmethod
        def Set(interface, name, value):
            calls.append((interface, name, str(value)))

    class Bus:
        @staticmethod
        def get_object(service, path):
            calls.append((service, path))
            return object()

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(
        pair_setup.dbus,
        "Interface",
        lambda _obj, interface: (
            calls.append(("interface", interface)) or Properties()
        ),
    )

    pair_setup._prefer_bearer("/org/bluez/hci0/dev_02_00_00_00_00_01", "le")

    assert calls[-1] == ("org.bluez.Device1", "PreferredBearer", "le")


def test_pairable_window_enables_and_restores_pairable_only(monkeypatch):
    state = {"Pairable": False, "Discoverable": False}
    calls = []

    class Properties:
        @staticmethod
        def Get(_interface, name, *, timeout):
            calls.append(("get", name))
            return state[name]

        @staticmethod
        def Set(_interface, name, value, *, timeout):
            calls.append(("set", name, bool(value)))
            state[name] = bool(value)

    class Bus:
        @staticmethod
        def get_object(_service, path):
            assert path == "/org/bluez/hci0"
            return object()

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Properties())
    attempt = {"timeline": []}

    with pair_setup._pairable_window("hci0", attempt=attempt):
        assert state == {"Pairable": True, "Discoverable": False}

    assert state == {"Pairable": False, "Discoverable": False}
    assert calls == [
        ("get", "Pairable"),
        ("set", "Pairable", True),
        ("set", "Pairable", False),
    ]
    assert attempt["timeline"][-1]["event"] == "pairable_window_open"


def test_pairable_window_restores_after_an_error(monkeypatch):
    state = {"Pairable": False, "Discoverable": True}

    class Properties:
        @staticmethod
        def Get(_interface, name, *, timeout):
            return state[name]

        @staticmethod
        def Set(_interface, name, value, *, timeout):
            state[name] = bool(value)

    monkeypatch.setattr(
        pair_setup,
        "get_system_bus",
        type("Bus", (), {"get_object": staticmethod(lambda *_args: object())}),
    )
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: Properties())

    with pytest.raises(RuntimeError, match="pairing failed"):
        with pair_setup._pairable_window("hci1"):
            assert state["Pairable"] is True
            assert state["Discoverable"] is True
            raise RuntimeError("pairing failed")

    assert state == {"Pairable": False, "Discoverable": True}


def test_post_pair_bearer_preference_is_optional_when_bluez_omits_it(monkeypatch):
    class Properties:
        @staticmethod
        def Set(_interface, _name, _value):
            raise pair_setup.dbus.exceptions.DBusException(
                "No such property 'PreferredBearer'",
                name="org.bluez.Error.InvalidArguments",
            )

    class Bus:
        @staticmethod
        def get_object(_service, _path):
            return object()

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda _obj, _iface: Properties())

    pair_setup._prefer_bredr("/org/bluez/hci0/dev_02_00_00_00_00_01")


def test_post_pair_bearer_preference_still_fails_on_unexpected_errors(monkeypatch):
    class Properties:
        @staticmethod
        def Set(_interface, _name, _value):
            raise pair_setup.dbus.exceptions.DBusException(
                "Permission denied",
                name="org.freedesktop.DBus.Error.AccessDenied",
            )

    class Bus:
        @staticmethod
        def get_object(_service, _path):
            return object()

    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda _obj, _iface: Properties())

    with pytest.raises(pair_setup.PairingError, match="Permission denied"):
        pair_setup._prefer_bredr("/org/bluez/hci0/dev_02_00_00_00_00_01")


def test_obex_mns_is_activated_before_pairing(monkeypatch):
    calls = []

    class Peer:
        @staticmethod
        def Ping(*, timeout):
            calls.append(("ping", timeout))

    class Bus:
        @staticmethod
        def get_object(service, path):
            calls.append((service, path))
            return object()

    monkeypatch.setattr(pair_setup, "get_session_bus", Bus)
    monkeypatch.setattr(
        pair_setup.dbus,
        "Interface",
        lambda _object, interface: calls.append(("interface", interface)) or Peer(),
    )

    pair_setup._activate_obex_mns()

    assert calls == [
        ("org.bluez.obex", "/org/bluez/obex"),
        ("interface", "org.freedesktop.DBus.Peer"),
        ("ping", 10.0),
    ]


@pytest.mark.parametrize(("name", "message", "expected"), [
    (
        "org.freedesktop.DBus.Error.NameHasNoOwner",
        "Could not activate remote peer 'org.bluez.obex': activation request failed: unit is masked",
        "systemctl --user unmask obex.service",
    ),
    (
        "org.freedesktop.systemd1.UnitMasked",
        "Unit obex.service is masked.",
        "systemctl --user unmask obex.service",
    ),
    (
        "org.freedesktop.DBus.Error.Spawn.ChildExited",
        "Activation via systemd failed for unit 'dbus-org.bluez.obex.service': Unit obex.service is masked.",
        "systemctl --user unmask obex.service",
    ),
    (
        "org.freedesktop.DBus.Error.NameHasNoOwner",
        "Could not activate remote peer 'org.bluez.obex': activation request failed: unknown unit",
        "systemctl --user enable obex.service",
    ),
    (
        "org.freedesktop.systemd1.NoSuchUnit",
        "Unit dbus-org.bluez.obex.service not found.",
        "systemctl --user enable obex.service",
    ),
    (
        "org.freedesktop.DBus.Error.ServiceUnknown",
        "The name is not activatable",
        "bluez-obex",
    ),
    (
        "org.freedesktop.DBus.Error.NoReply",
        "Did not receive a reply",
        "Could not activate BlueZ's MAP notification service: Did not receive a reply",
    ),
])
def test_obex_mns_activation_explains_common_failures(monkeypatch, name, message, expected):
    class Peer:
        @staticmethod
        def Ping(*, timeout):
            raise pair_setup.dbus.exceptions.DBusException(message, name=name)

    class Bus:
        @staticmethod
        def get_object(_service, _path):
            return object()

    monkeypatch.setattr(pair_setup, "get_session_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda _obj, _iface: Peer())

    with pytest.raises(pair_setup.PairingError, match=re.escape(expected)):
        pair_setup._activate_obex_mns()


def test_complete_pairing_headless_pairs_from_linux(monkeypatch):
    unpaired = _device(paired=False)
    paired = _device(paired=True)
    calls = []

    class DeviceInterface:
        def Pair(self, **kwargs):
            calls.append(("pair", kwargs["timeout"]))

    class Bus:
        @staticmethod
        def get_object(*_args):
            return object()

    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: unpaired)
    monkeypatch.setattr(pair_setup, "_wait_for_paired_device", lambda _mac, **_kwargs: paired)
    _compatible(monkeypatch)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "unregister_advert", lambda _adapter: None)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: DeviceInterface())
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "write_local_env", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: None)

    result = pair_setup.complete_pairing(unpaired.mac, _allow_headless=True)

    assert calls == [("pair", 120.0)]
    assert result.device.mac == unpaired.mac
    assert result.ancs == "connected"


def test_compatibility_pairing_connects_and_lets_the_iphone_initiate(monkeypatch):
    from blueferry import pairing_agent

    unpaired = _device(paired=False)
    paired = _device(paired=True)
    calls = []

    class Agent:
        def __init__(self, path, confirmation, display, *, make_default):
            calls.append(("agent", path, confirmation, display, make_default))

        def __enter__(self):
            calls.append("agent-enter")
            return self

        def __exit__(self, *_args):
            calls.append("agent-exit")

        def wait_for_pair(self, *, timeout):
            calls.append(("wait", timeout))

        def pair(self, *, timeout):
            pytest.fail(f"compatibility mode must not call Pair ({timeout})")

    def confirmation(_passkey):
        return True

    def display(_passkey):
        return None

    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: unpaired)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_paired_device",
        lambda _mac, **_kwargs: calls.append("settled") or paired,
    )
    _compatible(monkeypatch)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        bluez_setup,
        "unregister_advert",
        lambda _adapter: calls.append("advert-exit"),
    )
    monkeypatch.setattr(pairing_agent, "RegisteredPairingAgent", Agent)

    def connect_classic(path, **kwargs):
        calls.append(("connect", path, kwargs["timeout"]))

    monkeypatch.setattr(pair_setup, "_connect_classic", connect_classic)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_classic_settled",
        lambda path, **_kwargs: calls.append(("classic-settled", path)),
    )
    monkeypatch.setattr(
        pair_setup,
        "trust_device",
        lambda *_args: calls.append("trust"),
    )
    monkeypatch.setattr(
        pair_setup,
        "_prefer_bearer",
        lambda path, kind: calls.append((f"prefer-{kind}", path)),
    )
    monkeypatch.setattr(
        pair_setup,
        "write_local_env",
        lambda *_args: calls.append("persist"),
    )
    monkeypatch.setattr(
        pair_setup,
        "_restart_user_service",
        lambda: calls.append("daemon"),
    )

    pair_setup.complete_pairing(
        unpaired.mac,
        confirmation=confirmation,
        display=display,
        compatibility_mode=True,
    )

    # Compatibility mode uses Connect so iOS initiates authentication; there
    # must be no competing Linux-side Device1.Pair() call. After the Classic
    # bond is trusted and settled, the solicitation is advertised before the
    # daemon's first MAP/PBAP attempt, while ANCS remains disabled.
    assert calls[0][0] == "agent"
    assert calls[0][1] == unpaired.device_path
    assert calls[0][2] is not confirmation
    assert calls[0][2](12) is True
    assert calls[0][4] is True
    assert calls[1:] == [
        "agent-enter",
        ("connect", unpaired.device_path, 60.0),
        ("wait", 120.0),
        "settled",
        "trust",
        ("prefer-bredr", paired.device_path),
        ("classic-settled", paired.device_path),
        ("prefer-le", paired.device_path),
        "persist",
        "daemon",
        "advert-exit",
        "agent-exit",
    ]


def test_default_pairing_rediscovers_a_device_lost_before_connect(monkeypatch):
    from blueferry import pairing_agent

    unpaired = _device(paired=False)
    paired = _device(paired=True)
    calls = []

    class Agent:
        def __init__(self, path, confirmation, display, *, make_default):
            calls.append(("agent", path, make_default))

        def __enter__(self):
            calls.append("agent-enter")
            return self

        def __exit__(self, *_args):
            calls.append("agent-exit")

        def pair(self, *, timeout):
            pytest.fail(f"successful Connect must not call Pair ({timeout})")

        def wait_for_pair(self, *, timeout):
            calls.append(("wait", timeout))

    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: unpaired)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_paired_device",
        lambda _mac, **_kwargs: calls.append("settled") or paired,
    )
    _compatible(monkeypatch)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        bluez_setup,
        "unregister_advert",
        lambda _adapter: calls.append("advert-exit"),
    )
    monkeypatch.setattr(pairing_agent, "RegisteredPairingAgent", Agent)

    connect_attempts = 0

    def connect_classic(path, **kwargs):
        nonlocal connect_attempts
        connect_attempts += 1
        calls.append(("connect", path, kwargs["timeout"]))
        if connect_attempts == 1:
            raise pair_setup._ConnectDeviceMissing("Device1 disappeared")

    monkeypatch.setattr(
        pair_setup,
        "_connect_classic",
        connect_classic,
    )

    @contextmanager
    def rediscover_pairing_device(mac, **kwargs):
        calls.append(("rediscover", mac, kwargs["adapter"]))
        yield unpaired

    monkeypatch.setattr(
        pair_setup,
        "_rediscover_pairing_device",
        rediscover_pairing_device,
    )
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_classic_settled",
        lambda path, **_kwargs: calls.append(("classic-settled", path)),
    )
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: calls.append("trust"))
    monkeypatch.setattr(
        pair_setup,
        "_prefer_bearer",
        lambda path, kind: calls.append((f"prefer-{kind}", path)),
    )
    monkeypatch.setattr(pair_setup, "write_local_env", lambda *_args: calls.append("persist"))
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: calls.append("daemon"))

    pair_setup.complete_pairing(
        unpaired.mac,
        confirmation=lambda _passkey: True,
    )

    assert calls == [
        ("agent", unpaired.device_path, True),
        "agent-enter",
        ("connect", unpaired.device_path, 60.0),
        ("rediscover", unpaired.mac, "hci0"),
        ("connect", unpaired.device_path, 60.0),
        ("wait", 120.0),
        "settled",
        "trust",
        ("prefer-bredr", paired.device_path),
        ("classic-settled", paired.device_path),
        ("prefer-le", paired.device_path),
        "persist",
        "daemon",
        "advert-exit",
        "agent-exit",
    ]


def test_interactive_pairing_can_use_explicit_pair_without_connecting(monkeypatch):
    from blueferry import pairing_agent

    unpaired = _device(paired=False)
    paired = _device(paired=True)
    calls = []

    class Agent:
        def __init__(self, path, confirmation, display, *, make_default):
            calls.append(("agent", path, make_default))

        def __enter__(self):
            calls.append("agent-enter")
            return self

        def __exit__(self, *_args):
            calls.append("agent-exit")

        def pair(self, *, timeout):
            calls.append(("pair", timeout))

        def wait_for_pair(self, *, timeout):
            pytest.fail(f"explicit pairing must not wait for peer pairing ({timeout})")

    device_results = iter([unpaired])
    monkeypatch.setattr(
        pair_setup,
        "_device",
        lambda _mac, **_kwargs: next(device_results, paired),
    )
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_paired_device",
        lambda _mac, **_kwargs: calls.append("settled") or paired,
    )
    _compatible(monkeypatch)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        bluez_setup,
        "unregister_advert",
        lambda _adapter: calls.append("advert-exit"),
    )
    monkeypatch.setattr(pairing_agent, "RegisteredPairingAgent", Agent)
    monkeypatch.setattr(
        pair_setup,
        "_connect_classic",
        lambda *_args, **_kwargs: pytest.fail(
            "explicit pairing must not call Connect"
        ),
    )
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: calls.append("trust"))
    monkeypatch.setattr(pair_setup, "write_local_env", lambda *_args: calls.append("persist"))
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: calls.append("daemon"))

    result = pair_setup.complete_pairing(
        unpaired.mac,
        confirmation=lambda _passkey: True,
        explicit_pairing=True,
    )

    assert result.device.mac == unpaired.mac
    assert calls[:5] == [
        ("agent", unpaired.device_path, False),
        "agent-enter",
        ("pair", 120.0),
        "settled",
        "trust",
    ]
    report = pair_setup.quirks_report.issue_report()
    assert report is not None
    payload = json.loads(report.read_text())
    assert payload["pairing_transaction"] == "explicit-device-pair"
    assert payload["pairing_options"] == {
        "compatibility_mode": False,
        "explicit_pairing": True,
    }
    assert payload["pairing_policy"]["user_forced"] is True
    assert "pair_fallback" not in {
        item["event"] for item in payload["timeline"]
    }


def test_peer_initiated_pairing_is_allowed_to_finish(monkeypatch):
    unpaired = _device(paired=False)
    paired = _device(paired=True)
    pair_calls = []

    class DeviceInterface:
        def Pair(self, **_kwargs):
            pair_calls.append(True)
            raise pair_setup.dbus.exceptions.DBusException(
                "Pairing already in progress",
                name="org.bluez.Error.InProgress",
            )

    class Bus:
        @staticmethod
        def get_object(*_args):
            return object()

    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: unpaired)
    monkeypatch.setattr(pair_setup, "_wait_for_paired_device", lambda _mac, **_kwargs: paired)
    _compatible(monkeypatch)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "unregister_advert", lambda _adapter: None)
    monkeypatch.setattr(pair_setup, "get_system_bus", Bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda *_args: DeviceInterface())
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "write_local_env", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: None)

    result = pair_setup.complete_pairing(unpaired.mac, _allow_headless=True)

    assert pair_calls == [True]
    assert result.device.mac == unpaired.mac


def test_pairing_starts_daemon_even_when_ancs_is_still_missing(monkeypatch):
    device = _device(paired=True)
    device.uuids = frozenset()
    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: device)
    _compatible(monkeypatch)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "unregister_advert", lambda _adapter: None)
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: None)
    saved = []
    restarted = []
    monkeypatch.setattr(pair_setup, "write_local_env", lambda *_args: saved.append(True))
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_daemon_transports",
        lambda **_kwargs: pair_setup.PairingTransports(True, True, False),
    )
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: restarted.append(True))

    result = pair_setup.complete_pairing(device.mac, _allow_headless=True)

    assert saved == [True]
    assert restarted == [True]
    assert result.ancs == "daemon connecting"
    assert result.ancs_ready is False


def test_pairing_does_not_gate_map_on_inbound_ancs(monkeypatch):
    device = _device(paired=True)
    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: device)
    _compatible(monkeypatch)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "unregister_advert", lambda _adapter: None)
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: None)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_daemon_transports",
        lambda **_kwargs: pair_setup.PairingTransports(),
    )
    saved = []
    monkeypatch.setattr(pair_setup, "write_local_env", lambda *_args: saved.append(True))
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: None)

    result = pair_setup.complete_pairing(device.mac, _allow_headless=True)

    assert saved == [True]
    assert result.ancs_ready is False


def test_pairing_without_bearer_api_continues_with_map_and_pbap(monkeypatch):
    device = _device(paired=True)
    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: device)
    _compatible(monkeypatch, notifications=False)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    adverts = []
    monkeypatch.setattr(
        bluez_setup,
        "register_advert",
        lambda *_args, **_kwargs: adverts.append("registered") or True,
    )
    monkeypatch.setattr(
        bluez_setup,
        "unregister_advert",
        lambda *_args: adverts.append("removed"),
    )
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "_prefer_bredr", lambda *_args: None)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_daemon_transports",
        lambda **kwargs: (
            pytest.fail("MAP/PBAP-only flag was not passed")
            if kwargs.get("notifications_supported") is not False
            else pair_setup.PairingTransports(True, True, False)
        ),
    )
    saved = []
    monkeypatch.setattr(pair_setup, "write_local_env", lambda *_args: saved.append(True))
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: None)

    result = pair_setup.complete_pairing(device.mac, _allow_headless=True)

    assert saved == [True]
    assert adverts == ["registered", "removed"]
    assert result.ancs == "disabled"
    assert result.ancs_enabled is False
    assert result.ancs_ready is False


def test_pairing_succeeds_without_waiting_when_user_service_is_not_installed(
    monkeypatch,
):
    device = _device(paired=True)
    monkeypatch.setattr(pair_setup, "_device", lambda _mac, **_kwargs: device)
    _compatible(monkeypatch, notifications=False)
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "register_advert", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(bluez_setup, "unregister_advert", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "trust_device", lambda *_args: None)
    monkeypatch.setattr(pair_setup, "_prefer_bredr", lambda *_args: None)
    saved = []
    monkeypatch.setattr(
        pair_setup, "write_local_env", lambda *args: saved.append(args),
    )
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: False)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_daemon_transports",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("waited for an uninstalled daemon"),
        ),
    )
    recorded: list[dict] = []
    monkeypatch.setattr(
        pair_setup,
        "_record_pairing_report",
        lambda attempt, **_kwargs: recorded.append(dict(attempt)) or None,
    )

    result = pair_setup.complete_pairing(device.mac, _allow_headless=True)

    assert saved == [(device.mac, "hci0", False)]
    assert result.service == pair_setup.SERVICE_NOT_INSTALLED
    assert result.ancs == "disabled"
    assert result.transports == pair_setup.PairingTransports()
    events = [item["event"] for item in recorded[0]["timeline"]]
    assert "daemon_service_not_installed" in events
    assert "daemon_restarted" not in events


@pytest.mark.parametrize("result", ["ready", "missing", "unknown"])
def test_mns_registration_observes_selected_adapter_after_activation(monkeypatch, result):
    from types import SimpleNamespace

    attempt = {"timeline": []}
    calls = []

    def get(interface, name, *, timeout):
        assert (interface, name, timeout) == ("org.bluez.Adapter1", "UUIDs", 1)
        calls.append("probe")
        if result == "unknown":
            raise pair_setup.dbus.exceptions.DBusException("unavailable")
        if result == "ready" and calls.count("probe") == 2:
            return ["00001133-0000-1000-8000-00805F9B34FB"]
        return ["00001132-0000-1000-8000-00805f9b34fb"]

    def dispatch(_deadline, done):
        return done() or done()

    props = SimpleNamespace(Get=get)
    bus = SimpleNamespace(get_object=lambda service, path: calls.append((service, path)) or props)
    monkeypatch.setattr(pair_setup, "get_system_bus", lambda: bus)
    monkeypatch.setattr(pair_setup.dbus, "Interface", lambda obj, _: obj)
    monkeypatch.setattr(pair_setup, "_dispatching_wait", dispatch)
    monkeypatch.setattr(pair_setup, "_check_mns_registration", _REAL_CHECK_MNS)
    monkeypatch.setattr(pair_setup.mns_sdp, "inspect_mns", lambda: {"state": "unavailable"})
    monkeypatch.setattr(pair_setup, "_activate_obex_mns", lambda: calls.append("ping"))
    monkeypatch.setattr(bluez_setup, "prepare_classic", lambda **kwargs: True)
    pair_setup._prepare_classic_transport("hci2", attempt)
    assert calls[:3] == ["ping", ("org.bluez", "/org/bluez/hci2"), "probe"]
    assert [row["event"] for row in attempt["timeline"]][-3:] == [
        "obex_activated", f"obex_mns_{result}", "mns_sdp_checked",
    ]
    assert attempt["mns_sdp"] == {"state": "unavailable"}


def test_pairing_outcome_steps_only_cover_missing_profiles():
    assert pair_setup._iphone_steps(pair_setup.PairingTransports(True, True, True), True) == ()
    steps = " ".join(pair_setup._iphone_steps(pair_setup.PairingTransports(True, False, False), False))
    assert "Sync Contacts" in steps
    assert "Show Message Notifications" not in steps
    assert "Allow" not in steps


@pytest.mark.parametrize(("arrival", "elapsed"), [(None, 2.0), (1.0, 1.0)])
def test_compatibility_report_waits_briefly_for_incoming_messages(monkeypatch, arrival, elapsed):
    from blueferry.models import BackendStatus

    now = [0.0]
    attempt = {"timeline": []}
    monkeypatch.setattr(pair_setup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(pair_setup.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(pair_setup, "_record_bluez_state", lambda *_args: None)

    def read_status():
        return BackendStatus(
            map=True, pbap=True,
            extra={"mns_connected": arrival is not None and now[0] >= arrival},
        )

    result = pair_setup._wait_for_daemon_transports(
        status_reader=read_status, notifications_supported=False, attempt=attempt,
    )
    assert result.as_tuple() == (True, True, False)
    assert now[0] == elapsed
    assert attempt["daemon"]["mns_connected"] is (arrival is not None)


@pytest.fixture
def paired_without_notifications(tmp_path, monkeypatch):
    """Pairing saved notifications off; Bluetooth supports them by now."""
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", tmp_path / "local.env")
    monkeypatch.setattr(config, "SETTINGS_JSON", tmp_path / "settings.json")
    monkeypatch.setattr(config, "ANCS_ENABLED", False)
    monkeypatch.setattr(config, "EXPLICIT_ENV_KEYS", frozenset())
    monkeypatch.setenv("BLUEFERRY_ANCS_ENABLED", "false")
    now = {"notifications_active": True}
    monkeypatch.setattr(pair_setup, "bluetooth_compatibility", lambda _adapter: now)

    def pair(supported, *, saved=True):
        attempt = pair_setup.quirks_report.start_attempt(interactive=True)
        if supported is not None:
            attempt["controller"] = {"notifications_supported": supported}
        if saved:
            pair_setup.write_local_env("02:00:00:00:00:01", "hci0", False)
            pair_setup.quirks_report.mark(attempt, "daemon_restart_sent")
        assert pair_setup.quirks_report.save_report(attempt)

    return SimpleNamespace(pair=pair, now=now, setting=lambda: config.read_local_env(
        tmp_path / "local.env")["BLUEFERRY_ANCS_ENABLED"])


def test_unsupported_notifications_turn_on_once_supported(paired_without_notifications):
    setup = paired_without_notifications
    setup.pair(False)
    setup.now["notifications_active"] = False
    assert not pair_setup.restore_notifications()
    assert setup.setting() == "false"

    setup.now["notifications_active"] = True
    assert pair_setup.restore_notifications()
    assert setup.setting() == "true"
    assert config.ANCS_ENABLED is True


def test_an_attempt_that_saved_nothing_is_not_evidence(paired_without_notifications):
    paired_without_notifications.pair(False)
    paired_without_notifications.pair(True, saved=False)
    assert pair_setup.restore_notifications()


@pytest.mark.parametrize("supported", [True, None])
def test_notifications_stay_off_by_choice_or_without_evidence(
    paired_without_notifications, supported,
):
    paired_without_notifications.pair(False)
    paired_without_notifications.pair(supported)
    assert not pair_setup.restore_notifications()
    assert paired_without_notifications.setting() == "false"


def test_notifications_turned_off_again_stay_off(paired_without_notifications, monkeypatch):
    paired_without_notifications.pair(False)
    assert pair_setup.restore_notifications()
    monkeypatch.setattr(config, "ANCS_ENABLED", False)
    pair_setup.write_local_env("02:00:00:00:00:01", "hci0", False)
    assert not pair_setup.restore_notifications()
    assert paired_without_notifications.setting() == "false"


def test_an_environment_override_keeps_notifications_off(
    paired_without_notifications, monkeypatch,
):
    paired_without_notifications.pair(False)
    monkeypatch.setattr(config, "EXPLICIT_ENV_KEYS", frozenset({"BLUEFERRY_ANCS_ENABLED"}))
    assert not pair_setup.restore_notifications()
