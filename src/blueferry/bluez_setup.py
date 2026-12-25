"""BlueZ adapter preparation for the pairing flow in PROTOCOL.md.

For MAP/PBAP to be reachable on iOS 26.5, three things must be true on
the Linux side:

1. Adapter Class-of-Device set to A/V Hands-Free (Major=4 Minor=8).
2. A connectable, discoverable BLE peripheral advert is active with
   SolicitUUIDs containing the ANCS UUID.  The small manufacturer/service
   payloads keep the advertisement visible to iOS during first pairing.
3. Adapter is powered.

This module owns those three concerns. Class-of-Device changes run through a
hardened, argument-validating systemd service; its fixed operation is available
to an active local daemon so volatile controller state can be repaired after a
Bluetooth reset without granting raw Bluetooth capabilities to BlueFerry.
Without systemd, the same fixed helper runs noninteractively through
``sudo -n``; an administrator can authorize it with a narrow sudoers rule.
"""
from __future__ import annotations

import itertools
import logging
import os
import re
import stat as stat_mode
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import dbus
import dbus.exceptions
import dbus.service
from gi.repository import GLib

from blueferry import config, service_manager
from blueferry.bluetooth_capabilities import BTMGMT_STDIN
from blueferry.bus import bluez, get_system_bus
from blueferry.commands import run_command
from blueferry.dbus_object import StrictObject
from blueferry.errors import CommandError, PairingError

log = logging.getLogger(__name__)

ADVERT_ACTIVATION_TIMEOUT_SECONDS = 15
ADVERT_POLL_INTERVAL_SECONDS = 0.05
PAIRING_ADVERT_SETTLE_SECONDS = 5
POLKIT_UNAVAILABLE_MESSAGE = (
    "No Polkit authentication is available to set device class, "
    "please use the blueferry pair-setup command from a terminal"
)
DEVICE_CLASS_SERVICE_MISSING_MESSAGE = (
    "The BlueFerry device-class service is not installed; "
    "install blueferry-backend before pairing, or set the adapter class "
    f"manually with: sudo btmgmt --index {{index}} class "
    f"{config.COD_MAJOR} {config.COD_MINOR}"
)
_POLKIT_UNAVAILABLE_MARKERS = (
    "interactive authentication required",
    "no authentication agent",
)

# Non-systemd authorization: the packaged helper validates its single decimal
# argument and runs only ``btmgmt --index N class 4 8``.
SET_COD_HELPER = "/usr/lib/blueferry/blueferry-set-cod"
SUDO = "/usr/bin/sudo"
COD_AUTHORIZATION_UNAVAILABLE_MESSAGE = (
    "Setting the Bluetooth device class needs administrator rights, and "
    "systemd is not available to authorize it. Allow "
    f"{SET_COD_HELPER} through sudo (see BlueFerry's OpenRC notes) or run: "
    f"sudo {SET_COD_HELPER} {{index}}"
)
SUDO_NOT_AUTHORIZED_MESSAGE = (
    "sudo did not allow BlueFerry to set the Bluetooth device class without a "
    f"password. Add a sudoers rule for {SET_COD_HELPER} (see BlueFerry's "
    f"OpenRC notes) or run: sudo {SET_COD_HELPER} {{index}}"
)
SUDO_NO_NEW_PRIVILEGES_MESSAGE = (
    "sudo cannot set the Bluetooth device class from a process with "
    "no_new_privs set, such as the default OpenRC BlueFerry service. See "
    f"BlueFerry's OpenRC notes, or run: sudo {SET_COD_HELPER} {{index}}"
)
# Matched case-insensitively against output produced under LC_ALL=C. Covers
# sudo 1.9 and sudo-rs (src/common/error.rs). Wording missing here is still
# safe: the adapter-class supervisor backs off every failed repair.
SET_COD_HELPER_INSECURE_MESSAGE = (
    f"{SET_COD_HELPER} or one of its directories is not owned by root or is "
    "writable by other users. A sudoers rule for it would give passwordless "
    "root to anyone who can replace it, so BlueFerry does not use it. "
    "Reinstall it with: sudo install -D -o root -g root -m 755 "
    f"systemd/blueferry-set-cod {SET_COD_HELPER}"
)
_SUDO_REFUSAL_MARKERS = (
    # sudo: -n with a rule that needs a password.
    "a password is required",
    # sudo-rs: -n with a rule that needs a password.
    "interactive authentication is required",
    # Both: no rule for this command ("Sorry, user U is not allowed to
    # execute 'CMD' as root on HOST." / "Sorry, user U may not run CMD on
    # HOST.").
    "is not allowed to execute",
    "may not run",
    # sudo: user in no rule at all.
    "is not in the sudoers file",
    # sudo-rs: user in no rule at all.
    "i'm afraid i can't do that",
    # sudo: Defaults requiretty, or a password prompt without a terminal.
    "must have a tty",
    "a terminal is required",
    # Both: repeated wrong passwords (a cached prompt answered elsewhere).
    "incorrect password attempt",
    "incorrect authentication attempts",
    # Both: a broken sudo installation cannot authorize anything.
    "must be owned by uid 0 and have the setuid bit set",
)


