"""Opt-in charging state of the iPhone while it is plugged in by USB.

Over Bluetooth the iPhone reports no charging flag (the LE Battery Service
has only Battery Level, HFP only ``battchg``; see PROTOCOL.md). Plugged into
this computer with a data cable, an iPhone that trusts the computer answers
lockdown queries through usbmuxd, and libimobiledevice's ``ideviceinfo``
prints its battery domain, charging flag included.

Never report another device: a plugged-in Apple device counts only when its
lockdown ``BluetoothAddress`` equals the configured phone's address, and
exactly one device matches. Every doubt (tools missing, no trust, a timeout,
malformed or oversized output, several candidates) means "no charging
state".

How a plug-in is noticed: the daemon runs with
``RestrictAddressFamilies=AF_UNIX``, so a netlink uevent socket is not
available, and pyudev would be a new dependency. A slow timer therefore
reads ``idVendor`` of the entries in ``/sys/bus/usb/devices`` (a handful of
small in-memory sysfs files), only while the feature is on and a phone is
configured, and only on the worker. The libimobiledevice tools run only
when an Apple device is present: at once when the set of Apple devices
changes, then every ``REFRESH_INTERVAL_SEC`` (a device that is not the
phone at most ``MAX_UNMATCHED_PROBES`` times). An unplug clears the state on
the next tick.

The same battery answer carries ``BatteryCurrentCapacity``, the exact level
in percent. While the phone is matched the monitor keeps it with its read
time (``battery_percent``); the daemon shows it only when Bluetooth has no
exact level (source ``usb``, ahead of HFP's 20 % steps). It goes with the
cable, a failed probe or a refresh that does not come within
``MAX_LEVEL_AGE_SEC``.

Privacy: the UDIDs, addresses and names the tools print stay inside the
worker's probe. Nothing is stored or logged beyond content-free state
words, and the status carries only the state and two booleans (plus the
level, as ``phone_battery_level``, when it is the fallback). Error texts
of failed commands are never logged either, because they name the argv.
"""
from __future__ import annotations

import logging
import re
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from blueferry.commands import run_bounded
from blueferry.config import is_valid_mac

log = logging.getLogger(__name__)

APPLE_VENDOR_ID = "05ac"
# iPhone, iPad and iPod touch enumerate as 0x1290-0x12af (an iPhone 15 is
# 12a8). Other Apple USB devices (a keyboard, the watch's charging cable,
# which is 0503) never answer lockdown, so they must not start the tools.
_MOBILE_PRODUCT = re.compile(rb"12[9a][0-9a-f]")
USB_DEVICES = Path("/sys/bus/usb/devices")
BATTERY_DOMAIN = "com.apple.mobile.battery"

# Seconds between sysfs presence checks: an unplug clears within this.
POLL_INTERVAL_SEC = 5
# Seconds between tool runs while the same Apple devices stay plugged in.
REFRESH_INTERVAL_SEC = 60
# Probes of one unchanged set of devices that may end "unmatched" before any
# matched. Asking an untrusted device for its address shows it the "Trust
# This Computer?" prompt, which is the intended one-time setup on the user's
# iPhone: the second probe picks up a Trust tapped after the first, and a
# foreign device (or a "Don't Trust") is not asked again every minute, only
# after it is plugged in anew.
# Once the phone matched, failures do not stop the refresh.
MAX_UNMATCHED_PROBES = 2
# A kept battery level older than this (no refresh came, e.g. the worker
# refused the job) is dropped; normally each probe replaces it.
MAX_LEVEL_AGE_SEC = 3 * REFRESH_INTERVAL_SEC
TOOL_TIMEOUT_SEC = 5.0
MAX_LIST_OUTPUT_BYTES = 4096
MAX_ADDRESS_OUTPUT_BYTES = 256
MAX_INFO_OUTPUT_BYTES = 16 * 1024
# More devices than this on one computer is not a case worth guessing in.
MAX_DEVICES = 8
# sysfs entries looked at per check (devices, hubs and interfaces).
MAX_SYSFS_ENTRIES = 1024

# GetStatus ``phone_usb_charging``.
STATE_OFF = "off"  # feature off or no phone configured
STATE_UNAVAILABLE = "unavailable"  # ideviceinfo/idevice_id not installed
STATE_UNPLUGGED = "unplugged"  # no Apple device on USB
STATE_UNMATCHED = "unmatched"  # Apple device(s), none provably the phone
STATE_MATCHED = "matched"  # the configured phone, by its Bluetooth address
STATES = frozenset({
    STATE_OFF, STATE_UNAVAILABLE, STATE_UNPLUGGED, STATE_UNMATCHED, STATE_MATCHED,
})
# GetStatus ``phone_battery_source`` when the level comes from here.
SOURCE_USB = "usb"

