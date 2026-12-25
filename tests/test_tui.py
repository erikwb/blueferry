"""Terminal-client state and headless Textual presentation tests."""
from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import replace
from typing import Any

import pytest
from textual.widgets import Input, ListView, OptionList, Static, TextArea

from blueferry import tui as tui_module
from blueferry.client import BackendError
from blueferry.models import BackendStatus, Thread, ThreadMessage
from blueferry.tui import (
    BlueFerryApp,
    ConversationItem,
    DeleteConversationScreen,
    GroupConfirmScreen,
    GroupMembersScreen,
    MessageRow,
    SenderConfirmScreen,
    TuiState,
    _initials,
    _one_line,
)


def _thread(
    key: str,
    name: str,
    body: str,
    *,
    group: bool = False,
    reply_ready: bool = True,
    roster_changed: bool = False,
) -> Thread:
    return Thread(
        key=key,
        name=name,
        is_group=group,
        recipients=("+15551111111", "+15552222222") if group else ("+15551111111",),
        reply_ready=reply_ready,
        messages=(
            ThreadMessage(
                handle=f"handle-{key}",
                body=body,
                timestamp="2026-08-10T10:00:00-04:00",
                outgoing=False,
                read=False,
                sender="Beau" if group else "",
            ),
        ),
        last_ts="2026-08-10T10:00:00-04:00",
        group_origin="named" if group else "",
        roster_changed=roster_changed,
        unexpected_sender="Beau" if roster_changed else "",
        roster_warning_id="route-1:beau" if roster_changed else "",
    )


class _Backend:
    def __init__(self) -> None:
        self.loaded = [
            _thread("one", "Alice", "hello"),
            _thread("group", "Friends", "plans", group=True),
        ]
        self.sent = []
        self.deleted = []
        self.marked = []
        self.starred = []
        self.group_participants = None
        self.contact_queries = []
        self.contacts = [("Son", "+15552222222"), ("Son", "son@icloud.com")]

    @staticmethod
    def status() -> BackendStatus:
        return BackendStatus(daemon=True, map=True, pbap=True, ancs=True)

    def threads(self, limit: int = 1000) -> list[Thread]:
        assert limit == 200
        return self.loaded

    def send_to_thread(self, key: str, body: str, *, confirm_group: bool = False, expected_group_token: str = "") -> str:
        self.sent.append((key, body, confirm_group))
        return "/transfer/1"

    def send(self, recipient: str, body: str) -> str:
        self.sent.append((recipient, body))
        return "/transfer/2"

    def mark_thread_read(self, thread_key: str) -> int:
        self.marked.append(thread_key)
        return 0

    def set_thread_starred(self, thread_key: str, starred: bool) -> bool:
        self.starred.append((thread_key, starred))
        return starred

    def delete_threads(self, thread_keys: list[str]) -> int:
        self.deleted.append(list(thread_keys))
        before = len(self.loaded)
        self.loaded = [
            thread for thread in self.loaded if thread.key not in thread_keys
        ]
        return before - len(self.loaded)

    def find_contacts(self, query: str) -> list[tuple[str, str]]:
        self.contact_queries.append(query)
        return list(self.contacts)

    def set_group_participants(
        self, thread_key: str, recipients: list[str],
    ) -> Thread:
        self.group_participants = (thread_key, list(recipients))
        current = next(thread for thread in self.loaded if thread.key == thread_key)
        updated = replace(
            current,
            recipients=tuple(recipients),
            reply_ready=True,
            participants_required=False,
            roster_changed=False,
            unexpected_sender="",
            roster_warning_id="",
        )
        self.loaded = [
            updated if thread.key == thread_key else thread
            for thread in self.loaded
        ]
        return updated


def test_terminal_text_is_sanitized() -> None:
    assert _one_line("safe\n\x1b[31m") == "safe �[31m"


def test_avatar_initials_fill_an_odd_width_symmetrically() -> None:
    assert _initials("Dr. Sarah") == "D S"
    assert _initials("Blueferry") == "B L"
    assert _initials("") == "?"


def test_refresh_preserves_selection_and_navigation_is_bounded() -> None:
    backend = _Backend()
    state = TuiState(backend)

    state.refresh()
    state.move(1)
    state.move(10)
    assert state.selected_key == "group"

    backend.loaded = [backend.loaded[1], backend.loaded[0]]
    state.refresh()
    assert state.selected_key == "group"

    state.move(-10)
    assert state.selected_key == "group"
    state.move(1)
    assert state.selected_key == "one"


def test_notification_handle_selects_its_conversation() -> None:
    state = TuiState(_Backend())
    state.refresh()

    assert state.select_message("handle-group") is True
    assert state.selected_key == "group"
    assert state.select_message("missing") is False


def test_replies_use_opaque_thread_key_and_explicit_group_confirmation() -> None:
    backend = _Backend()
    state = TuiState(backend)
    state.refresh()
    state.selected_key = "group"

    assert state.send_reply("not yet") is False
    assert state.error == "Group reply requires participant confirmation"
    assert state.send_reply("hello all", confirm_group=True) is True

    assert backend.sent == [("group", "hello all", True)]
    group = state.thread("group")
    assert group is not None
    assert state.confirmed_groups == {group.key: group.confirmation_token}
    assert state.send_reply("second") is True
    assert backend.sent[-1] == ("group", "second", False)


def test_tui_rejects_a_confirmation_from_an_older_roster():
    from dataclasses import replace

    backend = _Backend()
    state = TuiState(backend)
    state.refresh()
    group = state.thread("group")
    approved = group.confirmation_token
    state.threads = [replace(group, recipients=("alice@example.com", "carol@example.com"))]
    assert not state.send_reply(
        "private draft", thread_key="group", confirm_group=True, expected_group_token=approved,
    )
    assert "group changed" in state.error
    assert not backend.sent