class CodAuthorizationRefused(PairingError):
    """No non-interactive authorization exists for the device-class helper."""


COD_ADAPTER_BUSY_MESSAGE = (
    "The Bluetooth adapter is busy and did not accept the device class yet "
    "(btmgmt status 0x0a). This is normal right after Bluetooth restarts; "
    "try again in a few seconds."
)
# btmgmt colours its failure line ("Set Dev Class failed, status 0x0a
# (Busy)") with ANSI escapes and may wrap it in readline's prompt markers
# \x01/\x02. Strip both before matching.
_TERMINAL_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x01\x02]")
_BTMGMT_BUSY = re.compile(r"status 0x0a\b|\(busy\)")


class CodAdapterBusy(PairingError):
    """btmgmt reported Busy (0x0a); the controller is still settling."""


def _btmgmt_busy(output: str) -> bool:
    """Return whether btmgmt output reports MGMT status 0x0a (Busy)."""
    plain = _TERMINAL_CONTROL.sub("", output).casefold()
    return _BTMGMT_BUSY.search(plain) is not None


# ---- Class-of-Device ----------------------------------------------------

def current_cod(adapter: str | None = None) -> int | None:
    """Return adapter Class field, or None if unavailable."""
    adapter = adapter or config.ADAPTER
    try:
        v = bluez(f"/org/bluez/{adapter}",
                  "org.freedesktop.DBus.Properties").Get(
            "org.bluez.Adapter1", "Class")
        return int(v)
    except dbus.exceptions.DBusException:
        return None


def desired_cod_matches(cod: int | None) -> bool:
    """Major & Minor match what we want? Service-class bits are derived
    by BlueZ from registered profiles, so we only compare the low 16 bits
    of (Major<<8 | Minor<<2)."""
    if cod is None:
        return False
    major = (cod >> 8) & 0x1F
    minor = (cod >> 2) & 0x3F
    return major == config.COD_MAJOR and (minor << 2) == config.COD_MINOR


def _polkit_authentication_unavailable(output: str) -> bool:
    normalized = output.casefold()
    return any(marker in normalized for marker in _POLKIT_UNAVAILABLE_MARKERS)


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _no_new_privs(status_path: str = "/proc/self/status") -> bool:
    """Return whether this process can no longer gain privileges via sudo."""
    try:
        with open(status_path, encoding="ascii") as status:
            return any(line.split() == ["NoNewPrivs:", "1"] for line in status)
    except (OSError, UnicodeError):
        return False


def _root_controlled(
    path: str, *,
    stat: Callable[[str], os.stat_result] = os.lstat,
    readlink: Callable[[str], str] = os.readlink,
) -> bool:
    """Check the original path and every symlink hop before allowing sudo.

    Checking only realpath() loses replaceable links and their directories.
    Walk components without collapsing ``..`` until the traversed directory
    has been checked. Symlink permission bits are ignored by Linux; their
    ownership and their parent directories still must be trusted.

    Group- or world-writable directories are refused even with the sticky
    bit (``/tmp``-style 1777): the sticky bit only stops others from
    deleting or renaming existing entries, and whether a link there is
    safe would depend on fs.protected_symlinks and on who created it. A
    helper belongs in a root-only tree, so this fails closed on purpose.
    """
    if not os.path.isabs(path):
        return False
    current = "/"
    remaining = deque(path.split("/"))
    links = 0
    try:
        root = stat(current)
        if root.st_uid != 0 or root.st_mode & 0o022 or not stat_mode.S_ISDIR(root.st_mode):
            return False
        while remaining:
            part = remaining.popleft()
            if part in ("", "."):
                continue
            if part == "..":
                current = os.path.dirname(current)
                continue
            candidate = os.path.join(current, part)
            info = stat(candidate)
            if info.st_uid != 0:
                return False
            if stat_mode.S_ISLNK(info.st_mode):
                links += 1
                if links > 40:
                    return False
                target = readlink(candidate)
                if not target:
                    return False
                if os.path.isabs(target):
                    current = "/"
                remaining.extendleft(reversed(target.split("/")))
                continue
            if info.st_mode & 0o022:
                return False
            if remaining and not stat_mode.S_ISDIR(info.st_mode):
                return False
            current = candidate
        return stat_mode.S_ISREG(stat(current).st_mode)
    except OSError:
        return False


