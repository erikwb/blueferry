"""Optional phone-call panel for the Textual client (Calls1).

The panel is a modal screen opened with ``c``. It reads ListCalls while it
is open (a poll plus ``CallsChanged``) and runs every blocking backend call
through :class:`~blueferry.tui_tasks.TextualTaskRunner`, so the terminal
never waits on oFono or the phone and an answer arriving after the panel
closed is dropped.

The wording is shared with the Qt and GTK Calls tabs
(``phone_link_view.call_card``, ``calls_hint``, ``dial_suggestions``). Where
those show a card with buttons per call, the terminal keeps one action row
whose buttons pick the obvious call (answer the ringing one, hold or resume
the connected one, hang up the active one first): fewer widgets to tab
through, the same actions. Keypad tones go to the active call. While a
call runs, the panel shows its speaker and microphone with a switch for
this call only (``call_audio_view.call_view``); the device lists are read
again whenever the call's audio report changes (a call starts, a choice is
applied, or a plugged or unplugged device is the chosen or the used one).
Mute/Unmute (``m``) mutes this computer's microphone for the running call
(``call_audio_view.mute``). A single ringing call whose caller has a number
can be declined with a message (:class:`DeclineMessageScreen`, wording and
checks from ``quick_reply_view``). Names, numbers, device names, saved
replies and errors are rendered as Rich ``Text`` after ``terminal_text``.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any, ClassVar, Protocol

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.notifications import SeverityLevel
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from blueferry import call_audio_view, phone_link_view, quick_reply_view
from blueferry.calls.model import MAX_DTMF_TONES
from blueferry.conversation_state import ConversationState
from blueferry.i18n import _
from blueferry.models import CALLS_STATE_TEXT, CallInfo, CallsSnapshot
from blueferry.text_safety import terminal_text
from blueferry.tui_call_audio import DeviceSelect
from blueferry.tui_tasks import TextualTaskRunner, TextualTimer

_POLL_SECONDS = 2.0
_SEARCH_DELAY_MS = 200
_TICK_SECONDS = 1.0
# The dial field's length, as in the Qt and GTK clients.
MAX_QUERY = 64
_RINGING = frozenset({"incoming", "waiting"})
# calls_hint covers these states; others (bluez_conflict) keep their own text.
_HINTED_STATES = frozenset({"ready", "connecting", "searching", "unavailable", "disabled"})


class CallsClient(Protocol):
    def calls(self) -> CallsSnapshot: ...

    def dial(self, number: str) -> str: ...

    def answer_call(self, call_id: str) -> None: ...

    def hangup_call(self, call_id: str) -> None: ...

    def swap_calls(self) -> None: ...

    def send_call_tones(self, call_id: str, tones: str) -> None: ...

    def find_contacts(self, query: str) -> list[tuple[str, str]]: ...

    def call_audio_devices(self) -> dict: ...

    def set_call_audio_device_for_call(self, direction: str, name: str) -> None: ...

    def set_call_muted(self, muted: bool) -> None: ...

    def decline_call_with_message(self, call_id: str, text: str) -> None: ...


def _plain(value: object) -> str:
    return terminal_text(value).replace("\n", " ")


def calls_text(snapshot: CallsSnapshot, now: float) -> Content:
    """The running calls as ``call_card`` titles and subtitles, plain text."""
    if not snapshot.calls:
        return Content(_("No active calls"))
    parts: list[str | tuple[str, str]] = []
    for index, call in enumerate(snapshot.calls):
        if index:
            parts.append("\n")
        card = phone_link_view.call_card(call.to_dict(), now)
        parts.append((_plain(card["title"]), "bold"))
        number = _plain(call.number)
        if number and number != _plain(card["title"]):
            parts.append((f"  ·  {number}", "dim"))
        if card["subtitle"]:
            parts.append(("\n" + _plain(card["subtitle"]), "bold $text-primary"))
    return Content.assemble(*parts)


def state_text(status: Mapping[str, Any], snapshot: CallsSnapshot) -> str:
    """Why calls cannot be placed yet; empty when they can."""
    if status.get("calls_enabled") is True and snapshot.state not in _HINTED_STATES:
        known = CALLS_STATE_TEXT.get(snapshot.state)
        if known:
            return known
    return phone_link_view.calls_hint(status, snapshot.state)


def ringing_call(snapshot: CallsSnapshot) -> str | None:
    ringing = [call.call_id for call in snapshot.calls if call.state in _RINGING]
    return ringing[0] if len(ringing) == 1 else None


_HANGUP_PRIORITY = (
    ("active",), ("held",), ("incoming", "waiting"), ("dialing", "alerting"),
)


def hangup_target(snapshot: CallsSnapshot) -> CallInfo | None:
    """Pick the one call the hang-up button ends: active, then held.

    A ringing call is declined only when nothing is connected, and the panel
    never falls back to "hang up all" (neither do the Qt and GTK clients).
    """
    for states in _HANGUP_PRIORITY:
        for call in snapshot.calls:
            if call.state in states:
                return call
    return None


def hold_target(snapshot: CallsSnapshot) -> CallInfo | None:
    """The call Hold/Resume (``SwapCalls``) acts on: active, else held."""
    for state in ("active", "held"):
        for call in snapshot.calls:
            if call.state == state:
                return call
    return None


def decline_target(snapshot: CallsSnapshot) -> CallInfo | None:
    """A ringing call the hang-up button does not reach (a call waiting
    while another is connected): it gets its own Decline button, as each
    call has its own in Qt and GTK."""
    ringing = ringing_call(snapshot)
    target = hangup_target(snapshot)
    if ringing is None or (target is not None and target.call_id == ringing):
        return None
    return next((call for call in snapshot.calls if call.call_id == ringing), None)


def active_call(snapshot: CallsSnapshot) -> CallInfo | None:
    """The call keypad tones go to."""
    return next((call for call in snapshot.calls if call.state == "active"), None)


def message_target(status: Mapping[str, Any], snapshot: CallsSnapshot) -> CallInfo | None:
    """The one ringing call "Decline with message" acts on, if it may."""
    call_id = ringing_call(snapshot)
    call = next((call for call in snapshot.calls if call.call_id == call_id), None)
    return call if quick_reply_view.can_decline_with_message(status, call) else None


class DeclineMessageScreen(ModalScreen[str | None]):
    """Pick a saved reply or type one; dismisses with the text to send.

    Enter on a saved reply sends it at once (that is what the list is for);
    "Own text…" moves to the field, where Enter or Send sends the typed text.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, status: Mapping[str, Any], call_id: str, caller: str) -> None:
        super().__init__()
        self.call_id = call_id
        self.caller = caller
        self.view = quick_reply_view.dialog_view(status)
        self.choices: list[dict[str, str]] = self.view["choices"]

    def compose(self) -> ComposeResult:
        with Vertical(id="calls-reply-dialog", classes="dialog"):
            yield Static(self.view["title"], classes="dialog-title")
            if self.caller:
                yield Static(Text(_plain(self.caller)), classes="dialog-copy")
            yield OptionList(
                *(Option(Text(_plain(choice["label"]))) for choice in self.choices),
                id="calls-reply-choices",
            )
            yield Input(
                placeholder=self.view["placeholder"], id="calls-reply-text",
                max_length=self.view["max_chars"],
            )
            yield Static("", id="calls-reply-error")
            with Horizontal(classes="dialog-actions"):
                yield Button(_("Cancel"), id="calls-reply-cancel")
                yield Button(_("Send"), variant="error", id="calls-reply-send")

    def on_mount(self) -> None:
        self.query_one("#calls-reply-error", Static).display = False
        choices = self.query_one("#calls-reply-choices", OptionList)
        if len(self.choices) > 1:
            choices.highlighted = 0
            choices.focus()
        else:  # no saved replies: only the own text remains
            choices.display = False
            self.query_one("#calls-reply-text", Input).focus()

    @on(OptionList.OptionSelected, "#calls-reply-choices")
    def choice_selected(self, event: OptionList.OptionSelected) -> None:
        if not 0 <= event.option_index < len(self.choices):
            return
        value = self.choices[event.option_index]["value"]
        if value == self.view["custom"]:
            self.query_one("#calls-reply-text", Input).focus()
        else:
            self.dismiss(value)

    @on(Button.Pressed, "#calls-reply-send")
    @on(Input.Submitted, "#calls-reply-text")
    def send(self) -> None:
        text = self.query_one("#calls-reply-text", Input).value
        error = quick_reply_view.custom_text_error(text)
        label = self.query_one("#calls-reply-error", Static)
        label.update(Text(error))
        label.display = bool(error)
        if not error:
            self.dismiss(text.strip())

    @on(Button.Pressed, "#calls-reply-cancel")
    def cancel_button(self) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class DialConfirmScreen(ModalScreen[bool]):
    """Ask before a number is dialed; a stray Enter must not place a call."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, number: str) -> None:
        super().__init__()
        self.number = number

    def compose(self) -> ComposeResult:
        shown = _plain(self.number)
        with Vertical(id="calls-confirm-dialog", classes="dialog"):
            yield Static(_("Place call?"), classes="dialog-title")
            yield Static(
                Text(_("Call {number} through the iPhone?").format(number=shown)),
                classes="dialog-copy",
            )
            with Horizontal(classes="dialog-actions"):
                yield Button(_("Cancel"), id="calls-confirm-cancel")
                yield Button(_("Call"), variant="primary", id="calls-confirm-call")

    def on_mount(self) -> None:
        self.query_one("#calls-confirm-cancel", Button).focus()

    @on(Button.Pressed, "#calls-confirm-cancel")
    def cancel_button(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#calls-confirm-call")
    def call_button(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class CallsScreen(ModalScreen[None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close", "Close", show=False),
        Binding("m", "toggle_mute", "Mute", show=False),
    ]
    # on_mount focuses the number field itself. Automatic focus would run
    # again on screen resume and could put the focus back into the empty
    # field after a connected call took it away.
    AUTO_FOCUS = ""

    def __init__(
        self,
        client: CallsClient,
        *,
        status: Mapping[str, Any],
        number: str = "",
        poll_seconds: float = _POLL_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__()
        self._shown = False  # composed and mounted; widgets exist
        self._client = client
        self._status: Mapping[str, Any] = dict(status)
        self._initial_number = phone_link_view.dialable(number)
        self._poll_seconds = poll_seconds
        self._clock = clock
        # The status's Calls1 state until ListCalls answers, so a call back
        # can ask for confirmation right away.
        self.snapshot = CallsSnapshot(state=str(status.get("calls_state") or "unknown"))
        self.loaded = False
        self.busy = False
        self._refreshing = False
        self._refresh_again = False
        self._contacts = ConversationState(select_first=False)
        # The text a picked suggestion put into the field: no new search.
        self._filled: str | None = None
        self._suggestions: list[str] = []
        # ListCallAudioDevices for the running call's switch.
        self.devices: dict[str, Any] = {}
        self._runner = TextualTaskRunner(self, group="calls")
        self._devices_runner = TextualTaskRunner(self, group="calls-devices")
        self._search_runner = TextualTaskRunner(self, group="calls-search")
        # Keypad tones: one SendTones at a time, keys pressed meanwhile follow
        # in order (phone_link_view.KeypadTones, shared with Qt and GTK).
        self._tones_runner = TextualTaskRunner(self, group="calls-tones")
        self._tones = phone_link_view.KeypadTones(
            self._send_tones, on_changed=self._render_tones_sent,
            on_error=lambda message: self.notify(
                _plain(message), severity="error", markup=False,
            ),
        )
        self._active_call = ""
        # The open "Decline with message" dialog and the call it is for.
        self._reply_screen: DeclineMessageScreen | None = None
        self._search_timer = TextualTimer(self, self._search_contacts)

    def compose(self) -> ComposeResult:
        with Vertical(id="calls-dialog", classes="dialog"):
            yield Static(_("Phone calls (experimental)"), classes="dialog-title")
            yield Static(_("Loading…"), id="calls-state")
            yield Static("", id="calls-list", classes="dialog-copy")
            with Horizontal(id="calls-reply-row"):
                yield Button(
                    quick_reply_view.button_label(), variant="error", id="calls-reply",
                )
            with Horizontal(id="calls-tones-row"):
                yield Input(
                    placeholder=_("Keypad tones (0-9 * #)"), id="calls-tones",
                    max_length=MAX_DTMF_TONES, restrict=r"[0-9*#]*",
                )
                yield Button(_("Send Tones"), id="calls-tones-send")
            yield Static("", id="calls-tones-sent", classes="dialog-copy")
            with Vertical(id="calls-audio"):
                for direction in call_audio_view.DIRECTIONS:
                    with Horizontal(classes="calls-audio-row"):
                        yield Static(
                            call_audio_view.label(direction), classes="calls-audio-label",
                        )
                        yield DeviceSelect(
                            id=f"calls-audio-{direction}", classes="call-audio-select",
                        )
                yield Static("", id="calls-audio-text", classes="dialog-copy")
                with Horizontal(id="calls-mute-row"):
                    yield Button(call_audio_view.mute_label(False), id="calls-mute")
                    yield Static("", id="calls-mute-hint")
            yield Static(_("Number or name"), classes="field-label")
            yield Input(
                value=self._initial_number, placeholder="+1 555 123 4567",
                id="calls-number", max_length=MAX_QUERY,
            )
            yield OptionList(id="calls-suggestions")
            with Horizontal(classes="dialog-actions"):
                yield Button(_("Close"), id="calls-close")
                yield Button(_("Hang Up"), variant="error", id="calls-hangup")
                yield Button(_("Decline"), variant="error", id="calls-decline")
                yield Button(_("Hold"), id="calls-hold")
                yield Button(_("Answer"), variant="success", id="calls-answer")
                yield Button(_("Call"), variant="primary", id="calls-dial")

    def on_mount(self) -> None:
        self._shown = True
        if self._initial_number:
            self._filled = self._initial_number
            self.call_after_refresh(self.dial)
        self.query_one("#calls-suggestions", OptionList).display = False
        # Now, not deferred like Input.focus(): an active call read back
        # first must find the field focused to take the focus off it.
        self.set_focus(self.query_one("#calls-number", Input))
        self._update_view()
        self.refresh_calls()
        self.set_interval(self._poll_seconds, self.refresh_calls)
        self.set_interval(_TICK_SECONDS, self._tick)

    # ---- the app's side -------------------------------------------------

    def status_changed(self, status: Mapping[str, Any]) -> None:
        """A new GetStatus: the readiness hint and buttons follow it."""
        self._status = dict(status)
        self._update_view()

    @property
    def hint(self) -> str:
        return state_text(self._status, self.snapshot)

    # ---- loading --------------------------------------------------------

    def refresh_calls(self) -> None:
        """Read ListCalls once; a request while one runs reads once more after."""
        if self._refreshing:
            self._refresh_again = True
            return
        self._refreshing = True
        self._runner.submit(
            self._client.calls, self._show, self._show_error, self._refresh_finished,
        )

    def _refresh_finished(self) -> None:
        self._refreshing = False
        if self._refresh_again:
            self._refresh_again = False
            self.refresh_calls()

    def _show(self, snapshot: object) -> None:
        if not isinstance(snapshot, CallsSnapshot):
            return
        previous = self.snapshot.audio
        self.snapshot, self.loaded = snapshot, True
        if snapshot.calls and snapshot.audio is not None and snapshot.audio != previous:
            self._load_devices()  # a call started or its chosen/used device changed
        self._update_view()

    def _load_devices(self) -> None:
        def loaded(devices: object) -> None:
            if isinstance(devices, dict):
                self.devices = devices
                self._render_audio()

        self._devices_runner.submit(self._client.call_audio_devices, loaded, lambda _m: None)

    def _show_error(self, message: str) -> None:
        # No stale calls or buttons after ListCalls failed.
        self.snapshot, self.loaded = CallsSnapshot(state="unavailable"), True
        self._update_view(error=message or _("Phone calls are unavailable"))

    # ---- rendering ------------------------------------------------------

    def _update_view(self, *, error: str = "") -> None:
        if not self._shown or not self.is_attached:
            return
        snapshot = self.snapshot
        state = self.query_one("#calls-state", Static)
        list_view = self.query_one("#calls-list", Static)
        if not self.loaded:
            state.update(_("Loading…"))
            list_view.update("")
        else:
            # Caller names and numbers come from the phone and contacts.
            # Render them as plain Text: a str would be parsed as Textual
            # markup, so a contact named "[@click=app.quit]x[/]" would
            # become an action link.
            state.update(Text(_plain(error or self.hint)))
            list_view.update(calls_text(snapshot, self._clock()))
        state.display = bool(error or self.hint) or not self.loaded
        list_view.display = self.loaded and (bool(snapshot.calls) or not state.display)
        list_view.set_class(bool(snapshot.calls), "in-call")
        self._render_audio()
        self._follow_active_call()
        self._render_buttons(failed=bool(error))

    def _render_audio(self) -> None:
        if not self._shown or not self.is_attached:
            return
        audio = self.snapshot.audio if self.snapshot.calls else None
        view = call_audio_view.call_view(audio, self.devices)
        self.query_one("#calls-audio").display = view["supported"] is True
        lines = [row["label"] + ": " + row["text"] for row in view["rows"]]
        if view["hint"]:
            lines.append(view["hint"])
        if view["rows"]:
            lines.append(view["call_hint"])
        self.query_one("#calls-audio-text", Static).update(
            Text("\n".join(_plain(line) for line in lines))
        )
        for row in view["rows"]:
            self.query_one(f"#calls-audio-{row['direction']}", DeviceSelect).show(row)
        offered = self._mute_view()
        mute = offered or view["mute"]
        self.query_one("#calls-mute-row").display = offered is not None
        # The key is part of the label, as in the recent calls' buttons.
        self.query_one("#calls-mute", Button).label = f"{mute['label']}  m"
        self.query_one("#calls-mute-hint", Static).update(Text(_plain(mute["hint"])))

    def _follow_active_call(self) -> None:
        active = active_call(self.snapshot)
        call_id = active.call_id if active is not None else ""
        if call_id and call_id != self._active_call:
            # A call just connected: an empty number field must not swallow
            # the keypad keys meant for the call's menu.
            number = self.query_one("#calls-number", Input)
            if self.focused is number and not number.value:
                self.set_focus(None)
        self._active_call = call_id
        self._tones.follow(call_id)
        self._render_tones_sent()

    def _render_tones_sent(self) -> None:
        if not self._shown or not self.is_attached:
            return
        text = phone_link_view.tones_feedback(self._tones.sent)
        sent = self.query_one("#calls-tones-sent", Static)
        sent.update(Text(text))
        sent.display = bool(text) and bool(self._active_call)

    def _render_buttons(self, *, failed: bool = False) -> None:
        snapshot, busy = self.snapshot, self.busy or failed
        answer = self.query_one("#calls-answer", Button)
        answer.display = ringing_call(snapshot) is not None
        answer.disabled = busy or not answer.display
        target = hangup_target(snapshot)
        hangup = self.query_one("#calls-hangup", Button)
        hangup.display = target is not None
        hangup.disabled = busy or target is None
        now = self._clock()
        hangup.label = (
            phone_link_view.call_card(target.to_dict(), now)["hangup"]
            if target is not None else _("Hang Up")
        )
        waiting = decline_target(snapshot)
        decline = self.query_one("#calls-decline", Button)
        decline.display = waiting is not None
        decline.disabled = busy or waiting is None
        if waiting is not None:
            decline.label = phone_link_view.call_card(waiting.to_dict(), now)["hangup"]
        held = hold_target(snapshot)
        hold = self.query_one("#calls-hold", Button)
        hold.display = held is not None
        hold.disabled = busy or held is None
        hold.label = (
            phone_link_view.call_card(held.to_dict(), now)["hold"]
            if held is not None else _("Hold")
        )
        for direction in call_audio_view.DIRECTIONS:
            self.query_one(f"#calls-audio-{direction}", DeviceSelect).disabled = busy
        self.query_one("#calls-mute", Button).disabled = busy or self._mute_view() is None
        message = message_target(self._status, snapshot)
        self.query_one("#calls-reply-row").display = message is not None
        self.query_one("#calls-reply", Button).disabled = busy or message is None
        reply = self._reply_screen
        if reply is not None and (message is None or message.call_id != reply.call_id):
            # The call stopped ringing (answered, declined, gone): nothing
            # left to decline, so the dialog closes without sending.
            self._reply_screen = None
            if reply is self.app.screen:
                reply.dismiss(None)
        active = active_call(snapshot)
        self.query_one("#calls-tones-row").display = active is not None
        # Tones queue up behind a running request, so busy does not block them.
        self.query_one("#calls-tones-send", Button).disabled = failed or active is None
        dial = self.query_one("#calls-dial", Button)
        dial.disabled = busy or bool(self.hint)
        dial.display = not snapshot.calls or bool(self.query_one("#calls-number", Input).value)

    def _tick(self) -> None:
        """The active call's duration, without reading ListCalls."""
        if self.loaded and self.snapshot.calls:
            self.query_one("#calls-list", Static).update(
                calls_text(self.snapshot, self._clock())
            )

    # ---- actions --------------------------------------------------------

    def _act(
        self, operation: Callable[[], object], done: str,
        failure: Callable[[str], str] = lambda message: message,
        severity: SeverityLevel = "error",
    ) -> None:
        if self.busy:
            return
        self.busy = True
        self._render_buttons()

        def succeeded(_value: object) -> None:
            self.notify(done, markup=False)

        def failed(message: str) -> None:
            self.notify(_plain(failure(message)), severity=severity, markup=False)

        def finished() -> None:
            self.busy = False
            self._render_buttons()
            self.refresh_calls()

        self._runner.submit(operation, succeeded, failed, finished)

    @on(Button.Pressed, "#calls-dial")
    @on(Input.Submitted, "#calls-number")
    def dial(self) -> None:
        number = phone_link_view.dialable(self.query_one("#calls-number", Input).value)
        if not number:
            self.notify(_("Enter a number to dial"), severity="warning", markup=False)
            return
        hint = self.hint
        if hint:
            self.notify(_plain(hint), severity="warning", markup=False)
            return

        def confirmed(accepted: bool | None) -> None:
            if accepted:
                self._act(lambda: self._client.dial(number), _("Calling…"))

        self.app.push_screen(DialConfirmScreen(number), confirmed)

    @on(Button.Pressed, "#calls-answer")
    def answer(self) -> None:
        call_id = ringing_call(self.snapshot)
        if call_id is not None:
            self._act(lambda: self._client.answer_call(call_id), _("Answered"))

    @on(Button.Pressed, "#calls-hold")
    def hold(self) -> None:
        target = hold_target(self.snapshot)
        if target is None:
            return
        done = _("Resumed") if target.state == "held" else _("On hold")
        self._act(self._client.swap_calls, done)

    @on(Button.Pressed, "#calls-hangup")
    def hangup(self) -> None:
        target = hangup_target(self.snapshot)
        if target is None:
            return
        call_id = target.call_id
        done = _("Declined") if target.ringing else _("Hung up")
        self._act(lambda: self._client.hangup_call(call_id), done)

    @on(Button.Pressed, "#calls-decline")
    def decline(self) -> None:
        target = decline_target(self.snapshot)
        if target is None:
            return
        call_id = target.call_id
        self._act(lambda: self._client.hangup_call(call_id), _("Declined"))

    def _mute_view(self) -> dict[str, Any] | None:
        """The mute button's view, offered only for an active call whose
        microphone stream exists and only where the daemon can mute.

        The daemon refuses mute (NotReady) before the call audio is there,
        which also covers a call that is still ringing."""
        if active_call(self.snapshot) is None:
            return None
        view = call_audio_view.mute(self.snapshot.audio)
        return view if view["available"] else None

    @on(Button.Pressed, "#calls-mute")
    def toggle_mute(self) -> None:
        view = self._mute_view()
        if view is None:
            return
        muted = not view["muted"]
        # A refusal (NotReady: the call audio went away, PipeWire cannot be
        # read) is a notice, not an error: the next ListCalls shows the state.
        self._act(
            lambda: self._client.set_call_muted(muted),
            call_audio_view.mute_hint(muted),
            failure=call_audio_view.mute_failure_text, severity="warning",
        )

    def action_toggle_mute(self) -> None:
        self.toggle_mute()

    @on(Button.Pressed, "#calls-reply")
    def decline_with_message(self) -> None:
        target = message_target(self._status, self.snapshot)
        if target is None or self.busy or self._reply_screen is not None:
            return
        call_id = target.call_id
        caller = phone_link_view.call_card(target.to_dict(), self._clock())["title"]
        screen = DeclineMessageScreen(self._status, call_id, str(caller or target.number))

        def chosen(text: str | None) -> None:
            if self._reply_screen is screen:
                self._reply_screen = None
            current = message_target(self._status, self.snapshot)
            if not text or current is None or current.call_id != call_id:
                return
            self._act(
                lambda: self._client.decline_call_with_message(call_id, text),
                quick_reply_view.sent_text(), quick_reply_view.failure_text,
            )

        self._reply_screen = screen
        self.app.push_screen(screen, chosen)

    @on(Button.Pressed, "#calls-tones-send")
    @on(Input.Submitted, "#calls-tones")
    def send_tones(self) -> None:
        field = self.query_one("#calls-tones", Input)
        target = active_call(self.snapshot)
        if target is not None and self._tones.press(target.call_id, field.value):
            field.value = ""

    def on_key(self, event: events.Key) -> None:
        """During an active call, 0-9, * and # are keypad tones, unless a
        text field has the focus (as in the Qt and GTK clients)."""
        if event.character not in phone_link_view.TONE_KEYS or isinstance(self.focused, Input):
            return
        target = active_call(self.snapshot)
        if target is not None and self._tones.press(target.call_id, event.character):
            event.stop()
            event.prevent_default()

    def _send_tones(self, call_id: str, tones: str, done, failed) -> None:
        self._tones_runner.submit(
            lambda: self._client.send_call_tones(call_id, tones), done, failed,
        )

    @on(Select.Changed, ".call-audio-select")
    def device_changed(self, event: Select.Changed) -> None:
        """Switch the running call to another speaker or microphone."""
        select, name = event.select, event.value
        audio = self.snapshot.audio
        if not isinstance(select, DeviceSelect) or audio is None or not isinstance(name, str):
            return
        direction = select.direction
        route = audio.output if direction == "output" else audio.input
        if not direction or name == route.selected:
            return
        self._act(
            lambda: self._client.set_call_audio_device_for_call(direction, name),
            call_audio_view.call_hint(),
        )

    # ---- contact suggestions -------------------------------------------

    @on(Input.Changed, "#calls-number")
    def number_changed(self, event: Input.Changed) -> None:
        self.query_one("#calls-dial", Button).display = not self.snapshot.calls or bool(event.value)
        self._search_timer.stop()
        self._contacts.begin_contact_search("")
        filled, self._filled = self._filled, None
        self._render_suggestions()
        if event.value != filled:
            self._search_timer.start(_SEARCH_DELAY_MS)

    def _search_contacts(self) -> None:
        text = self.query_one("#calls-number", Input).value.strip()
        request = self._contacts.begin_contact_search(text if len(text) >= 2 else "")
        if request is None:
            self._render_suggestions()
            return

        def found(matches: object) -> None:
            results = [
                (str(name), str(address))
                for name, address in (matches if isinstance(matches, list) else [])
            ]
            if self._contacts.apply_contact_results(request, results):
                self._render_suggestions()

        self._search_runner.submit(
            lambda: self._client.find_contacts(request.query), found, lambda _m: None,
        )

    def _render_suggestions(self) -> None:
        options = self.query_one("#calls-suggestions", OptionList)
        rows = phone_link_view.dial_suggestions(self._contacts.contact_result_rows())
        options.clear_options()
        for row in rows:
            label = Text(_plain(row["name"]))
            label.append(f"  {_plain(row['address'])}", style="dim")
            options.add_option(Option(label))
        self._suggestions = [row["address"] for row in rows]
        options.display = bool(rows)

    @on(OptionList.OptionSelected, "#calls-suggestions")
    def suggestion_selected(self, event: OptionList.OptionSelected) -> None:
        addresses = self._suggestions
        if not 0 <= event.option_index < len(addresses):
            return
        number = phone_link_view.dialable(addresses[event.option_index])
        field = self.query_one("#calls-number", Input)
        self._filled = number
        field.value = number
        field.cursor_position = len(number)
        field.focus()

    # ---- closing --------------------------------------------------------

    @on(Button.Pressed, "#calls-close")
    def close_button(self) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