def test_message_sender_metadata_is_sanitized() -> None:
    async def scenario() -> None:
        backend = _Backend()
        unsafe = replace(
            backend.loaded[1].messages[0],
            sender="Beau\x1b[31m\u202e\nforged",
        )
        backend.loaded[1] = replace(backend.loaded[1], messages=(unsafe,))
        state = TuiState(backend)
        state.selected_key = "group"
        app = BlueFerryApp(state, monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            app.action_next_thread()
            await _wait_for_conversation_title(app, pilot, "Friends  ·  Group")
            meta = await _wait_for_message_meta(
                app, pilot, "Beau�[31m� forged  ·  "
            )
            assert meta.render().plain.startswith("Beau�[31m� forged  ·  ")

    _run_headless(scenario())


def test_read_only_thread_cannot_send() -> None:
    backend = _Backend()
    backend.loaded = [_thread("unsafe", "Unknown group", "hello", reply_ready=False)]
    state = TuiState(backend)
    state.refresh()

    assert state.send_reply("nope") is False
    assert backend.sent == []
    assert state.error == "This conversation is read-only"


def test_new_message_uses_explicit_destination() -> None:
    backend = _Backend()
    state = TuiState(backend)
    state.refresh()

    assert state.send_new("person@example.com", "hello") is True

    assert backend.sent == [("person@example.com", "hello")]


def test_delete_uses_one_opaque_thread_key() -> None:
    backend = _Backend()
    state = TuiState(backend)
    state.refresh()

    assert state.delete_thread("one") is True

    assert backend.deleted == [["one"]]
    assert [thread.key for thread in state.threads] == ["group"]
    assert state.notice == "Conversation deleted locally"


def test_group_participant_update_replaces_local_thread_snapshot() -> None:
    backend = _Backend()
    backend.loaded = [
        _thread(
            "group", "Friends", "new here", group=True,
            reply_ready=False, roster_changed=True,
        )
    ]
    state = TuiState(backend)
    state.refresh()

    assert state.save_group_participants(
        "group", ["+15551111111", "+15553333333"]
    ) is True
    assert backend.group_participants == (
        "group", ["+15551111111", "+15553333333"]
    )
    assert state.selected is not None
    assert state.selected.reply_ready is True
    assert state.notice == "Group participants saved locally"


def test_send_failures_remain_user_visible() -> None:
    class FailingBackend(_Backend):
        def send_to_thread(self, key: str, body: str, *, confirm_group: bool = False, expected_group_token: str = "") -> str:
            raise BackendError("phone unavailable")

    state = TuiState(FailingBackend())
    state.refresh()

    assert state.send_reply("hello") is False
    assert state.error == "phone unavailable"


def test_noninteractive_invocation_stops_before_backend_io(monkeypatch) -> None:
    monkeypatch.setattr(
        tui_module,
        "ensure_backend_current",
        lambda: (_ for _ in ()).throw(AssertionError("backend was contacted")),
    )
    monkeypatch.setattr(tui_module.sys.stdin, "isatty", lambda: False)

    assert tui_module.main() == 2


async def _wait_for_threads(app: BlueFerryApp, pilot, count: int) -> None:
    for _attempt in range(30):
        if len(app.query(ConversationItem)) == count:
            await pilot.pause(0.1)
            return
        await pilot.pause(0.05)
    assert len(app.query(ConversationItem)) == count


async def _wait_for_conversation_title(
    app: BlueFerryApp, pilot, expected: str,
) -> None:
    await _wait_for_static_text(app, pilot, "#conversation-title", expected)


async def _wait_for_static_text(
    app: BlueFerryApp, pilot, selector: str, expected: str,
) -> Static:
    widget = app.query_one(selector, Static)
    for _attempt in range(30):
        if widget.render().plain == expected:
            return widget
        await pilot.pause(0.05)
    assert widget.render().plain == expected
    return widget


async def _wait_for_static_text_containing(
    app: BlueFerryApp, pilot, selector: str, expected: str,
) -> Static:
    widget = app.query_one(selector, Static)
    for _attempt in range(30):
        if expected in widget.render().plain:
            return widget
        await pilot.pause(0.05)
    assert expected in widget.render().plain
    return widget


async def _wait_for_message_meta(
    app: BlueFerryApp, pilot, expected_prefix: str,
) -> Static:
    for _attempt in range(30):
        for widget in app.query(".message-meta"):
            if (
                isinstance(widget, Static)
                and widget.render().plain.startswith(expected_prefix)
            ):
                return widget
        await pilot.pause(0.05)
    meta = app.query_one(MessageRow).query_one(".message-meta", Static)
    assert meta.render().plain.startswith(expected_prefix)
    return meta


def _run_headless(coroutine: Coroutine[Any, Any, None]) -> None:
    # Python 3.14's asyncio.Runner waits unnecessarily for Textual's already
    # drained async generators. A directly-owned loop is deterministic here;
    # App.run_test() performs its own task cleanup before returning.
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(coroutine)
    finally:
        loop.close()


def test_textual_app_renders_status_threads_and_messages() -> None:
    async def scenario() -> None:
        state = TuiState(_Backend())
        app = BlueFerryApp(state, monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)

            connection = await _wait_for_static_text(
                app, pilot, "#connection-summary", "iPhone connected"
            )
            title = await _wait_for_static_text(
                app, pilot, "#conversation-title", "Alice"
            )
            direct_meta = await _wait_for_message_meta(app, pilot, "Alice  ·  ")
            assert connection.render().plain == "iPhone connected"
            assert app.query_one("#service-strip").display  # storage locked
            state.status = replace(state.status, storage_state="ready")
            app._update_status()
            assert not app.query_one("#service-strip").display
            state.status = replace(state.status, pbap=False)
            app._update_status()
            assert app.query_one("#service-strip").display
            assert title.render().plain == "Alice"
            assert direct_meta.render().plain.startswith("Alice  ·  ")

            app.action_next_thread()
            await _wait_for_conversation_title(app, pilot, "Friends  ·  Group")
            assert state.selected_key == "group"
            assert app.query_one("#conversation-title").render().plain == "Friends  ·  Group"
            meta = await _wait_for_message_meta(app, pilot, "Beau  ·  ")
            assert meta.render().plain.startswith("Beau  ·  ")

    _run_headless(scenario())


def test_timeline_follows_late_row_layout_until_the_reader_scrolls_up() -> None:
    async def scenario() -> None:
        app = BlueFerryApp(TuiState(_Backend()), monitor_factory=lambda: None)
        async with app.run_test(size=(105, 32)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            await _wait_for_message_meta(app, pilot, "Alice  ·  ")
            app.action_open_thread()
            await pilot.pause()
            timeline = app.query_one("#message-timeline")
            assert timeline.scroll_y == timeline.max_scroll_y == 0

            # Make the row wrap after the first refresh, without another snapshot.
            body = app.query_one(".message-body", Static)
            body.update("A long message " * 100)
            await pilot.pause()
            assert timeline.scroll_y == timeline.max_scroll_y > 3

            limit = timeline.max_scroll_y
            timeline.scroll_to(y=3, animate=False, immediate=True)
            body.update("A long message " * 150)
            await pilot.pause()
            assert timeline.max_scroll_y > limit
            assert timeline.scroll_y == 3

    _run_headless(scenario())


@pytest.mark.parametrize("size", [(105, 32), (80, 24)])
def test_timeline_wraps_long_replies_and_keeps_the_reading_position(size) -> None:
    async def scenario() -> None:
        backend = _Backend()
        original = backend.loaded[0]
        messages = tuple(
            replace(original.messages[0], handle=str(i), body="A long message " * 8)
            for i in range(10)
        )
        backend.loaded[0] = replace(original, messages=messages)
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=size) as pilot:
            await _wait_for_threads(app, pilot, 2)
            await pilot.pause()
            app.action_open_thread()
            await pilot.pause(0.2)
            timeline = app.query_one("#message-timeline")
            assert timeline.scroll_y == timeline.max_scroll_y > 0
            assert app.query_one(".message-body").size.height > 1
            timeline.scroll_to(y=3, animate=False, immediate=True)
            incoming = replace(messages[-1], handle="new")
            backend.loaded[0] = replace(original, messages=(*messages, incoming))
            await app._apply_snapshot(app.state.fetch_snapshot())
            await pilot.pause(0.2)
            assert len(app.query(MessageRow)) == len(messages) + 1
            assert timeline.scroll_y == 3

    _run_headless(scenario())


def test_switching_conversations_restores_only_the_matching_reply() -> None:
    async def scenario() -> None:
        app = BlueFerryApp(TuiState(_Backend()), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            await _wait_for_conversation_title(app, pilot, "Alice")
            composer = app.query_one("#composer", TextArea)
            composer.text = "only for Alice"
            app.action_next_thread()
            await _wait_for_conversation_title(app, pilot, "Friends  ·  Group")
            assert composer.text == ""
            assert "Draft" in app.query_one(ConversationItem).detail_label.render().plain
            composer.text = "for the group"
            app.action_previous_thread()
            await _wait_for_conversation_title(app, pilot, "Alice")
            assert composer.text == "only for Alice"
            assert composer.cursor_location == composer.document.end
            await app._send_finished(True, "for the group", "group")
            assert composer.text == "only for Alice"
            app.action_next_thread()
            await _wait_for_conversation_title(app, pilot, "Friends  ·  Group")
            assert composer.text == ""

    _run_headless(scenario())


def test_delete_key_confirms_and_deletes_current_conversation() -> None:
    async def scenario() -> None:
        backend = _Backend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            await pilot.press("delete")

            assert isinstance(app.screen, DeleteConversationScreen)
            assert app.screen.thread.key == "one"
            assert backend.deleted == []

            confirmation = app.screen
            await pilot.press("delete")
            assert app.screen is confirmation
            assert backend.deleted == []

            await pilot.click("#delete-confirm")
            for _attempt in range(30):
                if backend.deleted:
                    break
                await pilot.pause(0.05)

            assert backend.deleted == [["one"]]
            await _wait_for_threads(app, pilot, 1)
            assert app.state.selected_key == "group"

    _run_headless(scenario())


def test_textual_masthead_shows_optional_phone_battery_and_signal() -> None:
    class PhoneStatusBackend(_Backend):
        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus(
                daemon=True, map=True, pbap=True, ancs=True, calls_enabled=True,
                phone_battery_level=60, phone_battery_source="hfp", phone_signal_strength=80,
                phone_network_name="Sunrise", phone_network_status="registered",
            )

    async def scenario() -> None:
        app = BlueFerryApp(TuiState(PhoneStatusBackend()), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            connection = await _wait_for_static_text_containing(
                app, pilot, "#connection-summary", "Battery about 60 %",
            )
            assert connection.render().plain == (
                "iPhone connected  ·  Battery about 60 %  ·  Signal 80 %"
            )

    _run_headless(scenario())


def test_textual_masthead_says_charging_next_to_the_battery() -> None:
    class ChargingBackend(_Backend):
        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus(
                daemon=True, map=True, pbap=True, ancs=True,
                phone_battery_level=81, phone_battery_source="gatt",
                phone_usb_charging="matched", phone_battery_charging=True,
                phone_battery_full=False,
            )

    async def scenario() -> None:
        app = BlueFerryApp(TuiState(ChargingBackend()), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            connection = await _wait_for_static_text_containing(
                app, pilot, "#connection-summary", "Battery 81 %",
            )
            assert connection.render().plain == "iPhone connected  ·  Battery 81 %, charging"

    _run_headless(scenario())


def test_textual_masthead_shows_the_usb_level_as_exact() -> None:
    class UsbBackend(_Backend):
        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus(
                daemon=True, map=True, pbap=True, ancs=True,
                phone_battery_level=82, phone_battery_source="usb",
                phone_usb_charging="matched", phone_battery_charging=True,
                phone_battery_full=False,
            )

    async def scenario() -> None:
        app = BlueFerryApp(TuiState(UsbBackend()), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            connection = await _wait_for_static_text_containing(
                app, pilot, "#connection-summary", "Battery 82 %",
            )
            assert connection.render().plain == "iPhone connected  ·  Battery 82 %, charging"

    _run_headless(scenario())


def test_textual_masthead_shows_a_plugin_level_as_exact() -> None:
    class PluginBackend(_Backend):
        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus(
                daemon=True, map=True, pbap=True, ancs=True,
                phone_battery_level=91, phone_battery_source="plugin",
                phone_battery_charging=True, phone_battery_plugin="iPhone over Wi-Fi",
            )

    async def scenario() -> None:
        app = BlueFerryApp(TuiState(PluginBackend()), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            connection = await _wait_for_static_text_containing(
                app, pilot, "#connection-summary", "Battery 91 %",
            )
            assert connection.render().plain == "iPhone connected  ·  Battery 91 %, charging"

    _run_headless(scenario())


def test_textual_treats_realtek_ancs_gap_as_expected(monkeypatch) -> None:
    class LimitedAncsBackend(_Backend):
        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus(
                daemon=True,
                map=True,
                pbap=True,
                ancs=False,
                controller_vendor="Realtek",
                ancs_limited_controller=True,
            )

    async def scenario() -> None:
        app = BlueFerryApp(
            TuiState(LimitedAncsBackend()), monitor_factory=lambda: None
        )

        async with app.run_test(size=(70, 36)) as pilot:
            notice = await _wait_for_static_text_containing(
                app,
                pilot,
                "#notice-bar",
                "This Realtek adapter does not support iPhone system notifications",
            )
            assert notice.has_class("success")
            assert "sudo systemctl restart bluetooth.service" not in notice.render().plain

    monkeypatch.setattr(tui_module.config, "ANCS_ENABLED", True)
    _run_headless(scenario())


def test_textual_explains_a_suspect_le_bond(monkeypatch) -> None:
    class SuspectBondBackend(_Backend):
        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus.from_dict(
                {
                    "daemon": True,
                    "map": True,
                    "pbap": True,
                    "ancs": False,
                    "le_bond_suspect": True,
                }
            )

    async def scenario() -> None:
        app = BlueFerryApp(TuiState(SuspectBondBackend()), monitor_factory=lambda: None)

        async with app.run_test(size=(70, 36)) as pilot:
            notice = await _wait_for_static_text_containing(
                app,
                pilot,
                "#notice-bar",
                "pairing may be outdated",
            )
            assert notice.has_class("warn")
            assert "sudo systemctl restart bluetooth.service" not in notice.render().plain

    monkeypatch.setattr(tui_module.config, "ANCS_ENABLED", True)
    _run_headless(scenario())


def test_textual_shows_when_only_outbound_messages_are_connected() -> None:
    class SendOnlyBackend(_Backend):
        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus(
                daemon=True, map=True, pbap=True, ancs=True, extra={"mns_connected": False},
            )

    async def scenario() -> None:
        app = BlueFerryApp(TuiState(SendOnlyBackend()), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 36)) as pilot:
            summary = await _wait_for_static_text_containing(
                app, pilot, "#connection-summary", "Waiting for incoming messages",
            )
            assert summary.has_class("warn")

    _run_headless(scenario())


def test_textual_waits_for_access_when_subscribed(
    monkeypatch,
) -> None:
    class MissingAncsBackend(_Backend):
        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus(daemon=True, map=True, pbap=True, ancs=False,
                                 extra={"ancs_subscribed": True})

    async def scenario() -> None:
        app = BlueFerryApp(TuiState(MissingAncsBackend()), monitor_factory=lambda: None)

        async with app.run_test(size=(70, 36)) as pilot:
            notice = await _wait_for_static_text_containing(
                app,
                pilot,
                "#notice-bar",
                "Waiting for notification access",
            )
            assert notice.has_class("warn")
            assert "restart" not in notice.render().plain
            for _attempt in range(30):
                if notice.region.height >= 3:
                    break
                await pilot.pause(0.05)
            assert notice.region.height >= 3

    monkeypatch.setattr(tui_module.config, "ANCS_ENABLED", True)
    _run_headless(scenario())


def test_unchanged_poll_does_not_rebuild_the_terminal_view() -> None:
    async def scenario() -> None:
        state = TuiState(_Backend())
        app = BlueFerryApp(state, monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            await pilot.pause(0.1)
            thread_items = tuple(app.query_one("#thread-list", ListView).children)
            message_items = tuple(app.query(MessageRow))
            assert message_items

            await app._apply_snapshot(state.fetch_snapshot())
            await pilot.pause(0.1)

            assert tuple(app.query_one("#thread-list", ListView).children) == thread_items
            assert tuple(app.query(MessageRow)) == message_items

    _run_headless(scenario())


def test_textual_reports_storage_unavailable_during_status_failure() -> None:
    class Backend(_Backend):
        fail = False

        def status(self):
            if self.fail:
                raise BackendError("status timed out")
            return BackendStatus(daemon=True, storage_policy="none", storage_state="disabled")

    async def scenario() -> None:
        backend = Backend()
        state = TuiState(backend)
        app = BlueFerryApp(state, monitor_factory=lambda: None)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            backend.fail = True
            await app._apply_snapshot(state.fetch_snapshot())
            await _wait_for_static_text(app, pilot, "#storage-status", "STORAGE  UNAVAILABLE")
            assert state.status.storage_policy == "none"
            backend.fail = False
            await app._apply_snapshot(state.fetch_snapshot())
            await _wait_for_static_text(app, pilot, "#storage-status", "STORAGE  DISABLED")

    _run_headless(scenario())


def test_textual_warns_once_when_saved_group_roster_changes() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.loaded = [
            _thread(
                "group", "Friends", "new here", group=True,
                reply_ready=False, roster_changed=True,
            )
        ]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 1)
            await pilot.pause(0.1)
            assert isinstance(app.screen, GroupMembersScreen)
            await pilot.press("escape")
            app.action_refresh()
            await pilot.pause(0.2)
            assert not isinstance(app.screen, GroupMembersScreen)

    _run_headless(scenario())


def test_textual_keeps_participant_editor_available_after_dismissal() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.loaded = [
            _thread(
                "group", "Friends", "new here", group=True,
                reply_ready=False, roster_changed=True,
            )
        ]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 1)
            await pilot.pause(0.1)
            await pilot.press("escape")
            button = app.query_one("#edit-group-participants")
            assert button.display is True

            await pilot.click("#edit-group-participants")
            assert isinstance(app.screen, GroupMembersScreen)

    _run_headless(scenario())


def test_textual_roster_warning_can_save_reviewed_participants() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.loaded = [
            _thread(
                "group", "Friends", "new here", group=True,
                reply_ready=False, roster_changed=True,
            )
        ]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 1)
            await pilot.pause(0.1)
            assert isinstance(app.screen, GroupMembersScreen)
            members = app.screen.query_one("#roster-members", OptionList)
            members.focus()
            members.highlighted = 1
            await pilot.press("delete")
            field = app.screen.query_one("#roster-add", Input)
            field.focus()
            field.value = "+15553333333"
            await pilot.press("enter")
            await pilot.click("#roster-save")
            for _attempt in range(30):
                if backend.group_participants is not None:
                    break
                await pilot.pause(0.05)

            assert backend.group_participants == (
                "group", ["+15551111111", "+15553333333"]
            )
            assert app.state.selected is not None
            assert app.state.selected.reply_ready is True

    _run_headless(scenario())


def test_textual_reopens_participant_editor_after_save_failure() -> None:
    class FailingBackend(_Backend):
        def set_group_participants(
            self, thread_key: str, recipients: list[str],
        ) -> Thread:
            raise BackendError("participant list rejected")

    async def scenario() -> None:
        backend = FailingBackend()
        backend.loaded = [
            _thread(
                "group", "Friends", "new here", group=True,
                reply_ready=False, roster_changed=True,
            )
        ]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 1)
            await pilot.pause(0.1)
            await pilot.click("#roster-save")
            for _attempt in range(30):
                if (
                    isinstance(app.screen, GroupMembersScreen)
                    and app.state.error == "participant list rejected"
                ):
                    break
                await pilot.pause(0.05)

            assert isinstance(app.screen, GroupMembersScreen)
            assert app.state.error == "participant list rejected"

    _run_headless(scenario())


def _unconfirmed_group() -> Thread:
    """Issue #300: the wife wrote; the son's address is ambiguous."""
    return Thread.from_dict({
        "key": "group:participants:son|wife", "name": "Son, Wife", "is_group": True,
        "recipients": ["+15551111111"], "observed_recipients": ["+15551111111"],
        "missing_members": ["Son"], "reply_ready": False, "participants_required": True,
        "group_origin": "unnamed", "last_ts": "2026-10-31T18:00:00Z",
        "messages": [{
            "handle": "1", "body": "dinner at 7", "timestamp": "2026-10-31T18:00:00Z",
            "outgoing": False, "read": True, "sender": "Wife", "address": "+15551111111",
        }],
    })


async def _send_draft(app: BlueFerryApp, pilot, body: str) -> GroupMembersScreen:
    composer = app.query_one("#composer", TextArea)
    assert not composer.disabled, "a group needing members can still be written to"
    composer.text = body
    composer.focus()
    await pilot.press("enter")
    for _attempt in range(30):
        if isinstance(app.screen, GroupMembersScreen):
            break
        await pilot.pause(0.05)
    assert isinstance(app.screen, GroupMembersScreen)
    return app.screen


def test_textual_reply_asks_for_group_members_every_time_and_keeps_the_draft() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.loaded = [_unconfirmed_group()]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 40)) as pilot:
            await _wait_for_threads(app, pilot, 1)
            screen = await _send_draft(app, pilot, "on my way")
            assert screen.query_one("#roster-hint", Static).render().plain == (
                "Still needed: Son"
            )
            assert screen.query_one("#roster-save").disabled
            await pilot.press("escape")
            assert app.query_one("#composer", TextArea).text == "on my way"
            assert backend.sent == [] and backend.group_participants is None
            await _send_draft(app, pilot, "on my way")

    _run_headless(scenario())