def _sudo_cod_command(index: str) -> list[str]:
    """Return the only non-systemd authorization path, or raise with guidance."""
    if not _executable(SET_COD_HELPER) or not _executable(SUDO):
        raise CodAuthorizationRefused(
            COD_AUTHORIZATION_UNAVAILABLE_MESSAGE.format(index=index)
        )
    if not _root_controlled(SET_COD_HELPER):
        raise CodAuthorizationRefused(SET_COD_HELPER_INSECURE_MESSAGE)
    if _no_new_privs():
        # sudo would fail and log an authentication error on every attempt.
        raise CodAuthorizationRefused(
            SUDO_NO_NEW_PRIVILEGES_MESSAGE.format(index=index)
        )
    return [SUDO, "-n", "--", SET_COD_HELPER, index]


def set_cod(
    *,
    adapter: str | None = None,
    authorize: bool = False,
    dry_run: bool = False,
) -> bool:
    """Apply the required CoD, optionally requesting system authorization."""
    adapter = adapter or config.ADAPTER
    if not config.is_valid_adapter(adapter):
        log.error("invalid Bluetooth adapter name: %s", adapter)
        return False
    index = adapter.removeprefix("hci")
    cmd = [
        "/usr/bin/btmgmt", "--index", index, "class",
        str(config.COD_MAJOR), str(config.COD_MINOR),
    ]
    if os.geteuid() != 0:
        if not authorize:
            log.warning("adapter CoD differs; pairing setup must authorize the change")
            return False
        if service_manager.init_system() == service_manager.SYSTEMD:
            systemctl = service_manager.SYSTEMCTL
            if not os.path.isfile(systemctl) or not os.access(systemctl, os.X_OK):
                log.error("systemctl is unavailable; cannot authorize adapter setup")
                return False
            cmd = [
                systemctl,
                "start",
                f"blueferry-btmgmt-set-class@{index}.service",
            ]
        else:
            # is_valid_adapter() admits leading zeros ("hci07"); the helper
            # and sudoers rule see the canonical decimal index.
            index = index.lstrip("0") or "0"
            cmd = _sudo_cod_command(index)
    log.info("setting adapter CoD via: %s", " ".join(cmd))
    if dry_run:
        return True
    canonical_index = index.lstrip("0") or "0"
    if (
        cmd[0] == service_manager.SYSTEMCTL
        and service_manager.systemd_unit_not_found(run_command, cmd[2])
    ):
        raise CodAuthorizationRefused(
            DEVICE_CLASS_SERVICE_MISSING_MESSAGE.format(index=canonical_index)
        )
    try:
        r = run_command(
            cmd,
            timeout=120 if authorize else 10,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
            # As root btmgmt runs directly and needs the empty stdin pipe the
            # packaged helper gives it. systemctl keeps the caller's stdin so
            # a terminal can still answer the Polkit prompt.
            input_text=BTMGMT_STDIN if cmd[0] == "/usr/bin/btmgmt" else None,
        )
    except CommandError as e:
        log.error("btmgmt failed: %s", e)
        return False
    if r.returncode != 0:
        output = r.stderr.strip() or r.stdout.strip()
        # btmgmt prints its status on stdout, sudo and systemctl on stderr.
        # systemctl normally shows only the unit's failure, not the
        # journal, so Busy is recognised there only if it is visible.
        if _btmgmt_busy(f"{r.stdout}\n{r.stderr}"):
            log.debug(
                "btmgmt class %d %d: adapter busy (status 0x0a)",
                config.COD_MAJOR, config.COD_MINOR,
            )
            raise CodAdapterBusy(COD_ADAPTER_BUSY_MESSAGE)
        if cmd[0] == service_manager.SYSTEMCTL:
            if _polkit_authentication_unavailable(output):
                raise PairingError(POLKIT_UNAVAILABLE_MESSAGE)
            normalized = output.casefold()
            if (
                "blueferry-btmgmt-set-class@" in normalized
                and "not found" in normalized
            ):
                raise CodAuthorizationRefused(
                    DEVICE_CLASS_SERVICE_MISSING_MESSAGE.format(
                        index=canonical_index
                    )
                )
        elif cmd[0] == SUDO:
            normalized = output.casefold()
            if "no new privileges" in normalized:
                raise CodAuthorizationRefused(
                    SUDO_NO_NEW_PRIVILEGES_MESSAGE.format(index=index)
                )
            if any(marker in normalized for marker in _SUDO_REFUSAL_MARKERS):
                raise CodAuthorizationRefused(
                    SUDO_NOT_AUTHORIZED_MESSAGE.format(index=index)
                )
        log.error("btmgmt class %d %d failed (rc=%d): %s",
                  config.COD_MAJOR, config.COD_MINOR, r.returncode,
                  output)
        return False
    log.info("CoD set ok: %s", r.stdout.strip())
    return True


