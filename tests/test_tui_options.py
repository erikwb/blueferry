"""The terminal client's Options screen: categories, saved preferences,
feature switches with "Restart Service", per-key actions and diagnostics."""
from __future__ import annotations

import asyncio
import threading

import pytest
from textual.widgets import (
    Button,
    Checkbox,
    Input,
    OptionList,
    Select,
    Static,
    TabbedContent,
    TextArea,
)

from blueferry import tui_doctor
from blueferry.client import BackendError
from blueferry.doctor_report import DoctorReport
from blueferry.models import BackendStatus
from blueferry.tui import BlueFerryApp, TuiState
from blueferry.tui_doctor import DoctorScreen
from blueferry.tui_notification_rules import NotificationRulesScreen
from blueferry.tui_options import (
    FEATURE_ROWS,
    GROUPS,
    SAVED_SWITCHES,
    OptionsScreen,
    categories,
)
from tests.test_tui import _Backend

_FULL_EXTRA = {
    "profile_reset_auto": False,
    "phone_reconnect_state": "waiting",
    "phone_reconnect_supported": True,
    "ancs_actions_preference": False,
    "mirror_iphone_removals": False,
    "call_history_enabled": False,
    "missed_call_notifications": True,
    "phone_battery_warning_percent": 15,
    "media_control_enabled": False,
    "media_mpris_enabled": False,
    "proximity_lock": "off",
    "proximity_lock_enabled": False,
    "proximity_lock_grace_sec": 90,
    "phone_audio_route": "phone",
    "notification_open_map_revision": 1,
}


def _feature(value: bool, *, running: bool | None = None, source: str = "settings",
             variable: str = "") -> dict:
    return {
        "value": value, "running": value if running is None else running,
        "source": source, "variable": variable,
        "restart_required": running is not None and running != value,
    }


class _OptionsBackend(_Backend):
    def __init__(
        self, *, photos: bool | None = False, otp: bool | None = False,
        saved_opt_ins: bool = True, fail: bool = False, extra: dict | None = None,
        features: dict | None = None, policy: str = "all",
    ) -> None:
        super().__init__()
        self.photos = photos
        self.photos_state: str | None = None
        self.otp = otp
        self.fail = fail
        self.saved_opt_ins = saved_opt_ins
        self.extra = dict(_FULL_EXTRA if extra is None else extra)
        self.feature_items = features
        self.policy = policy
        self.battery = False
        self.saved: list[bool] = []
        self.calls: list[tuple] = []
        self.feature_loads = 0

    def status(self) -> BackendStatus:  # type: ignore[override]
        return BackendStatus(
            daemon=True, map=True, pbap=True, ancs=True,
            contact_photos=self.photos, contact_photos_state=self.photos_state,
            otp_autocopy=self.otp,
            saved_opt_ins=self.saved_opt_ins, notification_policy=self.policy,
            phone_battery_warning=self.battery, storage_policy="encrypted",
            storage_state="ready", extra=dict(self.extra),
        )

    def _record(self, *call) -> None:
        self.calls.append(call)
        if self.fail:
            raise BackendError("could not save")

    def set_contact_photos(self, enabled: bool) -> dict:
        self.saved.append(enabled)
        self._record("contact_photos", enabled)
        self.photos = enabled
        return {"contact_photos": enabled}

    def set_otp_autocopy(self, enabled: bool) -> dict:
        self.saved.append(enabled)
        self._record("otp_autocopy", enabled)
        self.otp = enabled
        return {"otp_autocopy": enabled}

    def set_phone_battery_warning(self, enabled: bool) -> bool:
        self._record("battery", enabled)
        self.battery = enabled
        return enabled

    def set_proximity_lock(self, enabled: bool, grace: int) -> dict:
        self._record("proximity", enabled, grace)
        self.extra["proximity_lock_enabled"] = enabled
        return {"proximity_lock_enabled": enabled, "proximity_lock_grace_sec": grace}

    def set_auto_profile_reset(self, enabled: bool) -> bool:
        self._record("auto_reset", enabled)
        self.extra["profile_reset_auto"] = enabled
        return enabled

    def set_phone_audio_route(self, route: str) -> str:
        self._record("route", route)
        self.extra["phone_audio_route"] = route
        return route

    def set_call_history(self, enabled: bool, missed: bool) -> dict:
        self._record("call_history", enabled, missed)
        self.extra.update(call_history_enabled=enabled, missed_call_notifications=missed)
        return {"call_history_enabled": enabled, "missed_call_notifications": missed}

    def set_media_control(self, enabled: bool) -> dict:
        self._record("media", enabled)
        self.extra["media_control_enabled"] = enabled
        return {"media_control_enabled": enabled}

    def set_notification_policy(self, policy: str) -> str:
        self._record("policy", policy)
        self.policy = policy
        return policy

    def sync_contacts(self) -> int:
        self._record("sync")
        return 7

    def reconnect_phone(self) -> str:
        self._record("reconnect")
        return "started"

    def notification_open_map(self) -> list:
        return []

    def call_audio_devices(self) -> dict:
        self._record("audio_devices")
        return {
            "outputs": [{"name": "alsa_output.a50", "description": "A50 [b]Chat[/b]",
                         "default": True}],
            "inputs": [{"name": "alsa_input.cam", "description": "Webcam", "default": False}],
        }

    def set_call_audio_device(self, direction: str, name: str) -> dict:
        self._record("set_audio", direction, name)
        self.extra[f"calls_audio_{direction}"] = name
        return {f"calls_audio_{direction}": name}

    def set_call_quick_replies(self, replies: list[str]) -> dict:
        self._record("replies", list(replies))
        self.extra["calls_quick_replies"] = list(replies)
        return {"calls_quick_replies": list(replies)}

    def features(self) -> dict:
        self.feature_loads += 1
        if self.feature_items is None:
            raise BackendError("Unknown method GetFeatures")
        return {name: dict(info) for name, info in self.feature_items.items()}

    def set_feature(self, name: str, enabled: bool) -> str:
        self._record("feature", name, enabled)
        assert self.feature_items is not None
        info = self.feature_items[name]
        info["value"] = enabled
        info["restart_required"] = enabled != info["running"]
        return "restart-required" if info["restart_required"] else "active"