def test_textual_group_members_suggest_contacts_and_save_then_send() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.loaded = [_unconfirmed_group()]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 40)) as pilot:
            await _wait_for_threads(app, pilot, 1)
            screen = await _send_draft(app, pilot, "on my way")
            screen.query_one("#roster-add", Input).value = "Son"
            suggestions = screen.query_one("#roster-suggestions", OptionList)
            for _attempt in range(30):
                if suggestions.option_count:
                    break
                await pilot.pause(0.05)
            assert backend.contact_queries == ["Son"]
            assert [str(suggestions.get_option_at_index(index).prompt)
                    for index in range(suggestions.option_count)] == [
                "Son  +15552222222", "Son  son@icloud.com",
            ]
            suggestions.highlighted = 0
            suggestions.action_select()
            await pilot.pause()
            assert screen.draft.recipients == ["+15551111111", "+15552222222"]
            await pilot.click("#roster-save")
            for _attempt in range(30):
                if isinstance(app.screen, GroupConfirmScreen):
                    break
                await pilot.pause(0.05)
            assert backend.group_participants == (
                "group:participants:son|wife", ["+15551111111", "+15552222222"],
            )
            # The draft continues through the normal path, confirmation first.
            assert isinstance(app.screen, GroupConfirmScreen)
            await pilot.click("#confirm-send")
            for _attempt in range(30):
                if backend.sent:
                    break
                await pilot.pause(0.05)
            assert backend.sent == [("group:participants:son|wife", "on my way", True)]

    _run_headless(scenario())