# ---- BLE advertisement (SolicitUUIDs = ANCS) ----------------------------

# Adapters that get the compact advertisement. A legacy advertising packet
# carries 31 bytes: flags and tx-power take 3 each, the 128-bit solicitation
# 18, and the manufacturer and service payloads 8 each. Controllers with
# extended advertising fit all 40; the others fit only flags, solicitation
# and manufacturer data.
_compact_advert_adapters: set[str] = set()
# Adapters whose controller refused the full advertisement. Some controllers
# answer an over-long legacy advertisement that way (#431), but so does any
# other controller failure, so these get one compact attempt per BlueZ owner.
_controller_refused_adapters: set[str] = set()
# Of those, the adapters whose compact advertisement has not registered yet.
# If the controller refuses it too, the length was not the problem and the
# adapter goes back to the full advertisement.
_compact_trial_adapters: set[str] = set()


def _advert_payload_rejected(error: dbus.exceptions.DBusException) -> bool:
    """Whether BlueZ refused the advertisement's contents, as when too long.

    A controller-side failure is the same error name with "Failed to register
    advertisement" and says nothing about the payload.
    """
    return (
        error.get_dbus_name() == "org.bluez.Error.Failed"
        and "parse advertisement" in (error.get_dbus_message() or "").casefold()
    )


def _advert_controller_refused(error: dbus.exceptions.DBusException) -> bool:
    """Whether BlueZ passed the advertisement on and the controller refused it."""
    return (
        error.get_dbus_name() == "org.bluez.Error.Failed"
        and "failed to register advertisement"
        in (error.get_dbus_message() or "").casefold()
    )


