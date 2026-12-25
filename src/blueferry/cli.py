"""Typer CLI entrypoints."""

from __future__ import annotations

import logging
import os
import shutil
from typing import Optional

import typer

from blueferry import bluez_setup, config
from blueferry.cli_audio import audio
from blueferry.cli_call_history import call_history_app
from blueferry.cli_calls import calls_app, phone_status
from blueferry.cli_common import setup_logging as _setup_logging
from blueferry.cli_contacts import contact_photos_app, contacts_app, contacts_photo
from blueferry.cli_features import features_app
from blueferry.cli_media import media
from blueferry.cli_messages import sms_list, sms_send
from blueferry.cli_notification_actions import notification_actions_app
from blueferry.cli_notifications import notifications_app
from blueferry.cli_otp import otp_app, otp_check, otp_status
from blueferry.cli_photos import photos_app
from blueferry.cli_plugins import PLUGINS_CONTEXT, plugins
from blueferry.cli_proximity import proximity_app
from blueferry.cli_reconnect import reconnect
from blueferry.cli_search import search
from blueferry.cli_surfaces import cards as plugin_cards
from blueferry.cli_surfaces import send as send_files
from blueferry.cli_tether import tether
from blueferry.cli_tools import tools
from blueferry.notification_policy import NotificationPolicyStore

app = typer.Typer(
    add_completion=False,
    help="iPhone ↔ Linux Bluetooth bridge using BlueZ.",
)

_OBEXD_PATHS = (
    "/usr/lib/bluetooth/obexd",  # Arch Linux
    "/usr/libexec/bluetooth/obexd",  # Debian/Ubuntu, Fedora
)
_OBEX_SYSTEMD_UNITS = ("obex.service", "dbus-org.bluez.obex.service")


def _find_obexd() -> str | None:
    """Find BlueZ's user-session OBEX daemon across common layouts."""
    on_path = shutil.which("obexd")
    if on_path:
        return on_path
    return next((path for path in _OBEXD_PATHS if os.path.isfile(path)), None)


def _masked_obex_units() -> tuple[str, ...]:
    """Return masked systemd user OBEX units without activating them."""
    from blueferry import commands, service_manager
    from blueferry.errors import CommandError

    if service_manager.init_system() != service_manager.SYSTEMD:
        return ()
    try:
        result = commands.run_command(
            [
                service_manager.SYSTEMCTL,
                "--user",
                "show",
                "--property=Id,LoadState",
                *_OBEX_SYSTEMD_UNITS,
            ],
            timeout=5,
            check=False,
        )
    except CommandError:
        return ()
    if result.returncode != 0:
        return ()
    masked: list[str] = []
    for block in result.stdout.split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key.strip()] = value.strip()
        unit = fields.get("Id", "")
        if (
            fields.get("LoadState") == "masked"
            and unit in _OBEX_SYSTEMD_UNITS
            and unit not in masked
        ):
            masked.append(unit)
    return tuple(masked)


@app.command()
def run(verbose: bool = typer.Option(False, "-v", "--verbose", "--debug")):
    """Start the BlueFerry daemon (runs until Ctrl+C / SIGTERM)."""
    _setup_logging(verbose)
    # Import inside command to avoid loading dbus stack just to print --help
    from blueferry.daemon import Daemon
    from blueferry.pair_setup import restore_notifications

    restore_notifications()
    exit_code = Daemon().run()
    if exit_code:
        raise typer.Exit(code=exit_code)


def _check_controller_le(log: logging.Logger, adapter: str) -> bool:
    """Log the controller's LE state; return True when it needs attention."""
    from blueferry import bluetooth_capabilities
    from blueferry.commands import run_command

    if not config.is_valid_adapter(adapter):
        return False
    available, supported, current, _error, _identity = (
        bluetooth_capabilities.controller_settings(adapter, run_command=run_command)
    )
    if not available or "le" not in supported:
        # Missing LE hardware and unreadable settings are reported by pairing.
        return False
    mode = bluetooth_capabilities.bluez_controller_mode()
    if "le" in current:
        log.info("Bluetooth LE enabled on %s  OK", adapter)
        return False
    log.warning("%s", bluetooth_capabilities.le_disabled_issue(mode))
    if mode:
        log.warning("    /etc/bluetooth/main.conf: ControllerMode = %s", mode)
    else:
        log.warning("    /etc/bluetooth/main.conf: ControllerMode not set")
    return True


