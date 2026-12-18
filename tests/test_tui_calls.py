"""Optional calls panel in the Textual client, driven by a fake backend."""
from __future__ import annotations

import asyncio
import threading
import time

from textual.widgets import Button, Input, Static

from blueferry.client import BackendError
from blueferry.models import BackendStatus, CallsSnapshot
from blueferry.tui import BlueFerryApp, TuiState
from blueferry.tui_calls import (
    CallsScreen,
    DeclineMessageScreen,
    DialConfirmScreen,
    calls_text,
    hangup_target,
    hold_target,
    ringing_call,
    state_text,
)


def _snapshot(*calls, state="ready"):
    return CallsSnapshot.from_dict({"state": state, "calls": [
        {"call_id": call_id, "state": call_state, "number": "+41791234567",
         "contact_name": name, "first_seen": "2026-10-27T10:00:00+00:00"}
        for call_id, call_state, name in calls
    ]})


_NOW = 1_793_095_265.0  # 2026-10-27T10:01:05+00:00


def test_panel_text_uses_the_shared_call_card_wording() -> None:
    ringing = _snapshot(("voicecall01", "incoming", "Alice\x1b[2J"))
    busy = _snapshot(("voicecall01", "active", ""), ("voicecall02", "held", ""))

    text = calls_text(ringing, _NOW).plain
    assert "Incoming call…" in text and "+41791234567" in text and "\x1b" not in text
    busy_text = calls_text(busy, _NOW).plain
    assert "1:05" in busy_text and "On hold" in busy_text
    assert ringing_call(ringing) == "voicecall01"
    assert hangup_target(ringing).call_id == "voicecall01"
    assert ringing_call(busy) is None
    assert hold_target(busy).call_id == "voicecall01"
    assert calls_text(_snapshot(state="unavailable"), _NOW).plain == "No active calls"


def test_state_text_follows_calls_hint_and_keeps_special_states() -> None:
    on = {"calls_enabled": True}
    assert state_text(on, _snapshot()) == ""
    assert "oFono" in state_text(on, _snapshot(state="unavailable"))
    assert "Settings" in state_text({"calls_enabled": False}, _snapshot(state="disabled"))
    assert "-P hfp" in state_text(on, _snapshot(state="bluez_conflict"))


def test_tone_field_keeps_only_keypad_characters() -> None:
    from blueferry.phone_link_view import dial_tones

    assert dial_tones("1a2*#b +") == "12*#"
    assert len(dial_tones("1" * 50)) == 32
    assert dial_tones(None) == ""


def test_hang_up_prefers_the_active_call_and_never_hangs_up_all() -> None:
    held_first = _snapshot(("voicecall02", "held", ""), ("voicecall01", "active", ""))
    waiting = _snapshot(("voicecall01", "active", ""), ("voicecall02", "waiting", "Bob"))
    held_only = _snapshot(("voicecall02", "held", ""), ("voicecall03", "held", ""))

    assert hangup_target(held_first).call_id == "voicecall01"
    assert hangup_target(waiting).call_id == "voicecall01"
    assert hangup_target(held_only).call_id == "voicecall02"
    assert hangup_target(_snapshot()) is None