class _AncsAdvert(StrictObject):
    """LEAdvertisement1 object shaped like a real ANCS accessory.

    SolicitUUIDs is the meaningful protocol field.  The otherwise inert
    manufacturer/service payloads mirror the working ancs4linux pairing flow:
    some iOS/controller combinations ignored the solicitation-only advert
    during first pairing.  0xffff and 0x9999 are explicitly test/private IDs;
    they do not impersonate a hardware vendor or service.

    The compact form drops the service payload and tx-power, keeping the
    manufacturer payload, for controllers limited to legacy advertising.
    """

    PATH = config.BLE_ADVERT_DBUS_PATH

    def __init__(self, adapter: str, path: str) -> None:
        bus = get_system_bus()
        self._bus = bus
        # Pin the proxy to this BlueZ owner. A late cleanup must never reach
        # a replacement bluetoothd. Explicit signatures avoid introspection.
        self.manager = dbus.Interface(
            bus.get_object("org.bluez", f"/org/bluez/{adapter}", introspect=False),
            "org.bluez.LEAdvertisingManager1",
        )
        super().__init__(bus, path)
        self.adapter = adapter
        self.path = path
        self.compact = adapter in _compact_advert_adapters
        self.registered = False
        self.pending = False
        self.retired = False
        self.request: Any = None

    def start(self) -> None:
        self.pending = True
        try:
            # Proxy methods discard call_async's PendingCall. Use the
            # connection API so retirement can really cancel reply dispatch,
            # while retaining the proxy's pinned BlueZ owner for both calls.
            self.request = self._bus.call_async(
                bus_name=self.manager.bus_name,
                object_path=f"/org/bluez/{self.adapter}",
                dbus_interface="org.bluez.LEAdvertisingManager1",
                method="RegisterAdvertisement",
                signature="oa{sv}",
                args=(dbus.ObjectPath(self.path), dbus.Dictionary({}, signature="sv")),
                reply_handler=self._registered,
                error_handler=self._failed,
                timeout=float(ADVERT_ACTIVATION_TIMEOUT_SECONDS),
            )
        except dbus.exceptions.DBusException as error:
            self._failed(error)

    def _registered(self) -> None:
        if self.retired or not self.pending:
            return
        self.pending = False
        self.registered = True
        self.request = None
        if self.compact:
            _compact_trial_adapters.discard(self.adapter)
        log.info("BLE advert registered: %s", self.path)

    def _failed(self, error: dbus.exceptions.DBusException) -> None:
        if self.retired:
            return
        self.request = None
        log.warning("RegisterAdvertisement failed: %s: %s",
                    error.get_dbus_name(), error.get_dbus_message())
        if not self.compact and _advert_payload_rejected(error):
            log.info(
                "the next ANCS advertisement on %s omits its optional fields",
                self.adapter,
            )
            _compact_advert_adapters.add(self.adapter)
        elif (
            not self.compact
            and _advert_controller_refused(error)
            and self.adapter not in _controller_refused_adapters
        ):
            log.info(
                "the controller refused the ANCS advertisement on %s; "
                "trying once without its optional fields",
                self.adapter,
            )
            _controller_refused_adapters.add(self.adapter)
            _compact_trial_adapters.add(self.adapter)
            _compact_advert_adapters.add(self.adapter)
        elif (
            self.compact
            and self.adapter in _compact_trial_adapters
            and _advert_controller_refused(error)
        ):
            log.info(
                "the controller refused the compact ANCS advertisement on %s "
                "too; going back to the full one",
                self.adapter,
            )
            _compact_trial_adapters.discard(self.adapter)
            _compact_advert_adapters.discard(self.adapter)
        # NoReply and AlreadyExists are not activation proof. Retire this
        # unique path so an unresolved request cannot poison future retries.
        self.retire()

    def retire(self, *, unregister: bool = True) -> None:
        if self.retired:
            return
        self.retired = True
        self.pending = self.registered = False
        if self.request is not None:
            self.request.cancel()
            self.request = None
        if unregister:
            try:
                self.manager.UnregisterAdvertisement(
                    dbus.ObjectPath(self.path), signature="o",
                    reply_handler=lambda: None,
                    error_handler=lambda error: log.debug(
                        "UnregisterAdvertisement: %s", error.get_dbus_name()),
                    timeout=5.0,
                )
            except dbus.exceptions.DBusException:
                log.debug("could not unregister retired advert", exc_info=True)
        self.remove_from_connection()

    @dbus.service.method("org.bluez.LEAdvertisement1",
                         in_signature="", out_signature="")
    def Release(self) -> None:
        self.retire(unregister=False)
        log.info("BlueZ released the ANCS solicitation advertisement")
        return None

    @dbus.service.method("org.freedesktop.DBus.Properties",
                         in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface: str) -> dict[str, Any]:
        if iface != "org.bluez.LEAdvertisement1":
            raise dbus.exceptions.DBusException(
                f"Unknown interface {iface}",
                name="org.freedesktop.DBus.Error.InvalidArgs")
        properties: dict[str, Any] = {
            "Type": dbus.String("peripheral"),
            "SolicitUUIDs": dbus.Array([config.ANCS_SOLICIT_UUID], signature="s"),
            "ManufacturerData": dbus.Dictionary({
                dbus.UInt16(0xFFFF): dbus.Array(
                    [dbus.Byte(v) for v in (0x50, 0xB0, 0x13, 0xF0)],
                    signature="y", variant_level=1,
                ),
            }, signature="qv"),
            # Scoped to this advertisement rather than making the whole
            # adapter permanently discoverable.  Three minutes is enough for
            # a deliberate first-pair operation; ANCS solicitation remains
            # present after the discoverable flag expires.
            "Discoverable": dbus.Boolean(True),
            "DiscoverableTimeout": dbus.UInt16(180),
            # BlueZ places the name in the scan response, not the packet.
            "LocalName": dbus.String(config.BLE_ADVERT_LOCAL_NAME),
        }
        if not self.compact:
            properties["ServiceData"] = dbus.Dictionary({
                "00009999-0000-1000-8000-00805f9b34fb": dbus.Array(
                    [dbus.Byte(v) for v in (0x9E, 0x85, 0x39, 0x96)],
                    signature="y", variant_level=1,
                ),
            }, signature="sv")
            properties["Includes"] = dbus.Array(["tx-power"], signature="s")
        return properties

    @dbus.service.method("org.freedesktop.DBus.Properties",
                         in_signature="ss", out_signature="v")
    def Get(self, iface: str, prop: str):
        return self.GetAll(iface)[prop]