async def _until(pilot, predicate) -> None:
    for _attempt in range(60):
        if predicate():
            return
        await pilot.pause(0.05)
    assert predicate()


async def _mounted(pilot, app, kind):
    await _until(pilot, lambda: isinstance(app.screen, kind) and app.screen.is_mounted)
    await pilot.pause(0.05)
    return app.screen


async def _open(app, pilot, category: str = "phone") -> OptionsScreen:
    app.action_options(category)
    await _until(pilot, lambda: isinstance(app.screen, OptionsScreen))
    screen = app.screen
    assert isinstance(screen, OptionsScreen)
    await _until(pilot, lambda: screen.values is not None and screen.features["loaded"])
    return screen


def _app(backend, **options) -> BlueFerryApp:
    return BlueFerryApp(TuiState(backend), monitor_factory=lambda: None, **options)


def _plain(screen, selector: str) -> str:
    return str(screen.query_one(selector, Static).render())


def test_the_categories_follow_the_qt_and_gtk_settings() -> None:
    assert [c.key for c in categories()] == [
        "phone", "notifications", "calls", "security", "plugins", "about",
    ]
    # Every row named in a group exists, and every row is placed once.
    placed = [item for group in GROUPS for item in group.items]
    assert len(placed) == len(set(placed))
    assert {f"opt:{key}" for key in SAVED_SWITCHES} <= set(placed)
    assert {f"feature:{name}" for name in FEATURE_ROWS} <= set(placed)
    # The Plugins tab is PluginsPane instead of option groups.
    assert {group.category for group in GROUPS} == {
        c.key for c in categories()} - {"plugins"}


def test_options_screen_saves_the_contact_photo_opt_in() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("o")
            await _until(pilot, lambda: isinstance(app.screen, OptionsScreen))
            screen = app.screen
            await _until(pilot, lambda: screen.values is not None)
            assert screen.query_one("#options-tabs", TabbedContent).active == "options-phone"
            checkbox = screen.query_one("#opt-contact_photos", Checkbox)
            assert checkbox.display is True
            assert checkbox.value is False

            checkbox.toggle()
            await _until(pilot, lambda: backend.saved == [True] and not screen.pending)
            assert checkbox.value is True
            assert screen.values["contact_photos"] is True

            await pilot.press("o")
            await _until(pilot, lambda: not isinstance(app.screen, OptionsScreen))

    asyncio.run(scenario())


def test_an_unknown_contact_photo_choice_is_unavailable_until_it_reads() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        backend.photos_state = "unknown"
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot)
            checkbox = screen.query_one("#opt-contact_photos", Checkbox)
            assert checkbox.display is True and checkbox.disabled is True
            caption = _plain(screen, "#opt-contact_photos-caption")
            assert "settings.json cannot be read" in caption
            checkbox.focus()
            await pilot.press("space")
            await pilot.pause()
            assert backend.saved == [] and checkbox.value is False

            backend.photos, backend.photos_state = True, "on"
            screen.status_changed(backend.status())
            await pilot.pause()
            assert checkbox.disabled is False and checkbox.value is True
            assert "next contact sync" in _plain(screen, "#opt-contact_photos-caption")

    asyncio.run(scenario())


def test_a_photo_toggle_is_not_sent_once_the_choice_turns_unknown() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        backend.photos_state = "off"
        app = _app(backend)
        notices: list[str] = []
        app.notify = lambda message, **_kwargs: notices.append(message)  # type: ignore[method-assign]
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot)
            photos = screen.query_one("#opt-contact_photos", Checkbox)
            otp = screen.query_one("#opt-otp_autocopy", Checkbox)
            photos.toggle()
            otp.toggle()
            # settings.json stops reading before the Changed messages are handled.
            backend.photos_state = "unknown"
            screen.status_changed(backend.status())
            await _until(pilot, lambda: ("otp_autocopy", True) in backend.calls)
            await _until(pilot, lambda: not screen.pending)
            assert not any(call[0] == "contact_photos" for call in backend.calls)
            assert notices == ["Unavailable while settings.json cannot be read"]
            assert photos.value is False and otp.value is True

    asyncio.run(scenario())


def test_options_screen_saves_the_one_time_code_opt_in_under_security() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "security")
            assert screen.query_one("#options-tabs", TabbedContent).active == "options-security"
            checkbox = screen.query_one("#opt-otp_autocopy", Checkbox)
            assert checkbox.display is True
            assert checkbox.value is False

            checkbox.toggle()
            await _until(pilot, lambda: backend.saved == [True] and not screen.pending)
            assert checkbox.value is True
            assert screen.values["otp_autocopy"] is True

    asyncio.run(scenario())


@pytest.mark.parametrize("reported", [None, False, True])
def test_an_older_daemon_hides_what_it_lacks_and_names_the_local_env_variable(
    reported,
) -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(
            photos=reported, otp=reported, saved_opt_ins=False, extra={}, features=None,
        )
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot)
            for key in ("contact_photos", "otp_autocopy", "proximity_lock_enabled",
                        "phone_battery_warning", "profile_reset_auto", "phone_audio"):
                assert screen.query_one(f"#opt-{key}", Checkbox).display is False
            for group in ("photos", "otp", "away-lock", "battery", "sound", "media"):
                assert screen.query_one(f"#options-group-{group}").display is False
            # No GetFeatures: the switch stays visible but disabled, naming
            # the variable to set in local.env instead.
            history = screen.query_one("#feature-notification_history", Checkbox)
            assert history.disabled is True
            assert "BLUEFERRY_NOTIFICATION_HISTORY" in _plain(
                screen, "#feature-notification_history-caption",
            )
            assert "local.env" in _plain(screen, "#feature-notification_history-caption")
            assert screen.query_one("#options-restart").display is False

    asyncio.run(scenario())