@app.command()
def doctor(verbose: bool = typer.Option(False, "-v", "--verbose")):
    """Check that all prerequisites are in place."""
    _setup_logging(verbose)
    log = logging.getLogger("doctor")

    ok = True
    warnings = False

    # BLUEFERRY_MAC configured?
    if config.IPHONE_MAC.upper() in ("AA:BB:CC:DD:EE:FF", ""):
        log.error("BLUEFERRY_MAC not configured (still the placeholder).")
        log.error("    Set your iPhone's Bluetooth MAC via env var, e.g.:")
        log.error("    export BLUEFERRY_MAC=AA:BB:CC:DD:EE:FF")
        log.error("    Or persist it in ~/.config/blueferry/local.env")
        log.error("    (see README — 'Setup'). BlueFerry reads it directly.")
        ok = False
    else:
        log.info("Target MAC configured: %s", config.IPHONE_MAC)

    # BlueZ OBEX daemon present? Distros use different package names and paths.
    obexd = _find_obexd()
    if obexd is None:
        log.error("BlueZ OBEX daemon not found")
        log.error("    Arch: sudo pacman -S bluez-obex")
        log.error("    Debian/Ubuntu: sudo apt install bluez-obexd")
        ok = False
    else:
        log.info("BlueZ OBEX daemon installed: %s", obexd)
    masked_obex = _masked_obex_units()
    if masked_obex:
        units = " ".join(masked_obex)
        log.error("BlueZ OBEX user service is masked (%s)", ", ".join(masked_obex))
        log.error("    Unmask it: systemctl --user unmask %s", units)
        log.error(
            "    If masked system-wide, check: systemctl --user status %s",
            units,
        )
        ok = False

    # Adapter CoD
    cod = bluez_setup.current_cod()
    if cod is None:
        log.error("Adapter %s not reachable via DBus", config.ADAPTER)
        ok = False
    else:
        match = bluez_setup.desired_cod_matches(cod)
        if match:
            log.info("Adapter CoD = 0x%06x (A/V Hands-Free)  OK", cod)
        else:
            log.warning(
                "Adapter CoD = 0x%06x — not A/V Hands-Free. "
                "Pair in a graphical client or with blueferry pair-setup.",
                cod,
            )
            warnings = True

    actions_preference = NotificationPolicyStore().ancs_actions
    if actions_preference and config.SHOW_NOTIFICATION_CONTENT:
        actions_state = "enabled"
    elif actions_preference:
        actions_state = "disabled while BLUEFERRY_SHOW_NOTIFICATION_CONTENT=false"
    else:
        actions_state = "disabled"
    log.info("ANCS notification actions: %s", actions_state)

    # Bluetooth LE switched on? (#192)
    if _check_controller_le(log, config.ADAPTER):
        warnings = True

    # State dir writable
    try:
        config.ensure_dirs()
        log.info("State dir writable: %s", config.STATE_DIR)
    except OSError as e:
        log.error("State dir not writable: %s", e)
        ok = False

    # Optional one-time code auto-copy needs a clipboard helper.
    from blueferry.otp_settings import OtpSettings

    if OtpSettings().enabled:
        from blueferry.cli_otp import status_lines

        lines, otp_warning = status_lines(
            enabled=True,
            clear_after_s=config.OTP_CLEAR_SECONDS,
            environ=os.environ,
        )
        for line in lines[2:-1]:
            (log.warning if otp_warning else log.info)("%s", line)
        warnings = warnings or otp_warning
    if not _doctor_le_bond(log):
        warnings = True
    if not _doctor_hfp_plugin(log):
        warnings = True
    if not _doctor_mns(log):
        warnings = True
    if not _doctor_obex_mtu(log):
        warnings = True
    if not _doctor_av_sync(log):
        warnings = True
    if not _doctor_usb_charging(log):
        warnings = True
    _doctor_plugin_battery(log)
    _doctor_profile_reset(log)

    if not ok:
        typer.echo(typer.style("One or more checks FAILED.", fg=typer.colors.RED))
        raise typer.Exit(code=1)
    if warnings:
        typer.echo(
            typer.style("Checks completed with warnings.", fg=typer.colors.YELLOW)
        )
    else:
        typer.echo(typer.style("All checks passed.", fg=typer.colors.GREEN))