_advert_instance: _AncsAdvert | None = None
_advert_serial = itertools.count(1)


def advert_registered() -> bool:
    """Return whether the current BlueZ owner accepted our advertisement."""
    return bool(_advert_instance and _advert_instance.registered)


def advert_registration_pending() -> bool:
    return bool(_advert_instance and _advert_instance.pending)


def forget_advert_registration() -> None:
    """Discard registration state that belonged to a departed BlueZ owner."""
    global _advert_instance
    # A replacement bluetoothd gets the full advertisement first again.
    _compact_advert_adapters.clear()
    _controller_refused_adapters.clear()
    _compact_trial_adapters.clear()
    previous, _advert_instance = _advert_instance, None
    if previous is not None:
        previous.retire(unregister=False)


def register_advert(
    adapter: str | None = None,
    *,
    settle_for_pairing: bool = False,
) -> bool:
    """Start registration; only a successful BlueZ reply means active.

    Daemon callers return immediately and let GLib dispatch both BlueZ's
    GetAll request and the eventual reply. Pairing callers wait with dispatch
    enabled, then leave a settling interval before handing off to the daemon.
    ActiveInstances includes *pending* BlueZ registrations and proves nothing
    about whether a particular advertisement reached the controller.
    """
    global _advert_instance
    adapter = adapter or config.ADAPTER
    if not config.is_valid_adapter(adapter):
        raise ValueError("invalid Bluetooth adapter name")
    current = _advert_instance
    if current is not None and current.adapter != adapter:
        current.retire()
    if current is None or current.retired:
        # BlueZ keys registrations by sender + object path. Never reuse a
        # path that could still have a pending controller completion.
        try:
            current = _AncsAdvert(adapter, f"{_AncsAdvert.PATH}/r{next(_advert_serial)}")
        except dbus.exceptions.DBusException:
            log.warning("could not access the BlueZ advertising manager", exc_info=True)
            return False
        _advert_instance = current
        current.start()
    if not settle_for_pairing:
        return current.registered

    context = GLib.MainContext.default()
    deadline = time.monotonic() + ADVERT_ACTIVATION_TIMEOUT_SECONDS
    while current.pending and time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(ADVERT_POLL_INTERVAL_SECONDS)
    if current.pending:
        log.warning("timed out waiting for ANCS advertisement registration")
        current.retire()
    if not current.registered:
        if not current.compact and adapter in _compact_advert_adapters:
            # Pairing cannot wait for the daemon's next reconciliation.
            return register_advert(adapter, settle_for_pairing=True)
        return False
    deadline = time.monotonic() + PAIRING_ADVERT_SETTLE_SECONDS
    while current.registered and time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(ADVERT_POLL_INTERVAL_SECONDS)
    return current.registered


def unregister_advert(adapter: str | None = None) -> None:
    """Best-effort unregister; safe to call on shutdown."""
    global _advert_instance
    adapter = adapter or config.ADAPTER
    current = _advert_instance
    if current is not None and current.adapter == adapter:
        _advert_instance = None
        current.retire()


def prepare_classic(*, adapter: str | None = None, authorize: bool = False) -> bool:
    """Prepare only the BR/EDR identity, without exposing the LE advert.

    Advertising ANCS solicitation while Classic pairing is still in flight
    lets the iPhone connect the unbonded LE peripheral as a separate device,
    leaving two accessory records on the phone. Pairing therefore starts from
    the classic identity alone; the advert is registered only after the bond
    exists.
    """
    adapter = adapter or config.ADAPTER
    cod = current_cod(adapter)
    log.info("current adapter Class = 0x%06x", cod or 0)
    if desired_cod_matches(cod):
        log.info("CoD already matches A/V Hands-Free, leaving as-is")
        return True
    return set_cod(adapter=adapter, authorize=authorize)
