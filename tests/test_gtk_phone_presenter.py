"""Presentation rules of the GTK phone card and Calls tab (no display needed)."""
from __future__ import annotations

from blueferry.ui.phone_presenter import (
    battery_icon,
    direction_icon,
    media,
    phone_status,
    signal_icon,
)


def test_status_chips_keep_the_order_and_text_of_the_shared_fields() -> None:
    state = phone_status({
        "calls_enabled": True,
        "phone_battery_level": 57, "phone_battery_source": "hfp",
        "phone_signal_strength": 80, "phone_network_name": "<b>Sunrise</b>",
        "phone_network_status": "roaming",
    })
    assert [(chip.icon, chip.text) for chip in state.chips] == [
        ("battery-level-60-symbolic", "about 57 %"),
        ("network-cellular-signal-good-symbolic", "80 %"),
        ("network-cellular-symbolic", "<b>Sunrise</b> (roaming)"),
    ]
    assert state.summary == "Battery about 57 % · Signal 80 % · Network <b>Sunrise</b> (roaming)"
    assert state.hint == ""


def test_missing_status_explains_why() -> None:
    off = phone_status({})
    assert off.chips == () and "Enable phone calls through this computer" in off.hint
    waiting = phone_status({"calls_enabled": True, "calls_state": "ready"})
    assert waiting.hint == "Waiting for battery and signal from the iPhone."


def test_icons_round_to_names_adwaita_ships() -> None:
    assert [battery_icon(level) for level in (0, 4, 5, 96, 100)] == [
        "battery-level-0-symbolic", "battery-level-0-symbolic",
        "battery-level-0-symbolic", "battery-level-100-symbolic",
        "battery-level-100-symbolic",
    ]
    assert [signal_icon(value) for value in (0, 20, 50, 70, 100)] == [
        "network-cellular-signal-none-symbolic", "network-cellular-signal-weak-symbolic",
        "network-cellular-signal-ok-symbolic", "network-cellular-signal-good-symbolic",
        "network-cellular-signal-excellent-symbolic",
    ]
    assert direction_icon("missed") == "call-missed-symbolic"
    assert direction_icon("outgoing") == "call-outgoing-symbolic"
    assert direction_icon("incoming") == "call-incoming-symbolic"


def test_media_points_to_the_opt_in_then_waits_for_the_media_service() -> None:
    snapshot = {"available": True, "track": {"title": "Song"}}
    off = media({}, snapshot)
    assert not off.available and "Settings \u203a Calls & Audio" in off.hint
    waiting = media({"media_control_enabled": True}, {"enabled": True, "available": False})
    assert not waiting.available
    assert waiting.hint == "Waiting for the iPhone's media service."


def test_media_shows_remote_text_verbatim_and_supported_buttons() -> None:
    state = media({"media_control_enabled": True}, {
        "enabled": True, "available": True,
        "player": {"state": "paused"},
        "track": {"title": "<b>Song</b>", "artist": "A & B"},
        "supported_commands": ["play", "next"],
    })
    assert state.available and state.title == "<b>Song</b> — A & B"
    assert state.playing is False
    assert state.buttons == {"previous": False, "toggle": True, "next": True}


def test_media_passes_only_an_absolute_cover_path() -> None:
    base = {"enabled": True, "available": True, "track": {"title": "Song"}}
    status = {"media_control_enabled": True}
    assert media(status, {**base, "cover": "/c/cover-x-1000001.jpg"}).cover == (
        "/c/cover-x-1000001.jpg")
    for bad in ("relative.jpg", "file:///c/x.jpg", 3, None, "/c/x\0.jpg"):
        assert media(status, {**base, "cover": bad}).cover == ""
    assert media(status, base).cover == ""
    # Nothing while media is unavailable.
    assert media({}, {**base, "cover": "/c/x.jpg"}).cover == ""


def test_charging_over_usb_picks_the_charging_icons_and_wording() -> None:
    charging = phone_status({
        "phone_battery_level": 81, "phone_battery_source": "gatt",
        "phone_usb_charging": "matched", "phone_battery_charging": True,
        "phone_battery_full": False,
    })
    assert charging.chips[0].icon == "battery-level-80-charging-symbolic"
    assert charging.chips[0].text == "81 %, charging"
    assert charging.summary == "Battery 81 %, charging"
    # The exact level read over USB is never "about".
    usb = phone_status({
        "phone_battery_level": 82, "phone_battery_source": "usb",
        "phone_usb_charging": "matched", "phone_battery_charging": True,
        "phone_battery_full": False,
    })
    assert usb.chips[0].text == "82 %, charging"
    assert usb.summary == "Battery 82 %, charging"
    # A plugin's level is exact too.
    plugin = phone_status({
        "phone_battery_level": 91, "phone_battery_source": "plugin",
        "phone_battery_charging": True, "phone_battery_plugin": "iPhone over Wi-Fi",
    })
    assert plugin.chips[0].text == "91 %, charging"
    assert plugin.summary == "Battery 91 %, charging"
    full = phone_status({
        "phone_battery_level": 100, "phone_battery_full": True, "phone_battery_charging": False,
    })
    assert full.chips[0].icon == "battery-level-100-charged-symbolic"
    assert full.chips[0].text == "100 %, fully charged"
    # Charging known, Bluetooth level not: the chip still shows.
    only = phone_status({"phone_battery_charging": True, "calls_enabled": True})
    assert only.chips[0].icon == "battery-level-50-charging-symbolic"
    assert only.chips[0].text == "charging" and only.hint == ""
    assert battery_icon(100, "charging") == "battery-level-90-charging-symbolic"