_UDID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}|[0-9A-Fa-f]{40}")
_LIST_LINE = re.compile(r"(?P<udid>[0-9A-Za-z-]{1,64})(?: \((?P<kind>USB|Network)\))?")
_ADDRESS = re.compile(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}")
_INFO_LINE = re.compile(r"(?P<key>[A-Za-z][A-Za-z0-9]{0,63}): (?P<value>.{0,256})")
_CAPACITY = re.compile(r"[0-9]{1,3}")

Run = Callable[..., str]


@dataclass(frozen=True, slots=True)
class Tools:
    idevice_id: str
    ideviceinfo: str


@dataclass(frozen=True, slots=True)
class Reading:
    """What one probe found; the battery values only for ``matched``."""

    state: str
    charging: bool | None = None
    full: bool | None = None
    # BatteryCurrentCapacity, 0-100; None when missing or malformed.
    percent: int | None = None


@dataclass(frozen=True, slots=True)
class _Result:
    tools: Tools | None
    devices: frozenset[str]
    # None: the same devices as before and no refresh due, keep the reading.
    reading: Reading | None


def resolve_tools(which: Callable[[str], str | None] = shutil.which) -> Tools | None:
    """Absolute paths of both tools, or None when either is missing."""
    idevice_id, ideviceinfo = which("idevice_id"), which("ideviceinfo")
    if not idevice_id or not ideviceinfo:
        return None
    if not idevice_id.startswith("/") or not ideviceinfo.startswith("/"):
        return None
    return Tools(idevice_id=idevice_id, ideviceinfo=ideviceinfo)


def apple_usb_devices(root: Path = USB_DEVICES) -> frozenset[str]:
    """sysfs names (bus/port paths such as ``1-4``) of Apple mobile devices."""
    found: set[str] = set()
    try:
        entries = sorted(root.iterdir())[:MAX_SYSFS_ENTRIES]
    except OSError:
        return frozenset()
    for entry in entries:
        # "1-4:1.0" are interfaces and "usb1" root hubs; neither has the
        # device's vendor.
        if ":" in entry.name or entry.name.startswith("usb"):
            continue
        try:
            with (entry / "idVendor").open("rb") as handle:
                vendor = handle.read(16)
        except OSError:
            continue
        if vendor.strip().lower() != APPLE_VENDOR_ID.encode():
            continue
        try:
            with (entry / "idProduct").open("rb") as handle:
                product = handle.read(16)
        except OSError:
            continue
        if _MOBILE_PRODUCT.fullmatch(product.strip().lower()):
            found.add(entry.name)
    return frozenset(found)


def parse_udids(text: str) -> tuple[str, ...] | None:
    """USB device UDIDs from ``idevice_id -l``; None when anything is off.

    Some versions mark each line ``(USB)`` or ``(Network)``; network
    devices are not on the cable and are left out.
    """
    udids: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _LIST_LINE.fullmatch(line)
        if match is None or not _UDID.fullmatch(match["udid"]):
            return None
        if match["kind"] == "Network":
            continue
        if match["udid"] not in udids:
            udids.append(match["udid"])
    if len(udids) > MAX_DEVICES:
        return None
    return tuple(udids)


def normalize_address(value: str) -> str | None:
    """``aa:bb:…`` (any case, ``:`` or ``-``) as ``AA:BB:…``; None otherwise."""
    address = value.strip().upper().replace("-", ":")
    return address if _ADDRESS.fullmatch(address) else None


def parse_bluetooth_address(text: str) -> str | None:
    """The single address ``ideviceinfo -k BluetoothAddress`` prints."""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        return None
    return normalize_address(lines[0])


def parse_capacity(value: str | None) -> int | None:
    """``BatteryCurrentCapacity`` as 0-100 percent; None for anything else."""
    if value is None or not _CAPACITY.fullmatch(value):
        return None
    percent = int(value)
    return percent if percent <= 100 else None