class _Backend:
    def __init__(self, *, enabled=True) -> None:
        self.enabled = enabled
        self.requests: list[tuple] = []
        self.snapshot = _snapshot(("voicecall01", "incoming", "Alice"))
        self.contacts: dict[str, list[tuple[str, str]]] = {}
        self.extra: dict = {}
        self.mute_error = ""

    def status(self) -> BackendStatus:
        return BackendStatus(
            daemon=True, map=True, calls_enabled=self.enabled,
            calls_state="ready" if self.enabled else "disabled", extra=dict(self.extra),
        )

    def threads(self, limit: int = 1000):
        return []

    def calls(self) -> CallsSnapshot:
        return self.snapshot

    def dial(self, number: str) -> str:
        if number == "999":
            raise BackendError("phone number is invalid")
        self.requests.append(("dial", number))
        return "voicecall02"

    def answer_call(self, call_id: str) -> None:
        self.requests.append(("answer", call_id))

    def hangup_call(self, call_id: str) -> None:
        self.requests.append(("hangup", call_id))

    def hangup_all_calls(self) -> None:
        self.requests.append(("hangup_all",))

    def swap_calls(self) -> None:
        self.requests.append(("swap",))

    def send_call_tones(self, call_id: str, tones: str) -> None:
        self.requests.append(("tones", call_id, tones))

    def find_contacts(self, query: str) -> list[tuple[str, str]]:
        self.requests.append(("find", query))
        return self.contacts.get(query, [])

    def call_audio_devices(self) -> dict:
        self.requests.append(("devices",))
        return {"outputs": [{"name": "alsa_output.a50", "description": "A50 [b]Chat[/b]"}],
                "inputs": []}

    def set_call_audio_device_for_call(self, direction: str, name: str) -> None:
        self.requests.append(("call_audio", direction, name))

    def set_call_muted(self, muted: bool) -> None:
        if self.mute_error:
            raise BackendError(self.mute_error)
        self.requests.append(("mute", muted))

    def decline_call_with_message(self, call_id: str, text: str) -> None:
        if text == "fail":
            raise BackendError("The call was declined, but the message was not sent: busy")
        self.requests.append(("decline_message", call_id, text))


def _run(coroutine) -> None:
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(coroutine)
    finally:
        loop.close()


async def _until(pilot, predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        await pilot.pause(0.05)
    assert predicate()


def _confirm_shown(app) -> bool:
    screen = app.screen
    return isinstance(screen, DialConfirmScreen) and bool(screen.query("#calls-confirm-call"))


def test_calls_panel_answers_dials_and_hangs_up() -> None:
    async def scenario() -> None:
        backend = _Backend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 36)) as pilot:
            await _until(pilot, lambda: app.state.status.calls_enabled)
            app.set_focus(None)
            await pilot.press("c")
            await _until(pilot, lambda: isinstance(app.screen, CallsScreen))
            screen = app.screen
            await _until(pilot, lambda: not screen.query_one("#calls-answer", Button).disabled)
            assert "Alice" in str(screen.query_one("#calls-list", Static).render())
            assert screen.query_one("#calls-answer", Button).display
            assert not screen.query_one("#calls-hold", Button).display
            assert not screen.query_one("#calls-dial", Button).display

            screen.answer()
            await _until(pilot, lambda: ("answer", "voicecall01") in backend.requests)
            screen.query_one("#calls-number", Input).value = "+41 79 000 00 00"
            await _until(pilot, lambda: screen.query_one("#calls-dial", Button).display)
            screen.dial()
            await _until(pilot, lambda: _confirm_shown(app))
            assert "+41790000000" in str(app.screen.query_one(".dialog-copy", Static).render())
            app.screen.action_cancel()
            await _until(pilot, lambda: app.screen is screen)
            assert not any(request[0] == "dial" for request in backend.requests)
            screen.dial()
            await _until(pilot, lambda: _confirm_shown(app))
            app.screen.call_button()
            await _until(pilot, lambda: ("dial", "+41790000000") in backend.requests)
            screen.hangup()
            await _until(pilot, lambda: ("hangup", "voicecall01") in backend.requests)

            screen.query_one("#calls-number", Input).value = "999"
            screen.dial()
            await _until(pilot, lambda: _confirm_shown(app))
            app.screen.call_button()
            await pilot.pause(0.2)
            assert ("dial", "999") not in backend.requests
            screen.action_close()
            await _until(pilot, lambda: not isinstance(app.screen, CallsScreen))

    _run(scenario())


class _CallsMonitor:
    def __init__(self) -> None:
        self.pending = False

    def pump(self):
        return False, None

    def take_calls_changed(self) -> bool:
        pending, self.pending = self.pending, False
        return pending

    def take_tether_changed(self) -> bool:
        return False

    def close(self) -> None:
        pass


def test_calls_changed_announces_a_new_ringing_call_once() -> None:
    async def scenario() -> None:
        backend = _Backend()
        monitor = _CallsMonitor()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: monitor)
        notices = []
        app.notify = lambda message, **_kwargs: notices.append(message)
        async with app.run_test(size=(120, 36)) as pilot:
            await _until(pilot, lambda: app.state.status.calls_enabled)
            monitor.pending = True
            await _until(pilot, lambda: bool(notices))
            monitor.pending = True
            await pilot.pause(0.5)
            assert notices == ["Incoming call · press c"]

    _run(scenario())