def test_a_failed_save_keeps_the_daemon_state_and_shows_the_error() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(fail=True)
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot)
            checkbox = screen.query_one("#opt-contact_photos", Checkbox)
            checkbox.toggle()
            await _until(pilot, lambda: backend.saved == [True] and not screen.pending)
            assert checkbox.value is False
            assert "could not save" in _plain(screen, "#options-error")

    asyncio.run(scenario())


def test_away_lock_keeps_the_saved_grace_period() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "security")
            assert "90 seconds" in _plain(screen, "#opt-proximity_lock_enabled-caption")
            screen.query_one("#opt-proximity_lock_enabled", Checkbox).toggle()
            await _until(pilot, lambda: ("proximity", True, 90) in backend.calls)
            await _until(pilot, lambda: not screen.pending)
            assert screen.query_one("#opt-proximity_lock_enabled", Checkbox).value is True

    asyncio.run(scenario())


def test_battery_warning_shows_the_threshold_and_saves() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "calls")
            assert "15 %" in _plain(screen, "#opt-phone_battery_warning-caption")
            screen.query_one("#opt-phone_battery_warning", Checkbox).toggle()
            await _until(pilot, lambda: ("battery", True) in backend.calls)
            await _until(pilot, lambda: not screen.pending)
            assert screen.values["phone_battery_warning"] is True

    asyncio.run(scenario())


def test_dependent_switches_wait_for_their_parent() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "calls")
            assert screen.query_one("#opt-missed_call_notifications", Checkbox).disabled
            assert screen.query_one("#opt-media_mpris_enabled", Checkbox).disabled
            screen.query_one("#opt-call_history_enabled", Checkbox).toggle()
            # The missed-call choice is sent along, as in the GTK client.
            await _until(pilot, lambda: ("call_history", True, True) in backend.calls)
            await _until(pilot, lambda: not screen.pending)
            assert not screen.query_one("#opt-missed_call_notifications", Checkbox).disabled

    asyncio.run(scenario())


def test_a_call_history_save_holds_the_missed_call_switch() -> None:
    async def scenario() -> None:
        release = threading.Event()
        backend = _OptionsBackend()
        backend.extra.update(call_history_enabled=True, missed_call_notifications=True)
        original = backend.set_call_history

        def slow(enabled: bool, missed: bool) -> dict:
            release.wait(5)
            return original(enabled, missed)

        backend.set_call_history = slow  # type: ignore[method-assign]
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "calls")
            missed = screen.query_one("#opt-missed_call_notifications", Checkbox)
            assert not missed.disabled
            screen.query_one("#opt-call_history_enabled", Checkbox).toggle()
            await _until(pilot, lambda: "call_history_enabled" in screen.pending)
            # Both share one setter: a second write could turn history back on.
            assert missed.disabled
            missed.toggle()
            await pilot.pause(0.05)
            release.set()
            await _until(pilot, lambda: not screen.pending)
            assert [c for c in backend.calls if c[0] == "call_history"] == [
                ("call_history", False, True),
            ]

    asyncio.run(scenario())


def test_sound_route_and_automatic_reset_are_options_too() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "calls")
            route = screen.query_one("#opt-phone_audio", Checkbox)
            assert route.display is True and route.value is False
            route.toggle()
            await _until(pilot, lambda: ("route", "pc") in backend.calls)
            await _until(pilot, lambda: not screen.pending)
            assert route.value is True

            screen.query_one("#opt-profile_reset_auto", Checkbox).toggle()
            await _until(pilot, lambda: ("auto_reset", True) in backend.calls)

    asyncio.run(scenario())


def test_call_speaker_and_microphone_are_saved_through_selects() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await _open(app, pilot, "calls")
            group = screen.query_one("#options-group-call-audio")
            assert group.display is False  # calls off or an older daemon
            assert ("audio_devices",) not in backend.calls

            backend.extra.update(calls_audio_output="alsa_output.gone", calls_audio_input="")
            screen.load_status()
            await _until(pilot, lambda: ("audio_devices",) in backend.calls)
            speaker = screen.query_one("#options-call-audio-output", Select)
            await _until(pilot, lambda: len(speaker.choices) == 3)
            assert group.display is True
            assert [label for label, _value in speaker.choices] == [
                "Same as system (A50 [b]Chat[/b])", "A50 [b]Chat[/b]",
                "alsa_output.gone (not connected)",
            ]
            assert speaker.value == "alsa_output.gone"
            await pilot.pause(0.2)
            # Rendering never writes the choice back.
            assert not [call for call in backend.calls if call[0] == "set_audio"]

            microphone = screen.query_one("#options-call-audio-input", Select)
            microphone.value = "alsa_input.cam"
            await _until(pilot, lambda: ("set_audio", "input", "alsa_input.cam") in backend.calls)
            await _until(pilot, lambda: not screen.pending)
            assert screen.values["calls_audio_input"] == "alsa_input.cam"
            assert microphone.value == "alsa_input.cam"

    asyncio.run(scenario())


