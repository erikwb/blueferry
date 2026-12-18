"""The GTK main window as a phone card on a private Broadway display: the
card, the Messages/Calls/Notifications tabs and when they read."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar

import pytest

from tests.gtk_broadway import run_scenario


@pytest.mark.parametrize(
    "scenario", [
        "layout", "card", "quick-settings", "dial-pad", "running-calls", "call-tones",
        "call-audio", "call-mute", "decline-message", "keypad-tones", "recent-calls",
        "notifications", "close", "volume", "pins", "contacts", "contact-photo",
        "contact-photos", "search",
    ],
)
def test_gtk_phone_card(tmp_path, scenario):
    run_scenario(tmp_path, str(Path(__file__).resolve()), scenario)


CALLS_READY = {
    "daemon": True, "map": True, "calls_enabled": True, "calls_state": "ready",
    "storage_state": "ready",
}


class _Read(Exception):
    """Raised by the blocking reads so :meth:`FakeClient.submit` can name them."""

    def __init__(self, name):
        super().__init__(str(name))
        self.name = name


class FakeClient:
    """Queues every daemon call; the scenario answers them when it chooses."""

    available = True

    def __init__(self, status=None):
        from blueferry.models import BackendStatus

        self.status = BackendStatus.from_dict(status or {"daemon": True, "map": True})
        self.calls = []
        self.handlers = {}
        self.runners = {}
        self.opened = []  # what the window would have launched

    # GObject signals
    def connect(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)
        return 0

    def emit(self, name, *args):
        for handler in self.handlers.get(name, []):
            handler(self, *args)

    # reads the scenarios answer later
    def get_status_async(self, on_ok, on_err=None):
        # Like DaemonClient: every answer is also sent as "status-read".
        from blueferry.models import BackendStatus

        def loaded(status):
            self.emit("status-read", status.to_dict())
            on_ok(status)

        def failed(message):
            self.emit("status-read", BackendStatus().to_dict())
            if on_err is not None:
                on_err(message)

        self.calls.append(("status", loaded, failed))

    def reconnect_phone_async(self, on_ok, on_err):
        self.calls.append(("reconnect", on_ok, on_err))

    def now_playing_async(self, on_ok, on_err=None):
        self.calls.append(("media", on_ok, on_err))

    def call_history_async(self, limit, on_ok, on_err=None):
        self.calls.append((("calls", limit), on_ok, on_err))

    def sync_call_history_async(self, on_ok, on_err):
        self.calls.append(("sync", on_ok, on_err))

    def find_contacts_async(self, query, on_ok, on_err=None):
        self.calls.append((("contacts", query), on_ok, on_err))

    def send_media_command_async(self, command, on_ok, on_err):
        self.calls.append((("media-command", command), on_ok, on_err))

    def dial_async(self, number, on_ok, on_err):
        self.calls.append((("dial", number), on_ok, on_err))

    def calls_async(self, on_ok, on_err=None):
        self.calls.append(("list-calls", on_ok, on_err))

    def answer_call_async(self, call_id, on_ok, on_err):
        self.calls.append((("answer", call_id), on_ok, on_err))

    def hangup_call_async(self, call_id, on_ok, on_err):
        self.calls.append((("hangup", call_id), on_ok, on_err))

    def swap_calls_async(self, on_ok, on_err):
        self.calls.append(("swap", on_ok, on_err))

    def send_call_tones_async(self, call_id, tones, on_ok, on_err):
        self.calls.append((("tones", call_id, tones), on_ok, on_err))

    def call_audio_devices_async(self, on_ok, on_err=None):
        self.calls.append(("audio-devices", on_ok, on_err))

    def set_call_audio_device_for_call_async(self, direction, name, on_ok, on_err):
        self.calls.append((("call-audio", direction, name), on_ok, on_err))

    def set_call_muted_async(self, muted, on_ok, on_err):
        self.calls.append((("mute", muted), on_ok, on_err))

    def decline_call_with_message_async(self, call_id, text, on_ok, on_err):
        self.calls.append((("decline-message", call_id, text), on_ok, on_err))

    def set_phone_audio_route_async(self, route, on_ok, on_err):
        self.calls.append((("route", route), on_ok, on_err))

    def set_proximity_lock_async(self, enabled, grace, on_ok, on_err):
        self.calls.append((("proximity", enabled, grace), on_ok, on_err))

    def notification_apps_async(self, on_ok, on_err=None):
        self.calls.append(("apps", on_ok, on_err))

    def set_notification_pinned_async(self, key, pinned, on_ok, on_err):
        self.calls.append((("pin", key, pinned), on_ok, on_err))

    # TaskRunner for the shared models: the blocking reads name themselves.
    def submit(self, operation, on_done=None, on_error=None, on_finished=None):
        # Like the real runner: on_finished follows either answer.
        def answered(callback):
            def deliver(value):
                if callback is not None:
                    callback(value)
                if on_finished is not None:
                    on_finished()
            return deliver

        try:
            value = operation()
        except _Read as read:
            self.calls.append((read.name, answered(on_done), answered(on_error)))
        except AssertionError:
            self.calls.append(("notifications", answered(on_done), answered(on_error)))
        else:  # answered at once (a stale card id)
            answered(on_done)(value)

    def notifications(self, limit):
        raise AssertionError("only called through submit")

    # the plugin parts' workers: nothing runs unless a scenario says so
    def task_runner(self, name, _workers=1):
        from tests.client_fakes import ManualRunner

        return self.runners.setdefault(name, ManualRunner())

    def contact_cards(self, offset, limit, query):
        raise _Read(("cards", offset, query))

    def contact(self, contact_id):
        if contact_id == "gone":
            from blueferry.client import ContactNotFoundError

            raise ContactNotFoundError("unknown contact")
        raise _Read(("card", contact_id))

    # List photos: answered at once from ``row_photos`` so the page's worker
    # step (read and decode) runs; ``None`` queues the read instead.
    row_photos: dict | None = None
    photo_reads: list | None = None

    def contact_card_photos(self, contact_ids):
        self.photo_reads = [*(self.photo_reads or []), list(contact_ids)]
        if self.row_photos is None:
            raise _Read(("photos", tuple(contact_ids)))
        return {key: value for key, value in self.row_photos.items() if key in contact_ids}

    def search(self, query, limit):
        raise _Read(("search", query))

    # the Messages tab's reads stay unanswered
    def list_threads_async(self, *_args, **_kwargs):
        pass

    def contact_photo_async(self, address, on_ok, on_err=None):
        self.calls.append((("photo", address), on_ok, on_err))

    def mark_thread_read_async(self, *_args, **_kwargs):
        pass

    def names(self):
        return [call[0] for call in self.calls]

    def take(self, name):
        names = self.names()
        assert name in names, (name, names)
        return self.calls.pop(names.index(name))

    def answer_status(self, values):
        """StatusChanged, and every status read answered with ``values``."""
        from blueferry.models import BackendStatus

        self.emit("status-invalidated")
        while "status" in self.names():
            self.take("status")[1](BackendStatus.from_dict(values))


class FakeSettings:
    opened: ClassVar[list] = []

    def __init__(self, _client, *, ui_state=None):
        from types import SimpleNamespace

        self.ui_state = ui_state
        self.listeners = []
        self.plugins = SimpleNamespace(add_listener=self.listeners.append)

    def open(self, _parent, category=""):
        self.opened.append(category)

    def close(self):
        pass


def _window(status=None, *, width=940, timer=None):
    from types import SimpleNamespace
    from unittest.mock import patch

    from blueferry.setup_client import ConfigurationState
    from blueferry.ui import window as window_module

    Adw, Gtk = window_module.Adw, window_module.Gtk

    Adw.init()
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    configuration = ConfigurationState.from_dict({"configured": True, "saved": True})
    client = FakeClient()
    FakeSettings.opened = []
    with (
        patch.object(window_module, "SetupClient",
                     lambda: SimpleNamespace(configuration=lambda: configuration)),
        patch.object(window_module, "SettingsDialog", FakeSettings),
    ):
        window = window_module.MainWindow(
            None, client, name_loader=lambda done: done("<b>Test</b> iPhone"),
            timer=timer, opener=client.opened.append, open_file=client.opened.append,
            files=lambda *_args: None,
        )
    window.set_default_size(width, 700)
    window.present()
    _settle()
    if status is not None:
        client.answer_status(status)
    return window, client


def _recording(factory):
    """A timer factory that remembers which callback each timer runs."""
    made = []

    def timer(callback):
        made.append((callback, factory(callback)))
        return made[-1][1]

    return timer, made


def _timer_for(made, callback):
    [timer] = [timer for owner, timer in made if owner == callback]
    return timer


def _settle():
    import time

    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(0.01)


def _descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from _descendants(child)
        child = child.get_next_sibling()


def _labels(widget):
    from gi.repository import Gtk

    return [w.get_label() for w in _descendants(widget)
            if isinstance(w, Gtk.Label) and w.get_mapped()]


def _rows(widget):
    from gi.repository import Adw

    return [w for w in _descendants(widget) if isinstance(w, Adw.ActionRow)]


def _exercise_layout():
    from blueferry.ui.window import Adw, Gtk

    window, _client = _window(CALLS_READY)
    assert [page.get_name() for page in window.stack.get_pages()] == [
        "messages", "contacts", "calls", "notifications", "photos"]
    assert [page.get_title() for page in window.stack.get_pages()] == [
        "Messages", "Contacts", "Calls", "Notifications", "Photos"]
    assert window.header.get_title_widget() is window.switcher
    assert not window.switcher_bar.get_reveal()
    assert window.stack.get_visible_child_name() == "messages"
    # The old iPhone dialog is gone; the card replaces it.
    assert window.lookup_action("phone-overview") is None
    assert window.lookup_action("phone") is not None
    card = window.phone_card
    assert card.name_label.get_label() == "<b>Test</b> iPhone"  # verbatim, no markup
    assert card.connection_label.get_label() == "Connected"
    assert not window._recovery.get_revealed()
    waiting = dict(daemon=True, phone_reconnect_state="waiting",
                   phone_reconnect_paused=True, phone_reconnect_next_in_sec=240)
    _client.answer_status(waiting)
    assert window._recovery.get_revealed()
    assert "4 min" in window._recovery.get_title()
    assert window._recovery.get_button_label() == "Reconnect"
    window._recovery.emit("button-clicked")
    window._recovery.emit("button-clicked")
    assert _client.names().count("reconnect") == 1
    _client.take("reconnect")[1]("started")
    _client.answer_status({**waiting, "bluez_unresponsive": True})
    assert not window._recovery.get_button_label()
    _client.answer_status({**CALLS_READY, "phone_reconnect_state": "connected"})
    assert not window._recovery.get_revealed()
    assert not window.calls.running.props.compact
    # At the default width one line would cut the labels short: now playing
    # has a line of its own under the name, status and buttons.
    assert card.get_orientation() == Gtk.Orientation.VERTICAL
    assert card.summary.get_orientation() == Gtk.Orientation.HORIZONTAL
    assert card.get_last_child() is card.media_box
    window.destroy()

    # Narrow: the switcher moves to the bottom and the card stacks its parts.
    window, _client = _window(CALLS_READY, width=420)
    assert window.switcher_bar.get_reveal()
    assert isinstance(window.header.get_title_widget(), Adw.WindowTitle)
    assert card is not window.phone_card
    assert window.phone_card.get_orientation() == Gtk.Orientation.VERTICAL
    assert window.extras_button.is_ancestor(window.phone_card.summary)
    assert window.phone_card.quick_settings.is_ancestor(window.phone_card.summary)
    assert window.calls.columns.get_orientation() == Gtk.Orientation.VERTICAL
    assert window.calls.running.props.compact
    window.messages._apply_threads([])
    assert window.messages._no_threads.get_parent() is window.messages._thread_list
    assert window.messages.split_view.get_collapsed()
    window.destroy()


def _exercise_card():
    window, client = _window()
    card = window.phone_card
    # Without phone calls: the hint names the setting instead of values.
    client.answer_status({"daemon": True, "map": False})
    assert card.connection_label.get_label() == "Not connected"
    assert not card.status_chips.get_visible() and card.status_hint.get_visible()
    assert "Settings \u203a Calls & Audio" in card.status_hint.get_label()
    assert card.media_hint.get_visible() and not card.media_title.get_visible()
    assert "Show and control what the iPhone is playing" in card.media_hint.get_label()
    assert "media" not in client.names(), "media control is off: nothing is read"

    client.status_values = {
        **CALLS_READY, "media_control_enabled": True,
        "phone_battery_level": 57, "phone_battery_source": "ble",
        "phone_signal_strength": 80, "phone_network_name": "<i>Sunrise</i>",
        "phone_network_status": "roaming",
    }
    client.emit("status-invalidated")
    before = client.names().count("status")
    client.emit("status-invalidated")  # the card coalesces it into its read
    # One more read, the Messages tab's own; the card waits for its first.
    assert client.names().count("status") == before + 1 and card._status_read.pending
    client.answer_status(client.status_values)
    assert card.status_chips.get_visible() and not card.status_hint.get_visible()
    assert [label for label in _labels(card.status_chips)] == [
        "57 %", "80 %", "<i>Sunrise</i> (roaming)"]
    assert "Battery 57 %" in card.status_chips.get_tooltip_text()
    assert card.media_hint.get_label() == "Waiting for the iPhone's media service."
    client.take("media")[1]({
        "available": True, "player": {"state": "playing"},
        "track": {"title": "<b>Song</b>", "artist": "A & B"},
        "supported_commands": ["pause", "next"],
    })
    assert card.media_title.get_visible()
    assert card.media_title.get_label() == "<b>Song</b> — A & B"
    buttons = card.media_buttons
    assert [buttons[n].get_sensitive() for n in ("previous", "toggle", "next")] == [
        False, True, True]
    assert buttons["toggle"].get_icon_name() == "media-playback-pause-symbolic"
    assert card.media_icon.get_visible() and not card.media_cover.get_visible()

    # AVRCP cover art replaces the generic icon, decoded off the GTK thread.
    import tempfile

    from gi.repository import GdkPixbuf

    cover_dir = tempfile.TemporaryDirectory()
    cover = Path(cover_dir.name) / "cover-abc-1000001.jpg"
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 200, 200)
    pixbuf.fill(0xC0392BFF)
    pixbuf.savev(str(cover), "jpeg", [], [])
    card._media_loaded({
        "available": True, "player": {"state": "playing"},
        "track": {"title": "Song"}, "supported_commands": ["pause"],
        "cover": str(cover),
    })
    for _ in range(200):
        _settle()
        if card.media_cover.get_visible():
            break
    assert card.media_cover.get_visible() and not card.media_icon.get_visible()
    assert card.media_cover.get_paintable() is not None
    assert card.media_cover.get_pixel_size() == 48
    # The next track without a cover shows the icon again.
    card._media_loaded({
        "available": True, "player": {"state": "playing"},
        "track": {"title": "Other"}, "supported_commands": ["pause"],
    })
    assert card.media_icon.get_visible() and not card.media_cover.get_visible()
    # A cover that is gone (session ended) never shows a broken image.
    card._media_loaded({
        "available": True, "player": {"state": "playing"},
        "track": {"title": "Other"}, "supported_commands": ["pause"],
        "cover": str(cover.with_name("cover-gone-1.jpg")),
    })
    for _ in range(50):
        _settle()
    assert card.media_icon.get_visible() and not card.media_cover.get_visible()
    cover_dir.cleanup()
    # A refused command says why and reads the player again.
    toasts = []
    window.toast = toasts.append
    card._toast = toasts.append
    buttons["next"].emit("clicked")
    client.take(("media-command", "next"))[2]("Not supported")
    assert toasts == ["Not supported"] and "media" in client.names()
    client.take("media")

    # A hidden window reads nothing and forgets the track.
    window.set_visible(False)
    _settle()
    client.emit("status-invalidated")
    client.emit("now-playing-changed")
    assert "media" not in client.names() and not card._status_read.pending
    assert not card.media_title.get_visible()
    window.present()
    _settle()
    assert card._status_read.pending
    window.destroy()


def _exercise_dial_pad():
    from tests.client_fakes import ManualRunner

    runner = ManualRunner()
    window, client = _window({"daemon": True, "map": True}, timer=runner.timer)
    calls = window.calls
    window.show_tab("calls")
    _settle()
    # Calls are off: the banner says where to turn them on, the pad is grey.
    assert calls.hint_banner.get_revealed()
    assert "Enable phone calls through this computer" in calls.hint_banner.get_title()
    assert not calls.pad.get_sensitive() and not calls.call_button.get_sensitive()
    calls.hint_banner.emit("button-clicked")
    assert FakeSettings.opened == ["calls"]

    client.answer_status({**CALLS_READY, "calls_state": "connecting"})
    assert calls.pad.get_sensitive() and "online" in calls.hint_banner.get_title()
    client.answer_status(CALLS_READY)
    assert not calls.hint_banner.get_revealed()
    for key in ("0", "7", "9", "#"):
        calls.keys[key].emit("clicked")
    assert calls.entry.get_text() == "079#"
    assert runner.timers[0].delay is None, "the pad does not search contacts"
    calls.delete_button.emit("clicked")
    assert calls.entry.get_text() == "079"
    # A long press: on 0 it enters "+", on Delete it clears the field.
    from blueferry.ui.calls import Gtk

    calls._long_press(Gtk.GestureLongPress(), "+")
    assert calls.entry.get_text() == "079+"
    calls._long_press(Gtk.GestureLongPress(), "")
    assert calls.entry.get_text() == ""
    calls.append_key("0")
    calls.append_key("7")
    calls.append_key("9")
    assert calls.call_button.get_sensitive()

    # Typed letters search the contacts; numbers are offered as stored.
    calls.entry.set_text("Kim")
    runner.fire_timers()
    _call, found, _failed = client.take(("contacts", "Kim"))
    found([("Pat US", "+15550100123"), ("Kim AU", "0491570156"), ("Mail", "kim@example.org")])
    rows = _rows(calls.suggestions)
    assert [(row.get_title(), row.get_subtitle()) for row in rows] == [
        ("Pat US", "+15550100123"), ("Kim AU", "0491570156")]
    calls.suggestions.emit("row-activated", rows[1])
    assert calls.entry.get_text() == "0491570156"
    assert not calls.suggestions.get_visible()
    assert not any(t.active for t in runner.timers), "choosing does not search again"

    # Calling goes through the confirmation dialog, which dials on Call.
    calls.call_button.emit("clicked")
    client.answer_status(CALLS_READY)
    _settle()
    dialog = window._dial_dialog
    assert dialog is not None and "0491570156" in dialog.get_body()
    dialog.emit("response", "call")
    assert ("dial", "0491570156") in client.names()
    # Pressing Enter in the field asks too.
    calls.entry.emit("activate")
    client.answer_status(CALLS_READY)
    _settle()
    assert window._dial_dialog is not None
    window._dial_dialog.force_close()

    # Typed text is kept as it is, like in Qt: spacing is fine, but an
    # extension or a service code is refused by the dialog, never shortened
    # into another number.
    calls.entry.set_text("+41 79 000 00 01")
    assert calls.entry.get_text() == "+41 79 000 00 01"
    calls.call_button.emit("clicked")
    client.answer_status(CALLS_READY)
    _settle()
    assert "+41790000001" in window._dial_dialog.get_body()
    window._dial_dialog.force_close()
    for text in ("+1 555 123 4567 ext 89", "**21*15551234567#"):
        calls.entry.set_text(text)
        assert calls.call_button.get_sensitive()
        calls.call_button.emit("clicked")
        _settle()
        dialog = window._dial_dialog
        assert dialog is not None and dialog.get_heading() == "Can't Call This Number"
        assert calls.entry.get_text() == text
        dialog.force_close()
    assert not [name for name in client.names() if name[0] == "dial" and name[1] != "0491570156"]
    window.destroy()


def _exercise_running_calls():
    from blueferry.models import CallsSnapshot
    from tests.client_fakes import ManualRunner

    runner = ManualRunner()
    now = [1_000_000.0]
    window, client = _window(timer=runner.timer)
    running = window.calls.running
    running._clock = lambda: now[0]
    # Calls off: ListCalls is not even asked.
    client.answer_status({"daemon": True, "map": True})
    assert "list-calls" not in client.names() and not running.get_visible()
    # Read while the window is shown, whichever tab is visible.
    client.answer_status(CALLS_READY)
    from datetime import datetime, timezone
    started = datetime.fromtimestamp(now[0] - 65, timezone.utc).isoformat()
    ringing = {"call_id": "voicecall01", "state": "incoming", "number": "+41790000001",
               "contact_name": "<b>Kim</b>", "first_seen": started}
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [ringing]}))
    assert running.get_visible()
    [(row, _call, avatar, buttons)] = running.rows
    assert (row.get_title(), row.get_subtitle()) == ("<b>Kim</b>", "Incoming call…")
    assert [b.get_tooltip_text() for b in buttons] == ["Answer", "Decline"]
    captions = [button.get_child().get_last_child() for button in buttons]
    assert [caption.get_label() for caption in captions] == ["Answer", "Decline"]
    running.props.compact = True
    assert not any(caption.get_visible() for caption in captions)
    running.props.compact = False
    assert all(caption.get_visible() for caption in captions)
    assert avatar.get_text() == "<b>Kim</b>"
    assert running.sound.row.get_parent() is running  # the sound switch under the calls
    buttons[0].emit("clicked")
    assert not buttons[1].get_sensitive(), "no second action while one runs"
    buttons[1].emit("clicked")
    assert ("hangup", "voicecall01") not in client.names()
    client.take(("answer", "voicecall01"))[1](None)
    # Answered: the call ticks while the Calls tab is visible.
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        {**ringing, "state": "active"}]}))
    [(row, _call, _avatar, buttons)] = running.rows
    assert row.get_subtitle() == "1:05"
    assert [b.get_tooltip_text() for b in buttons] == ["Hold", "Hang Up"]
    ticker = running._ticker
    assert not ticker.active, "the duration ticks only on the visible Calls tab"
    window.show_tab("calls")
    _settle()
    assert ticker.active and ticker.delay == 1000
    now[0] += 10
    ticker.fire()
    assert row.get_subtitle() == "1:15" and ticker.active
    buttons[0].emit("clicked")
    client.take("swap")[2]("Not supported")
    assert "list-calls" in client.names()
    client.take("list-calls")[2]("Timed out")
    # A failed ListCalls: no stale call, and the pad says calls are unavailable.
    assert not running.get_visible() and not ticker.active
    assert running.state == "unavailable"
    assert "oFono" in window.calls.hint_banner.get_title()
    # CallsChanged reads again; a hidden window does not.
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        {**ringing, "state": "held"}]}))
    assert running.rows[0][0].get_subtitle() == "On hold"
    assert running.rows[0][3][0].get_tooltip_text() == "Resume"
    running.rows[0][3][1].emit("clicked")
    client.take(("hangup", "voicecall01"))[1](None)
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": []}))
    assert not running.get_visible() and running.rows == []
    window.set_visible(False)
    _settle()
    client.emit("calls-changed")
    assert "list-calls" not in client.names()
    window.destroy()


def _exercise_call_tones():
    from blueferry.models import CallsSnapshot

    window, client = _window()
    running = window.calls.running
    client.answer_status(CALLS_READY)
    window.show_tab("calls")
    ringing = {"call_id": "voicecall01", "state": "incoming", "number": "+41790000001"}
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [ringing]}))
    assert running.tones is None, "keypad tones only for the active call"
    active = {**ringing, "state": "active"}
    held = {"call_id": "voicecall02", "state": "held", "number": "+41790000002"}
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        held, active]}))
    tones, send = running.tones, running.tones_button
    assert tones is not None and tones.get_parent() is running
    assert tones.get_title() == "Keypad tones (0-9 * #)"
    assert send.get_tooltip_text() == "Send Tones" and not send.get_sensitive()
    assert running.rows[1][0].get_index() + 1 == tones.get_index(), "under the active call"
    tones.set_text("1a2*#b ")
    assert tones.get_text() == "12*#" and send.get_sensitive()
    tones.set_text("1" * 50)
    assert tones.get_text() == "1" * 32
    tones.set_text("12*#")
    # A new ListCalls read rebuilds the rows; the typed tones stay.
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        held, active]}))
    assert running.tones is not tones and running.tones.get_text() == "12*#"
    tones, send = running.tones, running.tones_button
    send.emit("clicked")
    assert tones.get_text() == "" and not send.get_sensitive()
    assert running.rows[0][3][0].get_sensitive(), "tones do not block the call buttons"
    tones.set_text("9")
    assert send.get_sensitive(), "tones queue up behind a running send"
    tones.emit("entry-activated")
    assert ("tones", "voicecall01", "9") not in client.names(), "one request at a time"
    toasts = []
    window._toasts.add_toast = toasts.append
    client.take(("tones", "voicecall01", "12*#"))[2]("<b>No</b> call")
    assert [(t.get_title(), t.get_use_markup()) for t in toasts] == [("<b>No</b> call", False)]
    assert ("tones", "voicecall01", "9") not in client.names(), "dropped after a failure"
    tones.set_text("9")
    tones.emit("entry-activated")
    client.take(("tones", "voicecall01", "9"))[1](None)
    assert running.tones_sent.get_visible() and running.tones_sent.get_title() == "Sent: 9"
    # The call ends: no tone row, and the next call starts with an empty field.
    while "list-calls" in client.names():
        client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
            held, active]}))
    running.tones.set_text("5")
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [held]}))
    assert running.tones is None
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [active]}))
    assert running.tones.get_text() == ""
    window.destroy()


def _exercise_call_audio():
    from blueferry.models import CallsSnapshot

    window, client = _window()
    running = window.calls.running
    client.answer_status(CALLS_READY)
    active = {"call_id": "voicecall01", "state": "active", "number": "+41790000001"}
    # An older daemon: no device rows.
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [active]}))
    speaker = running.audio_rows["output"]
    assert speaker.row.get_parent() is None and "audio-devices" not in client.names()

    audio = {"state": "waiting"}
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": audio,
    }))
    assert speaker.row.get_parent() is running
    assert running.audio_hint.get_visible()
    assert running.audio_hint.get_title() == "Waiting for the call audio…"
    assert speaker.row.get_subtitle() == "In use: Not connected yet"
    client.take("audio-devices")[1]({
        "outputs": [{"name": "alsa_output.a50", "description": "A50 Chat", "default": False}],
        "inputs": [],
    })
    assert speaker.values == ["", "alsa_output.a50"]

    parent_changes = []
    speaker.row.connect("notify::parent", lambda *_: parent_changes.append(True))
    ready = {"state": "ready", "output": {"stream": True, "description": "Built-in Audio"},
             "input": {"stream": True, "description": "Webcam"}}
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": ready,
    }))
    client.take("audio-devices")  # the call's audio changed: lists read again
    assert not parent_changes, "refresh must keep the open dropdown attached"
    assert speaker.row.get_subtitle() == "In use: Built-in Audio"
    assert not running.audio_hint.get_visible()
    assert speaker.row.get_tooltip_text() == "Applies to this call only."

    speaker.row.set_selected(1)
    assert not speaker.row.get_sensitive(), "busy while the call switches"
    client.take(("call-audio", "output", "alsa_output.a50"))[1](None)
    assert speaker.row.get_sensitive()
    moved = {**ready, "output": {"stream": True, "description": "A50 Chat",
                                 "selected": "alsa_output.a50", "origin": "call"}}
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": moved,
    }))
    assert speaker.row.get_selected() == 1
    assert speaker.row.get_subtitle() == "In use: A50 Chat"
    # The call ends: the rows go with it.
    client.take("audio-devices")
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [], "audio": {"state": "idle"},
    }))
    assert speaker.row.get_parent() is None and running.audio is None


def _exercise_keypad_tones():
    from gi.repository import Gdk

    from blueferry.models import CallsSnapshot

    window, client = _window()
    calls, running = window.calls, window.calls.running
    client.answer_status(CALLS_READY)
    window.show_tab("calls")
    _settle()
    # No call: the pad dials.
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": []}))
    calls.keys["1"].emit("clicked")
    assert calls.entry.get_text() == "1"
    calls.entry.set_text("")
    calls.entry.grab_focus()
    active = {"call_id": "voicecall01", "state": "active", "number": "+41790000001"}
    held = {"call_id": "voicecall02", "state": "held", "number": "+41790000002"}
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        held, active]}))
    focus = window.get_focus()
    assert focus is None or not focus.is_ancestor(calls.entry), "empty field kept the focus"
    # During the call: each click is a tone for the active call, in order.
    for key in ("1", "2", "#"):
        calls.keys[key].emit("clicked")
    assert calls.entry.get_text() == ""
    client.take(("tones", "voicecall01", "1"))[1](None)
    client.take(("tones", "voicecall01", "2#"))[1](None)
    assert running.tones_sent.get_title() == "Sent: 1 2 #"
    # A long press on 0 is just 0 during a call, never "+".
    gesture = calls.keys["0"].observe_controllers()
    long_press = next(c for c in gesture if c.__class__.__name__ == "GestureLongPress")
    long_press.emit("pressed", 0.0, 0.0)
    client.take(("tones", "voicecall01", "0"))[1](None)
    assert calls.entry.get_text() == ""
    # The keyboard, number pad included, outside text fields.
    assert calls.tone_key(Gdk.KEY_KP_5)
    client.take(("tones", "voicecall01", "5"))[1](None)
    assert not calls.tone_key(Gdk.KEY_7, int(Gdk.ModifierType.CONTROL_MASK))
    assert not calls.tone_key(Gdk.KEY_a)
    calls.entry.grab_focus()
    assert not calls.tone_key(Gdk.KEY_7), "the number field keeps its keys"
    running.tones.grab_focus()
    assert not calls.tone_key(Gdk.KEY_7), "the tone field keeps its keys"
    assert ("tones", "voicecall01", "7") not in client.names()
    window.destroy()


def _exercise_call_mute():
    from blueferry.models import CallsSnapshot

    window, client = _window()
    running = window.calls.running
    toasts = []
    running._toast = toasts.append
    client.answer_status(CALLS_READY)
    active = {"call_id": "voicecall01", "state": "active", "number": "+41790000001"}
    ready = {"state": "ready", "output": {"stream": True, "description": "Speaker"},
             "input": {"stream": True, "description": "Webcam"}}
    # A daemon without call mute: no button.
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": ready,
    }))
    client.take("audio-devices")
    button = running.mute_button
    assert running.mute_row.get_parent() is running and not running.mute_row.get_visible()

    # Mute is offered only once the call microphone stream exists.
    waiting = {"state": "waiting", "muted": False, "input": {"stream": True}}
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": waiting,
    }))
    client.take("audio-devices")
    assert not running.mute_row.get_visible()

    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": {**ready, "muted": False},
    }))
    client.take("audio-devices")
    assert running.mute_row.get_visible()
    assert button.get_tooltip_text() == "Mute" and not button.get_active()
    assert running.mute_row.get_title() == "Mutes this computer's microphone for this call only."
    # The call audio went away meanwhile: NotReady, a toast, the state back.
    button.set_active(True)
    client.take(("mute", True))[2]("No call is in progress")
    assert toasts == ["No call is in progress"] and not button.get_active()
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": {**ready, "muted": False},
    }))
    toasts.clear()

    button.set_active(True)
    assert not running.mute_row.get_sensitive(), "busy while the mute is applied"
    assert button.get_tooltip_text() == "Unmute", "the press shows at once"
    stale = CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": {**ready, "muted": False},
    })
    client.emit("calls-changed")
    client.take("list-calls")[1](stale)
    assert button.get_active()
    client.emit("calls-changed")
    client.take(("mute", True))[1](None)
    client.take("list-calls")[1](stale)
    assert button.get_active()
    assert running.mute_row.get_sensitive()
    running._render_audio()  # e.g. the device lists arrive before ListCalls
    assert button.get_active(), "optimistic until the next ListCalls read"
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": {**ready, "muted": True},
    }))
    client.take("audio-devices")
    assert button.get_active() and button.get_tooltip_text() == "Unmute"
    assert running.mute_row.get_title() == "Your microphone is muted for this call."
    assert ("mute", True) not in client.names(), "showing the state sends nothing"

    # A refused unmute: the toast, and the button shows the reported state again.
    button.set_active(False)
    client.take(("mute", False))[2]("No call microphone")
    assert toasts == ["No call microphone"]
    assert button.get_active() and running.mute_row.get_sensitive()
    assert ("mute", True) not in client.names()
    client.take("list-calls")[1](CallsSnapshot.from_dict({
        "state": "ready", "calls": [active], "audio": {**ready, "muted": True},
    }))
    # The call ends: the row goes with it.
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": []}))
    assert running.mute_row.get_parent() is None
    window.destroy()


def _exercise_decline_message():
    from blueferry.models import CallsSnapshot

    window, client = _window()
    running = window.calls.running
    toasts = []
    running._toast = toasts.append
    ringing = {"call_id": "voicecall01", "state": "incoming", "number": "+41790000001"}
    # Calls on, but a daemon without DeclineWithMessage: Answer and Decline only.
    client.answer_status(CALLS_READY)
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [ringing]}))
    assert [b.get_tooltip_text() for b in running.rows[0][3]] == ["Answer", "Decline"]
    assert running.decline_menus == {}

    client.answer_status({**CALLS_READY, "calls_quick_replies": ["<b>Busy</b>", "Later"]})
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [ringing]}))
    buttons = running.rows[0][3]
    assert [b.get_tooltip_text() for b in buttons] == [
        "Answer", "Decline with message", "Decline",
    ]
    menu = running.decline_menus["voicecall01"]
    assert [row.get_title() for row in menu.reply_rows] == ["<b>Busy</b>", "Later"]
    assert all(row.get_use_markup() is False for row in menu.reply_rows)
    assert menu.custom.get_title() == "Message to the caller"
    menu.custom.set_text("z" * 1001)
    assert menu.custom.get_text() == "z" * 1000
    menu.custom.set_text("")
    # A saved reply declines and sends it.
    menu.reply_rows[0].emit("activated")
    assert not buttons[0].get_sensitive() and not buttons[1].get_sensitive()
    client.take(("decline-message", "voicecall01", "<b>Busy</b>"))[1](None)
    assert toasts == ["Call declined and message sent."]
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [ringing]}))

    # An own text: empty is refused, typing survives a re-render.
    menu = running.decline_menus["voicecall01"]
    assert not menu.send_button.get_sensitive()
    menu.send_custom()
    assert menu.error.get_visible() and menu.error.get_label() == "Type a message first."
    assert not any(isinstance(n, tuple) and n[0] == "decline-message" for n in client.names())
    menu.custom.set_text("On a train ")
    assert menu.send_button.get_sensitive() and not menu.error.get_visible()
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [ringing]}))
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        {**ringing, "contact_name": "Alice"}]}))
    assert running.rows[0][0].get_title() == "Alice"
    assert menu is running.decline_menus["voicecall01"]
    assert menu.custom.get_text() == "On a train "
    menu.custom.emit("entry-activated")
    # Declined, but the message failed: the daemon's text is shown.
    client.take(("decline-message", "voicecall01", "On a train"))[2](
        "The call was declined, but the message could not be sent")
    assert toasts[-1] == "The call was declined, but the message could not be sent"
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        {**ringing, "state": "active"}]}))
    assert running.decline_menus == {} and running._reply_drafts == {}
    # Two ringing calls: each menu keeps its own draft.
    second = {**ringing, "call_id": "voicecall02", "state": "waiting",
              "number": "+41790000002"}
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        ringing, second]}))
    running.decline_menus["voicecall02"].custom.set_text("Second")
    running.decline_menus["voicecall01"].custom.set_text("First")
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        ringing, second]}))
    assert running.decline_menus["voicecall01"].custom.get_text() == "First"
    assert running.decline_menus["voicecall02"].custom.get_text() == "Second"
    assert running._reply_drafts == {"voicecall01": "First", "voicecall02": "Second"}
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [second]}))
    assert running._reply_drafts == {"voicecall02": "Second"}
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": []}))
    assert running._reply_drafts == {}
    # No saved replies: only the own text.
    client.answer_status({**CALLS_READY, "calls_quick_replies": []})
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        {**ringing, "call_id": "voicecall02"}]}))
    menu = running.decline_menus["voicecall02"]
    assert menu.reply_rows == [] and menu.custom.get_text() == ""
    # A caller without a number cannot get a message.
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": [
        {**ringing, "number": ""}]}))
    assert running.decline_menus == {}
    window.destroy()


def _exercise_quick_settings():
    window, client = _window()
    card = window.phone_card
    assert card.quick_settings.get_tooltip_text() == "Quick Settings"
    sound, lock = card.sound.row, card.away_lock.row
    # An older daemon: both switches greyed out, the reason underneath.
    client.answer_status({"daemon": True, "map": True})
    assert not sound.get_sensitive() and not lock.get_sensitive()
    assert "Update the BlueFerry backend" in lock.get_subtitle()
    client.answer_status({
        "daemon": True, "map": True, "phone_audio_route": "phone",
        "proximity_lock": "present",
        "proximity_lock_enabled": False, "proximity_lock_grace_sec": 30,
    })
    assert lock.get_sensitive() and not lock.get_active() and lock.get_subtitle() == ""
    lock.set_active(True)
    assert not lock.get_sensitive()
    client.take(("proximity", True, 30))[1]({})
    assert lock.get_active() and lock.get_sensitive()
    assert sound.get_sensitive() and not sound.get_active()
    assert sound.get_subtitle() == "iPhone sound plays on the iPhone."
    toasts = []
    card.sound._toast = toasts.append
    sound.set_active(True)
    assert not sound.get_sensitive()
    client.take(("route", "pc"))[2]("Bluetooth audio is not connected")
    assert not sound.get_active() and sound.get_sensitive()  # the daemon's report again
    assert toasts == ["Bluetooth audio is not connected"]
    # The popover opens from the card.
    card.quick_settings.popup()
    _settle()
    assert card.quick_settings.get_popover().get_visible()
    card.quick_settings.popdown()
    window.destroy()


def _entries():
    from blueferry.models import CallHistoryEntry

    return [
        CallHistoryEntry("missed", "2026-10-06T14:36:00", "+41790000001", "<b>Anna</b>"),
        CallHistoryEntry("missed", "2026-10-06T14:30:00", "+41790000001", "<b>Anna</b>"),
        CallHistoryEntry("outgoing", "2026-10-05T09:00:00", "+41790000002", None),
    ]


def _exercise_recent_calls():
    window, client = _window(CALLS_READY)
    calls = window.calls
    # Off: the tab says so, links the setting and reads nothing.
    window.show_tab("calls")
    _settle()
    assert calls.recent_stack.get_visible_child_name() == "off"
    assert "recent calls\u201d in Settings \u203a Calls" in calls.recent_off.get_description()
    assert not any(isinstance(n, tuple) and n[0] == "calls" for n in client.names())

    window.show_tab("messages")
    _settle()
    client.answer_status({**CALLS_READY, "call_history_enabled": True})
    assert ("calls", 200) not in client.names(), "nothing is read while the tab is hidden"
    window.show_tab("calls")
    _settle()
    assert calls.recent_placeholder.get_title() == "Loading…"
    client.emit("call-history-changed")  # coalesced into one more read
    client.take(("calls", 200))[1](_entries())
    client.take(("calls", 200))[1](_entries())
    assert calls.recent_stack.get_visible_child_name() == "list"
    rows = _rows(calls.recent_list)
    assert [(row.get_title(), row.get_subtitle()) for row in rows] == [
        ("<b>Anna</b> (2)", "Missed · +41790000001"), ("+41790000002", "Outgoing")]
    # Another StatusChanged with the same opt-in neither reads nor rebuilds.
    client.answer_status({**CALLS_READY, "call_history_enabled": True, "phone_battery_level": 9})
    assert ("calls", 200) not in client.names()
    assert _rows(calls.recent_list)[0] is rows[0]

    # Readiness from a ListCalls answer: the call-back buttons follow it,
    # and an answer that changes nothing does not rebuild the rows.
    from blueferry.models import CallsSnapshot

    def call_back_sensitive():
        return [b.get_sensitive() for b in _descendants(calls.recent_list)
                if isinstance(b, type(calls.call_button)) and b.get_tooltip_text() in (
                    "Call back", "Calls are not ready.")]

    while "list-calls" in client.names():
        client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": []}))
    rows = _rows(calls.recent_list)
    assert all(call_back_sensitive())
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": []}))
    assert _rows(calls.recent_list)[0] is rows[0]
    client.emit("calls-changed")
    client.take("list-calls")[2]("Timed out")
    assert calls.hint_banner.get_revealed() and not calls.call_button.get_sensitive()
    assert call_back_sensitive() and not any(call_back_sensitive())
    client.emit("calls-changed")
    client.take("list-calls")[1](CallsSnapshot.from_dict({"state": "ready", "calls": []}))
    assert all(call_back_sensitive())
    assert rows[0].has_css_class("error")
    calls._calls_loaded(_entries()[-1:])
    calls.missed_filter.set_active(True)
    assert calls.show_all.get_visible()
    calls.show_all.emit("clicked")
    assert calls.all_filter.get_active() and len(_rows(calls.recent_list)) == 1
    calls._calls_loaded(_entries())
    calls.missed_filter.set_active(True)
    assert [row.get_title() for row in _rows(calls.recent_list)] == ["<b>Anna</b> (2)"]

    # Call back asks first; Message opens New Message for the number.
    buttons = {b.get_tooltip_text(): b for b in _descendants(_rows(calls.recent_list)[0])
               if hasattr(b, "get_icon_name") and b.get_tooltip_text()}
    buttons["Call back"].emit("clicked")
    client.answer_status({**CALLS_READY, "call_history_enabled": True})
    _settle()
    assert "+41790000001" in window._dial_dialog.get_body()
    window._dial_dialog.force_close()
    buttons["Send a message"].emit("clicked")
    _settle()
    assert window.stack.get_visible_child_name() == "messages"
    assert window.messages._new_recipient.get_text() == "+41790000001"
    window.messages._new_message_dialog.force_close()

    # Refresh from iPhone syncs, then reads the list again.
    window.show_tab("calls")
    _settle()
    while ("calls", 200) in client.names():  # stale reads are ignored
        client.take(("calls", 200))[1](_entries())
    assert len(_rows(calls.recent_list)) == 1
    calls.sync_button.emit("clicked")
    assert not calls.sync_button.get_sensitive()
    client.take("sync")[1](2)
    client.take(("calls", 200))[2]("Timed out")
    assert calls.recent_placeholder.get_title() == "Call history is unavailable"
    assert calls.recent_placeholder.get_description() == "Timed out"
    # Leaving the tab forgets the list; a late reply is ignored.
    client.emit("call-history-changed")
    window.show_tab("messages")
    _settle()
    client.take(("calls", 200))[1](_entries())
    assert calls._calls == [] and calls.recent_placeholder.get_title() == "Loading…"
    window.destroy()


NOTIFICATIONS_ON = {
    "daemon": True, "map": True, "notification_history_enabled": True,
    "storage_state": "ready",
}


def _exercise_notifications():
    from tests.client_fakes import ManualRunner

    runner = ManualRunner()
    window, client = _window({"daemon": True, "map": True}, timer=runner.timer)
    page = window.notifications
    timer = page.history._timer
    assert "notifications" not in client.names(), "hidden tab: nothing is read"
    window.show_tab("notifications")
    _settle()
    # Off: nothing is read; why, and the way to the setting.
    assert "notifications" not in client.names()
    assert page.stack.get_visible_child_name() == "placeholder"
    assert page.placeholder.get_title() == "Notification List Is Off"
    assert "Keep recent iPhone notifications" in page.placeholder.get_description()
    assert page.settings_button.get_visible() and not page.refresh_button.get_sensitive()
    page.settings_button.emit("clicked")
    assert FakeSettings.opened == ["notifications"]

    client.answer_status(NOTIFICATIONS_ON)
    client.take("notifications")[1]({"enabled": True, "content": False, "notifications": [
        {"app_name": "<b>Chat</b>", "title": "Kim", "subtitle": "Group", "body": "",
         "time": "2026-10-26T10:00:00+00:00"},
    ]})
    assert page.stack.get_visible_child_name() == "list"
    [row] = _rows(page.list)
    # Content off: app name and time only, even if a reply carried text.
    assert (row.get_title(), row.get_subtitle()) == ("<b>Chat</b>", "")
    assert page.content_banner.get_revealed()
    assert "Show message content in popups" in page.content_banner.get_title()
    # NotificationsChanged reloads once, after a short delay.
    starts = timer.starts
    client.emit("notifications-changed")
    client.emit("notifications-changed")
    assert timer.active and timer.starts == starts + 2
    assert "notifications" not in client.names()
    timer.fire()
    client.take("notifications")[2]("Access denied")
    assert page.placeholder.get_title() == "Notifications Are Unavailable"
    assert page.placeholder.get_description() == "Access denied"
    # Another tab: forgotten, the pending reload cancelled, nothing re-armed.
    client.emit("notifications-changed")
    assert timer.active
    window.show_tab("calls")
    _settle()
    assert not timer.active and page.history.rows == []
    client.emit("notifications-changed")
    assert not timer.active
    # Back on the tab of a hidden window: still nothing.
    window.set_visible(False)
    window.show_tab("notifications")
    _settle()
    assert "notifications" not in client.names()
    window.present()
    _settle()
    assert "notifications" in client.names()
    window.destroy()


def _exercise_close():
    # With the real GLib timer: closing the window removes the armed source.
    from blueferry.ui.util import glib_timer

    factory, made = _recording(glib_timer)
    window, client = _window(NOTIFICATIONS_ON, timer=factory)
    window.show_tab("notifications")
    _settle()
    client.take("notifications")[1]({"enabled": True, "content": True, "notifications": []})
    client.emit("notifications-changed")
    timer = _timer_for(made, window.notifications.history.refresh)
    assert timer.active
    window.close()
    _settle()
    assert not timer.active
    client.emit("notifications-changed")
    client.emit("status-invalidated")
    assert not timer.active and not window.phone_card._status_read.pending


def _exercise_volume():
    window, client = _window()
    card = window.phone_card
    down, up, level = card.volume_buttons["down"], card.volume_buttons["up"], card.volume_level
    # Media control off: neither the buttons nor the level.
    assert not down.get_visible() and not up.get_visible() and not level.get_visible()
    client.answer_status({**CALLS_READY, "media_control_enabled": True})
    assert not up.get_visible(), "waiting for the media service"
    client.take("media")[1]({
        "available": True, "player": {"state": "playing", "volume": 0.4},
        "track": {"title": "Song"}, "supported_commands": ["pause", "volume-up"],
    })
    assert down.get_visible() and up.get_visible()
    assert level.get_visible() and level.get_label() == "Volume 40%"
    assert up.get_sensitive() and not down.get_sensitive()
    assert up.get_tooltip_text() == "Turn the iPhone volume up"
    assert down.get_tooltip_text() == (
        "The current iPhone player does not offer volume control")
    # Keep the controls together and the setup hint in Quick Settings.
    order = []
    child = card.media_box.get_first_child()
    while child is not None:
        order.append(child)
        child = child.get_next_sibling()
    assert order.index(card.media_buttons["next"]) < order.index(down) < order.index(
        level) < order.index(up)
    assert card.media_hint.is_ancestor(card.quick_settings.get_popover())
    up.emit("clicked")
    client.take(("media-command", "volume-up"))[1](None)
    down.emit("clicked")  # not offered: nothing is sent
    assert ("media-command", "volume-down") not in client.names()
    # A refused step says why and reads the player again.
    toasts = []
    card._toast = toasts.append
    up.emit("clicked")
    client.take(("media-command", "volume-up"))[2]("Not ready")
    assert toasts == ["Not ready"]
    # Commands not known yet: both offered; no level reported: no label.
    client.take("media")[1]({
        "available": True, "player": {"state": "paused"}, "track": {"title": "Song"},
        "supported_commands_known": False,
    })
    assert up.get_sensitive() and down.get_sensitive() and not level.get_visible()
    down.emit("clicked")
    client.take(("media-command", "volume-down"))
    # The media service went away: hidden again.
    client.emit("now-playing-changed")
    client.take("media")[1]({"available": False})
    assert not up.get_visible() and not down.get_visible() and not level.get_visible()
    window.destroy()


def _pin_records(*, removed=True):
    return [
        {"key": "k1", "id": 1, "app_id": "com.example.Mail", "app_name": "Mail",
         "title": "Invoice", "time": "2026-10-26T09:00:00+00:00",
         "pinned": True, "removed": removed, "actionable": False},
        {"key": "k2", "id": 2, "app_id": "com.example.Chat", "app_name": "<b>Chat</b>",
         "title": "Kim", "time": "2026-10-26T10:00:00+00:00",
         "pinned": False, "removed": False, "actionable": True},
        {"app_name": "Old", "time": "2026-10-26T08:00:00+00:00"},  # an older daemon
    ]


def _pin_buttons(row):
    from gi.repository import Gtk

    return [w for w in _descendants(row)
            if isinstance(w, Gtk.Button) and w.get_icon_name() == "view-pin-symbolic"]


def _exercise_pins():
    from blueferry import notification_pin_view as pins
    from tests.client_fakes import ManualRunner

    runner = ManualRunner()
    status = {
        **NOTIFICATIONS_ON, "notification_muted_app_count": 1,
        "notification_content_shown": True,
    }
    factory, made = _recording(runner.timer)
    window, client = _window(status, timer=factory)
    page = window.notifications
    timer = _timer_for(made, page.history.refresh)
    toasts = []
    page._toast = toasts.append
    assert "apps" not in client.names(), "hidden tab: the muted apps are not read"
    window.show_tab("notifications")
    _settle()
    client.take("apps")[1]({"apps": [
        {"app_id": "com.example.Chat", "app_name": "<b>Chat</b>", "muted": True, "seen": True},
    ], "mute_available": True})
    client.take("notifications")[1]({
        "enabled": True, "content": True, "pins_max": 20, "notifications": _pin_records(),
    })
    page.pinned_filter.set_active(True)
    assert [row.get_title() for row in _rows(page.list)] == ["Mail"]
    page.all_filter.set_active(True)
    mail, chat, old = _rows(page.list)
    # Pinned and removed on the iPhone: marked, dimmed, Unpin offered.
    assert mail.has_css_class("dim-label")
    mail.emit("activated")
    assert mail.get_subtitle_lines() == 0
    assert mail.get_subtitle() == "Invoice\nRemoved on iPhone"
    [unpin] = _pin_buttons(mail)
    assert unpin.get_tooltip_text() == pins.UNPIN_TOOLTIP and unpin.has_css_class("accent")
    assert unpin.get_sensitive()
    # A muted app's row is dimmed; it can still be pinned.
    assert chat.has_css_class("dim-label") and chat.get_title() == "<b>Chat</b>"
    [pin] = _pin_buttons(chat)
    assert pin.get_tooltip_text() == pins.PIN_TOOLTIP and not pin.has_css_class("accent")
    # Without a key (older daemon): no pin control, not dimmed.
    assert _pin_buttons(old) == [] and not old.has_css_class("dim-label")

    # Pinning: one call per row at a time, then a read; errors as toasts.
    pin.emit("clicked")
    [pin] = _pin_buttons(_rows(page.list)[1])
    assert not pin.get_sensitive()
    pin.emit("clicked")
    _name, _ok, failed = client.take(("pin", "k2", True))
    assert ("pin", "k2", True) not in client.names()
    failed(pins.FULL_TEXT)
    assert toasts == [pins.FULL_TEXT] and timer.active
    assert _pin_buttons(_rows(page.list)[1])[0].get_sensitive()
    [unpin] = _pin_buttons(_rows(page.list)[0])
    unpin.emit("clicked")
    client.take(("pin", "k1", False))[1](False)
    timer.fire()

    # At the limit: Pin is greyed out with the reason, Unpin still works.
    client.take("notifications")[1]({
        "enabled": True, "content": True, "pins_max": 1,
        "notifications": _pin_records(removed=False),
    })
    mail, chat, _old = _rows(page.list)
    assert not mail.has_css_class("dim-label")
    assert _pin_buttons(mail)[0].get_sensitive()
    [pin] = _pin_buttons(chat)
    assert not pin.get_sensitive() and pin.get_tooltip_text() == pins.pin_limit_text(1)

    # NotificationAppsChanged rereads the muted apps while the tab is shown.
    client.emit("notification-apps-changed")
    client.take("apps")[1]({"apps": [], "mute_available": True})
    assert not _rows(page.list)[1].has_css_class("dim-label")
    # An answer the model drops keeps the pin keys of the rows on screen.
    _check_dropped_answers()
    page.refresh_button.emit("clicked")
    _call, late, _failed = client.take("notifications")
    window.show_tab("messages")
    _settle()
    late({"enabled": True, "content": True, "pins_max": 20, "notifications": [
        {**record, "key": "late"} for record in _pin_records()
    ]})
    assert page._snapshot == {} and page.history.rows == []
    window.show_tab("notifications")
    _settle()
    client.take("apps")[1]({"apps": [], "mute_available": True})
    client.take("notifications")[1]({
        "enabled": True, "content": True, "pins_max": 20, "notifications": _pin_records(),
    })
    _pin_buttons(_rows(page.list)[1])[0].emit("clicked")
    client.take(("pin", "k2", True))[1](True)
    # Storage locks or the content is hidden: the records go with the rows.
    for changed in ({"storage_state": "locked"},
                    {"notification_content_shown": False}):
        client.answer_status(status)
        while "notifications" in client.names():
            client.take("notifications")[1]({
                "enabled": True, "content": True, "pins_max": 20,
                "notifications": _pin_records(),
            })
        assert page._snapshot and page.history.rows
        client.answer_status({**status, **changed})
        assert page._snapshot == {}, changed
        while "notifications" in client.names():
            client.take("notifications")
    client.answer_status(status)
    while "notifications" in client.names():
        client.take("notifications")[1]({
            "enabled": True, "content": True, "pins_max": 20, "notifications": _pin_records(),
        })
    # Hidden: records and muted apps are forgotten, nothing is read.
    window.show_tab("messages")
    _settle()
    assert page._snapshot == {} and page.history.rows == []
    client.emit("notification-apps-changed")
    assert "apps" not in client.names()
    window.destroy()


def _check_dropped_answers():
    """The pin records follow only the answers the shared model takes."""
    from blueferry import notification_pin_view as pins
    from blueferry.ui.notifications import _SnapshotRunner

    class Queue:
        def submit(self, _operation, done, failed, _finished):
            self.done, self.failed = done, failed

    def records(prefix):
        return {"notifications": [
            {**record, "key": f"{prefix}-{record['key']}"} if "key" in record else record
            for record in _pin_records()
        ]}

    def keys():
        return [pins.pin_row_extras(record)["key"] for record in state["snapshot"][
            "notifications"]]

    state = {"rows": ["on screen"], "snapshot": records("shown")}
    queue = Queue()
    runner = _SnapshotRunner(
        queue, rows=lambda: state["rows"], get=lambda: state["snapshot"],
        put=lambda value: state.__setitem__("snapshot", value),
    )
    seen = []

    def accept(_value):
        state["rows"] = ["new rows"]

    # Superseded or unwatched: the model keeps its rows, so the old records stay.
    runner.submit(None, lambda _value: seen.append(keys()))
    queue.done(records("superseded"))
    assert seen == [["superseded-k1", "superseded-k2", ""]], "visible while rendering"
    assert keys() == ["shown-k1", "shown-k2", ""]
    runner.submit(None, None, lambda _message: None)
    queue.failed("Timed out")
    assert keys() == ["shown-k1", "shown-k2", ""]
    # Taken: the new records belong to the new rows.
    runner.submit(None, accept)
    queue.done(records("taken"))
    assert keys() == ["taken-k1", "taken-k2", ""]
    runner.submit(None, None, lambda _message: accept(None))
    queue.failed("Timed out")
    assert state["snapshot"] == {}


CARDS_ON = {**CALLS_READY, "contact_card_count": 2, "contact_card_epoch": 1,
            "search_result_limit": 50}


def _cards_page(offset=0, total=2, query=""):
    cards = [
        {"id": "c1", "name": "<b>Ada</b> Lovelace", "primary": "+15550001",
         "phone_count": 1},
        {"id": "c2", "name": "Bob", "organization": "Example Inc."},
    ]
    return {"contacts": cards[offset:], "total": total, "offset": offset, "query": query}


ADA_CARD = {
    "id": "c1", "name": "<b>Ada</b> Lovelace", "organization": "Analytical",
    "title": "Countess",
    "phones": [{"kind": "mobile", "label": "", "value": "+1 555 0001",
                "number": "+15550001"}],
    "emails": [{"kind": "work", "label": "", "value": "ada@example.org"}],
    "addresses": [{"kind": "home", "label": "", "street": "1 Main St",
                   "locality": "London", "postal_code": "N1"}],
}


def _exercise_contacts():
    from tests.client_fakes import ManualRunner

    runner = ManualRunner()
    window, client = _window(timer=runner.timer)
    page = window.contacts
    client.answer_status(CARDS_ON)
    assert not [n for n in client.names() if isinstance(n, tuple) and n[0] == "cards"], (
        "hidden tab: nothing is read")
    window.show_tab("contacts")
    _settle()
    client.take(("cards", 0, ""))[1](_cards_page(total=3))
    assert page.list_stack.get_visible_child_name() == "list"
    rows = _rows(page.list)
    # Plain text, never markup.
    assert [row.get_title() for row in rows] == ["<b>Ada</b> Lovelace", "Bob"]
    assert not rows[0].get_use_markup()
    # The avatars show the presenter's initials (contacts_view.initials).
    avatars = [w for row in rows for w in _descendants(row) if type(w).__name__ == "Avatar"]
    assert [a.get_text() for a in avatars] == ["L", "B"]
    assert page.count_label.get_label() == "3 contacts"
    assert page.more_button.get_visible()
    page.more_button.emit("clicked")
    client.take(("cards", 2, ""))[1]({"contacts": [{"id": "c3", "name": "Chloé"}],
                                      "total": 3, "offset": 2, "query": ""})
    assert [row.get_title() for row in _rows(page.list)] == [
        "<b>Ada</b> Lovelace", "Bob", "Chloé"]
    assert _rows(page.list)[0] is rows[0], "a further page keeps the shown rows"
    assert not page.more_button.get_visible()

    # Typing waits for a pause, then reads the first page for the query.
    page.search_entry.set_text("ad")
    assert not [n for n in client.names() if isinstance(n, tuple) and n[0] == "cards"]
    runner.fire_timers()
    client.take(("cards", 0, "ad"))[1]({"contacts": [], "total": 0, "offset": 0,
                                        "query": "ad"})
    assert page.list_stack.get_visible_child_name() == "placeholder"
    assert page.list_placeholder.get_title() == "No Matching Contacts"
    assert page.clear_search.get_visible()
    page.clear_search.emit("clicked")
    assert page.search_entry.get_text() == ""
    runner.fire_timers()
    client.take(("cards", 0, ""))[1](_cards_page())

    # Opening a card shows every detail; Call asks first, Message opens New Message.
    page.list.emit("row-activated", _rows(page.list)[0])
    client.take(("card", "c1"))[1]((ADA_CARD, b""))
    assert page.card_stack.get_visible_child_name() == "card"
    assert page.title_label.get_label() == "<b>Ada</b> Lovelace"
    assert page.avatar.get_text() == "L"
    assert page.subtitle_label.get_label() == "Countess · Analytical"
    details = [(row.get_subtitle(), row.get_title()) for row in _rows(page.sections)]
    assert details == [("Mobile", "+1 555 0001"), ("Work", "ada@example.org"),
                       ("Home", "1 Main St\nN1 London")]
    page.call_button.emit("clicked")
    client.answer_status(CARDS_ON)
    _settle()
    assert "+15550001" in window._dial_dialog.get_body()
    window._dial_dialog.force_close()
    page.message_button.emit("clicked")
    _settle()
    assert window.stack.get_visible_child_name() == "messages"
    assert window.messages._new_recipient.get_text() == "+15550001"
    window.messages._new_message_dialog.force_close()

    # A new epoch reloads the list and reads the open card again; a stale
    # id says so.
    window.show_tab("contacts")
    _settle()
    while any(isinstance(n, tuple) and n[0] == "cards" for n in client.names()):
        client.take(next(n for n in client.names() if isinstance(n, tuple) and n[0] == "cards"))
    page.open_contact("c1")
    client.take(("card", "c1"))[1]((ADA_CARD, b""))
    client.answer_status({**CARDS_ON, "contact_card_epoch": 2})
    client.take(("cards", 0, ""))[1](_cards_page())
    client.take(("card", "c1"))[1]((ADA_CARD, b""))
    page.open_contact("gone")
    assert page.card_banner.get_revealed()
    assert page.card_banner.get_title() == (
        "This contact changed or was removed. Reload the list.")
    assert ("cards", 0, "") in client.names(), "the list is read again"

    # Leaving the tab forgets the cards.
    page.open_contact("c1")
    client.take(("card", "c1"))[1]((ADA_CARD, b""))
    assert page.title_label.get_label() == "<b>Ada</b> Lovelace"
    window.show_tab("messages")
    _settle()
    assert _rows(page.list) == [] and page.book.photo == b""
    # Nothing of the card stays in the hidden widgets either.
    assert page.title_label.get_label() == "" and page.subtitle_label.get_label() == ""
    assert page.avatar.get_text() == "" and page.sections.get_first_child() is None
    window.destroy()


def _png() -> bytes:
    from gi.repository import GdkPixbuf

    pixels = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 8, 8)
    pixels.fill(0x3366ccff)
    ok, data = pixels.save_to_bufferv("png", [], [])
    assert ok
    return bytes(data)


def _exercise_contact_photo():
    from blueferry.models import BackendStatus

    photos_on = {**CARDS_ON, "contact_photos": True, "contact_photos_state": "on"}
    window, client = _window(photos_on)
    page = window.contacts
    decoder = client.runners["contact-photo"]
    window.show_tab("contacts")
    _settle()
    client.take(("cards", 0, ""))[1](_cards_page())
    page.open_contact("c1")
    client.take(("card", "c1"))[1]((ADA_CARD, _png()))
    # The bytes are decoded on a worker, never on the GTK thread.
    assert page.book.photo and page.avatar.get_custom_image() is None
    assert len(decoder.pending) == 1
    decoder.run_tasks()
    assert page.avatar.get_custom_image() is not None

    # Any status answer that turns photos off drops the shown photo, even one
    # the Messages tab asked for and with the card itself unchanged.
    window.messages._refresh_status()
    client.take("status")[1](BackendStatus.from_dict(
        {**CARDS_ON, "contact_photos": False}))
    assert page.book.photo == b"" and page.book.card["open"]
    assert page.avatar.get_custom_image() is None

    # Back on: the card is read again; a decode that finishes after photos
    # became unknown shows nothing.
    client.answer_status(photos_on)
    client.take(("card", "c1"))[1]((ADA_CARD, _png()))
    while ("cards", 0, "") in client.names():
        client.take(("cards", 0, ""))
    assert len(decoder.pending) == 1
    client.answer_status({**photos_on, "contact_photos_state": "unknown"})
    decoder.run_tasks()
    assert page.book.photo == b"" and page.avatar.get_custom_image() is None

    # A failed status read counts as unknown too.
    client.answer_status(photos_on)
    client.take(("card", "c1"))[1]((ADA_CARD, _png()))
    decoder.run_tasks()
    assert page.avatar.get_custom_image() is not None
    window.messages._refresh_status()
    client.take("status")[2]("Timed out")
    assert page.avatar.get_custom_image() is None
    window.destroy()


def _settle_list(page, seconds=10.0):
    """Settle until the contact list has a viewport and laid-out rows; under
    a loaded test run the first allocation can take longer than _settle."""
    import time

    deadline = time.monotonic() + seconds
    while True:
        _settle()
        rows = _rows(page.list)
        if (page.list_scroll.get_vadjustment().get_page_size() > 0
                and rows and rows[0].get_height() > 0):
            return
        assert time.monotonic() < deadline, "the contact list was never laid out"


def _exercise_contact_photos():
    from tests.client_fakes import ManualRunner
    from tests.photo_fixtures import png

    runner = ManualRunner()
    window, client = _window(timer=runner.timer)
    page = window.contacts
    photo = png(8, 8)
    client.row_photos = {"c1": photo}
    status = {**CARDS_ON, "contact_photos": True, "contact_photo_revision": 1}
    client.answer_status(status)
    window.show_tab("contacts")
    _settle()
    cards = _cards_page()
    cards["contacts"][0]["has_photo"] = True
    client.take(("cards", 0, ""))[1](cards)
    _settle_list(page)
    avatars = [w for row in _rows(page.list) for w in _descendants(row)
               if type(w).__name__ == "Avatar"]
    assert [a.get_custom_image() for a in avatars] == [None, None], "initials first"
    runner.fire_timers()
    # Only the row with a photo is asked for, decoded on the worker step.
    assert client.photo_reads == [["c1"]]
    assert avatars[0].get_custom_image() is not None
    assert avatars[1].get_custom_image() is None
    assert page.book.row_photo("c1") == photo
    runner.fire_timers()
    assert client.photo_reads == [["c1"]], "a loaded photo is not read again"

    # Turning photos off (a new revision) drops them: back to initials.
    client.answer_status({**status, "contact_photos": False})
    _settle()
    assert avatars[0].get_custom_image() is None
    assert page.book.row_photo("c1") == b""

    # Turning them on again reads the list again (the photo hints were
    # dropped with the photos); the row photo follows that answer.
    client.answer_status(status)
    _settle()
    client.take(("cards", 0, ""))[1](cards)
    _settle_list(page)
    runner.fire_timers()
    # Leaving the tab forgets the photos with the rows.
    assert len(client.photo_reads) == 2 and page.book.row_photo("c1") == photo
    window.show_tab("messages")
    _settle()
    assert page.book.row_photo("c1") == b"" and page._row_textures == {}
    window.destroy()


SEARCH_ANSWER = {
    "query": "noon", "limit": 20,
    "conversations": {"total": 1, "results": [
        {"thread_key": "t1", "name": "Ada", "is_group": False}]},
    "messages": {"total": 3, "results": [
        {"thread_key": "t1", "handle": "h9", "thread_name": "Ada", "sender": "Ada",
         "snippet": "<i>at</i> noon", "match_start": 10, "match_length": 4}]},
    "contacts": {"total": 1, "results": [{"id": "c1", "name": "Ada Lovelace"}]},
    "calls": {"total": 1, "results": [
        {"id": "call-1", "direction": "missed", "timestamp": "2026-10-06T14:36:00",
         "address": "+41790000001", "name": "Anna"}]},
}


def _exercise_search():
    from blueferry.ui.search import snippet_markup
    from tests.client_fakes import ManualRunner

    runner = ManualRunner()
    window, client = _window(timer=runner.timer)
    client.answer_status({**CARDS_ON, "call_history_enabled": True})
    search = window.search
    window.activate_action("win.search", None)
    _settle()
    assert search.get_root() is window, "presented over the window"
    search.entry.set_text("noon")
    assert ("search", "noon") not in client.names(), "waits for a pause"
    runner.fire_timers()
    client.take(("search", "noon"))[1](SEARCH_ANSWER)
    rows = _rows(search.groups)
    assert len(rows) == 4
    # Escaped, with only the match in bold.
    assert rows[1].get_subtitle() == "Ada\n&lt;i&gt;at&lt;/i&gt; <b>noon</b>"
    assert snippet_markup("<a> b", (4, 1)) == "&lt;a&gt; <b>b</b>"
    groups = [w.get_title() for w in _descendants(search.groups)
              if type(w).__name__ == "PreferencesGroup"]
    assert groups == ["Conversations", "Messages · 2 more matches", "Contacts", "Calls"]

    # Changed history or call history drops the shown hits and searches again.
    for signal in ("history-changed", "call-history-changed"):
        if signal == "history-changed":
            client.emit(signal, {})
        else:
            client.emit(signal)
        assert _rows(search.groups) == [], signal
        assert search.stack.get_visible_child_name() == "loading"
        runner.fire_timers()
        client.take(("search", "noon"))[1](SEARCH_ANSWER)
        assert len(_rows(search.groups)) == 4
    # So does a changed source in any status answer, here the Messages tab's.
    from blueferry.models import BackendStatus

    window.messages._refresh_status()
    client.take("status")[1](BackendStatus.from_dict(
        {**CARDS_ON, "call_history_enabled": False}))
    assert _rows(search.groups) == []
    runner.fire_timers()
    client.take(("search", "noon"))[1](SEARCH_ANSWER)
    # A window nobody sees closes the search and forgets it; a late answer
    # brings nothing back.
    client.emit("history-changed", {})
    runner.fire_timers()
    late = client.take(("search", "noon"))[1]
    window.set_visible(False)
    _settle()
    late(SEARCH_ANSWER)
    assert search.entry.get_text() == "" and search.model.query == ""
    assert _rows(search.groups) == [] and search.get_root() is None
    window.present()
    _settle()
    window.open_search()
    _settle()
    search.entry.set_text("noon")
    runner.fire_timers()
    client.take(("search", "noon"))[1](SEARCH_ANSWER)
    rows = _rows(search.groups)

    # A message hit opens its conversation; closing forgets the query.
    rows[1].emit("activated")
    _settle()
    assert search.entry.get_text() == "" and search.model.query == ""
    assert window.stack.get_visible_child_name() == "messages"
    assert window.messages._focused_handle == "h9"
    assert window.messages._pending_thread_key == "t1"

    # The hit is centred once and stays marked; another conversation forgets it.
    from blueferry.models import Thread

    def thread(key, handles):
        return Thread.from_dict({
            "key": key, "name": key, "is_group": False, "recipients": [f"+4179{key}"],
            "reply_ready": True, "last_ts": "2026-10-06T14:36:00",
            "messages": [{"handle": h, "body": h, "timestamp": "2026-10-06T14:36:00"}
                         for h in handles]})

    messages = window.messages
    messages._apply_threads([thread("t1", ["h1", "h9"]), thread("t2", ["h2"])])
    messages._select_pending_thread()
    _settle()
    assert messages._state.selected_key == "t1"
    assert messages._focused_handle == "h9" and messages._focus_pending is False
    messages.open_thread("t2")
    _settle()
    assert messages._focused_handle == "" and messages._focus_pending is False

    messages._entry.set_text("a reply for t2")
    messages._filter.set_text("  T1  H9  4179 ")
    messages._filter.emit("search-changed")
    messages._refresh_avatars()
    assert messages._state.selected_key == "t2"
    assert messages._entry.get_text() == "a reply for t2"
    messages._filter.emit("activate")
    assert messages._state.selected_key == "t1"
    assert not messages._entry.get_text()
    messages._filter.set_text("no results")
    messages._filter.emit("activate")
    assert messages._state.selected_key == "t1"
    messages._no_matches.get_child().emit("clicked")
    assert not messages._filter.get_text()
    messages._filter.set_text("t1")
    messages._filter.emit("stop-search")
    assert not messages._filter.get_text()
    messages.open_thread("t2")
    assert messages._entry.get_text() == "a reply for t2"

    messages._filter.grab_focus()
    window.open_message("h2")
    _settle()
    assert window.get_focus() is messages._entry._view
    assert messages._entry.get_text() == "a reply for t2"

    window.open_search_target({"kind": "contact", "contact_id": "c1"})
    _settle()
    assert window.stack.get_visible_child_name() == "contacts"
    assert ("card", "c1") in client.names()

    window.open_search_target({"kind": "call", "call_id": "call-1"})
    _settle()
    assert window.stack.get_visible_child_name() == "calls"
    from blueferry.models import CallHistoryEntry

    client.take(("calls", 200))[1]([CallHistoryEntry.from_dict({
        "direction": "missed", "timestamp": "2026-10-06T14:36:00",
        "address": "+41790000001", "name": "Anna", "id": "call-1"})])
    [row] = _rows(window.calls.recent_list)
    assert row.has_css_class("call-focused")
    assert window.calls._focus_pending is False, "scrolled to once"
    window.calls.missed_filter.set_active(True)
    window.calls.all_filter.set_active(True)
    [row] = _rows(window.calls.recent_list)
    assert row.has_css_class("call-focused"), "a re-render keeps the mark"
    window.show_tab("messages")
    _settle()
    assert window.calls._focused_call == "", "leaving the tab forgets the hit"

    # A daemon without Search says so instead of searching.
    client.answer_status({"daemon": True, "map": True})
    window.open_search()
    _settle()
    search.entry.set_text("noon")
    runner.fire_timers()
    assert ("search", "noon") not in client.names()
    assert search.placeholder.get_title() == "Search Unavailable"
    search.close()
    window.destroy()


if __name__ == "__main__":
    {
        "contacts": _exercise_contacts,
        "contact-photo": _exercise_contact_photo,
        "contact-photos": _exercise_contact_photos,
        "search": _exercise_search,
        "volume": _exercise_volume,
        "pins": _exercise_pins,
        "layout": _exercise_layout,
        "card": _exercise_card,
        "dial-pad": _exercise_dial_pad,
        "running-calls": _exercise_running_calls,
        "call-tones": _exercise_call_tones,
        "call-audio": _exercise_call_audio,
        "call-mute": _exercise_call_mute,
        "decline-message": _exercise_decline_message,


        "keypad-tones": _exercise_keypad_tones,
        "quick-settings": _exercise_quick_settings,
        "recent-calls": _exercise_recent_calls,
        "notifications": _exercise_notifications,
        "close": _exercise_close,
    }[sys.argv[1]]()