def test_calls_key_explains_the_opt_in_when_disabled() -> None:
    async def scenario() -> None:
        backend = _Backend(enabled=False)
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.3)
            app.set_focus(None)
            app.action_calls()
            await pilot.pause(0.1)
            assert not isinstance(app.screen, CallsScreen)
            assert backend.requests == []

    _run(scenario())


def test_caller_text_is_never_parsed_as_markup() -> None:
    """A hostile contact name must neither link an action nor hide calls."""

    async def scenario() -> None:
        backend = _Backend()
        backend.snapshot = _snapshot(
            ("voicecall01", "incoming", "[@click=app.quit]x[/]"),
            ("voicecall02", "held", "Bob [/nope]"),
        )
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 36)) as pilot:
            await _until(pilot, lambda: app.state.status.calls_enabled)
            app.set_focus(None)
            await pilot.press("c")
            await _until(pilot, lambda: isinstance(app.screen, CallsScreen))
            screen = app.screen
            await _until(pilot, lambda: not screen.query_one("#calls-answer", Button).disabled)
            rendered = screen.query_one("#calls-list", Static).render()
            text = rendered.plain if hasattr(rendered, "plain") else str(rendered)
            assert "[@click=app.quit]x[/]" in text
            assert "Bob [/nope]" in text
            assert all(
                "@click" not in str(getattr(span.style, "meta", "") or "")
                for span in getattr(rendered, "spans", [])
            )
            assert app.is_running

    _run(scenario())


def test_backend_error_toast_is_not_parsed_as_markup() -> None:
    async def scenario() -> None:
        backend = _Backend()

        def failing_dial(_number: str) -> str:
            raise BackendError("[@click=app.quit]boom[/]")

        backend.dial = failing_dial
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 36)) as pilot:
            await _until(pilot, lambda: app.state.status.calls_enabled)
            app.set_focus(None)
            await pilot.press("c")
            await _until(pilot, lambda: isinstance(app.screen, CallsScreen))
            screen = app.screen
            seen = []
            screen.notify = lambda message, **kwargs: seen.append((message, kwargs))
            screen.query_one("#calls-number", Input).value = "123"
            screen.dial()
            await _until(pilot, lambda: _confirm_shown(app))
            app.screen.call_button()
            await _until(pilot, lambda: bool(seen))
            assert seen[0][1].get("markup") is False

    _run(scenario())


def test_help_lists_the_calls_key_only_when_calls_are_on() -> None:
    from blueferry.tui import HelpScreen

    for enabled in (False, True):
        async def scenario(enabled=enabled) -> None:
            backend = _Backend(enabled=enabled)
            app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
            async with app.run_test(size=(120, 36)) as pilot:
                await _until(pilot, lambda: app.state.status.daemon)
                app.set_focus(None)
                app.action_help()
                await _until(pilot, lambda: isinstance(app.screen, HelpScreen)
                             and bool(app.screen.query(".dialog-copy")))
                text = str(app.screen.query_one(".dialog-copy", Static).render())
                assert ("Phone calls" in text) is enabled

        _run(scenario())


async def _open_calls(app, pilot) -> CallsScreen:
    await _until(pilot, lambda: app.state.status.calls_enabled)
    app.set_focus(None)
    await pilot.press("c")
    await _until(pilot, lambda: isinstance(app.screen, CallsScreen))
    screen = app.screen
    await _until(pilot, lambda: screen.loaded)
    return screen