def test_textual_reply_to_a_maybe_group_message_asks_to_reply_to_the_sender_only() -> None:
    class Backend(_Backend):
        def send_to_thread(self, key, body, *, confirm_group=False, expected_group_token=""):
            self.sent.append((key, body, confirm_group, expected_group_token))
            return "/transfer/1"

    async def scenario() -> None:
        backend = Backend()
        backend.loaded = [Thread.from_dict({
            **_thread("one", "Alice", "ok", reply_ready=False).to_dict(),
            "group_ambiguous": True, "sender_reply_token": "sender:one",
        })]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async def send() -> SenderConfirmScreen:
            composer = app.query_one("#composer", TextArea)
            assert not composer.disabled
            composer.text = "just you"
            composer.focus()
            await pilot.press("enter")
            for _attempt in range(30):
                if isinstance(app.screen, SenderConfirmScreen):
                    break
                await pilot.pause(0.05)
            assert isinstance(app.screen, SenderConfirmScreen)
            return app.screen

        async with app.run_test(size=(120, 40)) as pilot:
            await _wait_for_threads(app, pilot, 1)
            screen = await send()
            assert "Reply to Alice only?" in screen.query_one(".dialog-title", Static).render().plain
            await pilot.press("escape")
            assert app.query_one("#composer", TextArea).text == "just you"
            assert backend.sent == []
            await send()
            await pilot.click("#confirm-send")
            for _attempt in range(30):
                if backend.sent:
                    break
                await pilot.pause(0.05)
            assert backend.sent == [("one", "just you", True, "sender:one")]

    _run_headless(scenario())


