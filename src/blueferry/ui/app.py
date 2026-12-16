"""BlueFerry GTK4 / libadwaita desktop app entry point.

A separate process from the daemon. Its application id is
`io.weirdware.BlueFerry.Gtk` — distinct from the daemon's bus name
`io.weirdware.BlueFerry`, which it talks to over D-Bus.
"""

from __future__ import annotations

import logging
import os
import sys

import dbus
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from blueferry import __version__  # noqa: E402
from blueferry.client_activation import forward_to_legacy_gtk, record_client_use  # noqa: E402
from blueferry.glib_client_activation import ClientActivation  # noqa: E402
from blueferry.i18n import _  # noqa: E402
from blueferry.quick_reply_state import click_opens_quick_reply  # noqa: E402
from blueferry.tel_links import phone_link_argument  # noqa: E402
from blueferry.ui.client import DaemonClient  # noqa: E402
from blueferry.ui.quick_reply import QuickReplyWindow  # noqa: E402
from blueferry.ui.ui_state import UiState  # noqa: E402
from blueferry.ui.window import MainWindow  # noqa: E402

APP_ID = "io.weirdware.BlueFerry.Gtk"
APP_ICON = "io.weirdware.BlueFerry"

_CSS = """
.reply-composer textview, .reply-composer textview text { background: transparent; }
.reply-composer {
  background: @view_bg_color;
  border-radius: 18px;
  border: 1px solid alpha(currentColor, 0.18);
}
.reply-composer:focus-within { border-color: @accent_color; }
.msg-bubble { padding: 9px 14px; border-radius: 17px; box-shadow: none; }
.msg-bubble .caption { opacity: 0.82; }
.msg-out {
  background: @accent_bg_color;
  color: @accent_fg_color;
}
.msg-out label link { color: @accent_fg_color; }
.msg-focused { outline: 2px solid @accent_color; outline-offset: 2px; }
.media-badge { background: rgba(0,0,0,0.7); color: white; border-radius: 50%; padding: 9px; }
.media-badge.downloaded { padding: 5px; }
row.notification-row { padding-top: 6px; padding-bottom: 6px; }
row.notification-row .title { font-weight: bold; }
row.notification-row .subtitle { font-weight: normal; opacity: 0.8; }
row.notification-row.pinned { background-color: alpha(@accent_bg_color, 0.1); }
row.running-call .title { font-size: 1.12em; font-weight: bold; }
row.running-call { padding-top: 5px; padding-bottom: 5px; }
button.call-control { border-radius: 22px; padding: 0 14px; }
row.call-focused { background-color: alpha(@accent_bg_color, 0.2); }
"""


class BlueFerryApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.SEND_ENVIRONMENT,
        )
        self.add_main_option(
            "message", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
            "Open the conversation containing a message handle", "HANDLE",
        )
        # Desktop files pass a clicked tel:/callto: link as a bare argument.
        self.add_main_option(
            "dial", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
            "Ask to call a tel: or callto: link or a phone number", "LINK",
        )
        self._client: DaemonClient | None = None
        self._activation: ClientActivation | None = None
        self._ui_state: UiState | None = None
        self._quick_reply: QuickReplyWindow | None = None
        # Positional arguments are not part of the parsed local options.
        self._local_arguments: list[str] = []

    def run(self, argv: list[str] | None = None) -> int:
        self._local_arguments = list(argv or [])[1:]
        return Adw.Application.run(self, argv)

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self._activation = ClientActivation("gtk", self._open_click, self._open_dial)
        for name, callback in (
            ("about", self._show_about),
            ("shortcuts", self._show_shortcuts),
            ("quit", lambda *_args: self.quit()),
            ("close", self._close_window),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
        self.set_accels_for_action("app.quit", ["<primary>q"])
        self.set_accels_for_action("app.close", ["<primary>w"])
        self.set_accels_for_action("app.shortcuts", ["<primary>question"])
        self.set_accels_for_action("win.phone", ["<primary>comma"])
        self.set_accels_for_action("win.search", ["<primary>k", "<primary>f"])

        provider = Gtk.CssProvider()
        provider.load_from_string(_CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _close_window(self, *_args) -> None:
        if self.props.active_window is not None:
            self.props.active_window.close()

    def _show_about(self, *_args) -> None:
        dialog = Adw.AboutDialog(
            application_name=_("BlueFerry"),
            application_icon=APP_ICON,
            version=__version__,
            developer_name=_("BlueFerry contributors"),
            website="https://github.com/erikwb/blueferry",
            issue_url="https://github.com/erikwb/blueferry/issues",
            copyright=_(
                "Copyright © 2026 Erik Bourget <erik@ebourget.net>\n"
                "Copyright © 2026 Gabe Shatunovsky <gabriel@shatunovsky.com>"
            ),
            license_type=Gtk.License.GPL_2_0_ONLY,
        )
        dialog.present(self.props.active_window)

    def _show_shortcuts(self, *_args) -> None:
        dialog = Adw.AlertDialog(
            heading=_("Keyboard Shortcuts"),
            body=_(
                "Ctrl+W  Close Window\n"
                "Ctrl+Q  Quit\n"
                "Ctrl+,  Settings\n"
                "Ctrl+K, Ctrl+F  Search\n"
                "Ctrl+?  Keyboard Shortcuts\n"
                "Enter   Send Message"
            ),
        )
        dialog.add_response("close", _("Close"))
        dialog.set_default_response("close")
        dialog.present(self.props.active_window)

    def do_activate(self) -> None:
        self._open_message("", "")

    def do_handle_local_options(self, options: GLib.VariantDict) -> int:
        handle = options.lookup_value("message", None)
        token = os.environ.get("XDG_ACTIVATION_TOKEN") or os.environ.get("DESKTOP_STARTUP_ID", "")
        try:
            forwarded = forward_to_legacy_gtk(handle.unpack() if handle is not None else "", token)
        except dbus.DBusException:
            logging.getLogger(__name__).exception("could not activate the existing GTK client")
            return 1
        if forwarded is None:
            return -1
        if dial_link(options, self._local_arguments):
            # The pre-upgrade window owns the application ID, so normal
            # forwarding (-1) would reach that process, which knows no phone
            # links: the link would be lost silently either way.
            logging.getLogger(__name__).warning(
                "the running BlueFerry window is from an older version and cannot "
                "call phone links; quit it and open the link again",
            )
            return 1
        return 0 if forwarded else 1

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        options = command_line.get_options_dict()
        handle = options.lookup_value("message", None)
        token = (
            command_line.getenv("XDG_ACTIVATION_TOKEN")
            or command_line.getenv("DESKTOP_STARTUP_ID") or ""
        )
        link = dial_link(options, command_line.get_arguments()[1:])
        if link:
            self._open_dial(link, token)
        else:
            self._open_click(handle.unpack() if handle is not None else "", token)
        return 0

    def _open_click(self, handle: str, token: str) -> None:
        """A popup click: the quick reply box when it is switched on, else the window."""
        if not handle:
            self._open_message(handle, token)
            return
        if self._client is None:
            self._client = DaemonClient()
        if self._ui_state is None:
            self._ui_state = UiState(self._client.task_runner("ui-state-app"))
        # No window is open while the preference loads; keep the app running.
        self.hold()

        def loaded(values: dict) -> None:
            self.release()
            if click_opens_quick_reply(handle, values):
                self._show_quick_reply(handle, token)
            else:
                self._open_message(handle, token)

        self._ui_state.load(loaded)

    def _show_quick_reply(self, handle: str, token: str) -> None:
        box = self._quick_reply
        if box is None:
            box = QuickReplyWindow(
                application=self, client=self._client, handle=handle,
                open_in_app=self._open_in_window,
            )
            box.connect("destroy", self._quick_reply_closed)
            self._quick_reply = box
            if token:
                box.set_startup_id(token)
            box.present()
        else:
            box.show_handle(handle)
        record_client_use("gtk")
        os.environ.pop("XDG_ACTIVATION_TOKEN", None)
        os.environ.pop("DESKTOP_STARTUP_ID", None)

    def _quick_reply_closed(self, _box: Gtk.Window) -> None:
        self._quick_reply = None

    def _open_in_window(self, handle: str, draft: str = "") -> None:
        self._open_message(handle, "", draft)

    def _main_window(self) -> MainWindow | None:
        """The open main window, even while the quick reply box is in front."""
        active = self.get_active_window()
        if isinstance(active, MainWindow):
            return active
        return next(
            (window for window in self.get_windows() if isinstance(window, MainWindow)), None,
        )

    def _open_dial(self, link: str, token: str) -> None:
        # Only asks for confirmation; the window dials after Call.
        self._open_message("", token).request_dial(link)

    def _open_message(self, handle: str, token: str, draft: str = "") -> MainWindow:
        win = self._main_window()
        if win is None:
            if self._client is None:
                self._client = DaemonClient()
            win = MainWindow(application=self, client=self._client)
            win.connect("notify::is-active", self._window_active_changed)
        if token:
            win.set_startup_id(token)
        if handle:
            win.open_message(handle, draft)
        else:
            win.present()
        record_client_use("gtk")
        if not handle:
            win.present_initial_setup()
        # A later manual activation must not accidentally reuse this token.
        os.environ.pop("XDG_ACTIVATION_TOKEN", None)
        os.environ.pop("DESKTOP_STARTUP_ID", None)
        return win

    def _window_active_changed(self, win: Gtk.Window, _pspec) -> None:
        if win.is_active():
            record_client_use("gtk")

    def do_shutdown(self) -> None:
        if self._activation is not None:
            self._activation.close()
        if self._client is not None:
            self._client.stop()
        Adw.Application.do_shutdown(self)


def dial_link(options: GLib.VariantDict, arguments: list[str]) -> str:
    """The phone link of a command line: ``--dial`` or a bare ``%u`` link."""
    dial = options.lookup_value("dial", None)
    if dial is not None and dial.unpack():
        return str(dial.unpack())
    return phone_link_argument(list(arguments))[0]


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-5s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    return BlueFerryApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