@app.command()
def contacts_sync(verbose: bool = typer.Option(False, "-v", "--verbose")):
    """Force a fresh PBAP pull from the iPhone (rebuilds the contacts cache)."""
    _setup_logging(verbose)

    from blueferry.client import BackendClient, BackendError

    try:
        n = BackendClient().sync_contacts()
    except BackendError as error:
        typer.echo(typer.style(f"Contact sync failed: {error}", fg=typer.colors.RED))
        raise typer.Exit(code=3) from None
    typer.echo(f"Pulled contacts; {n} cached destinations")


@app.command("pair-setup")
def pair_setup(
    no_verify: bool = typer.Option(
        False, "--no-verify", help="Don't wait for profile verification at the end"
    ),
    debug: bool = typer.Option(
        False,
        "--debug",
        help="Print detailed Bluetooth pairing and connection activity",
    ),
    compatibility_mode: bool = typer.Option(
        False,
        "--compatibility-mode",
        help=(
            "Skip ANCS connection attempts and use MAP/PBAP only "
            "(recommended for iOS 18 or earlier)"
        ),
    ),
    # Ubuntu 24.04's Typer 0.9 requires typing.Optional for nullable CLI options.
    explicit_pairing: Optional[bool] = typer.Option(  # noqa: UP045
        None,
        "--explicit-pairing/--no-explicit-pairing",
        help="Call Pair immediately instead of Connect (default depends on the adapter)",
    ),
):
    """First-run wizard: pick a paired iPhone, write the local config,
    walk through the iPhone-side toggle steps."""
    if debug:
        _setup_logging(True)

    from blueferry.pairing_cli import run_wizard

    code = run_wizard(
        verify_after=not no_verify,
        compatibility_mode=compatibility_mode,
        explicit_pairing=explicit_pairing,
    )
    raise typer.Exit(code=code)


@app.command("pairing-devices-json", hidden=True)
def pairing_devices_json(
    scan_seconds: int = typer.Option(0, "--scan-seconds", min=0, max=30),
    adapter: str = typer.Option("", "--adapter"),
) -> None:
    """List Bluetooth devices for graphical setup clients."""
    import json

    from blueferry.bluetooth_devices import iphone_candidates
    from blueferry.errors import PairingError
    from blueferry.setup_client import SetupClient

    try:
        setup = SetupClient()
        configuration = setup.configuration()
        selected = adapter.strip() or None
        devices = iphone_candidates(
            setup.devices(scan_seconds=scan_seconds, adapter=selected),
            adapter=selected or "",
            configured_mac=configuration.mac,
            include_unpaired=scan_seconds > 0,
        )
        typer.echo(json.dumps([device.to_dict() for device in devices]))
    except PairingError as error:
        typer.echo(json.dumps({"error": str(error)}))
        raise typer.Exit(code=2) from None


@app.command("pairing-bluez-status-json", hidden=True)
def pairing_bluez_status_json() -> None:
    """Report whether the packaged BlueZ bearer API is active."""
    import json

    from blueferry.errors import PairingError
    from blueferry.setup_client import SetupClient

    try:
        typer.echo(json.dumps(SetupClient().bluez_status().to_dict()))
    except PairingError as error:
        typer.echo(json.dumps({"active": False, "error": str(error)}))
        raise typer.Exit(code=2) from None


@app.command("pairing-compatibility-json", hidden=True)
def pairing_compatibility_json(
    adapter: str = typer.Option("", "--adapter"),
) -> None:
    """Report controller capabilities for graphical setup clients."""
    import json

    from blueferry.errors import PairingError
    from blueferry.setup_client import SetupClient

    try:
        selected = adapter.strip() or None
        typer.echo(json.dumps(SetupClient().compatibility(selected).to_dict()))
    except PairingError as error:
        typer.echo(json.dumps({"hardware_supported": False, "error": str(error)}))
        raise typer.Exit(code=2) from None


@app.command("pairing-configuration-json", hidden=True)
def pairing_configuration_json(
    saved_only: bool = typer.Option(False, "--saved-only"),
) -> None:
    """Report whether first-run configuration exists without activation."""
    import json

    from blueferry.setup_client import SetupClient

    typer.echo(json.dumps(SetupClient().configuration(check_bond=not saved_only).to_dict()))


