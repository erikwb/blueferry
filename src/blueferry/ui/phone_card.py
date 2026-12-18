"""The phone card: a strip above the tabs with the iPhone's name, connection,
battery/signal/network and the opt-in now playing with the iPhone's volume
steps.

GTK counterpart of the Qt client's ``PhoneCard.qml``. The card also reads
the daemon status for the Calls and Notifications tabs (see
:meth:`PhoneCard.add_status_listener`), so the window asks once per
``StatusChanged``. Nothing is read while the window is hidden
(:meth:`PhoneCard.set_watched`). Every label takes iPhone text (the phone's
name, track titles, the operator) verbatim, never as Pango markup. The
Quick Settings button holds the sound and away lock switches
(``ui/quick_switches.py``). The window adds the plugins' glance chips after
the battery and signal (:meth:`PhoneCard.add_accessories`).
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

from blueferry import phone_link_view
from blueferry import phone_overview as overview
from blueferry.i18n import _
from blueferry.media_volume_view import volume_controls
from blueferry.models import BackendStatus
from blueferry.ui.phone_presenter import media, phone_status
from blueferry.ui.quick_switches import (
    PhoneAudioSwitch,
    ProximitySwitch,
    away_lock_row,
    sound_row,
)
from blueferry.ui.reads import CoalescedRead

_END = Pango.EllipsizeMode.END
# The phone sends 200x200 thumbnails; shown at 48 px they stay sharp at 2x.
COVER_PIXELS = 48
NameLoader = Callable[[Callable[[str], None]], None]


def _media_buttons() -> dict[str, tuple[str, str]]:
    return {
        "previous": ("media-skip-backward-symbolic", _("Previous Track")),
        "toggle": ("media-playback-start-symbolic", _("Play or Pause")),
        "next": ("media-skip-forward-symbolic", _("Next Track")),
    }


def _volume_buttons() -> dict[str, tuple[str, str]]:
    names = volume_controls({})
    return {
        "down": ("audio-volume-low-symbolic", names["down_label"]),
        "up": ("audio-volume-high-symbolic", names["up_label"]),
    }


def load_phone_name(done: Callable[[str], None]) -> None:
    """Read the configured iPhone's Bluetooth name off the GTK thread."""
    from blueferry.setup_client import SetupClient

    def work() -> None:
        try:
            setup = SetupClient()
            mac = setup.configuration().mac
            devices = [device.to_dict() for device in setup.devices()]
            name = phone_link_view.phone_name(devices, mac)
        except Exception:
            name = "iPhone"

        def deliver() -> bool:
            done(name)
            return False

        GLib.idle_add(deliver)

    threading.Thread(target=work, name="blueferry-phone-name", daemon=True).start()


def _hint_label() -> Gtk.Label:
    return Gtk.Label(
        xalign=0, wrap=True, max_width_chars=40, use_markup=False,
        css_classes=["dim-label", "caption"], hexpand=True,
    )