def test_hold_resume_and_keypad_tones_for_the_active_call() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.snapshot = _snapshot(("voicecall01", "active", "Alice"))
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_calls(app, pilot)
            hold = screen.query_one("#calls-hold", Button)
            assert str(hold.label) == "Hold" and not hold.disabled
            assert str(screen.query_one("#calls-hangup", Button).label) == "Hang Up"
            assert screen.query_one("#calls-tones-row").display
            screen.hold()
            await _until(pilot, lambda: ("swap",) in backend.requests)

            field = screen.query_one("#calls-tones", Input)
            field.focus()
            await pilot.press("1", "x", "2", "#", "enter")
            await _until(pilot, lambda: ("tones", "voicecall01", "12#") in backend.requests)
            await _until(pilot, lambda: field.value == "")

            backend.snapshot = _snapshot(("voicecall01", "held", "Alice"))
            screen.refresh_calls()
            await _until(pilot, lambda: str(hold.label) == "Resume")
            assert not screen.query_one("#calls-tones-row").display
            assert backend.requests.count(("hangup_all",)) == 0

    _run(scenario())


def test_buttons_stay_disabled_while_an_action_runs_even_if_status_changes() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.snapshot = _snapshot(("voicecall01", "active", "Alice"))
        release = threading.Event()
        started = threading.Event()

        def slow_hangup(call_id: str) -> None:
            started.set()
            release.wait(5)
            backend.requests.append(("hangup", call_id))

        backend.hangup_call = slow_hangup
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_calls(app, pilot)
            screen.hangup()
            await _until(pilot, started.is_set)
            screen.status_changed(app.state.status.to_dict())
            screen.refresh_calls()
            await pilot.pause(0.2)
            for selector in ("#calls-hangup", "#calls-hold", "#calls-dial"):
                assert screen.query_one(selector, Button).disabled, selector
            # Keypad tones queue up on their own and stay usable.
            assert not screen.query_one("#calls-tones-send", Button).disabled
            screen.hangup()  # ignored while busy
            release.set()
            await _until(pilot, lambda: not screen.busy)
            assert backend.requests.count(("hangup", "voicecall01")) == 1
            assert not screen.query_one("#calls-hangup", Button).disabled

    _run(scenario())


def test_late_answers_after_closing_the_panel_are_dropped() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.snapshot = _snapshot(("voicecall01", "active", "Alice"))
        release = threading.Event()
        blocked = threading.Event()
        original_calls = backend.calls

        def slow_calls():
            if blocked.is_set():
                release.wait(5)
            return original_calls()

        def slow_swap() -> None:
            release.wait(5)
            raise BackendError("too late")

        backend.calls = slow_calls
        backend.swap_calls = slow_swap
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        notices = []
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_calls(app, pilot)
            screen.notify = lambda message, **_kw: notices.append(message)
            blocked.set()
            screen.refresh_calls()
            screen.hold()
            screen.action_close()
            await _until(pilot, lambda: not screen.is_attached)
            release.set()
            await pilot.pause(0.3)
            assert app.is_running
            assert notices == []

    _run(scenario())


def test_dial_suggestions_offer_phone_numbers_and_ignore_stale_results() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.snapshot = _snapshot()
        backend.contacts = {
            "An": [("[b]Ana[/b]", "+41 79 111 22 33"), ("Ana", "ana@icloud.com")],
        }
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_calls(app, pilot)
            field = screen.query_one("#calls-number", Input)
            field.focus()
            await pilot.press("A", "n")
            options = screen.query_one("#calls-suggestions")
            await _until(pilot, lambda: options.option_count == 1)
            assert options.display
            assert "[b]Ana[/b]" in options.get_option_at_index(0).prompt.plain
            options.highlighted = 0
            options.action_select()
            await _until(pilot, lambda: field.value == "+41791112233")
            await pilot.pause(0.4)
            assert not options.display
            assert backend.requests.count(("find", "An")) == 1

            # A reply for a query the user has typed past is not shown.
            request = screen._contacts.begin_contact_search("Old")
            screen._contacts.begin_contact_search("Newer")
            assert not screen._contacts.apply_contact_results(request, [("X", "1")])

    _run(scenario())


def test_calls_disabled_hint_names_the_setting() -> None:
    async def scenario() -> None:
        backend = _Backend(enabled=False)
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        seen = []
        app.notify = lambda message, **kwargs: seen.append((message, kwargs))
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.3)
            app.set_focus(None)
            app.action_calls()
            await pilot.pause(0.1)
            assert seen and "Calls & Audio" in seen[-1][0]
            assert seen[-1][1].get("markup") is False

    _run(scenario())