@app.command("pairing-activate-bluez", hidden=True)
def pairing_activate_bluez() -> None:
    """Activate the package's BlueZ drop-in through systemd."""
    import json

    from blueferry.errors import PairingError
    from blueferry.setup_client import SetupClient

    try:
        value = SetupClient().activate_bluez().to_dict()
        typer.echo(json.dumps({"ok": True, **value}))
    except PairingError as error:
        typer.echo(json.dumps({"ok": False, "error": str(error)}))
        raise typer.Exit(code=2) from None


@app.command("pairing-complete", hidden=True)
def pairing_complete(
    mac: str,
    interactive_agent: bool = typer.Option(False, "--interactive-agent", hidden=True),
    adapter: str = typer.Option("", "--adapter"),
    replace_saved_mac: str = typer.Option("", "--replace-saved-mac", hidden=True),
    compatibility_mode: bool = typer.Option(
        False, "--compatibility-mode", hidden=True,
    ),
    explicit_pairing: bool = typer.Option(
        False, "--explicit-pairing", hidden=True,
    ),
    debug: bool = typer.Option(False, "--debug"),
) -> None:
    """Pair and perform all Linux-side setup for graphical clients."""
    import json
    import sys

    from blueferry.errors import PairingError
    from blueferry.pairing_types import PairingTransports
    from blueferry.setup_client import SetupClient

    if debug:
        _setup_logging(True)

    def emit(event: dict) -> None:
        print(json.dumps(event), flush=True)

    def confirm(passkey: int | None) -> bool:
        emit(
            {
                "event": "confirmation",
                "passkey": f"{passkey:06d}" if passkey is not None else "",
            }
        )
        return sys.stdin.readline().strip().casefold() in {"yes", "y", "accept"}

    def display(passkey: int) -> None:
        emit({"event": "display", "passkey": f"{passkey:06d}"})

    def transports_changed(transports: PairingTransports) -> None:
        emit({
            "event": "transports",
            "map": transports.map,
            "pbap": transports.pbap,
            "ancs": transports.ancs,
        })

    try:
        if not interactive_agent:
            raise PairingError(
                "pairing-complete requires an interactive BlueFerry client"
            )
        emit({"event": "confirmation", "passkey": "", "purpose": "bind"})
        if sys.stdin.readline().strip().casefold() not in {
            "yes", "y", "accept"
        }:
            raise PairingError("Binding this phone was not approved")
        setup = SetupClient()
        selected = adapter.strip() or None
        if replace_saved_mac:
            compatibility = setup.compatibility(selected)
            if not compatibility.pairing_ready:
                raise PairingError(compatibility.issue)
            saved = setup.configuration().adapter or None
            setup.prepare_replacement(replace_saved_mac, mac, adapter=saved)
        result = setup.complete(
            mac,
            adapter=selected,
            confirmation=confirm,
            display=display,
            compatibility_mode=compatibility_mode,
            explicit_pairing=explicit_pairing,
            transports_changed=transports_changed,
        )
        emit(result.to_dict())
    except PairingError as error:
        payload = {"ok": False, "error": str(error)}
        if error.report_path:
            payload["report_path"] = error.report_path
        typer.echo(json.dumps(payload))
        raise typer.Exit(code=2) from None
    except Exception as error:
        from blueferry import quirks_report

        payload = {"ok": False, "error": str(error) or type(error).__name__}
        if report := quirks_report.latest_report():
            payload["report_path"] = str(report)
        typer.echo(json.dumps(payload))
        raise typer.Exit(code=2) from None


@app.command("pairing-issue")
def pairing_issue(
    no_open: bool = typer.Option(
        False,
        "--no-open",
        help="Print the GitHub URL without opening a browser",
    ),
    print_url: bool = typer.Option(
        False,
        "--print-url",
        hidden=True,
        help="Print only the GitHub new-issue URL",
    ),
) -> None:
    """File a GitHub issue using the latest pairing report."""
    from blueferry import quirks_report

    path = quirks_report.latest_report()
    if path is None:
        typer.echo("No pairing report found. Pair an iPhone first.")
        raise typer.Exit(code=1)
    url = quirks_report.issue_url(path)
    if print_url:
        typer.echo(url)
        return
    typer.echo(f"Pairing report: {path}")
    typer.echo(quirks_report.issue_instructions(path))
    typer.echo(url)
    if no_open:
        return
    if not quirks_report.open_issue_page(url):
        typer.echo("Open that URL in a browser to file the issue.")


