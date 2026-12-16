"""Opt-in USB charging state: matching, doubt, scheduling and privacy.

Everything here is hermetic: a fake command runner stands in for
libimobiledevice, a fake presence check for sysfs, and a queue for the
worker and the GLib timer. No real tool runs and no real sysfs is read.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from blueferry import usb_charging
from blueferry.errors import CommandError
from blueferry.usb_charging import (
    STATE_MATCHED,
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNMATCHED,
    STATE_UNPLUGGED,
    Reading,
    Tools,
    UsbChargingMonitor,
    apple_usb_devices,
    parse_battery,
    parse_bluetooth_address,
    parse_udids,
    probe,
)

PHONE_MAC = "A4:C3:37:12:34:56"
PHONE_ADDRESS = "a4:c3:37:12:34:56"
OTHER_ADDRESS = "f0:99:bf:65:43:21"
PHONE_UDID = "00008120-001A2D3E0E91401E"
OTHER_UDID = "00008030-000C11D22E38802E"
TOOLS = Tools(idevice_id="/usr/bin/idevice_id", ideviceinfo="/usr/bin/ideviceinfo")

CHARGING = (
    "BatteryCurrentCapacity: 81\n"
    "BatteryIsCharging: true\n"
    "ExternalChargeCapable: true\n"
    "ExternalConnected: true\n"
    "FullyCharged: false\n"
    "HasBattery: true\n"
)
FULL = CHARGING.replace("BatteryIsCharging: true", "BatteryIsCharging: false").replace(
    "FullyCharged: false", "FullyCharged: true",
)


class FakeTools:
    """libimobiledevice as a table: argv tuple -> output or exception."""

    def __init__(self, devices: dict[str, str | None], battery: dict[str, Any] | None = None):
        # udid -> Bluetooth address (None: the device does not trust us).
        self.devices = devices
        self.battery = battery or {}
        self.listing: Any = None
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: list[str], *, timeout: float, max_output_bytes: int) -> str:
        assert timeout <= 10
        assert max_output_bytes <= 64 * 1024
        assert argv[0].startswith("/")
        self.calls.append(tuple(argv))
        if argv[1:] == ["-l"]:
            result = self.listing if self.listing is not None else "".join(
                f"{udid}\n" for udid in self.devices
            )
        elif argv[1] == "-u" and argv[3:] == ["-k", "BluetoothAddress"]:
            address = self.devices.get(argv[2])
            if address is None:
                raise CommandError(tuple(argv), f"{argv[0]} exited with status 255")
            result = address + "\n"
        elif argv[1] == "-u" and argv[3:] == ["-q", "com.apple.mobile.battery"]:
            result = self.battery.get(argv[2], CHARGING)
        else:  # pragma: no cover - the test would be wrong
            raise AssertionError(argv)
        if isinstance(result, Exception):
            raise result
        return str(result)


# ---- parsers ---------------------------------------------------------------


def test_parse_udids_accepts_both_formats_and_skips_network_devices() -> None:
    text = f"{PHONE_UDID}\n{'ab' * 20} (USB)\n{OTHER_UDID} (Network)\n\n"
    assert parse_udids(text) == (PHONE_UDID, "ab" * 20)


@pytest.mark.parametrize("text", [
    "not a udid\n",
    f"{PHONE_UDID} extra\n",
    f"{PHONE_UDID}; rm -rf /\n",
    "\x1b[31m" + PHONE_UDID + "\n",
    "".join(f"{index:040x}\n" for index in range(usb_charging.MAX_DEVICES + 1)),
])
def test_parse_udids_rejects_anything_unexpected(text: str) -> None:
    assert parse_udids(text) is None


@pytest.mark.parametrize(("text", "expected"), [
    ("a4:c3:37:12:34:56\n", PHONE_MAC),
    ("A4:C3:37:12:34:56", PHONE_MAC),
    ("a4-c3-37-12-34-56\n", PHONE_MAC),
    ("", None),
    ("\n", None),
    ("a4:c3:37:12:34\n", None),
    ("a4:c3:37:12:34:56\na4:c3:37:12:34:56\n", None),
    ("ERROR: Could not connect to lockdownd\n", None),
])
def test_parse_bluetooth_address(text: str, expected: str | None) -> None:
    assert parse_bluetooth_address(text) == expected


def test_parse_battery_reads_the_charging_flags() -> None:
    assert parse_battery(CHARGING) == Reading(
        STATE_MATCHED, charging=True, full=False, percent=81,
    )
    assert parse_battery(FULL) == Reading(STATE_MATCHED, charging=False, full=True, percent=81)


@pytest.mark.parametrize(("capacity", "expected"), [
    ("0", 0), ("100", 100), ("82", 82),
    ("101", None), ("-1", None), ("81.5", None), ("abc", None),
    ("0x51", None), ("1000", None), ("\uff18\uff11", None), ("true", None), ("8 1", None),
])
def test_parse_battery_keeps_only_a_valid_capacity(capacity: str, expected: int | None) -> None:
    text = CHARGING.replace("BatteryCurrentCapacity: 81", f"BatteryCurrentCapacity: {capacity}")
    assert parse_battery(text) == Reading(
        STATE_MATCHED, charging=True, full=False, percent=expected,
    )


def test_parse_battery_without_a_capacity_still_reads_the_flags() -> None:
    text = CHARGING.replace("BatteryCurrentCapacity: 81\n", "")
    assert parse_battery(text) == Reading(STATE_MATCHED, charging=True, full=False)


@pytest.mark.parametrize("text", [
    "",
    "garbage",
    CHARGING.replace("BatteryIsCharging: true", "BatteryIsCharging: yes"),
    CHARGING.replace("FullyCharged: false\n", ""),
    CHARGING + "BatteryIsCharging: false\n",
    CHARGING.replace("HasBattery: true", "HasBattery: false"),
    CHARGING + "<plist>\n",
])
def test_parse_battery_rejects_doubtful_output(text: str) -> None:
    assert parse_battery(text) is None


def test_apple_usb_devices_reads_only_device_vendors(tmp_path: Path) -> None:
    def device(name: str, vendor: str | None, product: str | None = "12a8") -> None:
        entry = tmp_path / name
        entry.mkdir()
        if vendor is not None:
            (entry / "idVendor").write_text(vendor + "\n")
        if product is not None:
            (entry / "idProduct").write_text(product + "\n")

    device("1-4", "05ac")
    device("1-4:1.0", "05ac")  # an interface, not a device
    device("2-1", "046d")
    device("usb1", "1d6b")
    device("3-2", None)
    device("1-5", "05ac", "0503")  # the watch's charging cable
    device("1-6", "05ac", "024f")  # a keyboard
    device("1-7", "05ac", None)
    device("1-8", "05AC", "129A")  # an iPad; sysfs case does not matter
    assert apple_usb_devices(tmp_path) == frozenset({"1-4", "1-8"})
    assert apple_usb_devices(tmp_path / "missing") == frozenset()


# ---- probe: never another device -------------------------------------------


def test_probe_matches_the_paired_iphone() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(
        STATE_MATCHED, charging=True, full=False, percent=81,
    )


def test_probe_reports_fully_charged() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS}, {PHONE_UDID: FULL})
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(
        STATE_MATCHED, charging=False, full=True, percent=81,
    )


def test_probe_never_reports_a_foreign_device() -> None:
    tools = FakeTools({OTHER_UDID: OTHER_ADDRESS})
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(STATE_UNMATCHED)
    assert not any("-q" in call for call in tools.calls)


def test_probe_with_two_devices_reads_only_the_matching_second_one() -> None:
    tools = FakeTools(
        {OTHER_UDID: OTHER_ADDRESS, PHONE_UDID: PHONE_ADDRESS},
        {OTHER_UDID: FULL.replace(": 81", ": 55"), PHONE_UDID: CHARGING},
    )
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(
        STATE_MATCHED, charging=True, full=False, percent=81,
    )
    battery = [call for call in tools.calls if "-q" in call]
    assert battery == [(TOOLS.ideviceinfo, "-u", PHONE_UDID, "-q", "com.apple.mobile.battery")]


def test_probe_with_two_devices_where_none_matches_reports_nothing() -> None:
    tools = FakeTools({OTHER_UDID: OTHER_ADDRESS, "ab" * 20: "11:22:33:44:55:66"})
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(STATE_UNMATCHED)


def test_probe_with_two_devices_claiming_the_same_address_reports_nothing() -> None:
    tools = FakeTools({OTHER_UDID: PHONE_ADDRESS, PHONE_UDID: PHONE_ADDRESS})
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(STATE_UNMATCHED)


def test_probe_without_trust_reports_nothing() -> None:
    tools = FakeTools({PHONE_UDID: None})
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(STATE_UNMATCHED)


def test_probe_with_an_untrusted_first_device_still_finds_the_phone() -> None:
    tools = FakeTools({OTHER_UDID: None, PHONE_UDID: PHONE_ADDRESS})
    assert probe(TOOLS, PHONE_MAC, tools).state == STATE_MATCHED


@pytest.mark.parametrize("failure", [
    CommandError(("/usr/bin/ideviceinfo",), "/usr/bin/ideviceinfo timed out after 5 seconds"),
    CommandError(("/usr/bin/ideviceinfo",), "/usr/bin/ideviceinfo printed more than 16384 bytes"),
    "garbage\n" * 3,
])
def test_probe_keeps_quiet_on_doubtful_battery_answers(failure: Any) -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS}, {PHONE_UDID: failure})
    # Matched, but neither flag: the clients show nothing.
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(STATE_MATCHED)


def test_probe_with_garbage_in_the_device_list_asks_no_device() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    tools.listing = "garbage\n"
    assert probe(TOOLS, PHONE_MAC, tools) == Reading(STATE_UNMATCHED)
    assert len(tools.calls) == 1


def test_probe_list_failures_propagate_as_doubt() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    tools.listing = CommandError(("/usr/bin/idevice_id",), "timed out")
    with pytest.raises(CommandError):
        probe(TOOLS, PHONE_MAC, tools)


# ---- monitor ---------------------------------------------------------------


class Harness:
    """A monitor whose worker jobs and timers run only when the test says."""

    def __init__(
        self,
        tools: FakeTools,
        *,
        enabled: bool = True,
        mac: str = PHONE_MAC,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        self.tools = tools
        self.present: frozenset[str] = frozenset()
        self.presence_checks = 0
        self.jobs: list[tuple[Callable[[], Any], Callable, Callable]] = []
        self.timers: dict[int, Callable[[], bool]] = {}
        self.cancelled: list[int] = []
        self.changes = 0
        self.now = 1000.0
        self._next = 0
        self.monitor = UsbChargingMonitor(
            enabled=enabled,
            mac=mac,
            submit=self.submit,
            schedule=self.schedule,
            cancel=self.cancelled.append,
            on_change=self.changed,
            which=which or (lambda name: f"/usr/bin/{name}"),
            present=self.presence,
            run=tools,
            clock=lambda: self.now,
        )

    def presence(self) -> frozenset[str]:
        self.presence_checks += 1
        return self.present

    def submit(self, job, *, on_success, on_error) -> None:
        self.jobs.append((job, on_success, on_error))

    def schedule(self, seconds: int, callback: Callable[[], bool]) -> int:
        assert seconds == usb_charging.POLL_INTERVAL_SEC
        self._next += 1
        self.timers[self._next] = callback
        return self._next

    def changed(self) -> None:
        self.changes += 1

    def drain(self) -> None:
        while self.jobs:
            job, done, failed = self.jobs.pop(0)
            try:
                value = job()
            except Exception as error:
                failed(error)
            else:
                done(value)

    def tick(self, seconds: float = usb_charging.POLL_INTERVAL_SEC) -> None:
        self.now += seconds
        assert len(self.timers) == 1, self.timers
        _id, callback = self.timers.popitem()
        assert callback() is False
        self.drain()


def snapshot(harness: Harness) -> dict[str, Any]:
    return harness.monitor.snapshot()


def test_feature_off_runs_nothing() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    which_calls: list[str] = []
    harness = Harness(tools, enabled=False, which=lambda name: which_calls.append(name) or None)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    assert harness.jobs == [] and harness.timers == {}
    assert tools.calls == [] and which_calls == [] and harness.presence_checks == 0
    assert snapshot(harness) == {
        "phone_usb_charging": STATE_OFF,
        "phone_battery_charging": None,
        "phone_battery_full": None,
    }


@pytest.mark.parametrize("mac", ["", "AA:BB:CC:DD:EE:FF", "not-a-mac"])
def test_without_a_configured_phone_nothing_runs(mac: str) -> None:
    harness = Harness(FakeTools({}), mac=mac)
    harness.monitor.start()
    assert harness.jobs == [] and harness.timers == {}
    assert harness.monitor.state == STATE_OFF


def test_missing_tools_are_reported_and_nothing_else_runs(caplog) -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    harness = Harness(tools, which=lambda name: None if name == "ideviceinfo" else "/usr/bin/x")
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    with caplog.at_level(logging.INFO, logger="blueferry.usb_charging"):
        harness.drain()
    assert harness.monitor.state == STATE_UNAVAILABLE
    assert harness.timers == {} and tools.calls == [] and harness.presence_checks == 0
    assert "not installed" in caplog.text
    assert snapshot(harness)["phone_battery_charging"] is None


def test_relative_tool_paths_count_as_missing() -> None:
    harness = Harness(FakeTools({}), which=lambda name: name)
    harness.monitor.start()
    harness.drain()
    assert harness.monitor.state == STATE_UNAVAILABLE


def test_no_apple_device_runs_no_tool_and_polls_slowly() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    harness = Harness(tools)
    harness.monitor.start()
    harness.drain()
    for _ in range(5):
        harness.tick()
    assert tools.calls == []
    assert harness.presence_checks == 6
    assert harness.monitor.state == STATE_UNPLUGGED
    assert harness.changes == 0


def test_plugging_in_matches_refreshes_modestly_and_unplug_clears() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    harness = Harness(tools)
    harness.monitor.start()
    harness.drain()
    harness.present = frozenset({"1-4"})
    harness.tick()
    assert snapshot(harness) == {
        "phone_usb_charging": STATE_MATCHED,
        "phone_battery_charging": True,
        "phone_battery_full": False,
    }
    assert harness.changes == 1
    runs = len(tools.calls)
    # The same device stays: only sysfs is read until the refresh is due.
    for _ in range(usb_charging.REFRESH_INTERVAL_SEC // usb_charging.POLL_INTERVAL_SEC - 1):
        harness.tick()
    assert len(tools.calls) == runs
    tools.battery[PHONE_UDID] = FULL
    harness.tick()
    assert len(tools.calls) > runs
    assert snapshot(harness)["phone_battery_full"] is True
    assert harness.changes == 2
    # Unplugged: cleared on the next presence check, without any tool.
    runs = len(tools.calls)
    harness.present = frozenset()
    harness.tick()
    assert len(tools.calls) == runs
    assert snapshot(harness) == {
        "phone_usb_charging": STATE_UNPLUGGED,
        "phone_battery_charging": None,
        "phone_battery_full": None,
    }
    assert harness.changes == 3


def test_a_new_device_set_probes_at_once() -> None:
    tools = FakeTools({OTHER_UDID: OTHER_ADDRESS})
    harness = Harness(tools)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    assert harness.monitor.state == STATE_UNMATCHED
    tools.devices[PHONE_UDID] = PHONE_ADDRESS
    harness.present = frozenset({"1-4", "1-5"})
    harness.tick()
    assert harness.monitor.state == STATE_MATCHED
    assert snapshot(harness)["phone_battery_charging"] is True


def test_foreign_device_on_the_cable_is_never_reported() -> None:
    tools = FakeTools({OTHER_UDID: OTHER_ADDRESS}, {OTHER_UDID: CHARGING})
    harness = Harness(tools)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    assert snapshot(harness) == {
        "phone_usb_charging": STATE_UNMATCHED,
        "phone_battery_charging": None,
        "phone_battery_full": None,
    }


def test_a_failed_probe_is_doubt_and_clears_the_state() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    harness = Harness(tools)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    assert harness.monitor.state == STATE_MATCHED
    tools.listing = CommandError(("/usr/bin/idevice_id",), "timed out")
    harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    assert snapshot(harness)["phone_battery_charging"] is None
    assert harness.monitor.state == STATE_UNMATCHED
    assert len(harness.timers) == 1


def test_a_foreign_device_is_asked_at_most_twice_per_plug_in() -> None:
    tools = FakeTools({OTHER_UDID: None})
    harness = Harness(tools)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    for _ in range(10):
        harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    asked = [call for call in tools.calls if OTHER_UDID in call]
    assert len(asked) == usb_charging.MAX_UNMATCHED_PROBES
    assert harness.monitor.state == STATE_UNMATCHED
    # Plugged in anew (unplugged, then back): asked again.
    harness.present = frozenset()
    harness.tick()
    harness.present = frozenset({"1-4"})
    harness.tick()
    assert len([call for call in tools.calls if OTHER_UDID in call]) == 3


def test_trust_tapped_after_the_first_probe_is_picked_up() -> None:
    tools = FakeTools({PHONE_UDID: None})
    harness = Harness(tools)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    assert harness.monitor.state == STATE_UNMATCHED
    tools.devices[PHONE_UDID] = PHONE_ADDRESS  # the user tapped Trust
    harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    assert harness.monitor.state == STATE_MATCHED


def test_the_matched_phone_keeps_refreshing_after_failures() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    harness = Harness(tools)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    tools.listing = CommandError(("/usr/bin/idevice_id",), "timed out")
    for _ in range(4):
        harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    assert harness.monitor.state == STATE_UNMATCHED
    tools.listing = None
    harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    assert harness.monitor.state == STATE_MATCHED


def test_stop_drops_late_results_and_timers() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    harness = Harness(tools)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.monitor.stop()
    harness.drain()
    assert harness.monitor.state == STATE_OFF
    assert harness.timers == {} and harness.changes == 0


def test_stop_cancels_the_armed_timer() -> None:
    harness = Harness(FakeTools({}))
    harness.monitor.start()
    harness.drain()
    (timer,) = harness.timers
    harness.monitor.stop()
    assert harness.cancelled == [timer]


def test_a_full_worker_retries_on_the_next_tick() -> None:
    harness = Harness(FakeTools({}))

    def refuse(*_args, **_kwargs):
        raise RuntimeError("background worker is unavailable or busy")

    harness.monitor._submit = refuse
    harness.monitor.start()
    assert len(harness.timers) == 1


# ---- the exact level as a fallback ------------------------------------------


def test_the_level_is_kept_while_matched_refreshed_and_dropped_on_unplug() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    harness = Harness(tools)
    harness.monitor.start()
    harness.drain()
    assert harness.monitor.battery_percent is None
    harness.present = frozenset({"1-4"})
    harness.tick()
    assert harness.monitor.battery_percent == 81
    assert harness.monitor.battery_read_at == harness.now
    read_at = harness.now
    # Not between probes, only with the next one.
    tools.battery[PHONE_UDID] = CHARGING.replace(": 81", ": 82")
    harness.tick()
    assert harness.monitor.battery_percent == 81 and harness.monitor.battery_read_at == read_at
    for _ in range(usb_charging.REFRESH_INTERVAL_SEC // usb_charging.POLL_INTERVAL_SEC - 1):
        harness.tick()
    assert harness.monitor.battery_percent == 82
    assert harness.monitor.battery_read_at == harness.now
    changes = harness.changes
    # Unplugged: gone on the very next presence check, and announced.
    harness.present = frozenset()
    harness.tick()
    assert harness.monitor.battery_percent is None
    assert harness.monitor.battery_read_at is None
    assert harness.changes == changes + 1


def test_the_level_never_reaches_the_usb_status_keys() -> None:
    harness = Harness(FakeTools({PHONE_UDID: PHONE_ADDRESS}))
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    assert harness.monitor.battery_percent == 81
    assert snapshot(harness) == {
        "phone_usb_charging": STATE_MATCHED,
        "phone_battery_charging": True,
        "phone_battery_full": False,
    }


def test_the_level_is_dropped_when_the_phone_stops_answering() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    harness = Harness(tools)
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    assert harness.monitor.battery_percent == 81
    # Still matched, but the battery query fails: no stale value.
    tools.battery[PHONE_UDID] = CommandError(("/usr/bin/ideviceinfo",), "timed out")
    harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    assert harness.monitor.state == STATE_MATCHED
    assert harness.monitor.battery_percent is None
    # A malformed capacity is ignored; the flags still count.
    tools.battery[PHONE_UDID] = CHARGING.replace(": 81", ": 181")
    harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    assert harness.monitor.battery_percent is None
    assert snapshot(harness)["phone_battery_charging"] is True
    # A failed list: no longer matched, nothing kept.
    tools.battery[PHONE_UDID] = CHARGING
    harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    assert harness.monitor.battery_percent == 81
    tools.listing = CommandError(("/usr/bin/idevice_id",), "timed out")
    harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
    assert harness.monitor.state == STATE_UNMATCHED
    assert harness.monitor.battery_percent is None


def test_a_level_that_is_not_refreshed_expires() -> None:
    harness = Harness(FakeTools({PHONE_UDID: PHONE_ADDRESS}))
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    assert harness.monitor.battery_percent == 81

    def refuse(*_args, **_kwargs):
        raise RuntimeError("background worker is unavailable or busy")

    # The worker refuses every refresh; the state stays, the level must not.
    harness.monitor._submit = refuse
    harness.tick(usb_charging.MAX_LEVEL_AGE_SEC - usb_charging.POLL_INTERVAL_SEC)
    assert harness.monitor.battery_percent == 81
    changes = harness.changes
    harness.tick()
    assert harness.monitor.state == STATE_MATCHED
    assert harness.monitor.battery_percent is None
    assert harness.changes == changes + 1


def test_no_level_when_off_or_without_tools() -> None:
    tools = FakeTools({PHONE_UDID: PHONE_ADDRESS})
    off = Harness(tools, enabled=False)
    off.present = frozenset({"1-4"})
    off.monitor.start()
    off.drain()
    assert off.monitor.battery_percent is None
    missing = Harness(tools, which=lambda _name: None)
    missing.present = frozenset({"1-4"})
    missing.monitor.start()
    missing.drain()
    assert missing.monitor.battery_percent is None
    assert tools.calls == []


def test_stop_drops_the_level() -> None:
    harness = Harness(FakeTools({PHONE_UDID: PHONE_ADDRESS}))
    harness.present = frozenset({"1-4"})
    harness.monitor.start()
    harness.drain()
    harness.monitor.stop()
    assert harness.monitor.battery_percent is None
    assert harness.monitor.battery_read_at is None


def test_logs_carry_no_identifiers(caplog) -> None:
    tools = FakeTools(
        {OTHER_UDID: OTHER_ADDRESS, PHONE_UDID: PHONE_ADDRESS},
        {PHONE_UDID: CHARGING},
    )
    harness = Harness(tools)
    with caplog.at_level(logging.DEBUG):
        harness.present = frozenset({"1-4", "1-5"})
        harness.monitor.start()
        harness.drain()
        tools.listing = CommandError(
            ("/usr/bin/idevice_id", "-l"), f"{PHONE_UDID} {PHONE_ADDRESS}",
        )
        harness.tick(usb_charging.REFRESH_INTERVAL_SEC)
        tools.listing = None
        harness.present = frozenset()
        harness.tick()
    text = caplog.text
    # Nor the battery level (81 in the fake's answer).
    assert not any("81" in record.getMessage() for record in caplog.records)
    assert "matched the paired iPhone" in text
    assert "no matching device" in text
    for secret in (
        PHONE_UDID, OTHER_UDID, PHONE_ADDRESS, OTHER_ADDRESS, PHONE_MAC,
        OTHER_ADDRESS.upper(), "1-4", "1-5",
    ):
        assert secret not in text