class PhoneCard(Gtk.Box):
    def __init__(self, client, toast, *, name_loader: NameLoader = load_phone_name) -> None:
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=18,
            margin_top=8, margin_bottom=8, margin_start=12, margin_end=12,
        )
        self._client = client
        self._toast = toast
        self._name_loader = name_loader
        self._watched = False
        self._status: dict = BackendStatus().to_dict()
        self._now_playing: dict = {}
        self._listeners: list[Callable[[dict], None]] = []
        self._accessories: Gtk.Widget | None = None
        self._status_read = CoalescedRead(
            client.get_status_async, self._status_loaded,
            lambda _message: self._status_loaded(BackendStatus()),
            active=lambda: self._watched,
        )
        self._media_read = CoalescedRead(
            client.now_playing_async, self._media_loaded,
            lambda _message: self._media_loaded({}),
            active=lambda: self._watched and overview.media_control_enabled(self._status),
        )

        # ---- identity: icon, name, connection ---------------------------
        identity = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        identity.append(Gtk.Image(
            icon_name="phone-apple-iphone-symbolic", pixel_size=26, valign=Gtk.Align.CENTER,
        ))
        names = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.name_label = Gtk.Label(
            label="iPhone", xalign=0, ellipsize=_END, max_width_chars=24,
            use_markup=False, css_classes=["heading"],
        )
        self.connection_label = Gtk.Label(
            xalign=0, ellipsize=_END, max_width_chars=28, use_markup=False,
            css_classes=["dim-label", "caption"],
        )
        names.append(self.name_label)
        names.append(self.connection_label)
        identity.append(names)
        # Keep phone actions beside the name even when media wraps onto a second row.
        self.summary = Gtk.Box(spacing=12, hexpand=True)
        self.summary.append(identity)
        self.append(self.summary)

        # ---- battery, signal and network, or why they are missing -------
        self.status_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
            valign=Gtk.Align.CENTER, hexpand=True,
        )
        self.status_chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.status_hint = _hint_label()
        self.status_box.append(self.status_chips)
        self.summary.append(self.status_box)

        # ---- now playing, or why it is not shown ------------------------
        self.media_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
            valign=Gtk.Align.CENTER, hexpand=True,
        )
        self.media_box.update_property([Gtk.AccessibleProperty.LABEL], [_("Now Playing")])
        self.media_icon = Gtk.Image(icon_name="audio-x-generic-symbolic")
        self.media_box.append(self.media_icon)
        # The track's cover (AVRCP cover art) replaces the generic icon.
        self.media_cover = Gtk.Image(
            pixel_size=COVER_PIXELS, valign=Gtk.Align.CENTER, visible=False,
            overflow=Gtk.Overflow.HIDDEN, css_classes=["card"],
        )
        self.media_cover.update_property([Gtk.AccessibleProperty.LABEL], [_("Cover art")])
        self.media_box.append(self.media_cover)
        self._cover_path = ""
        self._cover_generation = 0
        self.media_title = Gtk.Label(
            xalign=0, ellipsize=_END, hexpand=True, max_width_chars=36, use_markup=False,
        )
        self.media_box.append(self.media_title)
        self.media_buttons: dict[str, Gtk.Button] = {}
        for command, (icon, label) in _media_buttons().items():
            button = Gtk.Button(
                icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=label,
                css_classes=["flat", "circular"],
            )
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.connect("clicked", lambda _b, name=command: self._media_command(name))
            self.media_box.append(button)
            self.media_buttons[command] = button
        # One relative step on the iPhone per click; the level is read-only.
        self.volume_buttons: dict[str, Gtk.Button] = {}
        self.volume_level = Gtk.Label(
            use_markup=False, css_classes=["dim-label", "caption", "numeric"],
        )
        for direction, (icon, label) in _volume_buttons().items():
            button = Gtk.Button(
                icon_name=icon, valign=Gtk.Align.CENTER, css_classes=["flat", "circular"],
            )
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.connect("clicked", lambda _b, name=direction: self._volume_step(name))
            self.volume_buttons[direction] = button
        self.media_box.append(self.volume_buttons["down"])
        self.media_box.append(self.volume_level)
        self.media_box.append(self.volume_buttons["up"])
        self.media_hint = _hint_label()
        self.append(self.media_box)

        # ---- quick settings: the sound and the away lock ----------------
        switches = Gtk.ListBox(
            css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE,
            width_request=320,
        )
        self.sound = PhoneAudioSwitch(sound_row(), client, toast)
        self.away_lock = ProximitySwitch(away_lock_row(), client, toast)
        switches.append(self.sound.row)
        switches.append(self.away_lock.row)
        options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        options.append(switches)
        options.append(self.status_hint)
        options.append(self.media_hint)
        self.quick_settings = Gtk.MenuButton(
            icon_name="preferences-system-symbolic", tooltip_text=_("Quick Settings"),
            valign=Gtk.Align.CENTER, halign=Gtk.Align.END, css_classes=["flat"],
            popover=Gtk.Popover(child=options),
        )
        self.quick_settings.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Quick Settings")],
        )
        self.actions = Gtk.Box(halign=Gtk.Align.END, hexpand=True)
        self.actions.append(self.quick_settings)
        self.summary.append(self.actions)

        client.connect("status-invalidated", lambda _c: self._status_read.refresh())
        client.connect("availability-changed", self._availability_changed)
        client.connect("now-playing-changed", lambda _c: self._media_read.refresh())
        self._render()
        self._name_loader(self._name_loaded)

    # ---- the window's side ---------------------------------------------

    @property
    def status(self) -> dict:
        return self._status

    def add_accessories(self, widget: Gtk.Widget) -> None:
        """Put ``widget`` (the plugins' glance chips) right after the
        phone's battery and signal, so it shows and hides with the card."""
        self.status_box.insert_child_after(widget, self.status_chips)
        self._accessories = widget
        widget.connect("notify::visible", lambda *_args: self._show_status_box())

    def _show_status_box(self) -> None:
        # The plugins' levels show without the phone's own battery too.
        accessories = self._accessories is not None and self._accessories.get_visible()
        self.status_box.set_visible(self.status_chips.get_visible() or accessories)

    def add_status_listener(self, listener: Callable[[dict], None]) -> None:
        """Call ``listener(status)`` with every status read (``to_dict``)."""
        self._listeners.append(listener)
        listener(self._status)

    def set_watched(self, watched: bool) -> None:
        """Read only while the window is shown; forget now playing when hidden."""
        if watched == self._watched:
            return
        self._watched = watched
        self._status_read.reset()
        self._media_read.reset()
        if watched:
            self._status_read.refresh()
            self._media_read.refresh()
        else:
            self._now_playing = {}
            self._render_media()

    def refresh(self) -> None:
        self._status_read.refresh()

    # ---- loading --------------------------------------------------------

    def _availability_changed(self, _client, available: bool) -> None:
        self._status_read.refresh()
        if available:
            self._name_loader(self._name_loaded)

    def _name_loaded(self, name: str) -> None:
        self.name_label.set_label(name or "iPhone")

    def _status_loaded(self, status: BackendStatus) -> None:
        values = status.to_dict()
        if overview.media_control_enabled(values) != overview.media_control_enabled(
            self._status
        ):
            self._media_read.reset()
            self._now_playing = {}
        self._status = values
        self._render()
        self._media_read.refresh()
        for listener in self._listeners:
            listener(values)

    def _media_loaded(self, snapshot: object) -> None:
        self._now_playing = snapshot if isinstance(snapshot, dict) else {}
        self._render_media()

    # ---- rendering ------------------------------------------------------

    def _render(self) -> None:
        self.connection_label.set_label(phone_link_view.connection_text(self._status))
        self.sound.apply(self._status)
        self.away_lock.apply(self._status)
        state = phone_status(self._status)
        child = self.status_chips.get_first_child()
        while child is not None:
            self.status_chips.remove(child)
            child = self.status_chips.get_first_child()
        for chip in state.chips:
            item = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            item.append(Gtk.Image(icon_name=chip.icon))
            item.append(Gtk.Label(label=chip.text, use_markup=False, ellipsize=_END))
            self.status_chips.append(item)
        self.status_chips.set_visible(bool(state.chips))
        self._show_status_box()
        self.status_chips.set_tooltip_text(state.summary or None)
        self.status_chips.update_property([Gtk.AccessibleProperty.LABEL], [state.summary])
        self.status_hint.set_label(state.hint)
        self.status_hint.set_tooltip_text(state.hint or None)
        self.status_hint.set_visible(not state.chips and bool(state.hint))
        self._render_media()

    def _render_media(self) -> None:
        state = media(self._status, self._now_playing)
        self.media_box.set_visible(state.available)
        self.media_title.set_visible(state.available)
        self.media_title.set_label(state.title)
        self.media_title.set_tooltip_text(state.title or None)
        for name, button in self.media_buttons.items():
            button.set_visible(state.available)
            button.set_sensitive(bool(state.buttons.get(name)))
        self.media_buttons["toggle"].set_icon_name(
            "media-playback-pause-symbolic" if state.playing
            else "media-playback-start-symbolic"
        )
        self.media_hint.set_visible(not state.available)
        self.media_hint.set_label(state.hint)
        self.media_hint.set_tooltip_text(state.hint or None)
        self._show_cover(state.cover if state.available else "")
        self._render_volume(state.available)

    def _show_cover(self, path: str) -> None:
        """Decode the cover off the GTK thread; a newer track wins."""
        if path == self._cover_path:
            return
        self._cover_path = path
        self._cover_generation += 1
        generation = self._cover_generation
        if not path:
            self._set_cover(None)
            return

        def work() -> None:
            try:
                # Decode at the shown size (2x for HiDPI), whatever the file has.
                size = COVER_PIXELS * 2
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
                texture: Gdk.Texture | None = Gdk.Texture.new_for_pixbuf(pixbuf)
            except Exception:
                # Removed with its session, or not an image after all.
                texture = None

            def deliver() -> bool:
                if generation == self._cover_generation:
                    self._set_cover(texture)
                return False

            GLib.idle_add(deliver)

        threading.Thread(target=work, name="blueferry-cover", daemon=True).start()

    def _set_cover(self, texture: Gdk.Texture | None) -> None:
        self.media_cover.set_from_paintable(texture)
        self.media_cover.set_visible(texture is not None)
        self.media_icon.set_visible(texture is None)

    def _render_volume(self, available: bool) -> None:
        volume = volume_controls(self._now_playing if available else {})
        shown = bool(volume["visible"])
        for direction, button in self.volume_buttons.items():
            button.set_visible(shown)
            button.set_sensitive(bool(volume[f"{direction}_enabled"]))
            button.set_tooltip_text(volume[f"{direction}_tooltip"] or None)
        self.volume_level.set_label(volume["level_text"])
        self.volume_level.set_visible(shown and bool(volume["level_text"]))

    # ---- actions --------------------------------------------------------

    def _volume_step(self, direction: str) -> None:
        volume = volume_controls(self._now_playing)
        if volume["visible"] and volume[f"{direction}_enabled"]:
            self._media_command(volume[f"{direction}_command"])

    def _media_command(self, command: str) -> None:
        def failed(message: str) -> None:
            self._toast(message)
            self._media_read.refresh()

        self._client.send_media_command_async(command, lambda _value: None, failed)