def test_a_waiting_call_can_be_declined_while_another_is_active() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.snapshot = _snapshot(
            ("voicecall01", "active", "Alice"), ("voicecall02", "waiting", "Bob"),
        )
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_calls(app, pilot)
            decline = screen.query_one("#calls-decline", Button)
            await _until(pilot, lambda: decline.display and not decline.disabled)
            assert str(decline.label) == "Decline"
            assert str(screen.query_one("#calls-hangup", Button).label) == "Hang Up"
            screen.decline()
            await _until(pilot, lambda: ("hangup", "voicecall02") in backend.requests)
            assert ("hangup", "voicecall01") not in backend.requests

            # Only one ringing call and nothing connected: Hang Up declines it.
            backend.snapshot = _snapshot(("voicecall02", "incoming", "Bob"))
            screen.refresh_calls()
            await _until(pilot, lambda: not decline.display)
            assert str(screen.query_one("#calls-hangup", Button).label) == "Decline"

    _run(scenario())


def _audio_snapshot(audio, *calls):
    snapshot = _snapshot(*calls)
    return CallsSnapshot.from_dict({
        "state": "ready", "calls": [call.to_dict() for call in snapshot.calls], "audio": audio,
    })


def test_running_call_shows_and_switches_its_audio_devices() -> None:
    from blueferry.tui_call_audio import DeviceSelect

    async def scenario() -> None:
        backend = _Backend()
        backend.snapshot = _snapshot(("voicecall01", "active", "Alice"))  # an older daemon
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await _open_calls(app, pilot)
            assert not screen.query_one("#calls-audio").display
            assert ("devices",) not in backend.requests

            backend.snapshot = _audio_snapshot(
                {"state": "ready",
                 "output": {"stream": True, "description": "Built-in [i]Audio[/i]"},
                 "input": {"stream": True, "description": "Webcam"}},
                ("voicecall01", "active", "Alice"),
            )
            screen.refresh_calls()
            await _until(pilot, lambda: ("devices",) in backend.requests)
            speaker = screen.query_one("#calls-audio-output", DeviceSelect)
            await _until(pilot, lambda: len(speaker.choices) == 2)
            assert screen.query_one("#calls-audio").display
            text = str(screen.query_one("#calls-audio-text", Static).render())
            assert "Speaker: Built-in [i]Audio[/i]" in text
            assert "Applies to this call only." in text
            assert speaker.value == ""
            await pilot.pause(0.2)
            assert not [r for r in backend.requests if r[0] == "call_audio"]

            speaker.value = "alsa_output.a50"
            await _until(
                pilot, lambda: ("call_audio", "output", "alsa_output.a50") in backend.requests,
            )

            backend.snapshot = _audio_snapshot({"state": "idle"})
            screen.refresh_calls()
            await _until(pilot, lambda: not screen.query_one("#calls-audio").display)

    _run(scenario())


def test_keypad_keys_send_tones_to_the_active_call_unless_a_field_has_focus() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.snapshot = _snapshot(("voicecall01", "active", "Alice"))
        release = threading.Event()
        original = backend.send_call_tones

        def slow_tones(call_id: str, tones: str) -> None:
            release.wait(5)
            original(call_id, tones)

        backend.send_call_tones = slow_tones
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_calls(app, pilot)
            # The empty number field gave up the focus when the call connected
            # (after the snapshot rendered, which may lag the screen opening).
            await _until(pilot, lambda: not isinstance(screen.focused, Input))
            await pilot.press("1", "2", "#")
            release.set()
            await _until(pilot, lambda: [r for r in backend.requests if r[0] == "tones"] == [
                ("tones", "voicecall01", "1"), ("tones", "voicecall01", "2#"),
            ])
            await _until(pilot, lambda: "Sent: 1 2 #" in str(
                screen.query_one("#calls-tones-sent", Static).render()))

            screen.query_one("#calls-number", Input).focus()
            await pilot.press("5")
            await pilot.pause(0.2)
            assert screen.query_one("#calls-number", Input).value == "5"
            assert ("tones", "voicecall01", "5") not in backend.requests

    _run(scenario())


