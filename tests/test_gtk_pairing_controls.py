"""Exercise GTK pairing controls and errors on a private Broadway display."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.gtk_broadway import run_scenario


@pytest.mark.parametrize("scenario", [
    "controls", "error-toasts", "message-links",
    pytest.param("activation", marks=pytest.mark.private_dbus),
    pytest.param("upgrade-activation", marks=pytest.mark.private_dbus),
])
def test_gtk_pairing_ui(tmp_path, scenario):
    run_scenario(tmp_path, str(Path(__file__).resolve()), scenario)


def _exercise_gtk_controls():
    # Run GTK in its own process: the suite also loads Qt and must not share
    # toolkit event loops or adopt the operator's Wayland/X11 display.
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from unittest.mock import patch

    from blueferry.bluetooth_devices import PairedDevice
    from blueferry.models import BackendStatus
    from blueferry.setup_client import BluetoothCompatibility, ConfigurationState
    from blueferry.ui import status

    status.Gtk.init()
    status.Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    calls, operations, dialogs = [], [], []
    configuration = ConfigurationState.from_dict({"configured": False, "saved": False})
    setup = SimpleNamespace(
        configuration=lambda: configuration,
        complete_isolated=lambda mac, **options: calls.append((mac, options)),
    )

    class Dialog:
        def __init__(self, **_kwargs):
            dialogs.append(self)

        def connect(self, _signal, callback):
            self.respond = lambda: callback(self, "replace")

        def __getattr__(self, _name):
            return lambda *_args: None

    with (
        patch.object(status, "SetupClient", lambda: setup),
        patch.object(status.SettingsDialog, "_load_setup_state", lambda self: None),
        patch.object(status.Adw, "AlertDialog", Dialog),
    ):
        from tests.client_fakes import ManualRunner

        page = status.SettingsDialog(
            SimpleNamespace(
                connect=lambda *_args: None,
                task_runner=lambda *_args: ManualRunner(),
                record_status=lambda *_args: None,
            ),
            lambda *_args: None,
        )
        page._run_setup = lambda operation, _done: operations.append(operation)
        page._devices = [PairedDevice.from_dict({
            "mac": "NEW", "name": "Phone", "paired": False,
            "adapter_path": "/org/bluez/hci1",
        })]
        page._device_model.append("Phone")
        page._device_row.set_selected(0)
        for compatibility in (False, True):
            for explicit in (False, True):
                for replace in (False, True):
                    for row_click in (False, True):
                        calls.clear()
                        operations.clear()
                        dialogs.clear()
                        page._configuration = ConfigurationState.from_dict({
                            "configured": False, "saved": replace,
                            "mac": "OLD" if replace else "",
                        })
                        capabilities = BluetoothCompatibility.from_dict({
                            "adapter": "hci1", "notifications_supported": not compatibility,
                            "explicit_pairing_default": not explicit,
                        })
                        page._explicit_pairing_overrides.clear()
                        page._apply_compatibility(capabilities)
                        switch = page._explicit_pairing_switch
                        assert switch.get_active() is not explicit
                        if row_click:
                            page._explicit_pairing_row.activate()
                        else:
                            switch.activate()
                        assert switch.get_active() is explicit
                        # Refreshing capabilities and switching adapters must
                        # preserve the option actually chosen by the user.
                        page._apply_compatibility(capabilities)
                        page._apply_compatibility(BluetoothCompatibility.from_dict({
                            "adapter": "hci0", "notifications_supported": True,
                        }))
                        page._apply_compatibility(capabilities)
                        assert switch.get_active() is explicit
                        page._pair_button.emit("clicked")
                        if replace:
                            assert len(dialogs) == 1 and not operations
                            # Background refreshes can still change controls
                            # while the replacement confirmation is open.
                            switch.set_active(not explicit)
                            dialogs[0].respond()
                        assert len(operations) == 1
                        switch.set_active(not explicit)

                        def forbid_worker_read():
                            raise AssertionError("Pairing worker read a GTK switch")

                        with (
                            patch.object(switch, "get_active", forbid_worker_read),
                            patch.object(page._compatibility_switch, "get_active", forbid_worker_read),
                            ThreadPoolExecutor(max_workers=1) as worker,
                        ):
                            worker.submit(operations[0]).result(timeout=5)
                        assert len(calls) == 1
                        mac, options = calls[0]
                        assert mac == "NEW" and options["adapter"] == "hci1"
                        assert options["explicit_pairing"] is explicit
                        assert options["compatibility_mode"] is compatibility
                        assert options["replace_saved_mac"] == ("OLD" if replace else "")

        page._configuration = ConfigurationState.from_dict({"configured": True})
        page._compatibility = BluetoothCompatibility.from_dict({
            "pairing_ready": True, "notifications_supported": True,
        })
        rows = page._iphone_setup_rows
        page._last_status = BackendStatus(
            daemon=True, map=True, pbap=True, extra={"ancs_subscribed": True, "mns_connected": False},
        )
        page._update_iphone_setup_tasks()
        assert "tap Allow" in rows["notification-access"].get_subtitle()
        assert "Waiting for incoming messages" in rows["message-notifications"].get_subtitle()
        assert not rows["contacts"].get_visible()
        page._last_status = BackendStatus(
            daemon=True, map=True, pbap=True, ancs=True, extra={"mns_connected": True},
        )
        page._update_iphone_setup_tasks()
        assert not page._iphone_setup_group.get_visible()
        # ANCS-limited controllers (e.g. AzureWave/Realtek 13d3:3601) must not
        # keep the notification-access setup prompt visible once MAP/PBAP work.
        page._compatibility = BluetoothCompatibility.from_dict({
            "pairing_ready": True,
            "notifications_supported": True,
            "ancs_limited_controller": True,
            "controller_vendor": "Realtek",
        })
        page._last_status = BackendStatus(
            daemon=True,
            map=True,
            pbap=True,
            ancs=False,
            storage_state="ready",
            controller_vendor="Realtek",
            ancs_limited_controller=True,
            extra={"mns_connected": True},
        )
        page._apply_status(page._last_status)
        assert not page._iphone_setup_group.get_visible()
        assert page._ancs_recovery_label.get_visible()
        assert "This Realtek adapter does not support iPhone system notifications" in page._ancs_recovery_label.get_label()
        assert page._ancs_row.get_subtitle() == "Expected on this adapter"


def _exercise_error_toasts():
    import io
    import traceback
    from types import SimpleNamespace
    from unittest.mock import patch

    from gi.repository import GLib

    from blueferry import setup_client
    from blueferry.ui.status import SettingsDialog
    from blueferry.ui.window import Adw, Gtk, MainWindow

    Adw.init()
    try:
        raise RuntimeError("Could not prepare <iPhone> & Bluetooth")
    except RuntimeError:
        diagnostic = traceback.format_exc()
    # Real tracebacks contain markup-like names such as <module>, and errors
    # can contain literal angle brackets and ampersands as well.
    process = SimpleNamespace(
        stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO(diagnostic),
        wait=lambda **_kwargs: 1, poll=lambda: 1,
    )
    with patch.object(setup_client.subprocess, "Popen", return_value=process):
        try:
            setup_client.SetupClient().complete_isolated(
                "02:00:00:00:00:01", confirmation=lambda _passkey: True,
            )
        except setup_client.PairingError as error:
            message = f"Setup failed: {error}"
        else:
            raise AssertionError("The failed helper must raise PairingError")
    assert diagnostic.strip() in message

    def label_texts(widget):
        if isinstance(widget, Gtk.Label):
            yield widget.get_text()
        child = widget.get_first_child()
        while child is not None:
            yield from label_texts(child)
            child = child.get_next_sibling()

    def show_in_window(overlay):
        MainWindow.toast(SimpleNamespace(_toasts=overlay), message)
        return overlay

    def show_in_settings(overlay):
        # The settings dialog shows its toasts itself (AdwPreferencesDialog).
        dialog = Adw.PreferencesDialog()
        dialog.present(overlay)
        SettingsDialog.show_toast(dialog, message)
        return dialog

    for show_toast in (show_in_window, show_in_settings):
        overlay = Adw.ToastOverlay(child=Gtk.Label(label="Test content"))
        window = Adw.Window(default_width=680, default_height=620, content=overlay)
        try:
            window.present()
            shown = show_toast(overlay)
            context = GLib.MainContext.default()
            while context.pending():
                context.iteration(False)
            assert message in list(label_texts(shown)), "GTK lost the diagnostic text"
        finally:
            window.destroy()


def _exercise_gtk_activation():
    import threading
    from types import SimpleNamespace
    from unittest.mock import patch

    from blueferry import client_activation
    from blueferry.ui import app as app_module

    calls, errors = [], []

    class Window(app_module.Adw.ApplicationWindow):
        def __init__(self, application, client):
            super().__init__(application=application)

        def set_startup_id(self, token):
            calls.append(("token", token))
            super().set_startup_id(token)

        def open_message(self, handle, draft=""):
            calls.append(("message", handle))
            self.present()

        def present_initial_setup(self):
            calls.append(("setup", ""))

    class FakeUiState:
        def __init__(self, _runner=None, _path=None):
            pass

        def load(self, done):
            done({})

    def request_existing():
        try:
            assert client_activation.open_message("existing", "warm-token")
        except Exception as error:
            errors.append(error)
        finally:
            app_module.GLib.idle_add(app.quit)

    def after_startup():
        threading.Thread(target=request_existing, daemon=True).start()
        return False

    with (
        patch.object(app_module, "MainWindow", Window),
        patch.object(
            app_module,
            "DaemonClient",
            lambda: SimpleNamespace(stop=lambda: None, task_runner=lambda _name: None),
        ),
        patch.object(app_module, "UiState", FakeUiState),
        patch.dict(os.environ, {"XDG_ACTIVATION_TOKEN": "cold-token"}),
    ):
        app = app_module.BlueFerryApp()
        app_module.GLib.timeout_add(100, after_startup)
        app_module.GLib.timeout_add_seconds(10, app.quit)
        assert app.run(["blueferry-gtk", "--message", "cold"]) == 0
    assert not errors, errors
    assert calls == [
        ("token", "cold-token"), ("message", "cold"),
        ("token", "warm-token"), ("message", "existing"),
    ], calls


def _serve_activation_backend():
    from types import SimpleNamespace

    import dbus.service
    from gi.repository import GLib

    from blueferry.bus import get_session_bus
    from blueferry.dbus_service import MessagesService
    from blueferry.protocol import BUS_NAME, EVENTS_IFACE, OBJECT_PATH

    bus = get_session_bus()
    name = dbus.service.BusName(BUS_NAME, bus=bus, do_not_queue=True)
    service = MessagesService(name, SimpleNamespace(map=None, pbap=None, map_path=None))
    # A second process listening for the same backend signal must not be
    # activated by the legacy relay. The GTK process has two bus connections.
    observer = dbus.SessionBus(private=True)
    # This runs as a script in a child process, outside conftest's
    # connection wrapper; disable libdbus's exit-on-disconnect by hand.
    observer.set_exit_on_disconnect(False)
    match = observer.add_signal_receiver(
        lambda handle: print("unexpected-broadcast:" + str(handle), flush=True),
        signal_name="OpenMessageRequested", dbus_interface=EVENTS_IFACE,
        bus_name=BUS_NAME, path=OBJECT_PATH,
    )
    print("ready", flush=True)
    loop = GLib.MainLoop()
    GLib.timeout_add_seconds(25, loop.quit)
    try:
        loop.run()
    finally:
        match.remove()
        observer.close()
        service.close()


def _exercise_gtk_upgrade_activation():
    import select
    import threading

    import gi
    gi.require_version("Adw", "1")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Adw, Gio, GLib, Gtk

    from blueferry.bus import get_session_bus
    from blueferry.protocol import BUS_NAME, EVENTS_IFACE, OBJECT_PATH

    backend = subprocess.Popen(
        [sys.executable, __file__, "activation-backend"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    )
    calls, errors = [], []
    done = threading.Event()

    class LegacyApp(Adw.Application):
        """The shipped GTK interface before --message/Client.Gtk existed."""
        def __init__(self):
            super().__init__(
                application_id="io.weirdware.BlueFerry.Gtk",
                flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
            )
            self.window = None

        def do_startup(self):
            Adw.Application.do_startup(self)
            self.match = get_session_bus().add_signal_receiver(
                self.open_message, signal_name="OpenMessageRequested", dbus_interface=EVENTS_IFACE,
                bus_name=BUS_NAME, path=OBJECT_PATH,
            )

        def do_activate(self):
            if self.window is None:
                self.draft = Gtk.Entry(text="unsent draft")
                self.window = Adw.ApplicationWindow(application=self, content=self.draft)
            self.window.present()

        def open_message(self, handle):
            calls.append(str(handle))
            self.window.present()

    def activate_from_new_client():
        try:
            commands = [
                [sys.executable, "-m", "blueferry.ui.app", "--message=from-new-gtk"],
                [sys.executable, "-m", "blueferry.client_activation", "--message=from-notification"],
                [sys.executable, "-m", "blueferry.ui.app"],
            ]
            for command in commands:
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                assert result.returncode == 0, result.stdout + result.stderr
        except Exception as error:
            errors.append(error)
        finally:
            done.set()

    def start_requests():
        threading.Thread(target=activate_from_new_client, daemon=True).start()
        return False

    def check_done():
        if done.is_set() and (errors or len(calls) == 2):
            app.quit()
            return False
        return True

    try:
        assert select.select([backend.stdout], [], [], 5)[0], "backend did not start"
        assert backend.stdout.readline() == b"ready\n"
        app = LegacyApp()
        GLib.timeout_add(100, start_requests)
        GLib.timeout_add(10, check_done)
        GLib.timeout_add_seconds(20, app.quit)
        assert app.run(["blueferry-gtk"]) == 0
        assert not errors, errors
        assert calls == ["from-new-gtk", "from-notification"], calls
        assert app.draft.get_text() == "unsent draft"
        app.match.remove()
    finally:
        backend.terminate()
        output, error = backend.communicate(timeout=5)
        assert b"unexpected-broadcast" not in output, output
        assert not error, error


def _exercise_message_links():
    from types import SimpleNamespace

    from blueferry.models import ThreadMessage
    from blueferry.ui.conversations import ConversationsPage, Gtk

    Gtk.init()
    page = SimpleNamespace(_msg_list=Gtk.ListBox())
    text = '  <b>literal</b> & 🚀\n“https://example.com/a?x=1&y=2”—see above\n\nwww.example.org\n'
    message = ThreadMessage.from_dict({"body": text.replace("\n", "\r\n")})
    ConversationsPage._append_bubble(page, message, is_group=False)
    row = page._msg_list.get_row_at_index(0)
    bubble = row.get_child().get_first_child()
    body = bubble.get_first_child()
    assert isinstance(body, Gtk.Label)
    assert body.get_text() == text
    assert body.get_use_markup() and body.get_selectable() and body.get_wrap()
    # GTK's native link activation uses the user's default URI handler. Stop
    # the signal before its default handler so this test cannot open a browser.
    urls = []
    body.connect("activate-link", lambda _label, url: urls.append(url) or True)
    for rejected in (
        "file:///tmp/blueferry-link-test", "javascript:alert(1)", "data:text/plain,hello",
        "mailto:friend@example.com", "custom:action", "//example.com", "https:example.com",
        "https://trusted.example@other.example/", "https://example.com/\u202etest",
    ):
        assert body.emit("activate-link", rejected) is True
    assert urls == []
    start = text.index("https://")
    body.select_region(start, start)
    body.emit("activate-current-link")
    assert urls == ["https://example.com/a?x=1&y=2"]
    body.select_region(0, -1)
    selected, start, end = body.get_selection_bounds()
    assert selected
    assert text[start:end] == text


if __name__ == "__main__":
    if sys.argv[1] == "controls":
        _exercise_gtk_controls()
    elif sys.argv[1] == "error-toasts":
        _exercise_error_toasts()
    elif sys.argv[1] == "upgrade-activation":
        _exercise_gtk_upgrade_activation()
    elif sys.argv[1] == "activation-backend":
        _serve_activation_backend()
    elif sys.argv[1] == "message-links":
        _exercise_message_links()
    else:
        _exercise_gtk_activation()