def test_textual_search_and_narrow_conversation_navigation() -> None:
    async def scenario() -> None:
        app = BlueFerryApp(TuiState(_Backend()), monitor_factory=lambda: None)

        async with app.run_test(size=(70, 30)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            workspace = app.query_one("#workspace")
            assert workspace.has_class("narrow")
            assert not workspace.has_class("chat-open")

            search = app.query_one("#thread-search", Input)
            search.value = "nonexistent"
            await _wait_for_static_text_containing(app, pilot, "#thread-list-empty", "No matches")
            assert app.query_one("#thread-list-empty").display
            search.value = "friends"
            await _wait_for_threads(app, pilot, 1)
            assert len(app.query_one("#thread-list", ListView).children) == 1
            assert not app.query_one("#thread-list-empty").display

            app.action_open_thread()
            assert workspace.has_class("chat-open")
            app.action_return_to_list()
            assert not workspace.has_class("chat-open")

    _run_headless(scenario())


def test_textual_composer_sends_without_blocking_ui() -> None:
    async def scenario() -> None:
        backend = _Backend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            composer = app.query_one("#composer", TextArea)
            composer.focus()
            compact_height = composer.size.height
            composer.text = "\n".join(f"Line {index}" for index in range(20))
            await pilot.pause()
            assert compact_height < composer.size.height <= 8
            assert composer.max_scroll_y > 0

            composer.text = "Line one"
            await pilot.press("shift+enter")
            assert "\n" in composer.text
            assert backend.sent == []

            composer.text = "A proper terminal reply"
            await pilot.press("enter")
            for _attempt in range(30):
                if backend.sent:
                    break
                await pilot.pause(0.05)

            assert backend.sent == [("one", "A proper terminal reply", False)]

    _run_headless(scenario())


def test_read_sync_waits_for_narrow_chat_and_pauses_under_dialogs():
    async def scenario() -> None:
        backend = _Backend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        marked = []
        app._mark_thread_read = marked.append
        async with app.run_test(size=(70, 30)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            selected = app.state.selected
            assert selected is not None and selected.unread
            app._maybe_mark_selected_read()
            assert marked == []
            app.action_open_thread()
            assert marked == [selected.key]
            marked.clear()
            app.action_help()
            await pilot.pause()
            app._maybe_mark_selected_read()
            assert marked == []
            app.pop_screen()
            await pilot.pause()
            marked.clear()
            app.app_focus = False
            app._maybe_mark_selected_read()
            assert marked == []
    _run_headless(scenario())


def test_search_finds_other_addresses_in_a_merged_contact(monkeypatch):
    from types import SimpleNamespace

    state = TuiState(_Backend())
    merged = replace(_thread("one", "Alice", "hello"), extra={"aliases": [
        "address:phone:15559998888", "address:email:alice@example.com",
    ]})
    state.threads = [merged, _thread("two", "Bob", "unrelated")]
    app = BlueFerryApp(state, monitor_factory=lambda: None)
    search = SimpleNamespace(value="")
    monkeypatch.setattr(app, "query_one", lambda *_args: search)
    for query in ["5559998888", "+15559998888", "ALICE@EXAMPLE.COM", "Alice", "hello", "15551111111"]:
        search.value = query
        assert merged in app._filtered_threads()
    search.value = "address:email:"
    assert app._filtered_threads() == []


class _TetherBackend(_Backend):
    """Records tethering calls; tethering starts out disabled."""

    def __init__(self, *, unsupported: bool = False) -> None:
        super().__init__()
        self.unsupported = unsupported
        self.tether_calls: list[str] = []
        self.tether = {"state": "off", "enabled": False, "autoconnect": False}

    def _reply(self, name: str):
        from blueferry.client import TetherUnsupportedError
        from blueferry.tether_status import TetherStatus

        self.tether_calls.append(name)
        if self.unsupported:
            raise TetherUnsupportedError("no Tether1")
        return TetherStatus.from_dict(self.tether)

    def tether_state(self):
        return self._reply("state")

    def tether_connect(self):
        self.tether = {**self.tether, "state": "connecting"}
        return self._reply("connect")

    def tether_disconnect(self):
        self.tether = {**self.tether, "state": "disconnecting"}
        return self._reply("disconnect")

    def tether_configure(self, enabled: bool, autoconnect: bool):
        self.tether = {**self.tether, "enabled": enabled, "autoconnect": autoconnect}
        return self._reply(f"configure:{enabled}:{autoconnect}")


async def _open_tethering(app: BlueFerryApp, pilot, backend: _TetherBackend):
    from blueferry.tui import TetherScreen

    await _wait_for_threads(app, pilot, 2)
    app.query_one("#thread-list").focus()
    await pilot.press("t")
    assert isinstance(app.screen, TetherScreen)
    for _attempt in range(40):
        if app.screen.status is not None or app.screen.unsupported:
            break
        await pilot.pause(0.05)
    return app.screen


async def _settle(pilot, screen, backend: _TetherBackend, count: int) -> None:
    for _attempt in range(40):
        if len(backend.tether_calls) >= count and not screen.pending:
            break
        await pilot.pause(0.05)
    await pilot.pause()


def test_tethering_dialog_shows_only_the_opt_in_while_disabled() -> None:
    async def scenario() -> None:
        backend = _TetherBackend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_tethering(app, pilot, backend)
            assert screen.query_one("#tether-enable").display is True
            assert screen.query_one("#tether-enable").value is False
            assert screen.query_one("#tether-connect-row").display is False
            assert screen.query_one("#tether-autoconnect").display is False
            assert backend.tether_calls == ["state"]

            await pilot.click("#tether-enable")
            await _settle(pilot, screen, backend, 2)

            # Enabling saves the opt-in and never connects by itself.
            assert backend.tether_calls == ["state", "configure:True:False"]
            assert screen.query_one("#tether-connect-row").display is True
            assert screen.query_one("#tether-autoconnect").display is True
            assert screen.query_one("#tether-enable").value is True
            await pilot.pause(0.2)
            assert backend.tether_calls == ["state", "configure:True:False"]

    _run_headless(scenario())


def test_tethering_switch_sends_one_explicit_connect() -> None:
    async def scenario() -> None:
        backend = _TetherBackend()
        backend.tether["enabled"] = True
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_tethering(app, pilot, backend)
            await pilot.click("#tether-connect")
            await _settle(pilot, screen, backend, 2)
            await pilot.pause(0.2)

            assert backend.tether_calls == ["state", "connect"]
            assert screen.query_one("#tether-connect").value is True
            # Still connecting: the switch waits for the daemon.
            assert screen.query_one("#tether-connect").disabled is True
            assert "Connecting" in screen.query_one("#tether-summary").render().plain

    _run_headless(scenario())


def test_tethering_autoconnect_checkbox_keeps_the_feature_on() -> None:
    async def scenario() -> None:
        backend = _TetherBackend()
        backend.tether["enabled"] = True
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_tethering(app, pilot, backend)
            await pilot.click("#tether-autoconnect")
            await _settle(pilot, screen, backend, 2)
            assert backend.tether_calls == ["state", "configure:True:True"]
            assert screen.query_one("#tether-autoconnect").value is True

    _run_headless(scenario())


def test_tethering_dialog_explains_an_older_backend() -> None:
    async def scenario() -> None:
        backend = _TetherBackend(unsupported=True)
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_tethering(app, pilot, backend)
            await pilot.pause()
            note = screen.query_one("#tether-unsupported")
            assert note.display is True
            assert "not offered" in note.render().plain
            assert screen.query_one("#tether-enable").display is False

    _run_headless(scenario())


def test_tether_changed_signal_refreshes_the_open_dialog() -> None:
    class _Monitor:
        changed = False

        def pump(self):
            return False, None

        def take_tether_changed(self) -> bool:
            changed, self.changed = self.changed, False
            return changed

        def close(self) -> None:
            pass

    async def scenario() -> None:
        backend = _TetherBackend()
        monitor = _Monitor()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: monitor)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_tethering(app, pilot, backend)
            backend.tether["enabled"] = True  # e.g. enabled from the CLI
            monitor.changed = True
            await _settle(pilot, screen, backend, 2)
            assert backend.tether_calls == ["state", "state"]
            assert screen.query_one("#tether-connect-row").display is True


def test_textual_sound_switch_moves_the_iphone_audio_and_explains_refusals() -> None:
    class Backend(_Backend):
        def __init__(self) -> None:
            super().__init__()
            self.routes: list[str] = []
            self.reported: dict = {
                "phone_audio_route": "unavailable",
                "phone_audio_reason": "keep_phone_audio_on_phone",
            }

        def status(self):
            return BackendStatus.from_dict({
                "daemon": True, "map": True, "storage_state": "ready", **self.reported,
            })

        def set_phone_audio_route(self, route):
            self.routes.append(route)
            self.reported = {"phone_audio_route": route}
            return route

    async def scenario() -> None:
        backend = Backend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            app.action_phone_audio()
            await pilot.pause(0.1)
            assert backend.routes == []
            assert any(
                "BLUEFERRY_KEEP_PHONE_AUDIO_ON_PHONE=false" in str(note.message)
                for note in app._notifications
            )
            backend.reported = {"phone_audio_route": "phone", "phone_audio_playing": "phone"}
            await app._apply_snapshot(app.state.fetch_snapshot())
            await _wait_for_static_text_containing(
                app, pilot, "#connection-summary", "sound on iPhone",
            )
            app.action_phone_audio()
            await app.workers.wait_for_complete()
            assert backend.routes == ["pc"]
            # The audio worker starts a refresh, which starts a render worker.
            # Wait for that result before run_test tears down the workspace.
            await _wait_for_static_text_containing(
                app, pilot, "#connection-summary", "sound here",
            )
            backend.reported = {
                "phone_audio_route": "pc", "phone_audio_playing": "pc",
                "phone_audio_delay_ms": 110, "phone_audio_delay_reporting": True,
            }
            await app._apply_snapshot(app.state.fetch_snapshot())
            await _wait_for_static_text_containing(
                app, pilot, "#connection-summary", "A/V sync: 110 ms",
            )
            # The terse fragment, not the sentence from the settings.
            summary = str(app.query_one("#connection-summary").render())
            assert summary.endswith("A/V sync: 110 ms"), summary

    _run_headless(scenario())


def test_b_reconnects_the_iphone_and_reports_the_result() -> None:
    class ReconnectBackend(_Backend):
        def __init__(self) -> None:
            super().__init__()
            self.reconnects = 0

        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus.from_dict({
                "daemon": True, "map": False, "pbap": False, "ancs": False,
                "phone_reconnect_state": "unreachable",
                "phone_reconnect_paused": True, "phone_reconnect_next_in_sec": 540,
            })

        def reconnect_phone(self) -> str:
            self.reconnects += 1
            return "started"

    async def scenario() -> None:
        backend = ReconnectBackend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        notes: list[str] = []
        original = app.notify

        def notify(message, *args, **kwargs):
            notes.append(str(message))
            return original(message, *args, **kwargs)

        app.notify = notify  # type: ignore[method-assign]
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            notice = await _wait_for_static_text_containing(app, pilot, "#notice-bar", "b Reconnect")
            assert "9 min" in notice.render().plain
            app.set_focus(None)
            await pilot.press("b")
            for _ in range(50):
                if notes:
                    break
                await pilot.pause(0.02)
            assert backend.reconnects == 1
            assert notes and notes[-1].startswith("Reconnecting")

    _run_headless(scenario())


def test_shift_b_toggles_the_automatic_profile_reset() -> None:
    class ResetBackend(_Backend):
        def __init__(self) -> None:
            super().__init__()
            self.saved: list[bool] = []

        @staticmethod
        def status() -> BackendStatus:
            return BackendStatus.from_dict({
                "daemon": True, "map": False, "pbap": False, "ancs": False,
                "profile_reset_auto": True,
            })

        def set_auto_profile_reset(self, enabled: bool) -> bool:
            self.saved.append(enabled)
            return enabled

    async def scenario() -> None:
        backend = ResetBackend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        notes: list[str] = []
        original = app.notify

        def notify(message, *args, **kwargs):
            notes.append(str(message))
            return original(message, *args, **kwargs)

        app.notify = notify  # type: ignore[method-assign]
        async with app.run_test(size=(120, 36)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            app.set_focus(None)
            await pilot.press("B")
            for _ in range(50):
                if notes:
                    break
                await pilot.pause(0.02)
            assert backend.saved == [False]
            assert notes and "no longer reset automatically" in notes[-1]

    _run_headless(scenario())


def test_textual_saved_members_never_send_the_draft_to_another_conversation() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.loaded = [_unconfirmed_group(), _thread("one", "Alice", "hi")]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 40)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            # While the group's members were saving, the user moved to Alice
            # with the same text in the composer.
            app.state.selected_key = "one"
            app.query_one("#composer", TextArea).text = "on my way"
            await app._roster_finished("group:participants:son|wife", True, "on my way")
            await pilot.pause(0.1)
            assert backend.sent == []

    _run_headless(scenario())


def test_read_refresh_keeps_scrolled_inbox_and_visible_messages() -> None:
    async def scenario() -> None:
        backend = _Backend()
        backend.loaded = [_thread(str(i), f"Person {i}", "hello") for i in range(30)]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(105, 32)) as pilot:
            await _wait_for_threads(app, pilot, 30)
            inbox = app.query_one("#thread-list", ListView)
            inbox.index = 15
            await pilot.pause(0.3)
            inbox.scroll_relative(y=3, animate=False, immediate=True)
            position = inbox.scroll_y
            assert position > 0
            bubble = app.query_one(".message-body")
            selected = backend.loaded[15]
            backend.loaded[15] = replace(selected, messages=(replace(selected.messages[0], read=True),))
            await app._apply_snapshot(app.state.fetch_snapshot())
            await pilot.pause(0.3)
            assert inbox.scroll_y == position
            assert app.query_one(".message-body") is bubble
            assert app._thread_items["15"].detail == ""

    _run_headless(scenario())