def test_keypad_keys_dial_while_no_call_is_active() -> None:
    async def scenario() -> None:
        backend = _Backend()  # one ringing call only
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_calls(app, pilot)
            await pilot.press("4")
            await pilot.pause(0.2)
            assert screen.query_one("#calls-number", Input).value == "4"
            assert not [r for r in backend.requests if r[0] == "tones"]

    _run(scenario())


def test_mute_toggles_the_running_call_only_where_the_daemon_can() -> None:
    async def scenario() -> None:
        backend = _Backend()
        audio = {"state": "ready", "output": {"stream": True, "description": "A50"},
                 "input": {"stream": True, "description": "Webcam"}}
        backend.snapshot = _audio_snapshot(audio, ("voicecall01", "active", "Alice"))
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await _open_calls(app, pilot)
            # An older daemon reports no audio.muted: no button, the key does nothing.
            assert not screen.query_one("#calls-mute-row").display
            app.set_focus(None)
            await pilot.press("m")
            await pilot.pause(0.2)
            assert not [r for r in backend.requests if r[0] == "mute"]

            backend.snapshot = _audio_snapshot(
                {**audio, "muted": False}, ("voicecall01", "active", "Alice"),
            )
            screen.refresh_calls()
            mute = screen.query_one("#calls-mute", Button)
            await _until(pilot, lambda: screen.query_one("#calls-mute-row").display)
            assert str(mute.label) == "Mute  m" and not mute.disabled
            screen.toggle_mute()
            await _until(pilot, lambda: ("mute", True) in backend.requests)

            backend.snapshot = _audio_snapshot(
                {**audio, "muted": True}, ("voicecall01", "active", "Alice"),
            )
            screen.refresh_calls()
            await _until(pilot, lambda: str(mute.label) == "Unmute  m")
            assert "muted for this call" in str(
                screen.query_one("#calls-mute-hint", Static).render())
            app.set_focus(None)
            await pilot.press("m")
            await _until(pilot, lambda: ("mute", False) in backend.requests)

            # The daemon refuses (NotReady): a notice, not an error.
            notices = []
            screen.notify = lambda message, **kw: notices.append((message, kw))
            backend.mute_error = "the call audio is not there yet"
            screen.toggle_mute()
            await _until(pilot, lambda: bool(notices))
            assert notices == [("the call audio is not there yet",
                                {"severity": "warning", "markup": False})]

            backend.snapshot = _audio_snapshot({"state": "idle", "muted": False})
            screen.refresh_calls()
            await _until(pilot, lambda: not screen.query_one("#calls-audio").display)
            assert mute.disabled

    _run(scenario())


def test_mute_waits_for_an_active_call_with_its_microphone_stream() -> None:
    async def scenario() -> None:
        backend = _Backend()
        waiting = {"state": "waiting", "muted": False,
                   "output": {"stream": False}, "input": {"stream": True}}
        ready = {"state": "ready", "muted": False,
                 "output": {"stream": True, "description": "A50"},
                 "input": {"stream": True, "description": "Webcam"}}
        backend.snapshot = _audio_snapshot(ready, ("voicecall01", "incoming", "Alice"))
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await _open_calls(app, pilot)
            row = screen.query_one("#calls-mute-row")
            await pilot.pause(0.1)
            assert not row.display  # still ringing
            app.set_focus(None)
            await pilot.press("m")

            backend.snapshot = _audio_snapshot(waiting, ("voicecall01", "active", "Alice"))
            screen.refresh_calls()
            await pilot.pause(0.2)
            assert not row.display  # answered, but no call audio yet
            assert screen.query_one("#calls-mute", Button).disabled

            backend.snapshot = _audio_snapshot(ready, ("voicecall01", "active", "Alice"))
            screen.refresh_calls()
            await _until(pilot, lambda: row.display)
            assert not [r for r in backend.requests if r[0] == "mute"]

    _run(scenario())


def _replies_backend(replies, *calls) -> _Backend:
    backend = _Backend()
    backend.extra = {} if replies is None else {"calls_quick_replies": replies}
    if calls:
        backend.snapshot = _snapshot(*calls)
    return backend