def test_decline_replies_are_listed_added_edited_and_removed() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "calls")
            group = screen.query_one("#options-group-call-replies")
            assert group.display is False  # calls off or an older daemon

            backend.extra["calls_quick_replies"] = ["Driving [b]now[/b]", "Later"]
            screen.load_status()
            await _until(pilot, lambda: group.display)
            replies = screen.query_one("#options-replies", OptionList)
            assert [str(replies.get_option_at_index(i).prompt) for i in range(2)] == [
                "Driving [b]now[/b]", "Later",
            ]
            add = screen.query_one("#options-reply-add", Button)
            save = screen.query_one("#options-reply-save", Button)
            field = screen.query_one("#options-reply-text", Input)
            assert not add.disabled and not save.display
            assert field.max_length == 160

            # Add: validated first, then the whole list is saved.
            field.value = "Later"
            screen.reply_add()
            await pilot.pause(0.05)
            assert "already exists" in _plain(screen, "#options-reply-error")
            assert not [call for call in backend.calls if call[0] == "replies"]
            field.value = "  In a meeting "
            screen.reply_add()
            await _until(pilot, lambda: (
                "replies", ["Driving [b]now[/b]", "Later", "In a meeting"]) in backend.calls)
            await _until(pilot, lambda: not screen.pending and field.value == "")
            assert not screen.query_one("#options-reply-error").display

            # Enter on a reply edits it in the field; Save replaces it.
            replies.focus()
            replies.highlighted = 1
            await pilot.press("enter")
            await _until(pilot, lambda: field.value == "Later")
            assert save.display and add.disabled
            field.value = "Call you later"
            await pilot.press("enter")
            await _until(pilot, lambda: (
                "replies", ["Driving [b]now[/b]", "Call you later", "In a meeting"],
            ) in backend.calls)
            await _until(pilot, lambda: not screen.pending and not save.display)

            replies.focus()
            replies.highlighted = 0
            await pilot.press("enter")
            await _until(pilot, lambda: field.value == "Driving [b]now[/b]")
            screen.reply_remove()
            await _until(pilot, lambda: (
                "replies", ["Call you later", "In a meeting"]) in backend.calls)

    asyncio.run(scenario())


def test_external_reply_removal_cancels_an_edit_at_a_shifted_index() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        backend.extra["calls_quick_replies"] = ["a", "b", "c"]
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "calls")
            replies = screen.query_one("#options-replies", OptionList)
            field = screen.query_one("#options-reply-text", Input)
            replies.focus()
            replies.highlighted = 1
            await pilot.press("enter")
            await _until(pilot, lambda: field.value == "b")
            backend.extra["calls_quick_replies"] = ["b", "c"]
            screen.load_status()
            await _until(pilot, lambda: replies.option_count == 2)
            assert screen.editing_reply is None and field.value == ""

    asyncio.run(scenario())


def test_decline_replies_show_the_empty_state_and_the_limit() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        backend.extra["calls_quick_replies"] = []
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "calls")
            await _until(pilot, lambda: screen.query_one("#options-group-call-replies").display)
            assert not screen.query_one("#options-replies").display
            assert "No saved replies" in _plain(screen, "#options-replies-empty")
            field = screen.query_one("#options-reply-text", Input)
            screen.reply_add()
            await pilot.pause(0.05)
            assert "cannot be empty" in _plain(screen, "#options-reply-error")

            backend.extra["calls_quick_replies"] = [f"Reply {n}" for n in range(5)]
            screen.load_status()
            add = screen.query_one("#options-reply-add", Button)
            await _until(pilot, lambda: add.disabled)
            assert not screen.query_one("#options-replies-empty").display
            field.value = "One more"
            screen.reply_submitted()
            await pilot.pause(0.05)
            assert "At most 5" in _plain(screen, "#options-reply-error")
            assert not [call for call in backend.calls if call[0] == "replies"]

    asyncio.run(scenario())


def test_a_failed_reply_save_keeps_the_text_and_shows_the_error() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(fail=True)
        backend.extra["calls_quick_replies"] = ["Busy"]
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "calls")
            field = screen.query_one("#options-reply-text", Input)
            field.value = "Soon"
            screen.reply_add()
            await _until(pilot, lambda: bool(screen.error) and not screen.pending)
            assert "could not save" in _plain(screen, "#options-error")
            assert field.value == "Soon"
            replies = screen.query_one("#options-replies", OptionList)
            assert replies.option_count == 1

    asyncio.run(scenario())


def test_sound_route_caption_shows_the_av_sync_line_under_the_hint() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(extra={
            **_FULL_EXTRA, "phone_audio_route": "pc", "phone_audio_playing": "pc",
            "phone_audio_delay_reporting": True, "phone_audio_delay_ms": 110,
        })
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "calls")
            caption = screen.query_one("#opt-phone_audio-caption", Static)
            assert str(caption.render()).split("\n") == [
                "Playing on this computer.",
                "A/V sync: this computer reports 110 ms.",
            ]
            # Without an open stream only the hint is left.
            backend.extra.pop("phone_audio_delay_reporting")
            screen.load_status()
            await _until(pilot, lambda: "A/V sync" not in str(caption.render()))
            assert str(caption.render()) == "Playing on this computer."

    asyncio.run(scenario())


def test_popup_policy_saves_through_the_select() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(policy="all")
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "notifications")
            select = screen.query_one("#options-policy", Select)
            await pilot.pause(0.2)
            # Opening and rendering never writes the policy back.
            assert select.value == "all"
            assert not [call for call in backend.calls if call[0] == "policy"]
            select.value = "none"
            await _until(pilot, lambda: ("policy", "none") in backend.calls)
            await _until(pilot, lambda: "policy" not in screen.pending)
            assert screen.values["notification_policy"] == "none"
            # Contacts-only has no meaning without popups.
            assert screen.query_one("#opt-contacts_only_notifications", Checkbox).disabled

    asyncio.run(scenario())


def test_a_feature_switch_asks_for_a_restart_and_restart_service_reloads() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(features={
            "show_notification_content": _feature(True),
            "mark_read_on_dismiss": _feature(True),
            "notification_history": _feature(False),
        })
        restarts: list[str] = []
        app = _app(backend, restart=lambda: restarts.append("restart"))
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "notifications")
            assert screen.query_one("#options-restart").display is False
            history = screen.query_one("#feature-notification_history", Checkbox)
            assert history.disabled is False and history.value is False

            history.toggle()
            await _until(pilot, lambda: ("feature", "notification_history", True) in backend.calls)
            await _until(pilot, lambda: not screen.saving_features)
            await _until(pilot, lambda: screen.query_one("#options-restart").display is True)
            assert history.value is True
            assert "Restart" in _plain(screen, "#options-restart-notice")
            assert "Applies after the service restarts." in _plain(
                screen, "#feature-notification_history-caption",
            )

            loads = backend.feature_loads
            backend.feature_items["notification_history"]["running"] = True
            backend.feature_items["notification_history"]["restart_required"] = False
            await pilot.click("#options-restart-button")
            await _until(pilot, lambda: restarts == ["restart"])
            # The switches reload after the restart delay, through a timer.
            await _until(pilot, lambda: backend.feature_loads > loads)
            await _until(pilot, lambda: screen.query_one("#options-restart").display is False)
            assert not screen.restarting

    asyncio.run(scenario())