@app.command("pairing-forget", hidden=True)
def pairing_forget(
    mac: str,
    adapter: str = typer.Option("", "--adapter"),
    interactive_approval: bool = typer.Option(
        False, "--interactive-approval", hidden=True
    ),
) -> None:
    """Unpair the phone and clear it from BlueFerry configuration."""
    import json
    import sys

    from blueferry.errors import PairingError
    from blueferry.setup_client import SetupClient

    try:
        if not interactive_approval:
            raise PairingError(
                "pairing-forget requires an interactive BlueFerry client"
            )
        print(
            json.dumps({"event": "confirmation", "purpose": "forget"}),
            flush=True,
        )
        if sys.stdin.readline().strip().casefold() not in {
            "yes", "y", "accept"
        }:
            raise PairingError("Unpairing this phone was not approved")
        setup = SetupClient()
        selected = adapter.strip() or setup.configuration().adapter or None
        setup.forget(mac, adapter=selected)
        typer.echo(json.dumps({"ok": True, "mac": mac.upper()}))
    except PairingError as error:
        typer.echo(json.dumps({"ok": False, "error": str(error)}))
        raise typer.Exit(code=2) from None


def _running_backend_status() -> dict | None:
    """Read status from a running backend; never start one for doctor."""
    from blueferry.bus import get_session_bus
    from blueferry.protocol import BUS_NAME

    try:
        if not get_session_bus().name_has_owner(BUS_NAME):
            return None
        status = _backend_client().status(check_compatibility=False)
    except Exception:
        # BackendError, D-Bus failures, or an unreachable session bus.
        logging.getLogger("doctor").debug("backend status unavailable", exc_info=True)
        return None
    # The known keys (phone_usb_charging, …) as well as the extras.
    return status.to_dict()


def _doctor_av_sync(log: logging.Logger) -> bool:
    """Report AVDTP delay reporting of the phone's audio stream; False = warning."""
    status = _running_backend_status()
    if status is None:
        log.info("Backend not running; skipped the A/V sync check")
        return True
    if "phone_audio_delay_reporting" not in status:
        log.info("Backend does not report A/V sync; skipped the check")
        return True
    reporting = status.get("phone_audio_delay_reporting")
    if reporting is None:
        log.info(
            "No iPhone audio stream open; skipped the A/V sync check. "
            "Play the iPhone's sound on this computer, then run doctor again."
        )
        return True
    if reporting is True:
        delay = status.get("phone_audio_delay_ms")
        valid = isinstance(delay, int) and not isinstance(delay, bool)
        shown = f"{delay} ms" if valid else "unknown"
        log.info("A/V sync: delay reporting active, audio delay %s  OK", shown)
        return True
    log.warning(
        "A/V sync: BlueZ exports no delay for the iPhone's audio stream "
        "(BlueZ 5.70 to 5.77 only while it is nonzero, or the audio server's "
        "sink does not register delay reporting); "
        "video on the iPhone may be out of sync with the sound here."
    )
    return False


def _doctor_hfp_plugin(log: logging.Logger) -> bool:
    """Warn when bluetoothd's hfp plugin competes with oFono; False = warning."""
    from blueferry.bluetooth_capabilities import hfp_plugin_conflict, hfp_plugin_hint
    from blueferry.calls.settings import CallsSettings

    if not CallsSettings().enabled:
        return True
    conflict = hfp_plugin_conflict()
    if conflict is None:
        log.info("oFono or bluetoothd not visible; skipped the HFP plugin check")
        return True
    if not conflict:
        log.info("bluetoothd does not load its own hfp plugin; oFono owns HFP")
        return True
    log.warning(
        "bluetoothd loads its own hfp plugin while oFono runs. Both race for "
        "the iPhone's call-audio channel; when bluetoothd wins, oFono's HFP "
        "modem never powers up and calls do not work."
    )
    log.warning("    %s", hfp_plugin_hint())
    return False