def parse_battery(text: str) -> Reading | None:
    """``BatteryIsCharging``/``FullyCharged`` from the battery domain.

    Strict: every line must be ``Key: value``, no key may repeat, and both
    flags must be ``true`` or ``false``; otherwise None. The level
    (``BatteryCurrentCapacity``) is optional: a missing or malformed one is
    left out and does not discard the flags.
    """
    values: dict[str, str] = {}
    for raw in text.splitlines():
        if not raw.strip():
            continue
        match = _INFO_LINE.fullmatch(raw.rstrip())
        if match is None or match["key"] in values:
            return None
        values[match["key"]] = match["value"].strip()
    flags: dict[str, bool] = {}
    for key in ("BatteryIsCharging", "FullyCharged"):
        value = values.get(key)
        if value not in ("true", "false"):
            return None
        flags[key] = value == "true"
    if values.get("HasBattery", "true") != "true":
        return None
    return Reading(
        STATE_MATCHED,
        charging=flags["BatteryIsCharging"],
        full=flags["FullyCharged"],
        percent=parse_capacity(values.get("BatteryCurrentCapacity")),
    )


def _address(tools: Tools, udid: str, run: Run) -> str | None:
    """One device's lockdown Bluetooth address; None without trust or on failure."""
    try:
        output = run(
            [tools.ideviceinfo, "-u", udid, "-k", "BluetoothAddress"],
            timeout=TOOL_TIMEOUT_SEC, max_output_bytes=MAX_ADDRESS_OUTPUT_BYTES,
        )
    except Exception:  # any failure: not provably the phone
        return None
    return parse_bluetooth_address(output)


def probe(tools: Tools, mac: str, run: Run = run_bounded) -> Reading:
    """Ask the tools whether the configured phone is on USB (worker only).

    ``run`` raises ``CommandError`` for a missing tool, timeout, oversized
    output or a non-zero exit; for the list that means "unmatched", for one
    device that it is not the phone (it may not trust this computer).
    """
    wanted = normalize_address(mac)
    if wanted is None:
        return Reading(STATE_UNMATCHED)
    listing = run(
        [tools.idevice_id, "-l"],
        timeout=TOOL_TIMEOUT_SEC, max_output_bytes=MAX_LIST_OUTPUT_BYTES,
    )
    udids = parse_udids(listing)
    if not udids:
        return Reading(STATE_UNMATCHED)
    matches = [udid for udid in udids if _address(tools, udid, run) == wanted]
    if len(matches) != 1:
        return Reading(STATE_UNMATCHED)
    try:
        output = run(
            [tools.ideviceinfo, "-u", matches[0], "-q", BATTERY_DOMAIN],
            timeout=TOOL_TIMEOUT_SEC, max_output_bytes=MAX_INFO_OUTPUT_BYTES,
        )
    except Exception:  # the phone, but no trustworthy values
        return Reading(STATE_MATCHED)
    return parse_battery(output) or Reading(STATE_MATCHED)