def test_usb_charging_switch_states_its_limits_and_a_missing_program() -> None:
    async def scenario() -> None:
        item = {**_feature(True), "variable": "BLUEFERRY_USB_CHARGING_STATE",
                "prerequisite_missing": True}
        backend = _OptionsBackend(features={"usb_charging_state": item})
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "calls")
            switch = screen.query_one("#feature-usb_charging_state", Checkbox)
            assert switch.value is True and switch.disabled is False
            assert screen.query_one("#options-group-charging").display is True
            caption = _plain(screen, "#feature-usb_charging_state-caption")
            assert "data cable" in caption and "Trust This Computer" in caption
            assert "anywhere else" in caption
            assert "is not installed" in caption

    asyncio.run(scenario())


def test_a_feature_pinned_by_the_environment_cannot_change() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(features={
            "show_notification_content": _feature(
                True, source="environment", variable="BLUEFERRY_SHOW_NOTIFICATION_CONTENT",
            ),
        })
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "notifications")
            pinned = screen.query_one("#feature-show_notification_content", Checkbox)
            assert pinned.disabled is True and pinned.value is True
            assert "service's environment" in _plain(
                screen, "#feature-show_notification_content-caption",
            )

    asyncio.run(scenario())


def test_a_failed_feature_save_puts_the_switch_back() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(features={"mark_read_on_dismiss": _feature(True)})
        backend.fail = True
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "notifications")
            switch = screen.query_one("#feature-mark_read_on_dismiss", Checkbox)
            switch.toggle()
            await _until(pilot, lambda: backend.calls == [
                ("feature", "mark_read_on_dismiss", False),
            ] and not screen.saving_features)
            assert switch.value is True
            assert "could not save" in _plain(screen, "#options-error")

    asyncio.run(scenario())


def test_a_failed_restart_is_reported_even_after_options_closed() -> None:
    async def scenario() -> None:
        release = threading.Event()

        def restart() -> None:
            release.wait(5)
            raise RuntimeError("systemctl failed")

        backend = _OptionsBackend(features={})
        app = _app(backend, restart=restart)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "about")
            assert "Running" in _plain(screen, "#options-service")
            await pilot.click("#options-service-restart")
            await _until(pilot, lambda: screen.restarting)
            assert screen.query_one("#options-service-restart", Button).disabled
            screen.dismiss(None)
            await _until(pilot, lambda: not isinstance(app.screen, OptionsScreen))
            release.set()
            await _until(pilot, lambda: any(
                "systemctl failed" in str(n.message) for n in app._notifications
            ))

    asyncio.run(scenario())


def test_reconnect_and_click_rules_are_reachable_from_their_category() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            screen = await _open(app, pilot)
            await _until(pilot, lambda: screen.query_one("#options-reconnect-row").display)
            await pilot.click("#options-reconnect")
            await _until(pilot, lambda: ("reconnect",) in backend.calls)

            screen.query_one("#options-tabs", TabbedContent).active = "options-notifications"
            await pilot.pause(0.1)
            await pilot.click("#options-click-rules")
            await _until(pilot, lambda: isinstance(app.screen, NotificationRulesScreen))

    asyncio.run(scenario())


def test_sync_contacts_reports_the_count() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot)
            screen.query_one("#options-sync-contacts", Button).press()
            await _until(pilot, lambda: any(
                "Synced 7" in str(n.message) for n in app._notifications
            ))
            assert not screen.query_one("#options-sync-contacts", Button).disabled

    asyncio.run(scenario())


def test_the_app_forwards_a_new_status_to_open_options() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(extra={})
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "security")
            assert screen.query_one("#opt-proximity_lock_enabled", Checkbox).display is False
            backend.extra = dict(_FULL_EXTRA, proximity_lock_enabled=True)
            app.action_refresh()
            await _until(
                pilot, lambda: screen.query_one("#opt-proximity_lock_enabled", Checkbox).display,
            )
            assert screen.query_one("#opt-proximity_lock_enabled", Checkbox).value is True

    asyncio.run(scenario())


def test_the_command_palette_opens_a_category_and_the_diagnostics() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        report = DoctorReport(True, False, "all good")
        app = _app(backend, doctor=lambda: report)
        async with app.run_test(size=(120, 40)) as pilot:
            commands = {command.title: command for command in app.get_system_commands(app.screen)}
            assert "Settings: Security" in commands and "Run Diagnostics" in commands
            commands["Settings: Calls & Audio"].callback()
            await _mounted(pilot, app, OptionsScreen)
            tabs = app.screen.query_one("#options-tabs", TabbedContent)
            assert tabs.active == "options-calls"
            # From within Options the palette switches the tab.
            commands["Settings: About"].callback()
            await _until(pilot, lambda: tabs.active == "options-about")
            commands["Run Diagnostics"].callback()
            await _mounted(pilot, app, DoctorScreen)

    asyncio.run(scenario())


def test_the_palette_offers_photos_only_while_a_photo_plugin_is_enabled() -> None:
    async def scenario() -> None:
        enabled = [False]
        app = _app(_OptionsBackend(), photos_plugin=lambda: enabled[0])

        def titles() -> set[str]:
            return {command.title for command in app.get_system_commands(app.screen)}

        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.1)
            assert "Photos" not in titles() and "Run Diagnostics" in titles()
            # Turned on in Settings > Plugins: checked again when Options closes.
            enabled[0] = True
            app.action_options()
            await _mounted(pilot, app, OptionsScreen)
            assert "Photos" not in titles()
            app.screen.dismiss(None)
            await _until(pilot, lambda: "Photos" in titles())

    asyncio.run(scenario())


