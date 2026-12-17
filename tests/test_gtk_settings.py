"""The GTK settings dialog on a private Broadway display: categories, feature
switches with the restart notice and the old-daemon fallback, the doctor."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.gtk_broadway import run_scenario


@pytest.mark.parametrize(
    "scenario", [
        "categories", "features", "old-daemon", "doctor", "mirror-removals",
        "battery-warning", "reconnect", "notification-rules", "call-audio", "muted-apps",
        "quick-replies",
        "feature-races", "status-save-races", "rule-races", "storage-reset",
        "quick-reply",
    ],
)
def test_gtk_settings(tmp_path, scenario):
    run_scenario(tmp_path, str(Path(__file__).resolve()), scenario)


ITEMS = {
    "show_notification_content": {
        "value": True, "running": True, "source": "environment",
        "variable": "BLUEFERRY_SHOW_NOTIFICATION_CONTENT", "restart_required": False,
    },
    "mark_read_on_dismiss": {
        "value": False, "running": False, "source": "default",
        "variable": "BLUEFERRY_MARK_READ_ON_DISMISS", "restart_required": False,
    },
    "notification_history": {
        "value": False, "running": False, "source": "default",
        "variable": "BLUEFERRY_NOTIFICATION_HISTORY", "restart_required": False,
    },
    "usb_charging_state": {
        "value": True, "running": True, "source": "settings",
        "variable": "BLUEFERRY_USB_CHARGING_STATE", "restart_required": False,
        "prerequisite_missing": True,
    },
}


class FakeClient:
    """Queues every daemon call; the scenario answers them when it chooses."""

    def __init__(self, status):
        self.status = status
        self.calls = []
        self.handlers = {}

    def connect(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)
        return 0

    def emit(self, name):
        for handler in self.handlers.get(name, []):
            handler(self)

    def record_status(self, _status):
        pass

    def get_status_async(self, on_ok, _on_err=None):
        on_ok(self.status)

    def get_tether_async(self, on_ok, _on_err=None):
        on_ok(None)

    def unlock_storage_async(self, *_args):
        pass

    def features_async(self, on_ok, on_err=None):
        self.calls.append(("features", on_ok, on_err))

    def set_feature_async(self, name, enabled, on_ok, on_err):
        self.calls.append((("set_feature", name, enabled), on_ok, on_err))

    def restart_backend_async(self, on_ok, on_err):
        self.calls.append(("restart", on_ok, on_err))

    def set_mirror_notification_removals_async(self, enabled, on_ok, on_err):
        self.calls.append((("mirror", enabled), on_ok, on_err))

    def set_phone_battery_warning_async(self, enabled, on_ok, on_err):
        self.calls.append((("battery", enabled), on_ok, on_err))

    def reconnect_phone_async(self, on_ok, on_err):
        self.calls.append(("reconnect", on_ok, on_err))

    def notification_open_map_async(self, on_ok, on_err=None):
        self.calls.append(("open_map", on_ok, on_err))

    def set_notification_open_target_async(self, bundle, target, on_ok, on_err):
        self.calls.append((("set_rule", bundle, target), on_ok, on_err))

    def remove_notification_open_target_async(self, bundle, on_ok, on_err):
        self.calls.append((("remove_rule", bundle), on_ok, on_err))

    def call_audio_devices_async(self, on_ok, on_err=None):
        self.calls.append(("audio_devices", on_ok, on_err))

    def set_call_audio_device_async(self, direction, name, on_ok, on_err):
        self.calls.append((("set_audio", direction, name), on_ok, on_err))

    def reset_storage_async(self, on_ok, on_err):
        self.calls.append(("reset_storage", on_ok, on_err))

    def set_call_quick_replies_async(self, replies, on_ok, on_err):
        self.calls.append((("set_replies", tuple(replies)), on_ok, on_err))

    def notification_apps_async(self, on_ok, on_err=None):
        self.calls.append(("apps", on_ok, on_err))

    def set_notification_app_muted_async(self, app_id, muted, on_ok, on_err):
        self.calls.append((("mute", app_id, muted), on_ok, on_err))

    def run_doctor_async(self, on_ok, on_err, runner=None):
        self.calls.append(("doctor", on_ok, on_err))

    def task_runner(self, _name, _workers=1):
        from tests.client_fakes import ManualRunner

        return ManualRunner()

    def take(self, name):
        names = [call[0] for call in self.calls]
        assert name in names, (name, names)
        return self.calls.pop(names.index(name))


def _settings(status=None, **options):
    from types import SimpleNamespace
    from unittest.mock import patch

    from blueferry.models import BackendStatus
    from blueferry.setup_client import ConfigurationState
    from blueferry.ui import status as status_module

    status_module.Adw.init()
    settings = status_module.Gtk.Settings.get_default()
    settings.set_property("gtk-enable-animations", False)
    configuration = ConfigurationState.from_dict({"configured": True, "saved": True})
    client = FakeClient(status or BackendStatus(daemon=True))
    with (
        patch.object(status_module, "SetupClient",
                     lambda: SimpleNamespace(configuration=lambda: configuration)),
        patch.object(status_module.SettingsDialog, "_load_setup_state", lambda self: None),
    ):
        dialog = status_module.SettingsDialog(client, **options)
    window = status_module.Adw.ApplicationWindow(default_width=760, default_height=720)
    window.present()
    return dialog, window, client


def _settle():
    from gi.repository import GLib

    context = GLib.MainContext.default()
    while context.pending():
        context.iteration(False)


def _wait_for(condition, timeout=3.0):
    """Run the main loop until ``condition()``."""
    import time

    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        context.iteration(False) or time.sleep(0.01)


def _descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from _descendants(child)
        child = child.get_next_sibling()


def _group_titles(page):
    from gi.repository import Adw

    return [
        widget.get_title() for widget in _descendants(page)
        if isinstance(widget, Adw.PreferencesGroup) and widget.get_title()
    ]


def _exercise_categories():
    from blueferry.ui.settings_presenter import categories

    dialog, window, client = _settings()
    assert list(dialog.pages) == [category.key for category in categories()]
    assert [page.get_title() for page in dialog.pages.values()] == [
        "Phone", "Notifications", "Calls & Audio", "Network", "Security", "Plugins", "About"]
    for key, groups in {
        "phone": ["Connection Health", "Diagnostics", "Contacts"],
        "notifications": ["Desktop Notifications", "Content and Actions", "History"],
        "calls": ["Phone Calls", "Call History", "iPhone Sound", "Media Control"],
        "network": ["Internet Sharing"],
        "security": ["One-Time Codes", "Away Lock", "Local Data"],
    }.items():
        titles = _group_titles(dialog.pages[key])
        assert [title for title in titles if title in groups] == groups, (key, titles)
    # The pairing report row now belongs to Diagnostics, as in the Qt client.
    assert dialog._issue_row.get_parent() is not None
    assert dialog._issue_row.get_ancestor(type(dialog.doctor.group)) is dialog.doctor.group
    # Opening on a category shows that page and asks for fresh switches.
    dialog.open(window, "calls")
    _settle()
    assert dialog.get_visible_page_name() == "calls"
    assert [call[0] for call in client.calls] == ["features"]
    # No restart is pending: no page shows the notice.
    notices = [group for group, _row in dialog.features._notices]
    assert len(notices) == len(dialog.pages) and not any(g.get_visible() for g in notices)
    assert dialog._service_row.get_subtitle() == "Running"
    dialog.close()
    _settle()
    window.destroy()


def _exercise_features():
    from tests.client_fakes import ManualTimer

    timers = []

    def timer(callback):
        timers.append(ManualTimer(callback))
        return timers[-1]

    dialog, window, client = _settings(timer=timer)
    dialog.open(window, "notifications")
    _settle()
    rows = {name: row for name, (row, _description) in dialog.features._rows.items()}
    assert set(rows) == set(ITEMS)
    # Until the daemon answers, nothing can be switched.
    assert not any(row.get_sensitive() for row in rows.values())
    client.take("features")[1](ITEMS)
    # The USB charging switch states its limits and the missing program.
    usb = rows["usb_charging_state"]
    assert usb.get_active() and usb.get_sensitive()
    assert "data cable" in usb.get_subtitle() and "Trust This Computer" in usb.get_subtitle()
    assert "libimobiledevice (ideviceinfo and idevice_id) is not installed" in (
        usb.get_subtitle()
    )
    assert usb.get_ancestor(type(dialog._usb_charging_group)) is dialog._usb_charging_group
    pinned, mark_read = rows["show_notification_content"], rows["mark_read_on_dismiss"]
    # One the service environment sets cannot be changed here.
    assert pinned.get_active() and not pinned.get_sensitive()
    assert "environment (BLUEFERRY_SHOW_NOTIFICATION_CONTENT)" in pinned.get_subtitle()
    assert mark_read.get_sensitive() and not mark_read.get_active()

    mark_read.set_active(True)
    assert mark_read.get_active() and not mark_read.get_sensitive()
    _call, saved, _failed = client.take(("set_feature", "mark_read_on_dismiss", True))
    saved("restart-required")
    # Saved, the reload not answered yet: the switch keeps the choice.
    assert mark_read.get_active() and mark_read.get_sensitive()
    client.take("features")[1]({**ITEMS, "mark_read_on_dismiss": {
        **ITEMS["mark_read_on_dismiss"], "value": True, "source": "settings",
        "restart_required": True,
    }})
    assert mark_read.get_active() and mark_read.get_sensitive()
    assert "Applies after the service restarts." in mark_read.get_subtitle()
    # Every page leads with the notice, worded by SetFeature's answer.
    for group, row in dialog.features._notices:
        assert group.get_visible()
        assert row.get_title() == "Restart the BlueFerry service to apply the change."

    # A failed save puts the switch back and says why.
    toasts = []
    dialog.features._toast = toasts.append
    history = rows["notification_history"]
    history.set_active(True)
    client.take(("set_feature", "notification_history", True))[2]("Access denied")
    assert not history.get_active() and history.get_sensitive()
    assert toasts == ["Could not save the setting: Access denied"]
    client.take("features")[1](dialog.features.state["items"])

    # Restart Service: every restart button waits for the restart.
    button = dialog.features._restart_buttons[0]
    button.emit("clicked")
    assert not any(b.get_sensitive() for b in dialog.features._restart_buttons)
    button.emit("clicked")
    assert [call[0] for call in client.calls] == ["restart"]
    client.take("restart")[1](None)
    assert all(b.get_sensitive() for b in dialog.features._restart_buttons)
    status_timer, features_timer = timers
    assert (status_timer.delay, features_timer.delay) == (800, 1200)
    features_timer.fire()
    client.take("features")[1](ITEMS)
    assert not any(group.get_visible() for group, _row in dialog.features._notices)
    # The daemon going away makes the switches insensitive again.
    dialog._apply_status(type(dialog._last_status)(daemon=False))
    assert not mark_read.get_sensitive()
    # Closing the dialog cancels the pending reload.
    dialog._apply_status(type(dialog._last_status)(daemon=True))
    button.emit("clicked")
    client.take("restart")[1](None)
    assert status_timer.active
    dialog.close()
    _settle()
    assert not status_timer.active and not features_timer.active
    # A restart that ends after the dialog closed arms nothing.
    dialog.features.restart()
    client.take("restart")[1](None)
    assert not status_timer.active and not features_timer.active

    # With the real GLib timers, closing removes the armed sources.
    dialog, window, client = _settings()
    dialog.open(window)
    _settle()
    dialog.features.restart()
    client.take("restart")[1](None)
    assert dialog.features._status_timer.active
    dialog.close()
    _settle()
    assert not dialog.features._status_timer.active
    assert not dialog.features._features_timer.active
    window.destroy()


def _exercise_old_daemon():
    dialog, window, client = _settings()
    dialog.open(window, "notifications")
    _settle()
    client.take("features")[2]("No such method 'GetFeatures'")
    for name, (row, _description) in dialog.features._rows.items():
        variable = ITEMS[name]["variable"]
        assert not row.get_sensitive() and not row.get_active()
        assert f"Set {variable}=true or false in ~/.config/blueferry/local.env" in (
            row.get_subtitle()), row.get_subtitle()
    assert not any(group.get_visible() for group, _row in dialog.features._notices)
    dialog.close()
    _settle()
    window.destroy()


def _exercise_doctor():
    from blueferry.doctor_report import DoctorReport

    dialog, window, client = _settings()
    doctor = dialog.doctor
    assert not doctor.report_row.get_visible()
    # A run that ends while Settings is closed does not pop up a dialog.
    doctor.run_button.emit("clicked")
    assert doctor.spinner.get_visible() and not doctor.run_button.get_sensitive()
    doctor.run()
    _name, done, _failed = client.take("doctor")
    assert [call[0] for call in client.calls] == []
    done(DoctorReport(False, False, "ERROR <b>bluetoothd</b> & obexd"))
    assert doctor.report_dialog is None and doctor.report_row.get_visible()
    assert doctor.report_row.get_title() == "One or more checks failed."
    assert doctor.run_button.get_sensitive() and not doctor.spinner.get_visible()

    dialog.open(window, "phone")
    _settle()
    # Activating the row clicks its button.
    assert doctor.run_row.get_activatable_widget() is doctor.run_button
    doctor.run_button.emit("clicked")
    client.take("doctor")[1](DoctorReport(True, True, "WARNING doctor: <b>Adapter</b> CoD"))
    _settle()
    report = doctor.report_dialog
    assert report is not None and report.get_mapped()
    assert report.summary.get_text() == "Checks completed with warnings."
    buffer = report.report.get_buffer()
    text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
    assert text == "WARNING doctor: <b>Adapter</b> CoD"  # plain text, no markup
    report.copy_button.emit("clicked")
    copied = []
    report.get_clipboard().read_text_async(
        None, lambda clipboard, result: copied.append(clipboard.read_text_finish(result)),
    )
    _wait_for(lambda: copied)
    assert copied == [text]
    report.close()
    _settle()
    assert doctor.report_dialog is None
    # The row reopens the last report; a failure shows its message.
    doctor.run()
    client.take("doctor")[2]("blueferry doctor did not finish: TimeoutExpired")
    _settle()
    assert doctor.report_dialog.summary.get_text() == "One or more checks failed."
    doctor.report_dialog.close()
    _settle()
    doctor.report_row.emit("activated")
    _settle()
    assert doctor.report_dialog is not None and doctor.report_dialog.get_mapped()
    doctor.report_dialog.close()
    dialog.close()
    _settle()
    window.destroy()


def _exercise_mirror_removals():
    from blueferry.models import BackendStatus

    dialog, window, client = _settings()
    row = dialog._mirror_removals_row
    assert not row.get_visible()  # older daemons do not report the preference
    status = BackendStatus.from_dict({"daemon": True, "mirror_iphone_removals": False})
    dialog._apply_status(status)
    assert row.get_visible() and not row.get_active() and row.get_sensitive()
    row.set_active(True)
    assert not row.get_sensitive()
    _call, _saved, failed = client.take(("mirror", True))
    failed("busy")
    # A failed save shows the daemon's value again.
    assert not row.get_active() and row.get_sensitive()
    client.status = BackendStatus.from_dict({"daemon": True, "mirror_iphone_removals": True})
    row.set_active(True)
    client.take(("mirror", True))[1](True)
    assert row.get_active() and row.get_sensitive()
    window.destroy()


def _exercise_battery_warning():
    from blueferry.models import BackendStatus

    dialog, window, client = _settings()
    group, row = dialog._battery_group, dialog._battery_warning_row
    assert group.get_ancestor(type(dialog.pages["calls"])) is dialog.pages["calls"]
    dialog._apply_status(BackendStatus.from_dict({"daemon": True}))  # an older daemon
    assert not group.get_visible()
    dialog._apply_status(BackendStatus.from_dict({
        "daemon": True, "phone_battery_warning": False, "phone_battery_warning_percent": 15,
    }))
    assert group.get_visible() and not row.get_active() and row.get_sensitive()
    assert row.get_subtitle() == "One desktop notification per discharge, at 15 % or less."
    toasts = []
    dialog._toast = toasts.append
    row.set_active(True)
    assert not row.get_sensitive()
    client.take(("battery", True))[2]("busy")
    assert not row.get_active() and row.get_sensitive()
    assert toasts == ["Could not save battery warning preference: busy"]
    client.status = BackendStatus.from_dict({
        "daemon": True, "phone_battery_warning": True, "phone_battery_warning_percent": 20,
    })
    row.set_active(True)
    client.take(("battery", True))[1](True)
    assert row.get_active() and row.get_sensitive()
    assert row.get_subtitle().endswith("at 20 % or less.")
    dialog._apply_status(BackendStatus.from_dict({"daemon": False}))
    assert not row.get_sensitive()
    window.destroy()


def _exercise_reconnect():
    from blueferry.models import BackendStatus
    from blueferry.reconnect_view import STARTED_TEXT, UNREACHABLE_TEXT

    dialog, window, client = _settings()
    row, button = dialog._paired_row, dialog._reconnect_button
    assert not button.get_visible()  # older daemons have no reconnect state
    toasts = []
    dialog._toast = toasts.append
    waiting = {"daemon": True, "phone_reconnect_state": "waiting"}
    dialog._apply_status(BackendStatus.from_dict(waiting))
    assert row.get_visible() and button.get_visible()
    assert row.get_subtitle() == "Reconnecting automatically."
    button.emit("clicked")
    assert not button.get_sensitive()
    client.status = BackendStatus.from_dict({**waiting, "phone_reconnect_state": "connecting"})
    client.take("reconnect")[1]("started")
    assert button.get_sensitive() and row.get_subtitle() == STARTED_TEXT
    # Re-rendering the old status (a failed save elsewhere) keeps the notice.
    dialog._apply_status(dialog._last_status)
    assert row.get_subtitle() == STARTED_TEXT
    # The outcome ends it; an unreachable phone is reported.
    dialog._apply_status(BackendStatus.from_dict(
        {**waiting, "phone_reconnect_state": "unreachable"}))
    assert toasts == [UNREACHABLE_TEXT]
    assert row.get_subtitle() == "Reconnecting automatically."
    button.emit("clicked")
    client.take("reconnect")[1]("unreachable")
    assert toasts[-1] == UNREACHABLE_TEXT
    button.emit("clicked")
    client.take("reconnect")[2]("Too many requests")
    assert toasts[-1] == "Too many requests" and button.get_sensitive()
    # Connected: nothing to offer; a hung bluetoothd hides the button.
    dialog._apply_status(BackendStatus.from_dict(
        {**waiting, "phone_reconnect_state": "connected"}))
    assert row.get_visible() and not button.get_visible()
    dialog._apply_status(BackendStatus.from_dict({**waiting, "bluez_unresponsive": True}))
    assert not button.get_visible() and "not responding" in row.get_subtitle()
    window.destroy()


def _exercise_notification_rules():
    from blueferry.models import BackendStatus

    dialog, window, client = _settings()
    rules = dialog.notification_rules
    page = dialog.pages["notifications"]
    assert rules.group.get_ancestor(type(page)) is page
    assert not rules.group.get_visible() and not rules.form.get_visible()

    def status(**values):
        return BackendStatus.from_dict({"daemon": True, "notification_policy": "all",
                                        "notification_open_map_revision": 1, **values})

    # Messages only, or a daemon without the revision: no editor, no read.
    dialog._apply_status(status(notification_policy="messages"))
    dialog._apply_status(BackendStatus.from_dict({"daemon": True,
                                                  "notification_policy": "all"}))
    assert not rules.group.get_visible() and client.calls == []
    dialog._apply_status(status())
    assert rules.group.get_visible() and rules.form.get_visible()
    client.take("open_map")[1]([])
    assert rules.empty_row.get_visible()
    # The same revision again is not reread.
    dialog._apply_status(status())
    assert client.calls == []

    assert not rules.add_button.get_sensitive()
    rules.bundle_entry.set_text("com.apple.mobilemail")
    rules.target_entry.set_text("javascript:alert(1)")
    assert not rules.add_button.get_sensitive()
    assert rules.target_entry.has_css_class("error")
    rules.target_entry.set_text(" https://mail.example.com/ ")
    assert rules.add_button.get_sensitive() and not rules.target_entry.has_css_class("error")
    rules.target_entry.emit("entry-activated")  # Enter in the target field adds
    _name, updated, failed = client.take(
        ("set_rule", "com.apple.mobilemail", "https://mail.example.com/"))
    # A failure keeps the form; an answer without this rule does too.
    failed("invalid target")
    rules.add()
    _name, updated, _failed = client.take(
        ("set_rule", "com.apple.mobilemail", "https://mail.example.com/"))
    updated([{"bundle_id": "org.other", "target": "https://other.example/"}])
    assert rules.bundle_entry.get_text() == "com.apple.mobilemail"
    rule = {"bundle_id": "com.apple.mobilemail", "target": "https://mail.example.com/"}
    client.take("open_map")[1]([rule])
    assert rules.bundle_entry.get_text() == "" and rules.target_entry.get_text() == ""
    assert not rules.empty_row.get_visible()
    rows = [row for row in _descendants(rules.group)
            if getattr(row, "get_title", None) and row.get_title() == "com.apple.mobilemail"]
    assert len(rows) == 1 and rows[0].get_subtitle() == "https://mail.example.com/"
    remove = next(widget for widget in _descendants(rows[0])
                  if getattr(widget, "get_icon_name", None)
                  and widget.get_icon_name() == "edit-delete-symbolic")
    remove.emit("clicked")
    client.take(("remove_rule", "com.apple.mobilemail"))[1](True)
    client.take("open_map")[1]([])
    assert rules.empty_row.get_visible() and rules.rules == []
    # Another client changed the rules: a new revision rereads them.
    dialog._apply_status(status(notification_open_map_revision=2))
    client.take("open_map")
    window.destroy()


def _exercise_call_audio():
    from blueferry.models import BackendStatus

    dialog, window, client = _settings()
    group = dialog._call_audio_group
    speaker, microphone = dialog.call_audio_rows["output"], dialog.call_audio_rows["input"]
    assert group.get_ancestor(type(dialog.pages["calls"])) is dialog.pages["calls"]
    dialog._apply_status(BackendStatus.from_dict({"daemon": True, "calls_enabled": True}))
    assert not group.get_visible()  # an older daemon
    assert "audio_devices" not in [call[0] for call in client.calls]

    saved = BackendStatus.from_dict({
        "daemon": True, "calls_enabled": True,
        "calls_audio_output": "alsa_output.gone", "calls_audio_input": "",
    })
    dialog._apply_status(saved)
    assert group.get_visible()
    assert group.get_description().startswith("Used only for phone calls")
    client.take("audio_devices")[1]({
        "outputs": [{"name": "alsa_output.a50", "description": "<b>A50</b>", "default": True}],
        "inputs": [{"name": "alsa_input.cam", "description": "Webcam", "default": False}],
    })
    assert speaker.row.get_title() == "Speaker for calls"
    model = speaker.row.get_model()
    labels = [model.get_string(i) for i in range(model.get_n_items())]
    assert labels == ["Same as system (<b>A50</b>)", "<b>A50</b>", "alsa_output.gone (not connected)"]
    assert speaker.row.get_selected() == 2 and microphone.row.get_selected() == 0
    assert speaker.row.get_use_markup() is False

    toasts = []
    dialog._toast = toasts.append
    microphone.row.set_selected(1)
    assert not microphone.row.get_sensitive()
    client.take(("set_audio", "input", "alsa_input.cam"))[2]("busy")
    assert toasts == ["Could not save the call audio device: busy"]
    assert microphone.row.get_selected() == 0 and microphone.row.get_sensitive()

    client.status = BackendStatus.from_dict({
        "daemon": True, "calls_enabled": True,
        "calls_audio_output": "", "calls_audio_input": "",
    })
    speaker.row.set_selected(0)
    client.take(("set_audio", "output", ""))[1]({"calls_audio_output": ""})
    assert speaker.row.get_selected() == 0 and speaker.row.get_sensitive()
    # Opening the dialog reads the devices again.
    dialog.open(window, "calls")
    _settle()
    client.take("audio_devices")
    dialog._apply_status(BackendStatus.from_dict({"daemon": True, "calls_enabled": False}))
    assert not group.get_visible()


APPS = {
    "apps": [
        {"app_id": "com.example.Chat", "app_name": "<b>Chat</b>", "muted": False,
         "seen": True},
        {"app_id": "com.example.Game", "app_name": "", "muted": True, "seen": False},
    ],
    "muted_count": 1, "max_muted": 100, "mute_available": True,
    "all_notifications": True, "env_allowlist": False, "env_blocklist": True,
}


def _exercise_muted_apps():
    from blueferry import notification_apps_view as view
    from blueferry.models import BackendStatus

    dialog, window, client = _settings()
    apps = dialog.muted_apps
    page = dialog.pages["notifications"]
    assert apps.group.get_ancestor(type(page)) is page
    assert apps.group.get_title() == "Muted apps"
    # An older daemon without the capability key: hidden, nothing read.
    dialog._apply_status(BackendStatus.from_dict({"daemon": True}))
    assert not apps.group.get_visible() and client.calls == []
    open_state = [False]
    apps._is_open = lambda: open_state[0]

    def status(count):
        return BackendStatus.from_dict({"daemon": True, "notification_muted_app_count": count})

    dialog._apply_status(status(1))
    assert apps.group.get_visible()
    assert client.calls == [], "the first read waits for the settings to open"
    # Opening reads once; the status read right after does not read again.
    dialog.open(window, "notifications")
    open_state[0] = True
    client.take("apps")[1](APPS)
    client.calls.clear()  # the other groups' reads on opening
    dialog._apply_status(status(1))
    assert client.calls == []
    open_state[0] = False
    # Status reads without a reachability change keep the rows as they are.
    renders = []
    original_render = apps._render
    apps._render = lambda: (renders.append(True), original_render())
    dialog._apply_status(status(1))
    assert renders == []
    dialog._apply_status(BackendStatus.from_dict({
        "daemon": False, "notification_muted_app_count": 1}))
    assert renders == [True] and not apps.group.get_visible()
    dialog._apply_status(status(1))
    assert renders == [True, True] and apps.group.get_visible()
    apps._render = original_render
    assert "apps" not in [call[0] for call in client.calls]
    client.calls.clear()  # other groups react to the daemon coming back
    chat, game = apps.rows["com.example.Chat"], apps.rows["com.example.Game"]
    assert (chat.get_title(), chat.get_active(), chat.get_sensitive()) == (
        "<b>Chat</b>", False, True)
    assert chat.get_subtitle() == "com.example.Chat"
    assert game.get_title() == "com.example.Game" and game.get_active()
    assert "Muted" in game.get_subtitle()
    assert apps.hint.get_visible() and "BLUEFERRY_ANCS_APP_BLOCKLIST" in apps.hint.get_label()
    assert apps.hint.get_label() == view.apps_hint(APPS)

    # Muting: the switch waits for the daemon, then the list is read again.
    chat.set_active(True)
    assert not chat.get_sensitive() and chat.get_active()
    _call, _saved, failed = client.take(("mute", "com.example.Chat", True))
    failed("Access denied")
    assert not chat.get_active() and chat.get_sensitive()
    client.take("apps")[1](APPS)
    toasts = []
    apps._toast = toasts.append
    chat.set_active(True)
    client.take(("mute", "com.example.Chat", True))[2]("")
    assert toasts == [view.change_failed_text("")]
    client.take("apps")
    chat.set_active(True)
    client.take(("mute", "com.example.Chat", True))[1](True)
    # Confirmed: shown at once, not only after the list is read again.
    assert chat.get_active() and chat.get_sensitive() and "Muted" in chat.get_subtitle()
    muted = {**APPS, "apps": [{**APPS["apps"][0], "muted": True}, APPS["apps"][1]]}
    client.take("apps")[1](muted)
    assert chat.get_active() and "Muted" in chat.get_subtitle()

    # While the settings are closed, signals and count changes read nothing.
    client.emit("notification-apps-changed")
    dialog._apply_status(status(2))
    assert client.calls == []
    open_state[0] = True
    client.emit("notification-apps-changed")
    client.take("apps")
    dialog._apply_status(status(3))
    client.take("apps")
    dialog._apply_status(status(3))
    assert client.calls == []
    # Opening the settings reads the list; an app that left it loses its row.
    dialog.muted_apps.load()
    client.take("apps")[1]({**APPS, "apps": [APPS["apps"][0]]})
    assert list(apps.rows) == ["com.example.Chat"]
    # Locked storage: switches greyed out, the hint says why.
    client.emit("notification-apps-changed")
    client.take("apps")[1]({**APPS, "mute_available": False})
    assert not apps.rows["com.example.Chat"].get_sensitive()
    assert "locked" in apps.hint.get_label()
    # settings.json can't be read: the daemon refuses with Configuration; the
    # toast carries its text and the list read next greys the switches.
    client.emit("notification-apps-changed")
    client.take("apps")[1](APPS)
    unreadable = ("settings.json could not be read, so the change was not saved; "
                  "repair or remove the file and try again")
    toasts.clear()
    apps.rows["com.example.Chat"].set_active(True)
    client.take(("mute", "com.example.Chat", True))[2](unreadable)
    assert toasts == [unreadable]
    assert not apps.rows["com.example.Chat"].get_active()
    client.take("apps")[1]({**APPS, "mute_available": False})
    assert not apps.rows["com.example.Chat"].get_sensitive()
    assert "settings.json can't be read" in apps.hint.get_label()


def _exercise_feature_races():
    for failed_read in (False, True):
        dialog, window, client = _settings()
        features = dialog.features
        features.load()
        client.take("features")[1](ITEMS)
        features.load()
        _name, read, read_failed = client.take("features")
        rows = {name: row for name, (row, _description) in features._rows.items()}
        rows["notification_history"].set_active(True)
        _name, _saved, failed = client.take(("set_feature", "notification_history", True))
        rows["mark_read_on_dismiss"].set_active(True)
        _name, saved, _failed = client.take(("set_feature", "mark_read_on_dismiss", True))
        if failed_read:
            read_failed("stale read failed")
        else:
            read(ITEMS)
        failed("save failed")
        assert client.calls == []  # Still saving the other switch.
        saved("restart-required")
        assert rows["mark_read_on_dismiss"].get_active()
        assert not rows["notification_history"].get_active()
        assert features.state["restart_pending"]
        client.take("features")[1](features.state["items"])
        window.destroy()


def _exercise_status_save_races():
    from blueferry.models import BackendStatus

    for field, attr, method in (
        ("mirror_iphone_removals", "_mirror_removals_row", "mirror"),
        ("phone_battery_warning", "_battery_warning_row", "battery"),
    ):
        initial = {"daemon": True, field: False, "phone_battery_warning_percent": 20}
        dialog, window, client = _settings(BackendStatus.from_dict(initial))
        row = getattr(dialog, attr)
        row.set_active(True)
        _name, saved, _failed = client.take((method, True))
        dialog._apply_status(BackendStatus.from_dict(initial))
        assert row.get_active() and not row.get_sensitive()
        assert client.calls == []  # Status rendering cannot enqueue another save.
        client.status = BackendStatus.from_dict({**initial, field: True})
        saved(True)
        assert row.get_active() and row.get_sensitive()
        window.destroy()


def _exercise_rule_races():
    from blueferry.models import BackendStatus

    dialog, window, client = _settings()
    rules = dialog.notification_rules

    def apply(revision=1, daemon=True):
        dialog._apply_status(BackendStatus.from_dict({
            "daemon": daemon, "notification_policy": "all",
            "notification_open_map_revision": revision,
        }))

    apply()
    client.take("open_map")[2]("temporary outage")
    apply()  # Same revision must retry after a failed read.
    client.take("open_map")[1]([])
    apply(2)
    _name, stale, _failed = client.take("open_map")
    apply(3)
    current = [{"bundle_id": "org.new", "target": "https://new.example/"}]
    client.take("open_map")[1](current)
    stale([{"bundle_id": "org.old", "target": "https://old.example/"}])
    assert rules.rules == current
    # A restart may report the same revision; availability still invalidates it.
    apply(3, daemon=False)
    apply(3)
    _name, stale, _failed = client.take("open_map")
    rules.bundle_entry.set_text("org.saved")
    rules.target_entry.set_text("https://saved.example/")
    rules.add()
    assert not rules.add_button.get_sensitive() and not rules.group.get_sensitive()
    rules.add()  # Repeated Enter must not enqueue a second write.
    _name, saved, _failed = client.take(("set_rule", "org.saved", "https://saved.example/"))
    updated = [{"bundle_id": "org.saved", "target": "https://saved.example/"}]
    saved(updated)
    stale(current)
    assert rules.rules == updated
    client.take("open_map")[1](updated)
    assert client.calls == [] and rules.group.get_sensitive()
    window.destroy()


def _exercise_storage_reset():
    from unittest.mock import patch

    from blueferry.models import BackendStatus
    from blueferry.ui import status as status_module

    dialog, window, client = _settings()
    dialog.present(window)
    row, button = dialog._storage_reset_row, dialog._storage_reset_button
    locked = {"daemon": True, "storage_policy": "encrypted", "storage_state": "locked"}
    dialog._apply_status(BackendStatus.from_dict(locked))  # an older daemon
    assert not row.get_visible()
    dialog._apply_status(BackendStatus.from_dict({**locked, "storage_reset": False}))
    assert not row.get_visible()
    policy_row = dialog._storage_policy_row
    unreadable = "Local data is not retained while settings.json cannot be read"
    dialog._apply_status(BackendStatus.from_dict(
        {**locked, "storage_reset": False, "storage_detail": unreadable},
    ))
    assert policy_row.get_subtitle() == unreadable and not row.get_visible()
    detail = "The key for saved encrypted history is no longer in the desktop keyring"
    dialog._apply_status(BackendStatus.from_dict(
        {**locked, "storage_reset": True, "storage_detail": detail},
    ))
    assert row.get_visible() and row.get_subtitle() == detail and button.get_sensitive()
    assert policy_row.get_subtitle() == "Protects message history and cached contacts"

    alerts = []
    toasts = []
    dialog._toast = toasts.append
    with patch.object(
        status_module.Adw.AlertDialog, "present", lambda alert, _parent: alerts.append(alert),
    ):
        dialog._confirm_storage_reset(button)
        alerts[-1].emit("response", "cancel")
        assert client.calls == []
        dialog._confirm_storage_reset(button)
        alerts[-1].emit("response", "reset")
    assert not button.get_sensitive()
    client.take("reset_storage")[1]({"storage_state": "ready"})
    assert toasts == ["Local storage reset"]
def _exercise_quick_replies():
    from blueferry.models import BackendStatus

    dialog, window, client = _settings()
    editor = dialog.quick_replies
    group = editor.group
    toasts = []
    editor._toast = toasts.append
    assert group.get_ancestor(type(dialog.pages["calls"])) is dialog.pages["calls"]
    dialog._apply_status(BackendStatus.from_dict({"daemon": True, "calls_enabled": True}))
    assert not group.get_visible()  # an older daemon

    def status(replies):
        return BackendStatus.from_dict({
            "daemon": True, "calls_enabled": True, "calls_quick_replies": replies,
        })

    dialog._apply_status(status([]))
    assert group.get_visible() and group.get_title() == "Replies when declining a call"
    assert editor.rows == [] and editor.empty_row.get_visible()
    assert editor.empty_row.get_title().startswith("No saved replies")

    # Add: validated as typed, saved, and the field cleared once accepted.
    editor.add_row.set_text("   ")
    assert not editor.add_button.get_sensitive()
    # The presenter's limit caps what can be typed.
    editor.add_row.set_text("x" * 161)
    assert editor.add_row.get_text() == "x" * 160
    editor.add_row.set_text("bad\tline")
    assert editor.add_row.has_css_class("error")
    assert editor.add_row.get_tooltip_text() == "A reply must be a single line."
    assert not editor.add_button.get_sensitive()
    editor.add_row.set_text("<b>Busy</b>")
    assert not editor.add_row.has_css_class("error") and editor.add_button.get_sensitive()
    client.status = status(["<b>Busy</b>"])
    editor.add_button.emit("clicked")
    assert not editor.add_row.get_sensitive(), "no second edit while one saves"
    client.take(("set_replies", ("<b>Busy</b>",)))[1]({"calls_quick_replies": ["<b>Busy</b>"]})
    assert editor.replies == ["<b>Busy</b>"] and editor.add_row.get_text() == ""
    assert [row.get_text() for row in editor.rows] == ["<b>Busy</b>"]
    assert editor.rows[0].get_use_markup() is False and not editor.empty_row.get_visible()
    editor.rows[0].set_text("y" * 200)
    assert editor.rows[0].get_text() == "y" * 160
    editor.rows[0].set_text("<b>Busy</b>")

    # A duplicate is refused before it is sent.
    editor.add_row.set_text("<b>Busy</b>")
    editor.add()
    assert toasts == ["This reply already exists."]
    assert not any(isinstance(call[0], tuple) and call[0][0] == "set_replies"
                   for call in client.calls)
    editor.add_row.set_text("Later")
    editor.add_row.emit("entry-activated")
    client.status = status(["<b>Busy</b>", "Later"])
    client.take(("set_replies", ("<b>Busy</b>", "Later")))[1](
        {"calls_quick_replies": ["<b>Busy</b>", "Later"]})

    # A status refresh keeps what is being typed in a row.
    editor.rows[1].set_text("Later today")
    dialog._apply_status(status(["<b>Busy</b>", "Later"]))
    assert editor.rows[1].get_text() == "Later today"
    editor.rows[1].emit("apply")
    client.status = status(["<b>Busy</b>", "Later today"])
    client.take(("set_replies", ("<b>Busy</b>", "Later today")))[1](
        {"calls_quick_replies": ["<b>Busy</b>", "Later today"]})
    assert editor.replies == ["<b>Busy</b>", "Later today"]
    # Editing into a duplicate of another reply is refused.
    editor.rows[1].set_text("<b>Busy</b>")
    assert editor.rows[1].has_css_class("error")
    editor.rows[1].emit("apply")
    assert toasts[-1] == "This reply already exists."

    # A refused save: the toast, and the rows show what is saved.
    editor.remove(0)
    client.take(("set_replies", ("Later today",)))[2]("disk full")
    assert toasts[-1] == "Could not save the replies: disk full"
    assert [row.get_text() for row in editor.rows] == ["<b>Busy</b>", "Later today"]

    # Five replies: no add row any more.
    five = ["a", "b", "c", "d", "e"]
    dialog._apply_status(status(five))
    assert len(editor.rows) == 5 and not editor.add_row.get_visible()
    editor.remove(4)
    client.status = status(five[:4])
    client.take(("set_replies", tuple(five[:4])))[1]({"calls_quick_replies": five[:4]})
    assert editor.add_row.get_visible() and len(editor.rows) == 4

    # Calls off or the daemon gone: hidden or read-only.
    dialog._apply_status(BackendStatus.from_dict({"daemon": False}))
    assert not group.get_visible()
    dialog._apply_status(status(five[:4]))
    assert editor.rows[0].get_sensitive()
    window.destroy()


def _exercise_quick_reply():
    from blueferry.quick_reply_state import QUICK_REPLY

    class FakeUiState:
        def __init__(self, values):
            self.values = values
            self.saved = []

        def load(self, done):
            done(dict(self.values))

        def save(self, **values):
            self.saved.append(values)

    dialog, window, _client = _settings()
    assert not dialog.quick_reply_row.get_visible()
    dialog.close()
    _settle()
    window.destroy()

    state = FakeUiState({QUICK_REPLY: True})
    dialog, window, _client = _settings(ui_state=state)
    _settle()
    row = dialog.quick_reply_row
    assert row.get_visible() and row.get_active()
    assert row.get_title() == "Quick Reply from Message Popups"
    assert state.saved == []
    row.set_active(False)
    _settle()
    assert state.saved == [{QUICK_REPLY: False}]
    row.set_active(True)
    _settle()
    assert state.saved[-1] == {QUICK_REPLY: True}
    dialog.close()
    _settle()
    window.destroy()


if __name__ == "__main__":
    {
        "call-audio": _exercise_call_audio,
        "storage-reset": _exercise_storage_reset,
        "quick-replies": _exercise_quick_replies,
        "muted-apps": _exercise_muted_apps,
        "notification-rules": _exercise_notification_rules,
        "feature-races": _exercise_feature_races,
        "status-save-races": _exercise_status_save_races,
        "rule-races": _exercise_rule_races,
        "reconnect": _exercise_reconnect,
        "battery-warning": _exercise_battery_warning,
        "mirror-removals": _exercise_mirror_removals,
        "categories": _exercise_categories,
        "features": _exercise_features,
        "old-daemon": _exercise_old_daemon,
        "doctor": _exercise_doctor,
        "quick-reply": _exercise_quick_reply,
    }[sys.argv[1]]()