def _doctor_mns(log: logging.Logger) -> bool:
    """Check the local incoming-MAP service without activating OBEX or BlueZ."""
    import dbus

    from blueferry.bus import get_session_bus, get_system_bus

    adapter = config.ADAPTER
    if not config.is_valid_adapter(adapter):
        log.warning("Could not check local MNS service: invalid Bluetooth adapter")
        return False
    try:
        if not get_session_bus().name_has_owner("org.bluez.obex"):
            log.info(
                "OBEX service not running; skipped the local MNS check. "
                "Open BlueFerry, let it connect, then run doctor again."
            )
            return True
        bus = get_system_bus()
        # Address the current owner so a shutdown between the lookup and GetAll
        # cannot D-Bus-activate bluetoothd. Inspect the adapter, not the phone.
        owner = bus.get_name_owner("org.bluez")
        props = dbus.Interface(
            bus.get_object(owner, f"/org/bluez/{adapter}", introspect=False),
            "org.freedesktop.DBus.Properties",
        )
        values = props.GetAll("org.bluez.Adapter1", timeout=5.0)
    except dbus.exceptions.DBusException:
        log.warning("Could not check local MNS service on %s: D-Bus unavailable", adapter)
        log.debug("local MNS probe failed", exc_info=True)
        return False
    uuids = values.get("UUIDs")
    if "Powered" not in values or not isinstance(uuids, (list, tuple)):
        log.warning("Could not check local MNS service on %s: incomplete adapter status", adapter)
        return False
    if not values["Powered"]:
        log.warning("Adapter %s is powered off; skipped the local MNS check", adapter)
        return False
    mns_uuid = "00001133-0000-1000-8000-00805f9b34fb"
    if mns_uuid in {str(uuid).lower() for uuid in uuids}:
        from blueferry.mns_sdp import inspect_mns

        log.info("Local MAP notification service (MNS) advertised on %s", adapter)
        record = inspect_mns()
        if record["state"] == "verified":
            log.info(
                "Local MNS SDP record verified (host-wide). RFCOMM channel %s, "
                "MAP version 0x%04x, L2CAP PSM %s, supported features %s",
                record["rfcomm_channel"], record["map_version"],
                record.get("l2cap_psm", "absent"), record.get("supported_features", "absent"),
            )
        elif record["state"] in ("missing", "invalid", "ambiguous"):
            log.warning("Local MNS SDP record is %s. Check obexd registration.", record["state"])
            return False
        else:
            log.info("Local SDP database %s. Only the adapter UUID could be checked.",
                     record["state"])
        return True
    log.warning(
        "Local MAP notification service (MNS, UUID %s) missing on %s "
        "although obexd is running. Sending and contacts can still work, "
        "but new messages cannot arrive over MAP.",
        mns_uuid, adapter,
    )
    log.warning(
        "    Check obexd's server-profile registration and plugin options. "
        "On systemd: journalctl --user -u obex.service -b"
    )
    log.warning(
        "    On affected Evolution-backed obexd builds, starting obexd with "
        "'-P irmc,pbap' avoids a BlueZ initialization bug. Check the symptoms "
        "and workaround before changing its configuration: "
        "https://blueferry.weirdware.io/docs/en/user/troubleshooting/"
        "#sending-works-but-incoming-messages-never-arrive"
    )
    return False


def _doctor_obex_mtu(log: logging.Logger) -> bool:
    """Warn on BlueZ versions affected by the obexd L2CAP MTU swap bug (< 5.84)."""
    from blueferry import bluetooth_capabilities, commands

    stack = bluetooth_capabilities.bluez_stack(
        run_command=commands.run_command,
        experimental=False,
    )
    version = str(stack.get("bluez_version") or "")
    if not version:
        return True
    if not bluetooth_capabilities.bluez_obex_mtu_swapped(version):
        log.info("BlueZ version: %s  OK", version)
        return True
    log.warning(
        "BlueZ %s has an upstream obexd MTU bug (fixed in BlueZ 5.84): "
        "outgoing messages longer than about 290 UTF-8 bytes fail with "
        "'Message too long' and can wedge or crash obexd.",
        version,
    )
    log.warning(
        "    Upgrade BlueZ to 5.84 or newer to send longer messages. "
        "Details: https://blueferry.weirdware.io/docs/en/user/troubleshooting/"
        "#long-messages-fail-to-send"
    )
    return False


_USB_CHARGING_STATES = {
    "matched": "the paired iPhone is plugged in",
    "unmatched": (
        "an Apple device is plugged in, but it is not provably the paired iPhone "
        "(tap Trust This Computer on the iPhone)"
    ),
    "unplugged": "no Apple device on USB",
}