def test_diagnostics_show_the_report_as_plain_text_and_copy_it() -> None:
    async def scenario() -> None:
        text = "Configured iPhone: [b]Robin[/b]\nWARNING: notification link down"
        app = _app(_OptionsBackend(), doctor=lambda: DoctorReport(True, True, text))
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot)
            await pilot.click("#options-doctor")
            await _until(pilot, lambda: isinstance(app.screen, DoctorScreen))
            doctor = app.screen
            await _until(pilot, lambda: doctor.state.get("ran") is True)
            assert "warnings" in str(doctor.query_one("#doctor-summary", Static).render())
            report = doctor.query_one("#doctor-report", TextArea)
            assert report.read_only and report.text == text
            await pilot.click("#doctor-copy")
            assert app.clipboard == text
            await pilot.press("escape")
            await _until(pilot, lambda: app.screen is screen)

    asyncio.run(scenario())


def test_closing_diagnostics_while_it_runs_ends_the_check(monkeypatch) -> None:
    async def scenario() -> None:
        release = threading.Event()
        terminated: list[bool] = []

        class _Runner:
            def run(self) -> DoctorReport:
                release.wait(5)
                return DoctorReport(False, False, "late")

            def stop(self) -> None:
                terminated.append(True)
                release.set()

        monkeypatch.setattr(tui_doctor, "DoctorRunner", _Runner)
        app = _app(_OptionsBackend())
        async with app.run_test(size=(120, 40)) as pilot:
            app.action_diagnostics()
            doctor = await _mounted(pilot, app, DoctorScreen)
            assert doctor.query_one("#doctor-run", Button).disabled
            assert "Running checks" in str(doctor.query_one("#doctor-summary", Static).render())
            await pilot.press("escape")
            await _until(pilot, lambda: terminated)
            await pilot.pause(0.1)
            # The late answer is dropped with the screen.
            assert doctor.state.get("ran") is False

    asyncio.run(scenario())


def test_a_failed_diagnostics_run_says_so() -> None:
    async def scenario() -> None:
        def broken() -> DoctorReport:
            raise OSError("no python")

        app = _app(_OptionsBackend(), doctor=broken)
        async with app.run_test(size=(120, 40)) as pilot:
            app.action_diagnostics()
            doctor = await _mounted(pilot, app, DoctorScreen)
            await _until(pilot, lambda: doctor.state.get("ran") is True)
            assert "failed" in str(doctor.query_one("#doctor-summary", Static).render())
            assert "no python" in doctor.query_one("#doctor-report", TextArea).text

    asyncio.run(scenario())


def test_a_toggle_survives_a_status_render_before_its_handler() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "calls")
            checkbox = screen.query_one("#opt-phone_battery_warning", Checkbox)
            checkbox.toggle()
            # The 15 s poll or StatusChanged renders the daemon's (old) value
            # before the Changed message is handled.
            screen.status_changed(backend.status())
            await _until(pilot, lambda: ("battery", True) in backend.calls)
            await _until(pilot, lambda: not screen.pending)
            assert checkbox.value is True

    asyncio.run(scenario())


def test_a_policy_choice_survives_a_status_render_and_stays_shown_while_saving() -> None:
    async def scenario() -> None:
        release = threading.Event()
        backend = _OptionsBackend(policy="all")
        original = backend.set_notification_policy

        def slow(policy: str) -> str:
            release.wait(5)
            return original(policy)

        backend.set_notification_policy = slow  # type: ignore[method-assign]
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "notifications")
            select = screen.query_one("#options-policy", Select)
            select.value = "none"
            screen.status_changed(backend.status())
            await _until(pilot, lambda: screen.pending.get("policy") == "none")
            # A render while saving keeps the user's choice.
            screen.status_changed(backend.status())
            await pilot.pause(0.05)
            assert select.value == "none"
            release.set()
            await _until(pilot, lambda: ("policy", "none") in backend.calls)
            await _until(pilot, lambda: "policy" not in screen.pending)
            assert select.value == "none"

    asyncio.run(scenario())


def test_the_palette_opens_options_while_search_has_the_focus() -> None:
    async def scenario() -> None:
        app = _app(_OptionsBackend())
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#thread-search").focus()
            await pilot.pause(0.05)
            # Typing "o" in search stays text.
            await pilot.press("o")
            await pilot.pause(0.1)
            assert not isinstance(app.screen, OptionsScreen)
            commands = {command.title: command for command in app.get_system_commands(app.screen)}
            commands["Settings: Security"].callback()
            screen = await _mounted(pilot, app, OptionsScreen)
            assert screen.query_one("#options-tabs", TabbedContent).active == "options-security"

    asyncio.run(scenario())


def test_reopening_options_during_a_restart_cannot_start_a_second_one() -> None:
    async def scenario() -> None:
        release = threading.Event()
        restarts: list[str] = []

        def restart() -> None:
            restarts.append("restart")
            release.wait(5)

        app = _app(_OptionsBackend(features={}), restart=restart)
        async with app.run_test(size=(120, 40)) as pilot:
            first = await _open(app, pilot, "about")
            first.restart_service()
            await _until(pilot, lambda: restarts == ["restart"])
            first.dismiss(None)
            await _until(pilot, lambda: not isinstance(app.screen, OptionsScreen))
            second = await _open(app, pilot, "about")
            assert second.restarting
            assert second.query_one("#options-service-restart", Button).disabled
            second.restart_service()
            release.set()
            await _until(pilot, lambda: not second.restarting)
            await pilot.pause(0.1)
            assert restarts == ["restart"]
            assert not second.query_one("#options-service-restart", Button).disabled

    asyncio.run(scenario())