async def _reply_dialog(app, pilot, screen) -> DeclineMessageScreen:
    reply = screen.query_one("#calls-reply", Button)
    await _until(pilot, lambda: screen.query_one("#calls-reply-row").display)
    assert str(reply.label) == "Decline with message" and not reply.disabled
    screen.decline_with_message()
    await _until(pilot, lambda: isinstance(app.screen, DeclineMessageScreen))
    dialog = app.screen
    await pilot.pause(0.05)
    return dialog


def test_a_ringing_call_is_declined_with_a_saved_reply() -> None:
    async def scenario() -> None:
        backend = _replies_backend(["Driving [b]now[/b]", "Call you later"])
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await _open_calls(app, pilot)
            dialog = await _reply_dialog(app, pilot, screen)
            choices = dialog.query_one("#calls-reply-choices")
            assert choices.option_count == 3
            assert str(choices.get_option_at_index(0).prompt) == "Driving [b]now[/b]"
            assert str(choices.get_option_at_index(2).prompt) == "Own text…"
            assert dialog.focused is choices
            await pilot.press("down", "enter")
            await _until(pilot, lambda: (
                "decline_message", "voicecall01", "Call you later") in backend.requests)
            assert app.screen is screen

    _run(scenario())


def test_own_text_is_checked_and_a_failed_send_says_the_call_was_declined() -> None:
    async def scenario() -> None:
        backend = _replies_backend([])  # replies saved empty: own text only
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        notices = []
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await _open_calls(app, pilot)
            screen.notify = lambda message, **kw: notices.append((message, kw))
            dialog = await _reply_dialog(app, pilot, screen)
            assert not dialog.query_one("#calls-reply-choices").display
            field = dialog.query_one("#calls-reply-text", Input)
            assert dialog.focused is field
            assert field.max_length == 1000  # quick_reply_view.MAX_CUSTOM_CHARS
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert "Type a message first." in str(
                dialog.query_one("#calls-reply-error", Static).render())
            assert app.screen is dialog

            field.value = "fail"
            await pilot.press("enter")
            await _until(pilot, lambda: bool(notices))
            message, kwargs = notices[0]
            assert "declined" in message and kwargs["severity"] == "error"
            assert not [r for r in backend.requests if r[0] == "hangup"]

            notices.clear()
            dialog = await _reply_dialog(app, pilot, screen)
            dialog.query_one("#calls-reply-text", Input).value = "  In a meeting  "
            dialog.send()
            await _until(pilot, lambda: (
                "decline_message", "voicecall01", "In a meeting") in backend.requests)
            await _until(pilot, lambda: bool(notices))
            assert notices[0][0] == "Call declined and message sent."

    _run(scenario())


def test_decline_with_message_is_offered_only_where_it_can_work() -> None:
    async def scenario() -> None:
        backend = _replies_backend(None)  # an older daemon
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await _open_calls(app, pilot)
            row = screen.query_one("#calls-reply-row")
            assert not row.display

            screen.status_changed({**app.state.status.to_dict(), "calls_quick_replies": []})
            await _until(pilot, lambda: row.display)
            # Connected calls have nothing to decline.
            backend.snapshot = _snapshot(("voicecall01", "active", "Alice"))
            screen.refresh_calls()
            await _until(pilot, lambda: not row.display)
            screen.decline_with_message()
            await pilot.pause(0.1)
            assert app.screen is screen

            # A caller without a number cannot get a message.
            backend.snapshot = CallsSnapshot.from_dict({"state": "ready", "calls": [
                {"call_id": "voicecall02", "state": "incoming", "number": ""},
            ]})
            screen.refresh_calls()
            await pilot.pause(0.2)
            assert not row.display

    _run(scenario())


def test_the_reply_dialog_closes_when_the_call_stops_ringing() -> None:
    async def scenario() -> None:
        backend = _replies_backend(["Busy"])
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await _open_calls(app, pilot)
            dialog = await _reply_dialog(app, pilot, screen)
            backend.snapshot = _snapshot(("voicecall01", "active", "Alice"))
            screen.refresh_calls()
            await _until(pilot, lambda: app.screen is screen and not dialog.is_attached)
            assert not [r for r in backend.requests if r[0] == "decline_message"]

    _run(scenario())