def _doctor_usb_charging(log: logging.Logger) -> bool:
    """The opt-in charging state over USB needs libimobiledevice; False = warning."""
    import shutil

    from blueferry.usb_charging import resolve_tools

    if not config.USB_CHARGING_STATE:
        log.info("Charging state over USB: off (BLUEFERRY_USB_CHARGING_STATE)")
        return True
    if resolve_tools(shutil.which) is None:
        log.warning(
            "Charging state over USB is on, but ideviceinfo and idevice_id "
            "(libimobiledevice) are not installed; it does nothing"
        )
        log.warning("    Arch: sudo pacman -S libimobiledevice")
        log.warning("    Debian/Ubuntu/Fedora: install libimobiledevice-utils")
        return False
    status = _running_backend_status()
    state = None if status is None else status.get("phone_usb_charging")
    detail = _USB_CHARGING_STATES.get(str(state), "")
    log.info("Charging state over USB: on%s", f" ({detail})" if detail else "")
    return True


def _doctor_plugin_battery(log: logging.Logger) -> None:
    """Name the plugin that may report the iPhone's battery (capability battery)."""
    from blueferry.plugin_battery import battery_plugins
    from blueferry.plugin_prefs import disabled_plugins
    from blueferry.text_safety import terminal_text

    status = _running_backend_status()
    used = None if status is None else status.get("phone_battery_plugin")
    if isinstance(used, str) and used:
        log.info(
            "iPhone battery from the plugin %s (BlueFerry cannot check that it "
            "reads your paired iPhone)", terminal_text(used),
        )
        return
    try:
        disabled = disabled_plugins()
        chosen = next((p for p in battery_plugins() if p.id not in disabled), None)
    except Exception:
        log.debug("could not read the plugin manifests", exc_info=True)
        return
    if chosen is not None:
        log.info(
            "iPhone battery plugin: %s (used only when Bluetooth LE and USB have "
            "no level; not in use right now)", terminal_text(chosen.name),
        )


def _doctor_profile_reset(log: logging.Logger) -> None:
    """Report BlueFerry's last automatic or manual profile reset."""
    import datetime

    from blueferry.reconnect_view import profile_reason_text

    status = _running_backend_status()
    if status is None or "profile_reset_auto" not in status:
        return
    state = "on" if status.get("profile_reset_auto") else "off"
    log.info(
        "Automatic profile reset: %s (settings.json auto_profile_reset, set by "
        "'blueferry reconnect --[no-]auto-reset' or the app, wins over "
        "BLUEFERRY_AUTO_PROFILE_RESET)",
        state,
    )
    stuck = profile_reason_text(status.get("profile_reset_suggested"))
    if stuck:
        log.warning("    %s Run 'blueferry reconnect' to reset it.", stuck)
    reason = status.get("profile_reset_last")
    at = status.get("profile_reset_last_at")
    if not reason or type(at) is not int or at <= 0:
        log.info("    No profile reset since the backend started")
        return
    when = datetime.datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M:%S")
    trigger = "automatic" if status.get("profile_reset_last_auto") else "manual"
    log.info(
        "    Last profile reset: %s (%s, %s)",
        when, trigger, profile_reason_text(reason) or "unknown reason",
    )


def _doctor_le_bond(log: logging.Logger) -> bool:
    """Report the daemon's stale-LE-bond finding; False means a warning."""
    from blueferry.pairing_diagnostics import le_bond_findings

    status = _running_backend_status()
    if status is None:
        log.info("Backend not running; skipped the iPhone LE link check")
        return True
    findings = le_bond_findings(status)
    reason = findings["last_le_disconnect_reason"] or "not reported"
    if not findings["le_bond_suspect"]:
        log.info(
            "iPhone LE link: no stale-bond pattern "
            "(%d recent short drops, last reason: %s)",
            findings["le_flap_count"],
            reason,
        )
        return True
    log.warning(
        "iPhone LE pairing may be stale: the LE link dropped %d times within "
        "seconds while Classic stayed connected (last reason: %s). If iPhone "
        "notifications (ANCS) never connect, pairing again may help.",
        findings["le_flap_count"],
        reason,
    )
    log.warning(
        "    On the iPhone: Settings > Bluetooth > (i) next to this computer "
        "> Forget This Device"
    )
    log.warning(
        "    On this computer: bluetoothctl remove %s, then pair again",
        config.IPHONE_MAC,
    )
    return False