def test_the_policy_select_mounts_once_without_an_initial_changed(monkeypatch) -> None:
    from textual.widgets import Select as TextualSelect

    from blueferry.tui_options import PolicySelect

    mounts: list[object] = []
    original = TextualSelect._on_mount

    def counting(self, event) -> None:
        mounts.append(self)
        original(self, event)

    monkeypatch.setattr(TextualSelect, "_on_mount", counting)

    async def scenario() -> None:
        changes: list[object] = []
        app = _app(_OptionsBackend(policy="all"))
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "notifications")
            select = screen.query_one("#options-policy", PolicySelect)
            assert mounts.count(select) == 1
            screen.policy_changed = lambda event: changes.append(event.value)  # type: ignore[method-assign]
            await pilot.pause(0.1)
            assert changes == []

    asyncio.run(scenario())


def test_a_restart_ending_while_options_is_being_pushed_does_not_crash() -> None:
    async def scenario() -> None:
        release = threading.Event()
        app = _app(_OptionsBackend(features={}), restart=lambda: release.wait(5))
        async with app.run_test(size=(120, 40)) as pilot:
            first = await _open(app, pilot, "about")
            first.restart_service()
            await _until(pilot, lambda: first.restarting)
            first.dismiss(None)
            await _until(pilot, lambda: not isinstance(app.screen, OptionsScreen))
            app._push_options("about")
            release.set()
            second = await _mounted(pilot, app, OptionsScreen)
            await _until(pilot, lambda: not second.restarting)
            await pilot.pause(0.1)
            assert app.is_running
            assert not second.query_one("#options-service-restart", Button).disabled

    asyncio.run(scenario())


def test_a_status_forwarded_while_options_is_being_pushed_does_not_crash() -> None:
    async def scenario() -> None:
        backend = _OptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)
            app._push_options("phone")
            # A new status arrives before the screen has composed.
            backend.battery = True
            app._schedule_snapshot(app.state.fetch_snapshot())
            screen = await _mounted(pilot, app, OptionsScreen)
            await _until(pilot, lambda: screen.values is not None)
            await pilot.pause(0.1)
            assert app.is_running

    asyncio.run(scenario())


@pytest.mark.parametrize("state", ["locked", "ready"])
def test_storage_caption_says_why_local_data_is_unavailable(state) -> None:
    detail = "Local data is not retained while settings.json cannot be read"

    async def scenario() -> None:
        backend = _OptionsBackend()
        backend.status = lambda: BackendStatus(
            daemon=True, storage_policy="encrypted", storage_state=state,
            storage_detail=detail, extra=dict(_FULL_EXTRA),
        )
        app = _app(backend)
        async with app.run_test(size=(160, 40)) as pilot:
            screen = await _open(app, pilot, "security")
            caption = _plain(screen, "#options-storage")
            assert ("settings.json cannot be read" in caption) is (state == "locked")
            assert "blueferry storage-reset" not in caption

    asyncio.run(scenario())


@pytest.mark.parametrize("offered", [False, True])
def test_storage_caption_names_the_reset_only_when_the_daemon_offers_it(offered) -> None:
    async def scenario() -> None:
        backend = _OptionsBackend(extra=dict(_FULL_EXTRA, storage_reset=offered))
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot, "security")
            caption = _plain(screen, "#options-storage")
            assert ("blueferry storage-reset" in caption) is offered
# ---- muted apps ---------------------------------------------------------------


class _MuteBackend(_OptionsBackend):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.extra["notification_muted_app_count"] = 1
        self.apps = [
            {"app_id": "com.example.mail", "app_name": "[@click=app.quit]Mail[/]",
             "muted": True, "seen": True},
            {"app_id": "com.example.chat", "app_name": "", "muted": False, "seen": False},
        ]
        self.app_loads = 0
        self.mute_error: str | None = None
        self.mute_error_name = ""
        self.mute_available = True
        self.apps_error: str | None = None

    def notification_apps(self) -> dict:
        self.app_loads += 1
        if self.apps_error:
            raise BackendError(self.apps_error)
        return {
            "apps": [dict(app) for app in self.apps], "max_muted": 100,
            "mute_available": self.mute_available, "all_notifications": True,
            "env_allowlist": False, "env_blocklist": True,
        }

    def set_notification_app_muted(self, app_id: str, muted: bool) -> bool:
        self._record("mute", app_id, muted)
        if self.mute_error:
            raise BackendError(self.mute_error, dbus_name=self.mute_error_name)
        for app in self.apps:
            if app["app_id"] == app_id:
                app["muted"] = muted
        return muted


def _mute_boxes(screen) -> dict:
    from blueferry.tui_options import MuteCheckbox

    return {box.app_id: box for box in screen.query(MuteCheckbox)}


def test_muted_apps_list_each_app_with_a_checkbox_and_save_a_change() -> None:
    async def scenario() -> None:
        backend = _MuteBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "notifications")
            group = screen.query_one("#options-group-muted-apps")
            await _until(pilot, lambda: len(_mute_boxes(screen)) == 2)
            assert group.display
            boxes = _mute_boxes(screen)
            mail, chat = boxes["com.example.mail"], boxes["com.example.chat"]
            # The iPhone's app name is plain text, never markup.
            assert mail.label.plain == "[@click=app.quit]Mail[/]"
            assert chat.label.plain == "com.example.chat"
            assert mail.value is True and chat.value is False
            assert "BLUEFERRY_ANCS_APP_BLOCKLIST" in _plain(screen, "#options-muted-apps-hint")

            chat.toggle()
            await _until(pilot, lambda: ("mute", "com.example.chat", True) in backend.calls)
            await _until(pilot, lambda: not screen.muting and backend.app_loads >= 2)
            await _until(pilot, lambda: _mute_boxes(screen)["com.example.chat"].value is True)

            # A failed change says so and shows the daemon's state again.
            backend.mute_error = "[b]storage locked[/b]"
            _mute_boxes(screen)["com.example.mail"].toggle()
            await _until(pilot, lambda: "storage locked" in _plain(screen, "#options-error"))
            assert "[b]storage locked[/b]" in _plain(screen, "#options-error")
            await _until(pilot, lambda: not screen.muting)
            await _until(pilot, lambda: _mute_boxes(screen)["com.example.mail"].value is True)

    asyncio.run(scenario())


