"""Running phone calls on the Calls tab: answer, hold or resume, hang up,
keypad tones (DTMF) for the active call, the call's speaker and
microphone with a switch for this call only, a mute button for this
computer's microphone and, on a ringing call, declining with a message.

GTK counterpart of the call cards in the Qt client's ``CallsTab.qml``. The
calls come from ``Calls1.ListCalls``, read again on ``CallsChanged``, when
the phone, daemon availability or call readiness changes and after each
action. They are not private history, so, as in Qt, they are read
whichever tab is visible; unlike Qt, which reads regardless of
visibility, the GTK client deliberately reads only while the window is
shown. The duration ticks only while the tab is visible. The wording is
``phone_link_view.call_card``; a failed ``ListCalls`` reports the calls as
unavailable. The rows are rebuilt on each read, so the keypad-tone text
is kept here and put back into the new row. The device rows follow
``call_audio_view.call_view``; the device lists are read again whenever the
call's audio report changes: when a call starts, a choice is applied, or a
plugged or unplugged device is the chosen or the used one. Other hot-plugs
show up the next time the lists are read. The mute button follows
``call_audio_view.mute`` (ListCalls ``audio.muted``; absent on older
daemons); declining with a message follows ``quick_reply_view`` and the
status key ``calls_quick_replies``.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from gi.repository import Adw, GObject, Gtk, Pango

from blueferry import call_audio_view, phone_link_view, quick_reply_view
from blueferry.client_tasks import TimerFactory
from blueferry.models import CallsSnapshot
from blueferry.ui.avatars import AvatarCache
from blueferry.ui.call_audio import DeviceRow
from blueferry.ui.quick_replies import DeclineMessageMenu
from blueferry.ui.quick_switches import PhoneAudioSwitch, sound_row
from blueferry.ui.reads import CoalescedRead
from blueferry.ui.util import glib_timer

TICK_MS = 1000


class RunningCalls(Gtk.ListBox):
    compact = GObject.Property(type=bool, default=False)

    def __init__(
        self,
        client,
        toast: Callable[[str], None],
        *,
        on_state: Callable[[], None] = lambda: None,
        timer: TimerFactory | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(
            css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE,
            margin_top=12, margin_start=12, margin_end=12, visible=False,
        )
        self._client = client
        self._toast = toast
        self._on_state = on_state
        self._clock = clock
        self._status: dict = {}
        self._status_key: tuple | None = None
        self._shown = False
        self._watched = False
        self._busy = False
        self._generation = 0
        self._rows_generation = 0
        self._ticking = False
        self.calls: list[dict] = []
        self._state: str | None = None
        self.rows: list[tuple[Adw.ActionRow, dict, Adw.Avatar, list[Gtk.Button]]] = []
        # Keypad tones for the active call: the row, its send button and
        # the text typed so far (kept across re-renders).
        self.tones: Adw.EntryRow | None = None
        self.tones_button: Gtk.Button | None = None
        self._tones_call = ""
        self._tones_draft = ""
        # Keypad, keyboard and tone field all go through one ordered queue
        # (phone_link_view.KeypadTones, shared with Qt and the terminal).
        self.keypad = phone_link_view.KeypadTones(
            self._send_tones, on_changed=self._render_tones_sent, on_error=toast,
        )
        self.tones_sent = Adw.ActionRow(use_markup=False, css_classes=["dim-label"])
        self._read = CoalescedRead(
            client.calls_async, self._loaded, self._failed,
            active=self._available,
        )
        self._ticker = (timer or glib_timer)(self._tick)
        self._avatars = AvatarCache(client.contact_photo_async, self._refresh_avatars)
        # Where the sound plays right now, as on the phone card.
        self.sound = PhoneAudioSwitch(sound_row(), client, toast)
        # The call's speaker and microphone (ListCalls "audio").
        self.audio: dict | None = None
        self.devices: dict = {}
        self.audio_rows = {
            direction: DeviceRow(self.choose_device) for direction in call_audio_view.DIRECTIONS
        }
        self.audio_hint = Adw.ActionRow(use_markup=False, css_classes=["dim-label"])
        # Mute this computer's microphone for the running call.
        self.mute_button = Gtk.ToggleButton(valign=Gtk.Align.CENTER, css_classes=["flat"])
        self.mute_button.connect("toggled", self._mute_toggled)
        self.mute_row = Adw.ActionRow(use_markup=False, activatable_widget=self.mute_button)
        self.mute_row.add_suffix(self.mute_button)
        self._applying_mute = False
        # A pressed mute shows until the next ListCalls read reports the state.
        self._mute_pending: bool | None = None
        # Decline with message: the menu of each ringing call and, per call,
        # the own text typed so far (kept across re-renders, like the tones).
        self.decline_menus: dict[str, DeclineMessageMenu] = {}
        self._reply_drafts: dict[str, str] = {}
        client.connect("calls-changed", lambda _c: self._read.refresh())

    # ---- the page's side -----------------------------------------------

    @property
    def state(self) -> str:
        """The Calls1 state: from ListCalls once read, else from the status."""
        if self._state is not None:
            return self._state
        return str(self._status.get("calls_state") or "disabled")

    def apply_status(self, status: dict) -> None:
        replies_changed = (self._status.get("calls_quick_replies")
                           != status.get("calls_quick_replies"))
        self._status = status
        self.sound.apply(status)
        key = tuple(status.get(field) for field in (
            "daemon", "calls_enabled", "calls_state", "phone_profile_id",
        ))
        if key == self._status_key:
            if replies_changed and self.calls:
                self._rows_generation += 1
                self._render()
            self._avatars.update_status(status)
            return
        self._status_key = key
        self._forget_calls()
        self._avatars.update_status(status)
        self._read.refresh()

    def set_shown(self, shown: bool) -> None:
        """Read while the window is shown."""
        if shown == self._shown:
            return
        self._shown = shown
        if shown:
            self._avatars.update_status(self._status)
            self._read.refresh()
        else:
            self._forget_calls()
        self._sync_ticker()

    def set_watched(self, watched: bool) -> None:
        """Tick the durations while the Calls tab is visible."""
        self._watched = watched
        self._sync_ticker()

    # ---- loading --------------------------------------------------------

    def _available(self) -> bool:
        return (self._shown and self._status.get("daemon") is True
                and self._status.get("calls_enabled") is True)

    def _forget_calls(self) -> None:
        self._generation += 1
        self._busy = False
        self._state = None
        self._read.reset()
        self._set_calls([])
        self._avatars.update_status({})

    def _loaded(self, snapshot: object) -> None:
        if not isinstance(snapshot, CallsSnapshot):
            return
        self._state = snapshot.state
        if not self._busy:
            self._mute_pending = None
        audio = snapshot.audio.to_dict() if snapshot.audio is not None else None
        if audio is not None and snapshot.calls and audio != self.audio:
            self._load_devices()  # a call started or its chosen/used device changed
        self.audio = audio if snapshot.calls else None
        self._set_calls([call.to_dict() for call in snapshot.calls])

    def _failed(self, _message: str) -> None:
        # No stale calls or a stale "ready" after ListCalls failed.
        state = str(self._status.get("calls_state") or "disabled")
        self._state = "unavailable" if state == "ready" else state
        self._set_calls([])

    def _load_devices(self) -> None:
        def loaded(devices: object) -> None:
            if isinstance(devices, dict) and devices != self.devices:
                self.devices = devices
                self._render_audio()

        self._client.call_audio_devices_async(loaded, lambda _message: None)

    def _set_calls(self, calls: list[dict]) -> None:
        # Replacing a menu button closes its popup while the user types.
        # Keep the rows when only caller details or audio changed.
        if self.decline_menus and len(calls) == len(self.rows) and all(
            old[key] == new[key]
            for old, new in zip(self.calls, calls, strict=True)
            for key in ("call_id", "state", "number")
        ):
            now = self._clock()
            for (row, old, avatar, _buttons), new in zip(self.rows, calls, strict=True):
                old.clear()
                old.update(new)
                card = phone_link_view.call_card(old, now)
                row.set_title(card["title"])
                row.set_tooltip_text(card["title"])
                row.set_subtitle(card["subtitle"])
                avatar.set_text(card["title"])
            self._render_audio()
            self._render_sensitivity()
            self._on_state()
            return
        self._rows_generation += 1
        if not calls:
            self._mute_pending = None
            self.audio = None
        self.calls = calls
        self._render()
        self._on_state()

    # ---- actions --------------------------------------------------------

    def answer(self, call_id: str) -> None:
        self._act(lambda done, failed: self._client.answer_call_async(call_id, done, failed))

    def swap(self) -> None:
        self._act(self._client.swap_calls_async)

    def hangup(self, call_id: str) -> None:
        self._act(lambda done, failed: self._client.hangup_call_async(call_id, done, failed))

    def choose_device(self, direction: str, name: str) -> None:
        """Switch the running call to another speaker or microphone."""
        self._act(lambda done, failed: self._client.set_call_audio_device_for_call_async(
            direction, name, done, failed))

    def set_muted(self, muted: bool) -> None:
        """Mute or unmute this computer's microphone for the running call.

        The button shows the request until the next ListCalls read; a refusal
        (NotReady before the call audio exists, for example) puts back the
        reported state and shows the error.
        """
        def request(done, failed) -> None:
            generation = self._generation

            def applied(value: object) -> None:
                if generation != self._generation:
                    return
                # Discard any ListCalls started before mute was applied.
                self._read.reset()
                done(value)

            def refused(message: str) -> None:
                if generation != self._generation:
                    return
                self._mute_pending = None
                self._render_mute()
                failed(call_audio_view.mute_failure_text(message))

            self._mute_pending = muted
            self._render_mute()

            self._client.set_call_muted_async(muted, applied, refused)

        self._act(request)

    def decline_with_message(self, call_id: str, text: str) -> None:
        """Decline a ringing call and send ``text`` to the caller."""
        def request(done, failed) -> None:
            def sent(value: object) -> None:
                if menu := self.decline_menus.get(call_id):
                    menu.custom.set_text("")
                self._reply_drafts.pop(call_id, None)
                self._toast(quick_reply_view.sent_text())
                done(value)

            self._client.decline_call_with_message_async(
                call_id, text, sent,
                lambda message: failed(quick_reply_view.failure_text(message)),
            )

        self._act(request)

    @property
    def active_call_id(self) -> str:
        """The call keypad tones go to; "" while no call is connected."""
        return phone_link_view.active_call_id(self.calls)

    def press_tone(self, key: str) -> bool:
        """A keypad click or key press during an active call: send it now."""
        return self.keypad.press(self.active_call_id, key)

    def send_tones(self) -> None:
        """Send the typed keypad tones to the active call, then clear them."""
        if self.keypad.press(self._tones_call, self._tones_draft):
            self._tones_draft = ""
            if self.tones is not None:
                self.tones.set_text("")

    def _send_tones(self, call_id: str, tones: str, done, failed) -> None:
        self._client.send_call_tones_async(call_id, tones, done, failed)

    def _render_tones_sent(self) -> None:
        text = phone_link_view.tones_feedback(self.keypad.sent)
        self.tones_sent.set_title(text)
        self.tones_sent.set_visible(bool(text))

    def _act(self, request) -> None:
        if self._busy or not self._available() or self.state != "ready" or not self.calls:
            return
        generation = self._generation
        self._busy = True
        self._render_sensitivity()

        def finished() -> None:
            if generation != self._generation:
                return
            self._busy = False
            self._render_sensitivity()
            self._read.refresh()

        def failed(message: str) -> None:
            if generation != self._generation:
                return
            self._toast(message)
            finished()

        request(lambda _value: finished(), failed)

    # ---- rendering ------------------------------------------------------

    def _render(self) -> None:
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        typing = self.tones is not None and focus is not None and focus.is_ancestor(self.tones)
        cursor = self.tones.get_position() if typing and self.tones is not None else -1
        # Rebuild the call cards above the sound controls. Unparenting a
        # ComboRow closes its popup even if its choices haven't changed.
        while (child := self.get_row_at_index(0)) is not None and child is not self.sound.row:
            self.remove(child)
        position = 0
        self.rows = []
        self.decline_menus = {}
        self.tones = self.tones_button = None
        self._tones_call = ""
        now = self._clock()
        for call in self.calls:
            card = phone_link_view.call_card(call, now)
            self.insert(self._row(call, card), position)
            position += 1
            if card["active"] and self.tones is None:
                self._tones_call = str(call.get("call_id") or "")
                self.insert(self._tones_row(card), position)
                self.insert(self.tones_sent, position + 1)
                position += 2
        self.keypad.follow(self._tones_call)
        self._render_tones_sent()
        if self.tones is None:
            self._tones_draft = ""  # no active call any more
        elif typing:
            self.tones.grab_focus()
            self.tones.set_position(cursor if 0 <= cursor <= len(self._tones_draft) else -1)
        if not self.calls:
            self.remove_all()
        elif self.sound.row.get_parent() is None:
            self.append(self.sound.row)
        # Drafts of calls that stopped ringing go.
        self._reply_drafts = {
            call_id: text for call_id, text in self._reply_drafts.items()
            if call_id in self.decline_menus
        }
        self._render_audio()
        self.set_visible(bool(self.calls))
        self._refresh_avatars()
        self._render_sensitivity()
        self._sync_ticker()

    def _row(self, call: dict, card: dict) -> Adw.ActionRow:
        row = Adw.ActionRow(title=card["title"], subtitle=card["subtitle"], use_markup=False)
        row.add_css_class("running-call")
        row.set_title_lines(1)
        row.set_tooltip_text(card["title"])
        avatar = Adw.Avatar(size=48, text=card["title"], show_initials=True)
        row.add_prefix(avatar)
        call_id = str(call.get("call_id") or "")
        buttons = []
        if card["ringing"]:
            buttons.append(self._button(
                "call-start-symbolic", card["answer"], "suggested-action",
                lambda: self.answer(call_id),
            ))
            if quick_reply_view.can_decline_with_message(self._status, call):
                buttons.append(self._decline_menu(call_id))
        else:
            buttons.append(self._button(
                "media-playback-start-symbolic" if card["held"]
                else "media-playback-pause-symbolic",
                card["hold"], "flat", self.swap,
            ))
        buttons.append(self._button(
            "call-stop-symbolic", card["hangup"], "destructive-action",
            lambda: self.hangup(call_id),
        ))
        for button in buttons:
            row.add_suffix(button)
        self.rows.append((row, call, avatar, buttons))
        return row

    def _decline_menu(self, call_id: str) -> Gtk.MenuButton:
        def typed(text: str) -> None:
            self._reply_drafts[call_id] = text

        def send(text: str) -> None:
            if self.decline_menus.get(call_id) is menu:
                self.decline_with_message(call_id, text)

        menu = DeclineMessageMenu(
            quick_reply_view.dialog_view(self._status),
            send,
            draft=self._reply_drafts.get(call_id, ""), on_draft=typed,
        )
        self.decline_menus[call_id] = menu
        return menu.button

    def _tones_row(self, card: dict) -> Adw.EntryRow:
        # Adw.EntryRow:max-length is libadwaita 1.6; dial_tones caps the text.
        row = Adw.EntryRow(
            title=card["tones"], use_markup=False, input_purpose=Gtk.InputPurpose.PHONE,
        )
        row.set_text(self._tones_draft)
        row.connect("changed", self._tones_changed)
        row.connect("entry-activated", lambda _row: self.send_tones())
        button = Gtk.Button(
            icon_name="input-dialpad-symbolic", tooltip_text=card["send_tones"],
            valign=Gtk.Align.CENTER, css_classes=["flat"],
        )
        button.update_property([Gtk.AccessibleProperty.LABEL], [card["send_tones"]])
        button.connect("clicked", lambda _b: self.send_tones())
        row.add_suffix(button)
        self.tones, self.tones_button = row, button
        return row

    def _tones_changed(self, row: Adw.EntryRow) -> None:
        text = row.get_text()
        cleaned = phone_link_view.dial_tones(text)
        if cleaned != text:
            # Keep the cursor where it was, minus the characters dropped before it.
            position = len(phone_link_view.dial_tones(text[:row.get_position()]))
            row.set_text(cleaned)  # runs this handler again with the clean text
            row.set_position(position)
            return
        self._tones_draft = cleaned
        self._render_sensitivity()

    def _button(self, icon: str, label: str, style: str, action) -> Gtk.Button:
        content = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        content.append(Gtk.Image(icon_name=icon))
        caption = Gtk.Label(label=label, ellipsize=Pango.EllipsizeMode.END, max_width_chars=16)
        content.append(caption)
        self.bind_property(
            "compact", caption, "visible",
            GObject.BindingFlags.INVERT_BOOLEAN | GObject.BindingFlags.SYNC_CREATE,
        )
        button = Gtk.Button(
            child=content, tooltip_text=label, valign=Gtk.Align.CENTER,
            width_request=44, height_request=44, css_classes=["call-control", style],
        )
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        generation = self._rows_generation

        def clicked(_button) -> None:
            if generation == self._rows_generation:
                action()

        button.connect("clicked", clicked)
        return button

    def _render_audio(self) -> None:
        controls = [item.row for item in self.audio_rows.values()]
        for control in [*controls, self.mute_row, self.audio_hint]:
            if self.audio is not None and control.get_parent() is None:
                self.append(control)
            elif self.audio is None and control.get_parent() is self:
                self.remove(control)
        view = call_audio_view.call_view(self.audio, self.devices)
        for item in view["rows"]:
            self.audio_rows[item["direction"]].show(item, subtitle=item["using"])
        for row in self.audio_rows.values():
            row.row.set_tooltip_text(view.get("call_hint") or None)
        self.audio_hint.set_title(view["hint"])
        self.audio_hint.set_visible(bool(view["hint"]))
        self._render_mute()

    def _render_mute(self) -> None:
        view = call_audio_view.mute(self.audio)
        self.mute_row.set_visible(view["available"] and bool(self.active_call_id))
        muted = view["muted"] if self._mute_pending is None else self._mute_pending
        self.mute_row.set_title(call_audio_view.mute_hint(muted))
        self.mute_button.set_icon_name(
            "microphone-sensitivity-muted-symbolic" if muted
            else "audio-input-microphone-symbolic"
        )
        label = call_audio_view.mute_label(muted)
        self.mute_button.set_tooltip_text(label)
        self.mute_button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        self._applying_mute = True
        try:
            self.mute_button.set_active(muted)
        finally:
            self._applying_mute = False

    def _mute_toggled(self, button: Gtk.ToggleButton) -> None:
        if self._applying_mute:
            return
        if self._busy:
            self._render_mute()
            return
        self.set_muted(button.get_active())

    def _render_sensitivity(self) -> None:
        for row in self.audio_rows.values():
            row.row.set_sensitive(not self._busy)
        self.mute_row.set_sensitive(not self._busy)
        for _row, _call, _avatar, buttons in self.rows:
            for button in buttons:
                button.set_sensitive(not self._busy and self._available() and self.state == "ready")
        if self.tones_button is not None:
            # Tones queue up on their own; other actions do not block them.
            self.tones_button.set_sensitive(bool(self._tones_draft))

    def _refresh_avatars(self) -> None:
        if not self._shown:
            return
        for _row, call, avatar, _buttons in self.rows:
            avatar.set_custom_image(self._avatars.get(str(call.get("number") or "")))

    def _tick(self) -> None:
        self._ticking = False
        now = self._clock()
        for row, call, _avatar, _buttons in self.rows:
            row.set_subtitle(phone_link_view.call_card(call, now)["subtitle"])
        self._sync_ticker()

    def _sync_ticker(self) -> None:
        wanted = bool(self.calls) and self._shown and self._watched
        if wanted and not self._ticking:
            self._ticking = True
            self._ticker.start(TICK_MS)
        elif not wanted and self._ticking:
            self._ticking = False
            self._ticker.stop()