def _backend_client():
    """Construct the shared backend client without loading D-Bus for --help."""
    from blueferry.client import BackendClient

    return BackendClient()


@app.command("backend-ensure", hidden=True)
def backend_ensure() -> None:
    """Start the packaged backend and replace an old running release."""
    import json

    from blueferry.backend_lifecycle import (
        BackendLifecycleError,
        ensure_backend_current,
    )

    try:
        status = ensure_backend_current()
        typer.echo(json.dumps({"ok": True, "status": status}, ensure_ascii=False))
    except BackendLifecycleError as error:
        typer.echo(json.dumps({"ok": False, "error": str(error)}))
        raise typer.Exit(code=2) from None


@app.command("storage-policy-set")
def storage_policy_set(policy: str = typer.Argument(...)) -> None:
    """Choose encrypted, unencrypted, or unretained local data."""
    import json

    from blueferry.client import BackendError

    client = _backend_client()
    try:
        typer.echo(json.dumps(client.set_storage_policy(policy)))
    except BackendError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=2) from None


@app.command("storage-unlock")
def storage_unlock() -> None:
    """Ask the desktop keyring to unlock BlueFerry's retained data."""
    import json

    from blueferry.client import BackendError

    client = _backend_client()
    try:
        typer.echo(json.dumps(client.unlock_storage()))
    except BackendError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=2) from None


@app.command("storage-reset")
def storage_reset(
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation prompt"),
) -> None:
    """Erase all local data and start over with a new keyring key."""
    if not yes and not typer.confirm(
        "Erase all local BlueFerry history, cached contacts, call history and "
        "conversation preferences, and replace the storage key? "
        "Nothing on the iPhone is deleted."
    ):
        raise typer.Exit()
    import json

    from blueferry.client import BackendError

    client = _backend_client()
    try:
        typer.echo(json.dumps(client.reset_storage()))
    except BackendError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=2) from None


@app.command("history-clear")
def history_clear(
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation prompt"),
) -> None:
    """Delete local message history and group-correlation metadata."""
    if not yes and not typer.confirm(
        "Delete local BlueFerry history? Nothing on the iPhone is deleted."
    ):
        raise typer.Exit()
    from blueferry.client import BackendError

    client = _backend_client()
    try:
        client.clear_history()
    except BackendError as error:
        typer.echo(f"Could not clear history through the daemon: {error}", err=True)
        raise typer.Exit(code=2) from None
    typer.echo("Local BlueFerry history cleared.")


app.command("contacts-photo")(contacts_photo)
app.command("sms-list")(sms_list)
app.command("sms-send")(sms_send)
app.add_typer(contact_photos_app, name="contact-photos")
app.add_typer(contacts_app, name="contacts")
app.command("search")(search)
app.add_typer(proximity_app, name="proximity-lock")
# Earlier names of "otp status" and "otp check", kept for scripts.
app.command("otp-status", hidden=True)(otp_status)
app.command("otp-check", hidden=True)(otp_check)
app.add_typer(call_history_app, name="call-history")
app.add_typer(notifications_app, name="notifications")
app.command("media")(media)
app.command("audio")(audio)
app.add_typer(features_app, name="features")
app.command("tools")(tools)
app.command("plugins", context_settings=PLUGINS_CONTEXT)(plugins)
app.command("send")(send_files)
app.command("cards")(plugin_cards)
app.add_typer(photos_app, name="photos")
app.add_typer(notification_actions_app, name="notification-actions")
app.add_typer(calls_app, name="calls")
app.command("phone-status")(phone_status)
app.command("tether")(tether)
app.command("reconnect")(reconnect)
app.add_typer(otp_app, name="otp")


@app.command()
def tui() -> None:
    """Open the interactive terminal messaging client."""
    from blueferry.tui_launcher import main as tui_main

    exit_code = tui_main()
    if exit_code:
        raise typer.Exit(code=exit_code)


@app.command()
def version():
    """Print version and exit."""
    from blueferry import __version__

    typer.echo(f"BlueFerry {__version__}")


if __name__ == "__main__":
    app()