def test_a_mute_refused_while_settings_json_cannot_be_read_shows_why_and_locks_the_list() -> None:
    async def scenario() -> None:
        backend = _MuteBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "notifications")
            await _until(pilot, lambda: len(_mute_boxes(screen)) == 2)
            assert not _mute_boxes(screen)["com.example.chat"].disabled

            # settings.json broke meanwhile: the daemon refuses with
            # Configuration, saves nothing and now lists mute_available false.
            backend.mute_error = (
                "settings.json could not be read, so the change was not saved; "
                "repair or remove the file and try again"
            )
            backend.mute_error_name = "io.weirdware.BlueFerry.Error.Configuration"
            backend.mute_available = False
            _mute_boxes(screen)["com.example.chat"].toggle()
            await _until(pilot, lambda: "could not be read" in _plain(screen, "#options-error"))
            await _until(pilot, lambda: not screen.muting)
            await _until(pilot, lambda: all(box.disabled for box in _mute_boxes(screen).values()))
            boxes = _mute_boxes(screen)
            # The daemon's state again: chat unmuted, mail still muted.
            assert boxes["com.example.chat"].value is False
            assert boxes["com.example.mail"].value is True
            assert "settings.json can't be read" in _plain(screen, "#options-muted-apps-hint")

            # An unavailable list sends nothing, not even an unmute.
            calls = list(backend.calls)
            screen._set_muted("com.example.mail", False)
            await pilot.pause(0.2)
            assert backend.calls == calls

            # Once the file reads again the list can be changed again.
            backend.mute_error = None
            backend.mute_available = True
            screen.apps_changed()
            await _until(pilot, lambda: not _mute_boxes(screen)["com.example.chat"].disabled)
            assert "settings.json" not in _plain(screen, "#options-muted-apps-hint")

    asyncio.run(scenario())


def test_muted_apps_stay_hidden_without_daemon_support() -> None:
    async def scenario() -> None:
        backend = _MuteBackend()
        del backend.extra["notification_muted_app_count"]
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "notifications")
            await pilot.pause(0.2)
            assert not screen.query_one("#options-group-muted-apps").display
            assert backend.app_loads == 0

    asyncio.run(scenario())


def test_notification_apps_changed_reloads_the_open_list() -> None:
    class _Monitor:
        def __init__(self) -> None:
            self.changed = False

        def pump(self):
            return False, None

        def take_notification_apps_changed(self) -> bool:
            changed, self.changed = self.changed, False
            return changed

        def close(self) -> None:
            pass

    async def scenario() -> None:
        backend = _MuteBackend()
        monitor = _Monitor()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: monitor)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "notifications")
            await _until(pilot, lambda: len(_mute_boxes(screen)) == 2)
            loads = backend.app_loads
            backend.apps.append(
                {"app_id": "com.example.news", "app_name": "News", "muted": False, "seen": True},
            )
            monitor.changed = True
            await _until(pilot, lambda: len(_mute_boxes(screen)) == 3)
            assert backend.app_loads == loads + 1

    asyncio.run(scenario())


def test_a_failed_app_list_keeps_the_last_answer_and_only_shows_the_error() -> None:
    from blueferry import notification_apps_view

    locked = notification_apps_view.apps_hint({"mute_available": False})
    assert "locked" in locked

    async def scenario() -> None:
        backend = _MuteBackend()
        backend.apps_error = "first read failed"
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "notifications")
            # The first read fails: no list, no "storage locked" hint, no retry loop.
            await _until(pilot, lambda: "first read failed" in _plain(screen, "#options-error"))
            await pilot.pause(0.2)
            hint = screen.query_one("#options-muted-apps-hint")
            assert screen.apps is None and not hint.display
            assert locked not in _plain(screen, "#options-muted-apps-hint")
            assert backend.app_loads == 1

            backend.apps_error = None
            screen.apps_changed()
            await _until(pilot, lambda: len(_mute_boxes(screen)) == 2)

            # A later failure keeps the list the user already sees.
            backend.apps_error = "read failed again"
            screen.apps_changed()
            await _until(pilot, lambda: "read failed again" in _plain(screen, "#options-error"))
            assert len(_mute_boxes(screen)) == 2
            assert _mute_boxes(screen)["com.example.mail"].value is True
            assert locked not in _plain(screen, "#options-muted-apps-hint")

    asyncio.run(scenario())



def _rebuild_apps_without_the_list(*, closing: bool) -> None:
    async def scenario() -> None:
        backend = _MuteBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 60)) as pilot:
            screen = await _open(app, pilot, "notifications")
            await _until(pilot, lambda: bool(_mute_boxes(screen)))
            gate = asyncio.Event()
            original = screen._rebuild_apps

            async def held(rows):
                await gate.wait()
                await original(rows)

            screen._rebuild_apps = held
            backend.apps.append({"app_id": "com.example.news", "app_name": "News",
                                 "muted": False, "seen": True})
            screen.apps_changed()
            await pilot.pause(0.5)
            # Textual removes a closing screen's widgets before it cancels
            # the screen's workers; the rebuild then resumes.
            await screen.query_one("#options-muted-apps-list").remove()
            screen._closing = closing
            try:
                gate.set()
                await pilot.pause(0.5)
            finally:
                screen._closing = False

    asyncio.run(scenario())


def test_a_muted_apps_rebuild_on_a_closing_screen_stops_quietly() -> None:
    _rebuild_apps_without_the_list(closing=True)


def test_a_missing_muted_apps_list_on_a_healthy_screen_still_fails() -> None:
    with pytest.raises(Exception, match="options-muted-apps-list"):
        _rebuild_apps_without_the_list(closing=False)