class UsbChargingMonitor:
    """Follow the configured phone's charging state while it is on USB.

    Runs on the daemon's GLib loop; every sysfs read and tool run happens
    in ``submit``'s worker and comes back through its callbacks. Inert
    unless ``enabled`` and ``mac`` is a configured address.
    """

    def __init__(
        self,
        *,
        enabled: bool,
        mac: str,
        submit: Callable[..., None],
        schedule: Callable[..., int],
        cancel: Callable[[int], object],
        on_change: Callable[[], None],
        which: Callable[[str], str | None] = shutil.which,
        present: Callable[[], frozenset[str]] = apple_usb_devices,
        run: Run = run_bounded,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._enabled = bool(enabled) and is_valid_mac(mac) and mac != "AA:BB:CC:DD:EE:FF"
        self._mac = mac
        self._submit = submit
        self._schedule = schedule
        self._cancel = cancel
        self._on_change = on_change
        self._which = which
        self._present = present
        self._run = run
        self._clock = clock
        self._generation = 0
        self._running = False
        self._busy = False
        self._timer: int | None = None
        self._tools: Tools | None = None
        self._devices: frozenset[str] = frozenset()
        self._probed_at: float | None = None
        self._unmatched = 0
        self._matched_once = False
        self._reading = Reading(STATE_OFF)
        # Loop clock time of the kept battery level; None without one.
        self._level_read_at: float | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def state(self) -> str:
        return self._reading.state

    @property
    def battery_percent(self) -> int | None:
        """The exact level over USB while the phone is matched, else None."""
        if self._reading.state != STATE_MATCHED:
            return None
        return self._reading.percent

    @property
    def battery_read_at(self) -> float | None:
        """When ``battery_percent`` was read (the monitor's clock)."""
        return self._level_read_at if self.battery_percent is not None else None

    def snapshot(self) -> dict[str, Any]:
        """GetStatus keys: the state word and two booleans (None = unknown)."""
        matched = self._reading.state == STATE_MATCHED
        return {
            "phone_usb_charging": self._reading.state,
            "phone_battery_charging": self._reading.charging if matched else None,
            "phone_battery_full": self._reading.full if matched else None,
        }

    def start(self) -> None:
        if not self._enabled or self._running:
            return
        self._running = True
        self._generation += 1
        self._reading = Reading(STATE_UNPLUGGED)
        self._check()

    def stop(self) -> None:
        self._running = False
        self._generation += 1
        self._busy = False
        if self._timer is not None:
            timer, self._timer = self._timer, None
            try:
                self._cancel(timer)
            except Exception:  # best-effort cleanup
                log.debug("could not cancel the USB charging timer", exc_info=True)
        self._devices = frozenset()
        self._probed_at = None
        self._unmatched = 0
        self._matched_once = False
        self._reading = Reading(STATE_OFF)
        self._level_read_at = None

    # ---- loop side ---------------------------------------------------------

    def _arm(self) -> None:
        if self._running and self._timer is None:
            self._timer = self._schedule(POLL_INTERVAL_SEC, self._tick)

    def _tick(self) -> bool:
        self._timer = None
        self._check()
        return False

    def _check(self) -> None:
        if not self._running:
            return
        self._expire_level()
        if self._busy:
            return
        self._busy = True
        generation = self._generation
        tools, known, mac = self._tools, self._devices, self._mac
        due = self._probed_at is None or (
            self._clock() - self._probed_at >= REFRESH_INTERVAL_SEC
            and (self._matched_once or self._unmatched < MAX_UNMATCHED_PROBES)
        )
        which, present, run = self._which, self._present, self._run

        def job() -> _Result:
            resolved = tools or resolve_tools(which)
            if resolved is None:
                return _Result(None, frozenset(), None)
            devices = present()
            if not devices:
                return _Result(resolved, devices, Reading(STATE_UNPLUGGED))
            if devices == known and not due:
                return _Result(resolved, devices, None)
            try:
                reading = probe(resolved, mac, run)
            except Exception:  # a failed list: no device is provably the phone
                reading = Reading(STATE_UNMATCHED)
            return _Result(resolved, devices, reading)

        try:
            self._submit(
                job,
                on_success=lambda value: self._checked(generation, value),
                on_error=lambda error: self._failed(generation, error),
            )
        except Exception:  # worker closed or full: try later
            log.debug("could not queue the USB charging check")
            self._busy = False
            self._arm()

    def _checked(self, generation: int, result: object) -> None:
        if generation != self._generation:
            return
        self._busy = False
        if not isinstance(result, _Result):  # pragma: no cover - job contract
            self._arm()
            return
        if result.tools is None:
            # Nothing more runs; installing the tools needs a service restart.
            log.warning(
                "USB charging state: ideviceinfo and idevice_id (libimobiledevice) "
                "are not installed; the feature does nothing",
            )
            self._tools = None
            self._set(Reading(STATE_UNAVAILABLE))
            return
        self._tools = result.tools
        if result.devices != self._devices:
            self._unmatched, self._matched_once = 0, False
        self._devices = result.devices
        reading = result.reading
        if reading is not None:
            self._probed_at = None if reading.state == STATE_UNPLUGGED else self._clock()
            self._level_read_at = self._clock() if reading.percent is not None else None
            if reading.state == STATE_UNMATCHED:
                self._unmatched += 1
            elif reading.state == STATE_MATCHED:
                self._matched_once = True
            self._set(reading)
        self._arm()

    def _failed(self, generation: int, error: Exception) -> None:
        if generation != self._generation:
            return
        self._busy = False
        # The message would name the argv; the type says enough.
        log.debug("USB charging check failed (%s)", type(error).__name__)
        self._probed_at = self._clock()
        self._level_read_at = None
        self._set(Reading(STATE_UNMATCHED))
        self._arm()

    def _expire_level(self) -> None:
        """Drop a kept level that no refresh replaced in time."""
        if self._reading.percent is None or self._level_read_at is None:
            return
        if self._clock() - self._level_read_at >= MAX_LEVEL_AGE_SEC:
            self._level_read_at = None
            self._set(replace(self._reading, percent=None))

    def _set(self, reading: Reading) -> None:
        if reading == self._reading:
            return
        previous, self._reading = self._reading.state, reading
        if reading.state != previous:
            message = _LOG_MESSAGES.get(reading.state)
            if message:
                log.info("USB charging state: %s", message)
        self._on_change()


_LOG_MESSAGES: Mapping[str, str] = {
    STATE_MATCHED: "matched the paired iPhone",
    STATE_UNMATCHED: "no matching device",
    STATE_UNPLUGGED: "no Apple device on USB",
}