def test_tui_css_uses_theme_variables_instead_of_hex_colors() -> None:
    import re
    from pathlib import Path

    css = Path(BlueFerryApp.CSS_PATH).read_text(encoding="utf-8")
    # Strip selector lines (which contain #widget-id tokens) and check declarations only.
    declarations = [
        line for line in css.splitlines()
        if ":" in line and not line.strip().startswith("/*")
    ]
    hex_values = [
        (line.strip(), match.group(0))
        for line in declarations
        for match in re.finditer(r"#[0-9a-fA-F]{3,8}\b", line)
    ]
    assert hex_values == []


def test_tui_defaults_to_blueferry_theme_and_follows_textual_themes() -> None:
    from blueferry.tui import BLUEFERRY_THEME, HelpScreen

    async def scenario() -> None:
        backend = _Backend()
        thread = _thread("1", "Alice", "hello")
        outgoing = replace(thread.messages[0], handle="handle-out", body="hi back", outgoing=True)
        backend.loaded = [replace(thread, messages=(thread.messages[0], outgoing))]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)
        async with app.run_test(size=(105, 32)) as pilot:
            await _wait_for_threads(app, pilot, 1)
            await _wait_for_message_meta(app, pilot, "You  ·  ")
            assert app.theme == BLUEFERRY_THEME.name
            assert app.theme_variables["background"] == "#0A0F1D"
            assert app.theme_variables["accent"] == "#38BDF8"
            assert app.query_one(".message-bubble.outgoing").styles.background.hex.lower() == "#194879"

            # Switching to light, dark and ANSI Textual themes updates the
            # stylesheet variables and renders the main screen and help modal.
            expected_backgrounds = {
                "catppuccin-mocha": ("#181825", "#cba6f7"),
                "textual-light": ("#e0e0e0", "#0178d4"),
                "ansi-dark": None,
                "ansi-light": None,
            }
            for theme_name, expected in expected_backgrounds.items():
                app.theme = theme_name
                await pilot.pause()
                assert app.theme == theme_name
                if expected is not None:
                    screen_hex, bubble_hex = expected
                    assert app.screen.styles.background.hex.lower() == screen_hex
                    assert (
                        app.query_one(".message-bubble.outgoing").styles.background.hex.lower()
                        == bubble_hex
                    )

            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(app.screen, HelpScreen)
            help_copy = app.screen.query_one(".dialog-copy", Static).render()
            assert "Move" in help_copy.plain
            assert any(
                "$text-accent" in str(span.style)
                for span in getattr(help_copy, "spans", [])
            )

    _run_headless(scenario())
