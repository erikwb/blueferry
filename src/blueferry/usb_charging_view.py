"""Toolkit-free wording of the opt-in charging state over USB.

Shared by every client: the settings switch (title and the description that
states its limits), the note when libimobiledevice is missing, and the
charging word next to the battery (``models.charging_text``). The Qt
controller and the Quickshell bridge hand :func:`view` to QML; GTK and the
terminal client use the functions directly. Plain text throughout.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from blueferry.i18n import _
from blueferry.models import BackendStatus, charging_state, charging_text

FEATURE = "usb_charging_state"


def title() -> str:
    return _("Show Charging over USB")


def description() -> str:
    return _(
        "Shows whether the iPhone is charging while it is plugged into this "
        "computer with a data cable. Needs libimobiledevice. Any iPhone or iPad "
        "plugged in that does not trust this computer yet may ask “Trust This "
        "Computer?”: tap Trust once on your iPhone (unplug and plug in again "
        "if you tap it after a minute); other devices are never shown. Says "
        "nothing while the iPhone charges anywhere else."
    )


def tools_missing() -> str:
    return _(
        "libimobiledevice (ideviceinfo and idevice_id) is not installed, so "
        "this does nothing."
    )


def view(status: Mapping[str, Any]) -> dict[str, Any]:
    """``state`` (``charging``, ``full`` or ""), its ``text``, and the switch
    ``title``/``description``/``note`` for clients that word nothing themselves."""
    model = BackendStatus.from_dict(status)
    return {
        "supported": model.phone_usb_charging is not None,
        "state": charging_state(model),
        "text": charging_text(model),
        "title": title(),
        "description": description(),
        "note": tools_missing() if model.phone_usb_charging == "unavailable" else "",
    }
