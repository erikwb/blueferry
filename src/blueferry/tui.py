"""Modern terminal client for BlueFerry."""
from __future__ import annotations

import sys
from collections import deque
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path
from typing import Any, ClassVar, Protocol

from gi.repository import GLib
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.css.query import NoMatches
from textual.message import Message
from textual.screen import ModalScreen, Screen
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import (
    Button,
    Checkbox,
    Footer,
    Input,
    ListItem,
    ListView,
    OptionList,
    Static,
    Switch,
    TabbedContent,
    TextArea,
)
from textual.widgets.option_list import Option

from blueferry import (
    config,
    contacts_view,
    media_volume_view,
    phone_link_view,
    phone_overview,
    photos_view,
    search_view,
)
from blueferry.backend_lifecycle import BackendLifecycleError, ensure_backend_current
from blueferry.bus import get_session_bus
from blueferry.client import BackendClient, BackendError, TetherUnsupportedError
from blueferry.conversation_state import (
    ConversationSnapshot,
    ConversationState,
    ParticipantDraft,
    ReplyDisposition,
    ReplyDrafts,
    fetch_conversation_snapshot,
    read_status_updates,
    thread_preview,
)
from blueferry.doctor_report import DoctorReport
from blueferry.i18n import _
from blueferry.models import (
    BackendStatus,
    CallHistoryEntry,
    CallsSnapshot,
    Thread,
    ThreadMessage,
    phone_status_fields,
)
from blueferry.onboarding import ancs_unavailable_detail
from blueferry.phone_audio_view import av_sync, phone_audio
from blueferry.protocol import BUS_NAME, EVENTS_IFACE, OBJECT_PATH, TETHER_IFACE
from blueferry.reconnect_view import (
    UNSUPPORTED_AUTO_RESET_TEXT,
    auto_reset_text,
    reconnect_view,
    result_text,
)
from blueferry.tether_status import TetherStatus
from blueferry.text_safety import terminal_text
from blueferry.time_display import format_message_timestamp, inbox_timestamp
from blueferry.tui_calls import CallsScreen
from blueferry.tui_contacts import ContactsResult, ContactsScreen
from blueferry.tui_doctor import DoctorScreen
from blueferry.tui_notification_rules import REVISION_KEY, NotificationRulesScreen
from blueferry.tui_notifications import NotificationsScreen
from blueferry.tui_options import OptionsScreen, RestartState, categories
from blueferry.tui_phone import (
    PhoneOverviewScreen,
    RecentCallsResult,
    RecentCallsScreen,
    load_phone_name,
    now_playing_text,
    volume_controls,
)
from blueferry.tui_photos import PhotosScreen
from blueferry.tui_plugins import PluginCardsPanel
from blueferry.tui_search import SearchResult, SearchScreen
from blueferry.tui_tasks import TextualTaskRunner, TextualTimer

_REFRESH_SECONDS = 15.0
_SIGNAL_PUMP_SECONDS = 0.2
_NARROW_WIDTH = 82
_MAX_INPUT = 4096

BLUEFERRY_THEME = Theme(
    name="blueferry",
    primary="#1d4ed8",
    secondary="#194879",
    accent="#38bdf8",
    foreground="#dbeafe",
    background="#0a0f1d",
    surface="#0f1729",
    panel="#151f35",
    success="#86efac",
    warning="#fde68a",
    error="#fca5a5",
    dark=True,
    variables={
        "border": "#38bdf8",
        "border-blurred": "#243656",
        "surface-darken-1": "#0d1425",
        "primary-muted": "#172b49",
        "secondary-muted": "#132b3e",
        "success-muted": "#123526",
        "warning-muted": "#403313",
        "error-muted": "#37202a",
        "text-accent": "#7dd3fc",
        "text-primary": "#bae6fd",
        "text-success": "#86efac",
        "text-warning": "#fde68a",
        "text-error": "#fca5a5",
        "footer-background": "#17233a",
        "footer-foreground": "#94a3b8",
        "footer-key-background": "#1d4ed8",
        "footer-key-foreground": "#eff6ff",
        "scrollbar": "#2e4d72",
        "scrollbar-hover": "#38bdf8",
    },
)


class _TetherClient(Protocol):
    def tether_state(self) -> TetherStatus: ...

    def tether_connect(self) -> TetherStatus: ...

    def tether_disconnect(self) -> TetherStatus: ...

    def tether_configure(self, enabled: bool, autoconnect: bool) -> TetherStatus: ...


class _Client(_TetherClient, Protocol):
    def status(self) -> BackendStatus: ...

    def threads(self, limit: int = 1000) -> list[Thread]: ...

    def send_to_thread(
        self, key: str, body: str, *, confirm_group: bool = False,
        expected_group_token: str = "",
    ) -> str: ...

    def send(self, recipient: str, body: str) -> str: ...

    def set_group_participants(
        self, thread_key: str, recipients: list[str],
    ) -> Thread: ...

    def delete_threads(self, thread_keys: list[str]) -> int: ...

    def mark_thread_read(self, thread_key: str) -> int: ...

    def set_thread_starred(self, thread_key: str, starred: bool) -> bool: ...

    # Optional phone calls (Calls1); used only by the calls panel.
    def calls(self) -> CallsSnapshot: ...

    def dial(self, number: str) -> str: ...

    def answer_call(self, call_id: str) -> None: ...

    def hangup_call(self, call_id: str) -> None: ...

    def swap_calls(self) -> None: ...

    def send_call_tones(self, call_id: str, tones: str) -> None: ...

    def call_audio_devices(self) -> dict: ...

    def set_call_audio_device(self, direction: str, name: str) -> dict: ...

    def set_call_quick_replies(self, replies: list[str]) -> dict: ...

    def set_call_audio_device_for_call(self, direction: str, name: str) -> None: ...

    def set_call_muted(self, muted: bool) -> None: ...

    def decline_call_with_message(self, call_id: str, text: str) -> None: ...

    # Contact matches for the calls panel's number field.
    def find_contacts(self, query: str) -> list[tuple[str, str]]: ...

    def contact_cards(
        self, offset: int = 0, limit: int = 150, query: str = "",
    ) -> dict: ...

    def contact(self, contact_id: str) -> tuple[dict, bytes]: ...

    def search(self, query: str, limit: int = 20) -> dict: ...

    # Opt-in recent iPhone notifications (ListNotifications).
    def notifications(self, limit: int = 50) -> dict: ...

    # Notification click rules; used only by the rules panel.
    def notification_open_map(self) -> list[dict[str, str]]: ...

    def set_notification_open_target(
        self, bundle_id: str, target: str,
    ) -> list[dict[str, str]]: ...

    def remove_notification_open_target(self, bundle_id: str) -> bool: ...
    # Optional PC/iPhone sound switch (Media1.SetPhoneAudioRoute).
    def set_phone_audio_route(self, route: str) -> str: ...
    # Manual Classic reconnect (Messages1.ReconnectPhone).
    def reconnect_phone(self) -> str: ...

    # Options screen: local.env switches, the popup policy, contact sync.
    def features(self) -> dict: ...

    def set_feature(self, name: str, enabled: bool) -> str: ...

    def set_notification_policy(self, policy: str) -> str: ...

    def sync_contacts(self) -> int: ...

    # Messages1.SetAutoProfileReset; returns the saved value.
    def set_auto_profile_reset(self, enabled: bool) -> bool: ...

    # Opt-in media control (Media1) and call history (CallHistory1).
    def now_playing(self) -> dict: ...

    def send_media_command(self, command: str) -> None: ...

    # Messages1 notification list pins and muted apps.
    def set_notification_pinned(self, key: str, pinned: bool) -> bool: ...

    def notification_apps(self) -> dict: ...

    def set_notification_app_muted(self, app_id: str, muted: bool) -> bool: ...

    def call_history(self, limit: int = 200) -> list[CallHistoryEntry]: ...

    def sync_call_history(self) -> int: ...


class _Monitor(Protocol):
    def pump(self) -> tuple[bool, str | None]: ...

    def close(self) -> None: ...


def photos_plugin_enabled() -> bool:
    """*Blocking* (reads plugin manifests): is a photo plugin enabled?"""
    return photos_view.find_plugin() is not None


def _one_line(value: object) -> str:
    return terminal_text(value).replace("\n", " ")


def _short_timestamp(value: str) -> str:
    formatted = format_message_timestamp(value)
    return formatted.removeprefix("Today at ")


def _initials(name: str) -> str:
    words = [word for word in _one_line(name).split() if word]
    if not words:
        return "?"
    if len(words) == 1:
        initials = words[0][:2].upper()
    else:
        initials = (words[0][0] + words[-1][0]).upper()
    return " ".join(initials)


class TuiState(ConversationState):
    def __init__(self, client: _Client) -> None:
        super().__init__()
        self.client = client

    def fetch_snapshot(self) -> ConversationSnapshot:
        return fetch_conversation_snapshot(self.client, limit=200)

    def refresh(self) -> None:
        self.apply_snapshot(self.fetch_snapshot())

    def select_message(self, handle: str) -> bool:
        selected = super().select_message(handle)
        if selected:
            self.notice = "Opened desktop notification"
        return selected

    def send_reply(
        self,
        body: str,
        *,
        confirm_group: bool = False,
        thread_key: str | None = None,
        expected_group_token: str | None = None,
    ) -> bool:
        plan = self.plan_reply(
            body,
            thread_key=thread_key,
            confirm_group=confirm_group,
            expected_group_token=expected_group_token,
        )
        if not plan.ready or plan.thread is None:
            if plan.disposition.message:
                self.error = plan.disposition.message
            return False
        try:
            self.client.send_to_thread(
                plan.thread.key,
                plan.body,
                confirm_group=plan.confirm_group,
                expected_group_token=plan.expected_group_token,
            )
        except BackendError as error:
            self.error = str(error)
            return False
        self.reply_sent(plan, preserve_selection=True)
        self.error = ""
        self.notice = "Message sent"
        self.refresh()
        return True

    def send_new(self, recipient: str, body: str) -> bool:
        try:
            self.client.send(recipient, body)
        except BackendError as error:
            self.error = str(error)
            return False
        self.error = ""
        self.notice = "Message sent"
        self.refresh()
        return True

    def save_group_participants(
        self, thread_key: str, recipients: list[str],
    ) -> bool:
        try:
            updated = self.client.set_group_participants(thread_key, recipients)
        except BackendError as error:
            self.error = str(error)
            return False
        self.group_participants_saved(updated)
        self.error = ""
        self.notice = "Group participants saved locally"
        return True

    def delete_thread(self, thread_key: str) -> bool:
        try:
            removed = self.client.delete_threads([thread_key])
        except BackendError as error:
            self.error = str(error)
            return False
        self.error = ""
        self.notice = (
            "Conversation deleted locally"
            if removed
            else "Conversation was already deleted"
        )
        self.refresh()
        return True


class _EventMonitor:
    """Bridge GLib-dispatched daemon signals into Textual's event loop."""

    def __init__(self) -> None:
        self.handles: deque[str] = deque()
        self.invalidated = False
        # HistoryChanged on its own: a StatusChanged also reloads the
        # snapshot, but only stored history can make a search hit stale.
        self.history_changed = False
        self.calls_changed = False
        self.tether_changed = False
        self.now_playing_changed = False
        self.call_history_changed = False
        self.notifications_changed = False
        self.notification_apps_changed = False
        self._context = GLib.MainContext.default()
        bus = get_session_bus()
        common = {
            "dbus_interface": EVENTS_IFACE,
            "bus_name": BUS_NAME,
            "path": OBJECT_PATH,
        }
        self._matches = [
            bus.add_signal_receiver(
                lambda _props: self._history_changed(),
                signal_name="HistoryChanged",
                **common,
            ),
            bus.add_signal_receiver(
                lambda: self._invalidate(),
                signal_name="StatusChanged",
                **common,
            ),
            bus.add_signal_receiver(
                lambda handle: self.handles.append(str(handle)),
                signal_name="OpenMessageRequested",
                **common,
            ),
            # Optional calls: content-free, details come from ListCalls.
            bus.add_signal_receiver(
                self._calls_changed,
                signal_name="CallsChanged",
                **common,
            ),
            # Content-free; the tethering dialog refetches Tether1.GetState.
            bus.add_signal_receiver(
                lambda: setattr(self, "tether_changed", True),
                signal_name="TetherChanged",
                dbus_interface=TETHER_IFACE,
                bus_name=BUS_NAME,
                path=OBJECT_PATH,
            ),
            # Content-free; details come from GetNowPlaying / ListCallHistory.
            bus.add_signal_receiver(
                lambda: setattr(self, "now_playing_changed", True),
                signal_name="NowPlayingChanged",
                **common,
            ),
            bus.add_signal_receiver(
                lambda: setattr(self, "call_history_changed", True),
                signal_name="CallHistoryChanged",
                **common,
            ),
            # Content-free; the list itself comes from ListNotifications.
            bus.add_signal_receiver(
                lambda: setattr(self, "notifications_changed", True),
                signal_name="NotificationsChanged",
                **common,
            ),
            # Content-free; the muted apps come from ListNotificationApps.
            bus.add_signal_receiver(
                lambda: setattr(self, "notification_apps_changed", True),
                signal_name="NotificationAppsChanged",
                **common,
            ),
        ]

    def _calls_changed(self) -> None:
        self.calls_changed = True

    def take_calls_changed(self) -> bool:
        changed, self.calls_changed = self.calls_changed, False
        return changed

    def take_now_playing_changed(self) -> bool:
        changed, self.now_playing_changed = self.now_playing_changed, False
        return changed

    def take_call_history_changed(self) -> bool:
        changed, self.call_history_changed = self.call_history_changed, False
        return changed

    def take_notifications_changed(self) -> bool:
        changed, self.notifications_changed = self.notifications_changed, False
        return changed

    def take_notification_apps_changed(self) -> bool:
        changed, self.notification_apps_changed = self.notification_apps_changed, False
        return changed

    def _invalidate(self) -> None:
        self.invalidated = True

    def _history_changed(self) -> None:
        self.history_changed = True
        self.invalidated = True

    def take_history_changed(self) -> bool:
        changed, self.history_changed = self.history_changed, False
        return changed

    def pump(self) -> tuple[bool, str | None]:
        while self._context.pending():
            self._context.iteration(False)
        invalidated, self.invalidated = self.invalidated, False
        return invalidated, (self.handles.pop() if self.handles else None)

    def take_tether_changed(self) -> bool:
        changed, self.tether_changed = self.tether_changed, False
        return changed

    def close(self) -> None:
        for match in self._matches:
            match.remove()


class ConversationItem(ListItem):
    def __init__(self, thread: Thread) -> None:
        self.thread_key = thread.key
        preview = _one_line(thread_preview(thread))
        self.detail_label = Static(classes="thread-detail")
        self.title_label = Static(classes="thread-name")
        self.update_read_status(thread, False)
        avatar = Static(Text(_initials(thread.name), justify="center"), classes="avatar")
        timestamp = Static(
            Text(inbox_timestamp(thread.last_ts), justify="right"),
            classes="thread-time",
        )
        heading = Horizontal(self.title_label, timestamp, classes="thread-heading")
        copy = Vertical(
            heading,
            Static(Text(preview), classes="thread-preview"),
            self.detail_label,
            classes="thread-copy",
        )
        super().__init__(Horizontal(avatar, copy), classes="conversation-item")

    def update_read_status(self, thread: Thread, saved: bool) -> None:
        unread = thread.unread_count
        self.detail = f"{unread} unread" if unread else ("Group" if thread.is_group else "")
        self.detail_label.set_class(bool(unread), "unread")
        self.set_draft(saved)
        star = "★ " if thread.starred else ""
        self.title_label.update(Text(
            star + _one_line(thread.name), style="bold" if unread or thread.starred else "",
        ))

    def set_draft(self, saved: bool) -> None:
        parts: list[str | tuple[str, str]] = [self.detail]
        if saved:
            if self.detail:
                parts.append("  ·  ")
            parts.append(("Draft", "bold $text-warning"))
        self.detail_label.update(Content.assemble(*parts))


class MessageRow(Horizontal):
    def __init__(self, message: ThreadMessage, fallback_name: str, clock: str) -> None:
        direction = "outgoing" if message.outgoing else "incoming"
        sender = _one_line(
            "You" if message.outgoing else (message.sender or fallback_name)
        )
        meta = f"{sender}  ·  {clock or _short_timestamp(message.timestamp)}"
        bubble = Vertical(
            Static(Text(meta), classes="message-meta"),
            Static(Text(terminal_text(message.body)), classes="message-body"),
            classes=f"message-bubble {direction}",
        )
        super().__init__(bubble, classes=f"message-row {direction}")


class MessageComposer(TextArea):
    """Message editor where Enter sends and Shift+Enter inserts a newline."""

    class Submitted(Message):
        def __init__(self, composer: MessageComposer) -> None:
            super().__init__()
            self.composer = composer

        @property
        def control(self) -> MessageComposer:
            return self.composer

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self))
            return
        if event.key == "shift+enter":
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        await super()._on_key(event)


class GroupConfirmScreen(ModalScreen[bool]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False)
    ]

    def __init__(self, thread: Thread) -> None:
        super().__init__()
        self.thread = thread

    def compose(self) -> ComposeResult:
        recipients = "\n".join(f"• {_one_line(value)}" for value in self.thread.recipients)
        with Vertical(id="confirm-dialog", classes="dialog"):
            yield Static("Confirm group reply", classes="dialog-title")
            yield Static(
                Text(f"This message will be sent to:\n\n{recipients}"),
                classes="dialog-copy",
            )
            with Horizontal(classes="dialog-actions"):
                yield Button("Cancel", id="confirm-cancel")
                yield Button("Send to group", variant="primary", id="confirm-send")

    @on(Button.Pressed, "#confirm-cancel")
    def cancel_button(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#confirm-send")
    def confirm_button(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class SenderConfirmScreen(GroupConfirmScreen):
    """Asks whether a reply to a message that may be from a group goes to
    its sender only."""

    def compose(self) -> ComposeResult:
        name = _one_line(self.thread.name)
        address = _one_line(", ".join(self.thread.recipients))
        with Vertical(id="confirm-dialog", classes="dialog"):
            # Names come from the phone; never parse them as markup.
            yield Static(Text(f"Reply to {name} only?"), classes="dialog-title")
            yield Static(
                Text(
                    "The latest message may have been sent in a group. "
                    f"Your reply goes only to {address}."
                ),
                classes="dialog-copy",
            )
            with Horizontal(classes="dialog-actions"):
                yield Button("Cancel", id="confirm-cancel")
                yield Button(
                    Text(f"Reply only to {name}"), variant="primary", id="confirm-send",
                )


class DeleteConversationScreen(ModalScreen[bool]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False)
    ]

    def __init__(self, thread: Thread) -> None:
        super().__init__()
        self.thread = thread

    def compose(self) -> ComposeResult:
        with Vertical(id="delete-conversation-dialog", classes="dialog"):
            yield Static("Delete conversation?", classes="dialog-title")
            yield Static(
                Text(
                    "This permanently deletes this local message history and "
                    "group metadata. Nothing is deleted from your iPhone. A "
                    "new message can create the conversation again."
                ),
                classes="dialog-copy",
            )
            with Horizontal(classes="dialog-actions"):
                yield Button("Cancel", id="delete-cancel")
                yield Button(
                    "Delete locally", variant="error", id="delete-confirm"
                )

    @on(Button.Pressed, "#delete-cancel")
    def cancel_button(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#delete-confirm")
    def confirm_button(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


_MEMBER_SEARCH_DELAY_MS = 200
# Groups whose participant list the user can supply: BlueFerry can't route
# them from what the iPhone reports.
_EDITABLE_GROUP_ORIGINS = ("named", "unnamed")


def _group_members_copy(thread: Thread) -> str:
    if thread.roster_changed:
        sender = thread.unexpected_sender or _("Someone new")
        return _(
            "{sender} sent a message to {group}, but is not in BlueFerry's "
            "saved participant list. Replies are disabled until you review it. "
            "This may also mean you have multiple groups with the name {group}, "
            "which BlueFerry cannot distinguish."
        ).format(sender=sender, group=thread.name)
    if thread.group_origin == "unnamed":
        return _(
            "BlueFerry couldn't match everyone in this group to one phone "
            "number or email. Add everyone else in it so you can reply from here."
        )
    return " ".join((
        _(
            "BlueFerry can't tell who is in {group}. Add everyone else in it "
            "so you can reply from here."
        ).format(group=thread.name),
        _("Groups with the same name share this list."),
    ))


class GroupMembersScreen(ModalScreen[tuple[str, ...] | None]):
    """Confirm who is in a group, suggesting contacts as the user types.

    ``find_contacts`` is the slow seam: it runs on a worker thread.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("delete", "remove", "Remove", show=False),
    ]

    def __init__(
        self, thread: Thread, find_contacts: Callable[[str], list[tuple[str, str]]],
    ) -> None:
        super().__init__()
        self.thread = thread
        self.draft = ParticipantDraft(thread)
        self._find_contacts = find_contacts
        self._contacts = ConversationState(select_first=False)
        self._suggestions: list[tuple[str, str]] = []
        self._search_runner = TextualTaskRunner(self, group="group-members-search")
        self._search_timer = TextualTimer(self, self._search_contacts)

    def compose(self) -> ComposeResult:
        title = (
            _("Group membership may have changed") if self.thread.roster_changed
            else _("Who is in {group}?").format(group=self.thread.name)
        )
        with Vertical(id="roster-changed-dialog", classes="dialog"):
            yield Static(Text(terminal_text(title)), classes="dialog-title")
            yield Static(
                Text(terminal_text(_group_members_copy(self.thread))), classes="dialog-copy",
            )
            yield OptionList(id="roster-members")
            yield Static("", id="roster-hint", classes="dialog-copy")
            yield Input(
                placeholder=_("Add a contact, phone number, or email"), id="roster-add",
                max_length=256,
            )
            yield OptionList(id="roster-suggestions")
            yield Static(
                _("This changes only BlueFerry, not the group on your iPhone."),
                classes="dialog-copy",
            )
            with Horizontal(classes="dialog-actions"):
                yield Button(_("Cancel"), id="roster-cancel")
                yield Button(_("Remove"), id="roster-remove")
                yield Button(_("Save participants"), variant="primary", id="roster-save")

    def on_mount(self) -> None:
        self._render_members()
        self._render_suggestions()
        self.query_one("#roster-add", Input).focus()

    def _render_members(self) -> None:
        members = self.query_one("#roster-members", OptionList)
        members.clear_options()
        for name, address in self.draft.entries:
            label = Text(_one_line(name or address))
            if name:
                label.append(f"  {_one_line(address)}", style="dim")
            members.add_option(Option(label))
        hint = self.draft.hint
        self.query_one("#roster-hint", Static).update(Text(_one_line(hint)))
        self.query_one("#roster-hint", Static).display = bool(hint)
        self.query_one("#roster-remove", Button).disabled = not self.draft.entries
        self.query_one("#roster-save", Button).disabled = not self.draft.can_save

    def _render_suggestions(self) -> None:
        options = self.query_one("#roster-suggestions", OptionList)
        self._suggestions = self.draft.suggestions(self._contacts.contact_results)
        options.clear_options()
        for name, address in self._suggestions:
            label = Text(_one_line(name))
            label.append(f"  {_one_line(address)}", style="dim")
            options.add_option(Option(label))
        options.display = bool(self._suggestions)

    @on(Input.Changed, "#roster-add")
    def add_changed(self) -> None:
        self._search_timer.stop()
        self._contacts.begin_contact_search("")
        self._render_suggestions()
        self._search_timer.start(_MEMBER_SEARCH_DELAY_MS)

    def _search_contacts(self) -> None:
        text = self.query_one("#roster-add", Input).value.strip()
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
            lambda: self._find_contacts(request.query), found, lambda _message: None,
        )

    def _added(self) -> None:
        field = self.query_one("#roster-add", Input)
        self._search_timer.stop()
        self._contacts.begin_contact_search("")
        with field.prevent(Input.Changed):
            field.value = ""
        self._render_members()
        self._render_suggestions()
        field.focus()

    @on(OptionList.OptionSelected, "#roster-suggestions")
    def suggestion_selected(self, event: OptionList.OptionSelected) -> None:
        if not 0 <= event.option_index < len(self._suggestions):
            return
        name, address = self._suggestions[event.option_index]
        if self.draft.add(address, name):
            self._added()

    @on(Input.Submitted, "#roster-add")
    def add_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        if self.draft.add(text):
            self._added()
        else:
            self.notify(_("Enter a phone number or email address"), severity="warning")

    @on(Button.Pressed, "#roster-remove")
    def remove_button(self) -> None:
        self.action_remove()

    def action_remove(self) -> None:
        members = self.query_one("#roster-members", OptionList)
        index = members.highlighted
        if index is None or not 0 <= index < len(self.draft.entries):
            return
        self.draft.remove(self.draft.entries[index][1])
        self._render_members()
        self._render_suggestions()

    @on(Button.Pressed, "#roster-cancel")
    def cancel_button(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#roster-save")
    def save_button(self) -> None:
        if not self.draft.can_save:
            self.notify(_("Add 2 to 20 participants"), severity="warning")
            return
        self.dismiss(tuple(self.draft.recipients))

    def action_cancel(self) -> None:
        self.dismiss(None)


class NewMessageScreen(ModalScreen[tuple[str, str] | None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, recipient: str = "") -> None:
        super().__init__()
        self.recipient = recipient

    def compose(self) -> ComposeResult:
        with Vertical(id="new-message-dialog", classes="dialog"):
            yield Static("New message", classes="dialog-title")
            yield Static("Phone number or email", classes="field-label")
            yield Input(
                value=self.recipient, placeholder="+1 555 123 4567", id="new-recipient",
            )
            yield Static("Message", classes="field-label")
            yield MessageComposer(
                placeholder="Write a message…",
                soft_wrap=True,
                show_line_numbers=False,
                id="new-body",
            )
            with Horizontal(classes="dialog-actions"):
                yield Button("Cancel", id="new-cancel")
                yield Button("Send message", variant="primary", id="new-send")

    def on_mount(self) -> None:
        if self.recipient:
            self.query_one("#new-body", TextArea).focus()
        else:
            self.query_one("#new-recipient", Input).focus()

    @on(Button.Pressed, "#new-cancel")
    def cancel_button(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#new-send")
    def send_button(self) -> None:
        self.action_submit()

    @on(MessageComposer.Submitted, "#new-body")
    def message_submitted(self) -> None:
        self.action_submit()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_submit(self) -> None:
        recipient = self.query_one("#new-recipient", Input).value.strip()
        body = self.query_one("#new-body", TextArea).text.strip()
        if not recipient or not body:
            self.notify("Add both a recipient and a message", severity="warning")
            return
        if len(body) > _MAX_INPUT:
            self.notify(f"Messages are limited to {_MAX_INPUT} characters", severity="error")
            return
        self.dismiss((recipient, body))


class HelpScreen(ModalScreen[None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,question_mark", "close", "Close", show=False),
    ]

    def __init__(
        self,
        *,
        calls_enabled: bool = False,
        media_control: bool = False,
        call_history: bool = False,
        phone_audio: bool = False,
    ) -> None:
        super().__init__()
        self.calls_enabled = calls_enabled
        self.phone_audio = phone_audio
        self.media_control = media_control
        self.call_history = call_history

    def compose(self) -> ComposeResult:
        # Opt-in features are listed only while they are switched on.
        calls_line = "[bold $text-accent]Phone calls[/]  c\n" if self.calls_enabled else ""
        # Likewise the sound switch, for backends that report the route.
        audio_line = "[bold $text-accent]iPhone sound here / on iPhone[/]  a\n" if (
            self.phone_audio
        ) else ""
        if self.call_history:
            calls_line += "[bold $text-accent]Recent calls · refresh from iPhone[/]  h · s\n"
        if self.media_control:
            calls_line += (
                "[bold $text-accent]iPhone play/pause · previous · next · volume down/up[/]"
                "  p \\[ ] - + (or =)\n"
            )
        help_text = Content.from_markup(
            "[bold $text-accent]Move[/]  ↑ ↓ or j k\n"
            "[bold $text-accent]Open / reply[/]  Enter\n"
            "[bold $text-accent]Send[/]  Enter\n"
            "[bold $text-accent]New line[/]  Shift+Enter\n"
            "[bold $text-accent]Search conversations[/]  /\n"
            "[bold $text-accent]Search messages, contacts and calls[/]  f\n"
            "[bold $text-accent]Contacts · call · message · copy[/]  C · c m y\n"
            "[bold $text-accent]New message[/]  n\n"
            "[bold $text-accent]Star conversation[/]  s\n"
            "[bold $text-accent]Delete conversation[/]  Delete\n"
            f"{calls_line}"
            "[bold $text-accent]Internet sharing[/]  t\n"
            "[bold $text-accent]Settings · diagnostics · restart service[/]  o\n"
            "[bold $text-accent]Plugins: on/off · settings · updates · remove · log[/]"
            "  o > Plugins: Space Enter u Delete g\n"
            "[bold $text-accent]Photos from a photo plugin[/]  Ctrl+P > Photos\n"
            "[bold $text-accent]Notification click rules[/]  l\n"
            "[bold $text-accent]iPhone overview (From Plugins, Send to…) · iPhone notifications[/]"
            "  Ctrl+P\n"
            "[bold $text-accent]Pin or unpin in iPhone notifications[/]  P\n"
            f"{audio_line}"
            "[bold $text-accent]Reconnect iPhone[/]  b\n"
            "[bold $text-accent]Automatic connection reset on/off[/]  B\n"
            "[bold $text-accent]Commands[/]  Ctrl+P\n"
            "[bold $text-accent]Refresh[/]  r\n"
            "[bold $text-accent]Back[/]  Esc\n"
            "[bold $text-accent]Quit[/]  q"
        )
        with Vertical(id="help-dialog", classes="dialog"):
            yield Static("Keyboard map", classes="dialog-title")
            yield Static(help_text, classes="dialog-copy")
            yield Button("Got it", variant="primary", id="help-close")

    @on(Button.Pressed, "#help-close")
    def close_button(self) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class TetherScreen(ModalScreen[None]):
    """Opt-in Bluetooth tethering, matching the Qt Internet Sharing section.

    Only the "Enable Bluetooth tethering" checkbox is shown until the user
    enables the feature; the connect switch and automatic tethering appear
    afterwards. Every backend call runs in a worker thread.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,t", "close", "Close", show=False),
    ]

    def __init__(self, client: _TetherClient) -> None:
        super().__init__()
        self.client = client
        self.status: TetherStatus | None = None
        self.unsupported = False
        self.pending = False

    def compose(self) -> ComposeResult:
        with Vertical(id="tether-dialog", classes="dialog"):
            yield Static("Internet sharing", classes="dialog-title")
            yield Static("Loading…", id="tether-unsupported", classes="dialog-copy")
            yield Checkbox("Enable Bluetooth tethering", id="tether-enable")
            yield Static(
                "While this is off, BlueFerry leaves Bluetooth network "
                "connections alone, including ones started elsewhere.",
                id="tether-explain",
            )
            with Horizontal(id="tether-connect-row"):
                yield Switch(id="tether-connect")
                yield Static("Share iPhone Internet", id="tether-connect-label")
            yield Checkbox(
                "Connect automatically when the iPhone is connected",
                id="tether-autoconnect",
            )
            yield Static("", id="tether-summary")
            yield Button("Close", id="tether-close")

    def on_mount(self) -> None:
        self._render_state()
        self.refresh_state()

    def refresh_state(self) -> None:
        self._request(lambda: self.client.tether_state(), command=False)

    def _request(self, call: Callable[[], TetherStatus], *, command: bool = True) -> None:
        if command:
            if self.pending:
                return
            self.pending = True
            self._render_state()
        self.run_worker(
            lambda: self._call(call, command),
            thread=True,
            group="tether",
            exit_on_error=False,
        )

    def _call(self, call: Callable[[], TetherStatus], command: bool) -> None:
        status: TetherStatus | None = None
        error = ""
        unsupported = False
        try:
            status = call()
        except TetherUnsupportedError:
            unsupported = True
        except BackendError as failure:
            error = _one_line(failure)
        self.app.call_from_thread(self._finished, status, error, unsupported, command)

    def _finished(
        self, status: TetherStatus | None, error: str, unsupported: bool, command: bool,
    ) -> None:
        if command:
            # A read (e.g. after TetherChanged) must not release the guard of
            # a command that is still in flight.
            self.pending = False
        self.unsupported = unsupported
        if status is not None:
            self.status = status
        self._render_state(error)

    def _render_state(self, error: str = "") -> None:
        status = self.status
        loaded = status is not None and not self.unsupported
        enabled = bool(status and status.enabled)
        busy = self.pending or bool(
            status and status.state in {"connecting", "disconnecting"}
        )
        note = self.query_one("#tether-unsupported", Static)
        note.update(
            "Bluetooth tethering is not offered by this backend."
            if self.unsupported else "Loading…"
        )
        note.display = not loaded
        checkbox = self.query_one("#tether-enable", Checkbox)
        checkbox.display = loaded
        checkbox.disabled = self.pending
        self.query_one("#tether-explain").display = loaded and not enabled
        row = self.query_one("#tether-connect-row")
        row.display = loaded and enabled
        switch = self.query_one("#tether-connect", Switch)
        switch.disabled = busy
        automatic = self.query_one("#tether-autoconnect", Checkbox)
        automatic.display = loaded and enabled
        automatic.disabled = self.pending
        summary = self.query_one("#tether-summary", Static)
        summary.display = loaded and (enabled or bool(error))
        text = status.summary() if status is not None and enabled else ""
        summary.update(Text(_one_line(error or text)))
        # Reflect the daemon's state, not the click. Programmatic updates must
        # not post Changed messages: one handled after a newer state arrived
        # would look like a user toggle.
        with self.prevent(Checkbox.Changed, Switch.Changed):
            checkbox.value = enabled
            switch.value = self._wants_connection()
            automatic.value = bool(status and status.autoconnect)

    def _wants_connection(self) -> bool:
        return bool(self.status and self.status.state in {"connecting", "connected"})

    @on(Checkbox.Changed, "#tether-enable")
    def enable_changed(self, event: Checkbox.Changed) -> None:
        if self.status is None or event.value == self.status.enabled:
            return
        enabled, autoconnect = event.value, self.status.autoconnect
        self._request(lambda: self.client.tether_configure(enabled, autoconnect))

    @on(Checkbox.Changed, "#tether-autoconnect")
    def autoconnect_changed(self, event: Checkbox.Changed) -> None:
        if self.status is None or event.value == self.status.autoconnect:
            return
        value = event.value
        self._request(lambda: self.client.tether_configure(True, value))

    @on(Switch.Changed, "#tether-connect")
    def connect_changed(self, event: Switch.Changed) -> None:
        if self.status is None or event.value == self._wants_connection():
            return
        if event.value:
            self._request(lambda: self.client.tether_connect())
        else:
            self._request(lambda: self.client.tether_disconnect())

    @on(Button.Pressed, "#tether-close")
    def close_button(self) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class BlueFerryApp(App[None]):
    TITLE = "BlueFerry"
    SUB_TITLE = "Messages over Bluetooth"
    CSS_PATH = Path(__file__).with_name("tui.tcss")
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit", "Quit"),
        Binding("n", "new_message", "New"),
        Binding("/", "focus_search", "Search"),
        Binding("r", "refresh", "Refresh"),
        Binding("question_mark", "help", "Help"),
        Binding("j,down", "next_thread", "Next", show=False),
        Binding("k,up", "previous_thread", "Previous", show=False),
        Binding("enter", "open_thread", "Open", show=False),
        Binding("s", "toggle_star", "Star"),
        Binding("delete", "delete_thread", "Delete"),
        Binding("c", "calls", "Calls", show=False),
        Binding("C", "contacts", "Contacts", show=False),
        Binding("f", "global_search", "Search everything", show=False),
        Binding("t", "tethering", "Tethering"),
        Binding("o", "options", "Settings"),
        Binding("l", "click_rules", "Click rules", show=False),
        Binding("a", "phone_audio", "Sound", show=False),
        Binding("b", "reconnect", "Reconnect iPhone", show=False),
        Binding("B", "toggle_auto_reset", "Automatic connection reset", show=False),
        Binding("h", "recent_calls", "Recent calls", show=False),
        Binding("p", "media('toggle')", "Play/Pause", show=False),
        Binding("left_square_bracket", "media('previous')", "Previous track", show=False),
        Binding("right_square_bracket", "media('next')", "Next track", show=False),
        Binding("minus", "volume('down')", "iPhone volume down", show=False),
        Binding("plus,equals_sign", "volume('up')", "iPhone volume up", show=False),
        Binding("escape", "return_to_list", "Back", show=False),
    ]

    def __init__(
        self,
        state: TuiState,
        *,
        monitor_factory: Callable[[], _Monitor | None] = _EventMonitor,
        restart: Callable[[], None] | None = None,
        doctor: Callable[[], DoctorReport] | None = None,
        phone_name: Callable[[], str] = load_phone_name,
        plugin_cards: Callable[[], Widget] | None = PluginCardsPanel,
        photos_plugin: Callable[[], bool] = photos_plugin_enabled,
    ) -> None:
        super().__init__()
        self.register_theme(BLUEFERRY_THEME)
        self.theme = BLUEFERRY_THEME.name
        self.state = state
        # Blocking; checked on a worker. The palette offers Photos only
        # while a photo plugin is enabled, as the other clients do.
        self._photos_plugin = photos_plugin
        self.has_photos_plugin = False
        # Builds the overview's "From Plugins" panel; None leaves it out.
        self._plugin_cards = plugin_cards
        # Blocking; read on a worker when the iPhone overview opens.
        self._phone_name_loader = phone_name
        self._phone_name = ""
        # Seams for tests; None keeps OptionsScreen's restart_backend.
        self._restart = restart
        self._doctor = doctor
        self._restart_state = RestartState()
        self._monitor_factory = monitor_factory
        self._monitor: _Monitor | None = None
        self._pending_open_handle: str | None = None
        self._sending = False
        self._drafts = ReplyDrafts()
        self._thread_items: dict[str, ConversationItem] = {}
        self._deleting = False
        self._announced_calls: set[str] = set()
        self.now_playing = phone_overview.now_playing(None)
        self.volume = volume_controls(None)
        self._now_playing_key: tuple[bool, bool] | None = None
        self._media_generation = 0
        self._media_loading = False
        self._media_again = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="masthead"):
            yield Static("●  BLUEFERRY", id="brand")
            yield Static("Starting…", id="connection-summary")
            yield Static("", id="release")
        with Horizontal(id="service-strip"):
            yield Static("MESSAGES  …", id="map-status", classes="status-pill")
            yield Static("CONTACTS  …", id="pbap-status", classes="status-pill")
            yield Static("NOTIFICATIONS  …", id="ancs-status", classes="status-pill")
            yield Static("STORAGE  …", id="storage-status", classes="status-pill")
        # Opt-in iPhone media control; hidden unless something can be shown.
        yield Static("", id="now-playing")
        with Horizontal(id="workspace"):
            with Vertical(id="sidebar"):
                with Horizontal(id="sidebar-heading"):
                    yield Static("Conversations", id="sidebar-title")
                    yield Button("+", id="new-message", tooltip="New message")
                yield Input(placeholder="Search conversations  /", id="thread-search")
                yield Static("", id="thread-list-empty")
                yield ListView(id="thread-list")
            with Vertical(id="conversation"):
                with Horizontal(id="conversation-heading"):
                    yield Button("<", id="back-to-list", tooltip="Back to conversations")
                    with Vertical(id="conversation-title-wrap"):
                        yield Static("Select a conversation", id="conversation-title")
                        yield Static("", id="conversation-subtitle")
                    yield Button(
                        "Participants",
                        id="edit-group-participants",
                        tooltip="Edit BlueFerry's local participant list",
                    )
                    yield Static("", id="conversation-badge")
                with VerticalScroll(id="message-timeline"):
                    yield Vertical(
                        Static("Choose a conversation to start", id="empty-conversation"),
                        id="message-rows",
                    )
                with Vertical(id="composer-wrap"):
                    yield MessageComposer(
                        placeholder="Write a reply…",
                        soft_wrap=True,
                        show_line_numbers=False,
                        id="composer",
                    )
                    with Horizontal(id="composer-meta"):
                        yield Static("Enter sends · Shift+Enter newline", id="send-hint")
                        yield Static(f"0 / {_MAX_INPUT}", id="character-count")
                        yield Button("Send  ↵", variant="primary", id="send-reply")
        yield Static("Ready", id="notice-bar")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        try:
            self._monitor = self._monitor_factory()
        except Exception:
            self._monitor = None
        self.set_interval(_SIGNAL_PUMP_SECONDS, self._pump_events)
        self.set_interval(_REFRESH_SECONDS, self._load_data)
        self._update_responsive(self.size.width)
        self._load_data()
        self._check_photos_plugin()

    @work(thread=True, exclusive=True, group="photos-plugin", exit_on_error=False)
    def _check_photos_plugin(self) -> None:
        try:
            found = bool(self._photos_plugin())
        except Exception:  # an unreadable manifest or settings file
            found = False
        self.call_from_thread(setattr, self, "has_photos_plugin", found)

    def on_app_focus(self) -> None:
        self.call_later(self._maybe_mark_selected_read)

    def on_screen_resume(self) -> None:
        self.call_later(self._maybe_mark_selected_read)

    def on_unmount(self) -> None:
        if self._monitor is not None:
            self._monitor.close()
        # A diagnostics run still going would hold up interpreter exit
        # until its timeout.
        for screen in self.screen_stack:
            if isinstance(screen, DoctorScreen):
                screen.cancel()

    def on_resize(self, event: events.Resize) -> None:
        self._update_responsive(event.size.width)

    def _update_responsive(self, width: int) -> None:
        workspace = self.query_one("#workspace", Horizontal)
        workspace.set_class(width < _NARROW_WIDTH, "narrow")
        if width >= _NARROW_WIDTH:
            workspace.remove_class("chat-open")

    def _pump_events(self) -> None:
        if self._monitor is None:
            return
        invalidated, handle = self._monitor.pump()
        take_calls = getattr(self._monitor, "take_calls_changed", None)
        if take_calls is not None and take_calls():
            self._calls_changed()
        take_tether = getattr(self._monitor, "take_tether_changed", None)
        if take_tether is not None and take_tether() and isinstance(self.screen, TetherScreen):
            self.screen.refresh_state()
        take_media = getattr(self._monitor, "take_now_playing_changed", None)
        if take_media is not None and take_media():
            self._load_now_playing()
        take_history = getattr(self._monitor, "take_history_changed", None)
        history_changed = take_history is not None and take_history()
        take_call_history = getattr(self._monitor, "take_call_history_changed", None)
        call_history_changed = take_call_history is not None and take_call_history()
        if call_history_changed and isinstance(self.screen, RecentCallsScreen):
            self.screen.refresh_calls()
        if history_changed or call_history_changed:
            # A shown search answer may name a deleted message or call.
            for screen in self.screen_stack:
                if isinstance(screen, SearchScreen):
                    screen.data_changed()
        take_notifications = getattr(self._monitor, "take_notifications_changed", None)
        if take_notifications is not None and take_notifications():
            for screen in self.screen_stack:
                if isinstance(screen, NotificationsScreen):
                    screen.invalidated()
        take_apps = getattr(self._monitor, "take_notification_apps_changed", None)
        if take_apps is not None and take_apps():
            for screen in self.screen_stack:
                if isinstance(screen, NotificationsScreen | OptionsScreen):
                    screen.apps_changed()
        if handle:
            self._pending_open_handle = handle
            if self.state.select_message(handle):
                self._pending_open_handle = None
                self.call_later(self._show_selected_from_notification)
            else:
                invalidated = True
        if invalidated:
            self._load_data()

    def _calls_changed(self) -> None:
        if not self.state.status.calls_enabled or isinstance(self.screen, CallsScreen):
            return
        self._check_ringing_calls()

    @work(thread=True, exclusive=True, group="calls-check", exit_on_error=False)
    def _check_ringing_calls(self) -> None:
        try:
            snapshot = self.state.client.calls()
        except BackendError:
            return
        ringing = {call.call_id for call in snapshot.calls if call.ringing}
        self.call_from_thread(self._announce_ringing_calls, ringing)

    def _announce_ringing_calls(self, ringing: set[str]) -> None:
        new = ringing - self._announced_calls
        self._announced_calls = ringing
        if new and not isinstance(self.screen, CallsScreen):
            self.notify("Incoming call · press c", severity="warning", timeout=20)

    async def _show_selected_from_notification(self) -> None:
        await self._populate_threads()
        self.query_one("#workspace").add_class("chat-open")
        await self._render_conversation()
        self._update_notice()
        self._maybe_mark_selected_read()

    @work(thread=True, exclusive=True, group="refresh", exit_on_error=False)
    def _load_data(self) -> None:
        snapshot = self.state.fetch_snapshot()
        try:
            self.call_from_thread(self._schedule_snapshot, snapshot)
        except Exception as error:
            self.state.error = f"Could not update terminal view: {_one_line(error)}"
            self.call_from_thread(self._update_notice)

    def _schedule_snapshot(self, snapshot: ConversationSnapshot) -> None:
        self.run_worker(
            self._apply_snapshot(snapshot),
            name="render-snapshot",
            group="render",
            exclusive=True,
        )

    async def _apply_snapshot(self, snapshot: ConversationSnapshot) -> None:
        previous_status = self.state.status
        previous_threads = tuple(self.state.threads)
        previous_selection = self.state.selected_key
        previous_error = self.state.error
        self.state.apply_snapshot(snapshot)
        if self._pending_open_handle and self.state.select_message(self._pending_open_handle):
            self._pending_open_handle = None
            self.query_one("#workspace").add_class("chat-open")
        threads_changed = tuple(self.state.threads) != previous_threads
        selection_changed = self.state.selected_key != previous_selection
        updates = (
            read_status_updates(previous_threads, self.state.threads) if threads_changed else None
        )
        if updates is not None and not selection_changed:
            for thread in updates.values():
                item = self._thread_items.get(thread.key)
                if item is not None:
                    item.update_read_status(thread, self._drafts.has(thread.key))
            if self.state.selected is not None:
                unread = self.state.selected.unread_count
                badge = self.query_one("#conversation-badge", Static)
                badge.display = bool(unread)
                badge.update(Text(f"{unread} unread"))
        elif threads_changed or selection_changed:
            await self._populate_threads()
            await self._render_conversation()
        if self.state.status != previous_status:
            self._update_status()
            self._update_notice()
            values = self.state.status.to_dict()
            for screen in self.screen_stack:
                # An Options screen not mounted yet loads the status itself;
                # the phone screens keep it and show it once mounted.
                if isinstance(screen, OptionsScreen):
                    if screen.is_mounted:
                        screen.status_changed(self.state.status)
                elif isinstance(screen, (
                    PhoneOverviewScreen, CallsScreen, RecentCallsScreen, NotificationsScreen,
                    ContactsScreen, SearchScreen,
                )):
                    screen.status_changed(values)
        elif self.state.error != previous_error:
            self._update_notice()
        if threads_changed:
            self._warn_about_roster_changes()
        self._maybe_mark_selected_read()

    def _warn_about_roster_changes(self) -> None:
        thread = self.state.next_roster_warning()
        if thread is not None:
            self._open_roster_editor(thread)

    def _open_roster_editor(self, thread: Thread, then_send: str = "") -> None:
        """Ask who is in a group; ``then_send`` is the reply to continue."""
        self.push_screen(
            GroupMembersScreen(thread, self.state.client.find_contacts),
            lambda recipients, key=thread.key: self._roster_review_ready(
                key, recipients, then_send,
            ),
        )

    def _roster_review_ready(
        self, thread_key: str, recipients: tuple[str, ...] | None, then_send: str = "",
    ) -> None:
        if recipients is None:
            return
        self.state.notice = "Saving group participants…"
        self._update_notice()
        self._save_group_participants_worker(thread_key, list(recipients), then_send)

    def _filtered_threads(self) -> list[Thread]:
        query = self.query_one("#thread-search", Input).value.strip().casefold()
        if not query:
            return self.state.threads
        selected: list[Thread] = []
        for thread in self.state.threads:
            preview = thread.messages[-1].body if thread.messages else ""
            addresses = []
            for key in thread.extra.get("aliases", []):
                kind, _, address = str(key).removeprefix("address:").partition(":")
                addresses.append(f"+{address}" if kind == "phone" else address)
            haystack = " ".join((thread.name, *thread.recipients, *addresses, preview)).casefold()
            if query in haystack:
                selected.append(thread)
        return selected

    async def _populate_threads(self) -> None:
        if not self.is_running:
            return
        try:
            thread_list = self.query_one("#thread-list", ListView)
        except NoMatches:
            return
        visible = self._filtered_threads()
        empty = self.query_one("#thread-list-empty", Static)
        empty.display = not visible
        if not visible:
            empty.update(
                "No matches. Try another name or number."
                if self.query_one("#thread-search", Input).value.strip()
                else "No conversations yet. Press n to write a message."
            )
        await thread_list.clear()
        self._thread_items = {thread.key: ConversationItem(thread) for thread in visible}
        if visible:
            for key, item in self._thread_items.items():
                if self._drafts.has(key):
                    item.set_draft(True)
            await thread_list.extend(self._thread_items.values())
            selected_index = next(
                (
                    index
                    for index, thread in enumerate(visible)
                    if thread.key == self.state.selected_key
                ),
                0,
            )
            thread_list.index = selected_index

    async def _render_conversation(self) -> None:
        if not self.is_running:
            return
        thread = self.state.selected
        try:
            timeline = self.query_one("#message-timeline", VerticalScroll)
            rows = timeline.query_one("#message-rows", Vertical)
            composer = self.query_one("#composer", TextArea)
            send_button = self.query_one("#send-reply", Button)
            roster_button = self.query_one("#edit-group-participants", Button)
            title_view = self.query_one("#conversation-title", Static)
            subtitle_view = self.query_one("#conversation-subtitle", Static)
            badge_view = self.query_one("#conversation-badge", Static)
        except NoMatches:
            return
        key = thread.key if thread else ""
        position = timeline.scroll_y
        old = self._drafts.active
        follow = key != old or timeline.max_scroll_y - position <= 1
        if key != old:
            restored = self._drafts.switch(key, composer.text)
            if restored or composer.text:
                composer.load_text(restored)
                composer.move_cursor(composer.document.end)
            for changed in (old, key):
                if changed in self._thread_items:
                    self._thread_items[changed].set_draft(self._drafts.has(changed))
        self._drafts.retain(self.state.threads)
        # Wrapped rows can grow over several layouts. Follow them until the
        # reader scrolls up, even if the first layout has no scroll range.
        timeline.anchor(follow)
        await rows.remove_children()
        if thread is None:
            title_view.update("Select a conversation")
            subtitle_view.update("")
            badge_view.display = False
            badge_view.update("")
            hint = (
                "Choose a conversation to read and reply." if self.state.threads
                else "Press n to start a conversation."
            )
            await rows.mount(Static(hint, id="empty-conversation"))
            composer.disabled = True
            send_button.disabled = True
            roster_button.display = False
            return

        title = thread.name + ("  ·  Group" if thread.is_group else "")
        recipients = ", ".join(thread.recipients)
        title_view.update(Text(_one_line(title)))
        subtitle_view.update(Text(_one_line(
            recipients if thread.is_group else f"Reply to: {recipients}"
        )))
        unread = thread.unread_count
        badge_view.display = bool(unread)
        badge_view.update(Text(f"{unread} unread"))
        roster_button.display = bool(
            thread.group_origin in _EDITABLE_GROUP_ORIGINS
            or thread.key.startswith("group:named:")
        )

        widgets: list[Static | MessageRow] = []
        if thread.extra.get("messages_truncated"):
            widgets.append(Static(
                "Showing recent messages. Older messages remain in local history."
            ))
        for message, day, clock in thread.timeline():
            if day:
                widgets.append(Static(Text(day, justify="center"), classes="date-separator"))
            widgets.append(MessageRow(message, thread.name, clock))
        if widgets:
            await rows.mount(*widgets)
        else:
            await rows.mount(Static("No messages yet", id="empty-conversation"))
        composer.disabled = self._sending or not thread.can_compose
        composer.placeholder = (
            "Write a reply…" if thread.can_compose else "This conversation is read-only"
        )
        send_button.disabled = composer.disabled

        def restore_position() -> None:
            if key == self._drafts.active:
                timeline.scroll_to(y=position, animate=False, immediate=True)

        if not follow:
            self.call_after_refresh(restore_position)

    def _update_status(self) -> None:
        if not self.is_running:
            return
        status = self.state.status
        if status.map and status.extra.get("mns_connected") is False:
            summary, summary_class = "Ready to send  ·  Waiting for incoming messages", "warn"
        elif status.map:
            summary, summary_class = "iPhone connected", "ok"
        elif status.initializing:
            summary, summary_class = "Connecting to iPhone…", "warn"
        else:
            summary, summary_class = "iPhone offline", "bad"
        # Optional HFP phone status (battery/signal) when oFono provides it.
        extras = [
            f"{label} {value}"
            for label, value in phone_status_fields(status, include_network=False)
        ]
        values = status.to_dict()
        audio = phone_audio(values)
        if audio["available"]:
            extras.append("sound here" if audio["on_pc"] else "sound on iPhone")
        sync = av_sync(values, terse=True)
        if sync:
            extras.append(sync)
        if extras:
            summary = "  ·  ".join([summary, *extras])
        connection = self.query_one("#connection-summary", Static)
        connection.update(Text(_one_line(summary)))
        connection.set_classes(summary_class)
        self.query_one("#release", Static).update(
            Text(_one_line(f"backend {status.backend_release}"))
        )
        self._set_pill("#map-status", "MESSAGES", status.map)
        self._set_pill("#pbap-status", "CONTACTS", status.pbap)
        self._set_pill("#ancs-status", "NOTIFICATIONS", status.ancs)
        storage_ok = status.storage_state in {"ready", "unlocked", "plaintext"}
        self.query_one("#service-strip").display = not (
            status.map and status.pbap and status.ancs
            and status.storage_state in {"ready", "unlocked"}
        )
        storage = self.query_one("#storage-status", Static)
        storage.update(Text(_one_line(f"STORAGE  {status.storage_state.upper()}")))
        storage.set_classes(f"status-pill {'ok' if storage_ok else 'warn'}")
        # NowPlayingChanged covers track and player changes. Fetch here only
        # when there is nothing to have signalled yet: the first status, the
        # media opt-in switching, or the daemon coming (back) up.
        media_key = (status.daemon, phone_overview.media_control_enabled(status.to_dict()))
        if media_key != self._now_playing_key:
            self._now_playing_key = media_key
            self._load_now_playing()
        if isinstance(self.screen, RecentCallsScreen) and (
            not status.daemon or not phone_overview.call_history_enabled(status.to_dict())
        ):
            self.screen.dismiss(None)

    def _set_pill(self, selector: str, label: str, active: bool) -> None:
        pill = self.query_one(selector, Static)
        pill.update(f"{label}  {'ON' if active else 'OFF'}")
        pill.set_classes(f"status-pill {'ok' if active else 'bad'}")

    def _update_notice(self) -> None:
        if not self.is_running:
            return
        try:
            notice = self.query_one("#notice-bar", Static)
        except NoMatches:
            return
        values = self.state.status.to_dict()
        recovery = reconnect_view(values)
        notice.display = True
        if self.state.error:
            # Backend errors may quote phone or contact text: never markup.
            notice.update(Text(_one_line(f"!  {self.state.error}")))
            notice.set_classes("error")
        elif self.state.notice:
            notice.update(Text(_one_line(f"✓  {self.state.notice}")))
            notice.set_classes("success")
        elif recovery.attention:
            hint = recovery.hint
            if recovery.offered and values.get("bluez_unresponsive") is not True:
                hint += "  ·  b Reconnect"
            notice.update(Text(_one_line(hint)))
            notice.set_classes("warn")
        elif self.state.status.extra.get("le_bond_suspect") is True:
            notice.update(
                "!  iPhone notifications keep failing to connect; the "
                "Bluetooth pairing may be outdated. Forget this computer on "
                "the iPhone, remove the iPhone here, and pair again. "
                "Details: blueferry doctor"
            )
            notice.set_classes("warn")
        elif (
            config.ANCS_ENABLED
            and self.state.status.map
            and self.state.status.pbap
            and not self.state.status.ancs
        ):
            limited = self.state.status.ancs_limited_controller
            notice.update(Text(_one_line(
                ancs_unavailable_detail(
                    status=values,
                    limited=limited,
                    vendor=self.state.status.controller_vendor,
                )
            )))
            notice.set_classes("success" if limited else "warn")
        else:
            notice.display = False
            notice.set_classes("")

    def _maybe_mark_selected_read(self) -> None:
        if not self.app_focus or isinstance(self.screen, ModalScreen):
            return
        workspace = self.query_one("#workspace")
        if workspace.has_class("narrow") and not workspace.has_class("chat-open"):
            return
        thread = self.state.selected
        if thread is None or not thread.unread:
            return
        self._mark_thread_read(thread.key)

    @work(thread=True, exit_on_error=False)
    def _mark_thread_read(self, thread_key: str) -> None:
        try:
            self.state.client.mark_thread_read(thread_key)
        except BackendError:
            return

    @on(ListView.Highlighted, "#thread-list")
    async def thread_highlighted(self, event: ListView.Highlighted) -> None:
        if not isinstance(event.item, ConversationItem):
            return
        self.state.selected_key = event.item.thread_key
        self.state.notice = ""
        await self._render_conversation()
        self._update_notice()
        self._maybe_mark_selected_read()

    @on(ListView.Selected, "#thread-list")
    def thread_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, ConversationItem):
            self.state.selected_key = event.item.thread_key
        self.action_open_thread()
        self._maybe_mark_selected_read()

    @on(Input.Changed, "#thread-search")
    async def search_changed(self) -> None:
        await self._populate_threads()

    @on(TextArea.Changed, "#composer")
    def composer_changed(self, event: TextArea.Changed) -> None:
        length = len(event.text_area.text)
        try:
            counter = self.query_one("#character-count", Static)
        except NoMatches:
            # A queued edit can arrive after the conversation has unmounted.
            return
        counter.update(f"{length} / {_MAX_INPUT}")
        counter.set_class(length > _MAX_INPUT, "over-limit")

    @on(MessageComposer.Submitted, "#composer")
    def composer_submitted(self) -> None:
        self.action_send_reply()

    @on(Button.Pressed, "#new-message")
    def new_message_button(self) -> None:
        self.action_new_message()

    @on(Button.Pressed, "#back-to-list")
    def back_button(self) -> None:
        self.action_return_to_list()

    @on(Button.Pressed, "#edit-group-participants")
    def edit_group_participants_button(self) -> None:
        thread = self.state.selected
        if thread is not None:
            self._open_roster_editor(thread)

    @on(Button.Pressed, "#send-reply")
    def send_button(self) -> None:
        self.action_send_reply()

    def action_refresh(self) -> None:
        self.state.notice = "Refreshing…"
        self._update_notice()
        self._load_data()

    def action_next_thread(self) -> None:
        thread_list = self.query_one("#thread-list", ListView)
        if thread_list.index is not None and thread_list.children:
            thread_list.index = min(thread_list.index + 1, len(thread_list.children) - 1)
        thread_list.focus()

    def action_previous_thread(self) -> None:
        thread_list = self.query_one("#thread-list", ListView)
        if thread_list.index is not None:
            thread_list.index = max(thread_list.index - 1, 0)
        thread_list.focus()

    def action_open_thread(self) -> None:
        if self.state.selected is None:
            return
        workspace = self.query_one("#workspace")
        if workspace.has_class("narrow") and not workspace.has_class("chat-open"):
            # The hidden timeline had no viewport when its rows were mounted.
            timeline = self.query_one("#message-timeline", VerticalScroll)
            timeline.anchor()
        workspace.add_class("chat-open")
        composer = self.query_one("#composer", TextArea)
        if not composer.disabled:
            composer.focus()
        self._maybe_mark_selected_read()

    def action_focus_search(self) -> None:
        self.query_one("#workspace").remove_class("chat-open")
        self.query_one("#thread-search", Input).focus()

    def action_return_to_list(self) -> None:
        workspace = self.query_one("#workspace")
        if workspace.has_class("chat-open"):
            workspace.remove_class("chat-open")
        self.query_one("#thread-list", ListView).focus()

    def action_help(self) -> None:
        status = self.state.status
        values = status.to_dict()
        self.push_screen(HelpScreen(
            calls_enabled=bool(status.calls_enabled),
            media_control=phone_overview.media_control_enabled(values),
            call_history=phone_overview.call_history_enabled(values),
            phone_audio="phone_audio_route" in status.extra,
        ))

    def action_options(self, category: str = "phone") -> None:
        # The guard keeps typing "o" in search or the composer from opening
        # Options; the command palette opens it whatever has the focus.
        if isinstance(self.focused, Input | TextArea):
            return
        self._push_options(category)

    def _push_options(self, category: str) -> None:
        if isinstance(self.screen, OptionsScreen):
            return
        self.push_screen(OptionsScreen(
            self.state.client, category=category, restart=self._restart,
            doctor=self._doctor, restart_state=self._restart_state,
        ), self._options_closed)

    def _options_closed(self, _result: None) -> None:
        self._check_photos_plugin()  # Settings > Plugins may have changed it

    def action_diagnostics(self) -> None:
        if not isinstance(self.screen, DoctorScreen):
            self.push_screen(DoctorScreen(self._doctor))

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        # The settings live in the Settings screen (o); the palette (Ctrl+P) jumps
        # straight to a category, so no new single-letter keys are needed.
        for category in categories():
            yield SystemCommand(
                _("Settings: {category}").format(category=category.title),
                _("Open the {category} settings").format(category=category.title),
                partial(self._open_options_from_palette, category.key),
            )
        yield SystemCommand(
            _("iPhone Overview"),
            _("The iPhone's connection, battery, signal, network and which features are off"),
            self.action_phone_overview,
        )
        yield SystemCommand(
            _("iPhone Notifications"),
            _("Recent iPhone app notifications (shown only while open)"),
            self.action_notifications,
        )
        yield SystemCommand(
            _("Search Everything"),
            _("Search messages, contacts and calls (f)"),
            self._open_global_search,
        )
        yield SystemCommand(
            _("Contacts"),
            _("Browse the iPhone's contacts, then call or message one (C)"),
            self._open_contacts,
        )
        yield SystemCommand(
            _("Phone Calls"), _("Dial, answer, hold, mute (m) and hang up (c)"), self._open_calls,
        )
        yield SystemCommand(
            _("Recent Calls"), _("The iPhone's recent calls (h)"), self._open_recent_calls,
        )
        if self.has_photos_plugin:
            yield SystemCommand(
                _("Photos"),
                _("The newest photos of a photo plugin; Enter opens one in the image viewer"),
                self._open_photos,
            )
        yield SystemCommand(
            _("Run Diagnostics"),
            _("Check Bluetooth, BlueZ OBEX, the iPhone and notifications (blueferry doctor)"),
            self.action_diagnostics,
        )

    def _open_photos(self) -> None:
        if not isinstance(self.screen, PhotosScreen):
            self.push_screen(PhotosScreen())

    def _open_options_from_palette(self, category: str) -> None:
        if isinstance(self.screen, OptionsScreen):
            self.screen.query_one("#options-tabs", TabbedContent).active = f"options-{category}"
            return
        self._push_options(category)

    def action_tethering(self) -> None:
        focused = self.focused
        if isinstance(focused, Input | TextArea) or isinstance(self.screen, ModalScreen):
            return
        self.push_screen(TetherScreen(self.state.client))

    def action_new_message(self) -> None:
        self.push_screen(NewMessageScreen(), self._new_message_ready)

    def action_calls(self) -> None:
        if isinstance(self.focused, Input | TextArea):
            return
        self._open_calls()

    def _open_calls(self, number: str = "") -> None:
        if isinstance(self.screen, CallsScreen):
            return
        values = self.state.status.to_dict()
        if not self.state.status.calls_enabled:
            hint = phone_link_view.calls_hint(values, "disabled")
            self.notify(terminal_text(hint), severity="warning", markup=False)
            return
        # A number (call back) goes straight to the confirmation, as in the
        # Qt and GTK clients.
        self.push_screen(CallsScreen(self.state.client, status=values, number=number))

    def action_phone_overview(self) -> None:
        if isinstance(self.screen, PhoneOverviewScreen):
            return
        screen = PhoneOverviewScreen(
            self.state.status.to_dict(), self.now_playing, self._phone_name,
            load_name=None if self._phone_name else self._phone_name_loader,
            on_name=self._remember_phone_name,
            volume=self.volume,
            send_media=self._overview_media,
            plugin_cards=self._plugin_cards,
        )
        self.push_screen(screen, self._overview_closed)

    def _remember_phone_name(self, name: str) -> None:
        """On the UI thread: keep the name for the next overview."""
        self._phone_name = name

    def _overview_closed(self, choice: str | None) -> None:
        if choice == "notifications":
            self.action_notifications()
        elif choice == "recent_calls":
            self._open_recent_calls()
        elif choice == "calls":
            self._open_calls()
        elif choice == "options":
            self._push_options("phone")

    def action_notifications(self) -> None:
        if isinstance(self.screen, NotificationsScreen):
            return
        self.push_screen(
            NotificationsScreen(self.state.client, status=self.state.status.to_dict()),
            self._notifications_closed,
        )

    def _notifications_closed(self, choice: str | None) -> None:
        if choice == "options":
            self._push_options("notifications")

    def action_click_rules(self) -> None:
        focused = self.focused
        if isinstance(focused, Input | TextArea) or isinstance(
            self.screen, NotificationRulesScreen,
        ):
            return
        status = self.state.status
        # Older, not yet restarted backends lack the methods and the key.
        if status.extra.get(REVISION_KEY) is None:
            self.notify(
                "The running backend does not support notification click rules; "
                "restart it after upgrading",
                severity="warning",
            )
            return
        self.push_screen(NotificationRulesScreen(
            self.state.client, policy_all=status.notification_policy == "all",
        ))

    def action_phone_audio(self) -> None:
        if isinstance(self.focused, Input | TextArea) or isinstance(self.screen, ModalScreen):
            return
        # to_dict(): phone_audio_playing is a typed field, not in .extra.
        audio = phone_audio(self.state.status.to_dict())
        if not audio["available"]:
            self.notify(terminal_text(audio["hint"]), severity="warning", markup=False)
            return
        self._phone_audio_worker("phone" if audio["on_pc"] else "pc")

    @work(thread=True, exclusive=True, group="phone-audio", exit_on_error=False)
    def _phone_audio_worker(self, route: str) -> None:
        try:
            self.state.client.set_phone_audio_route(route)
        except BackendError as error:
            self.call_from_thread(
                self.notify, terminal_text(error).replace("\n", " "),
                severity="error", markup=False,
            )
            return
        done = "iPhone sound on this computer" if route == "pc" else "iPhone sound on the iPhone"
        self.call_from_thread(self.notify, done, markup=False)
        self.call_from_thread(self.action_refresh)

    def action_reconnect(self) -> None:
        if isinstance(self.focused, Input | TextArea):
            return
        view = reconnect_view(self.state.status.to_dict())
        if not view.offered or self.state.status.extra.get("bluez_unresponsive") is True:
            self.notify(view.hint, severity="information", markup=False)
            return
        self._reconnect()

    @work(thread=True, group="reconnect", exclusive=True, exit_on_error=False)
    def _reconnect(self) -> None:
        try:
            result = self.state.client.reconnect_phone()
        except BackendError as error:
            self.call_from_thread(
                self.notify, terminal_text(error), severity="error", markup=False,
            )
            return
        failed = result in (
            "unreachable", "bluez-kernel", "bluez-unresponsive", "call-active",
        )
        self.call_from_thread(
            self.notify, result_text(result),
            severity="error" if failed else "information", markup=False,
        )
        self.call_from_thread(self.action_refresh)

    def action_toggle_auto_reset(self) -> None:
        if isinstance(self.focused, Input | TextArea):
            return
        current = self.state.status.to_dict().get("profile_reset_auto")
        if not isinstance(current, bool):
            self.notify(UNSUPPORTED_AUTO_RESET_TEXT, severity="warning", markup=False)
            return
        self._set_auto_reset(not current)

    @work(thread=True, group="auto-reset", exclusive=True, exit_on_error=False)
    def _set_auto_reset(self, enabled: bool) -> None:
        try:
            selected = self.state.client.set_auto_profile_reset(enabled)
        except BackendError as error:
            self.call_from_thread(
                self.notify, terminal_text(error), severity="error", markup=False,
            )
            return
        self.call_from_thread(
            self.notify, auto_reset_text(selected), severity="information", markup=False,
        )
        self.call_from_thread(self.action_refresh)

    def _load_now_playing(self) -> None:
        self._media_generation += 1
        status = self.state.status
        if not status.daemon or not phone_overview.media_control_enabled(status.to_dict()):
            self._media_again = False
            self._show_now_playing(phone_overview.now_playing(None), volume_controls(None))
            return
        if self._media_loading:
            self._media_again = True
            return
        self._media_loading = True
        self._fetch_now_playing(self._media_generation)

    @work(thread=True, group="now-playing", exit_on_error=False)
    def _fetch_now_playing(self, generation: int) -> None:
        snapshot: dict = {}
        try:
            snapshot = self.state.client.now_playing()
        except BackendError:
            pass
        self.call_from_thread(
            self._media_loaded, phone_overview.now_playing(snapshot), generation,
            volume_controls(snapshot),
        )

    def _media_loaded(
        self, view: phone_overview.NowPlaying, generation: int,
        volume: dict[str, Any] | None = None,
    ) -> None:
        self._media_loading = False
        if generation == self._media_generation:
            self._show_now_playing(view, volume or volume_controls(None))
        if self._media_again:
            self._media_again = False
            self._load_now_playing()

    def _show_now_playing(
        self, view: phone_overview.NowPlaying, volume: dict[str, Any],
    ) -> None:
        self.now_playing = view
        self.volume = volume
        if not self.is_running:
            return
        try:
            line = self.query_one("#now-playing", Static)
        except NoMatches:
            return
        line.update(now_playing_text(view, volume))
        line.display = view.visible
        for screen in self.screen_stack:
            if isinstance(screen, PhoneOverviewScreen):
                screen.now_playing_changed(view, volume)

    def _media_unavailable(self) -> bool:
        """Say why media keys do nothing; True when media control is not shown."""
        if self.now_playing.visible:
            return False
        if not phone_overview.media_control_enabled(self.state.status.to_dict()):
            self.notify(
                "iPhone media control is off; enable it with 'blueferry media enable'",
                severity="warning",
            )
        else:
            self.notify("iPhone media control is not connected", severity="warning")
        return True

    def action_volume(self, direction: str) -> None:
        """One iPhone volume step (``-`` and ``+``); the phone has no absolute level."""
        if isinstance(self.focused, Input | TextArea) or self._media_unavailable():
            return
        volume = self.volume
        command = media_volume_view.volume_command(direction)
        if command is None:
            return
        side = "up" if command == media_volume_view.VOLUME_UP else "down"
        if volume.get(f"{side}_enabled") is not True:
            message = str(volume.get(f"{side}_tooltip") or "")
            self.notify(
                _one_line(message or "The iPhone player does not offer this right now"),
                severity="warning", markup=False,
            )
            return
        self._send_media_command(command)

    def _overview_media(self, command: str) -> None:
        """A media button in the iPhone overview."""
        if command in {media_volume_view.VOLUME_UP, media_volume_view.VOLUME_DOWN}:
            self.action_volume(command)
        else:
            self.action_media(command)

    def action_media(self, command: str) -> None:
        if isinstance(self.focused, Input | TextArea):
            return
        view = self.now_playing
        if self._media_unavailable():
            return
        if command not in view.commands:
            self.notify("The iPhone player does not offer this right now", severity="warning")
            return
        self._send_media_command(command)

    @work(thread=True, group="media-command", exit_on_error=False)
    def _send_media_command(self, command: str) -> None:
        try:
            self.state.client.send_media_command(command)
        except BackendError as error:
            message = _one_line(error)
            self.call_from_thread(
                lambda: self.notify(message, severity="error", markup=False)
            )

    def action_recent_calls(self) -> None:
        if isinstance(self.focused, Input | TextArea):
            return
        self._open_recent_calls()

    def _open_recent_calls(self, call_id: str = "") -> None:
        if isinstance(self.screen, RecentCallsScreen):
            return
        values = self.state.status.to_dict()
        if not phone_overview.call_history_enabled(values):
            hint = phone_overview.call_history_hint(values)
            self.notify(terminal_text(hint), severity="warning", markup=False)
            return
        self.push_screen(
            RecentCallsScreen(self.state.client, status=values, focus_call_id=call_id),
            self._recent_call_chosen,
        )

    def _recent_call_chosen(self, choice: RecentCallsResult | ContactsResult) -> None:
        if choice is None:
            return
        action, address = choice
        if action == "call":
            self._open_calls(address)
        elif action == "message":
            self.push_screen(NewMessageScreen(address), self._new_message_ready)

    def action_contacts(self) -> None:
        if isinstance(self.focused, Input | TextArea):
            return
        self._open_contacts()

    def _open_contacts(self, contact_id: str = "") -> None:
        if isinstance(self.screen, ContactsScreen):
            if contact_id:
                self.screen.open_card(contact_id)
            return
        values = self.state.status.to_dict()
        if not contacts_view.supported(values):
            self.notify(
                _("The running backend cannot show contact cards; restart it after upgrading"),
                severity="warning", markup=False,
            )
            return
        self.push_screen(
            ContactsScreen(self.state.client, status=values, open_id=contact_id),
            self._recent_call_chosen,
        )

    def action_global_search(self) -> None:
        if isinstance(self.focused, Input | TextArea):
            return
        self._open_global_search()

    def _open_global_search(self) -> None:
        if isinstance(self.screen, SearchScreen):
            return
        if not search_view.supported(self.state.status.to_dict()):
            self.notify(
                _("The running backend cannot search; restart it after upgrading"),
                severity="warning", markup=False,
            )
            return
        self.push_screen(
            SearchScreen(self.state.client, status=self.state.status.to_dict()),
            self._search_hit_chosen,
        )

    def _search_hit_chosen(self, target: SearchResult) -> None:
        """Open where a search hit lives (``search_view`` row targets)."""
        if target is None:
            return
        kind = target.get("kind")
        if kind == "contact":
            self._open_contacts(str(target.get("contact_id") or ""))
        elif kind == "call":
            self._open_recent_calls(str(target.get("call_id") or ""))
        elif kind in {"conversation", "message"}:
            self._open_conversation_hit(
                str(target.get("thread_key") or ""), str(target.get("handle") or ""),
            )

    def _open_conversation_hit(self, thread_key: str, handle: str) -> None:
        found = bool(handle) and self.state.select_message(handle)
        thread = None if found or not thread_key else self.state.thread(thread_key)
        if thread is not None:
            self.state.selected_key = thread.key
        elif not found:
            self.notify(
                _("This conversation is not in the list; refresh and try again."),
                severity="warning", markup=False,
            )
            return
        self.call_later(self._show_selected_from_notification)

    def action_toggle_star(self) -> None:
        focused = self.focused
        if isinstance(focused, Input | TextArea):
            return
        thread = self.state.selected
        if thread is None:
            return
        self._set_thread_starred(thread.key, not thread.starred)

    @work(thread=True, exit_on_error=False)
    def _set_thread_starred(self, thread_key: str, starred: bool) -> None:
        try:
            self.state.client.set_thread_starred(thread_key, starred)
        except BackendError:
            return

    def action_delete_thread(self) -> None:
        thread = self.state.selected
        if (
            thread is None
            or self._deleting
            or isinstance(self.screen, DeleteConversationScreen)
        ):
            return
        self.push_screen(
            DeleteConversationScreen(thread),
            lambda confirmed, key=thread.key: self._delete_thread_ready(
                confirmed, key
            ),
        )

    def _delete_thread_ready(self, confirmed: bool, thread_key: str) -> None:
        if not confirmed:
            return
        self._deleting = True
        self.state.notice = "Deleting conversation…"
        self._update_notice()
        self._delete_thread_worker(thread_key)

    def _new_message_ready(self, result: tuple[str, str] | None) -> None:
        if result is None:
            return
        recipient, body = result
        self._set_sending(True, "Sending new message…")
        self._send_new_worker(recipient, body)

    def action_send_reply(self) -> None:
        if self._sending:
            return
        thread = self.state.selected
        body = self.query_one("#composer", TextArea).text.strip()
        if thread is None or self._drafts.active != thread.key or not body:
            self.notify("Write a message first", severity="warning")
            return
        if len(body) > _MAX_INPUT:
            self.notify(f"Messages are limited to {_MAX_INPUT} characters", severity="error")
            return
        plan = self.state.plan_reply(body)
        if plan.disposition is ReplyDisposition.NEEDS_PARTICIPANTS:
            # The draft stays in the composer whether or not they save.
            self._open_roster_editor(thread, then_send=body)
            return
        if plan.disposition is ReplyDisposition.CONFIRM_GROUP:
            self.push_screen(
                GroupConfirmScreen(thread),
                lambda confirmed: self._group_reply_ready(
                    confirmed, thread.key, body, plan.expected_group_token
                ),
            )
            return
        if plan.disposition is ReplyDisposition.CONFIRM_SENDER:
            self.push_screen(
                SenderConfirmScreen(thread),
                lambda confirmed: self._group_reply_ready(
                    confirmed, thread.key, body, plan.expected_group_token,
                    cancelled="Reply cancelled",
                ),
            )
            return
        self._begin_reply(thread.key, body, False, plan.expected_group_token)

    def _group_reply_ready(
        self, confirmed: bool, thread_key: str, body: str, expected_group_token: str,
        *, cancelled: str = "Group reply cancelled",
    ) -> None:
        if confirmed:
            self._begin_reply(thread_key, body, True, expected_group_token)
        else:
            self.state.notice = cancelled
            self._update_notice()

    def _begin_reply(
        self, thread_key: str, body: str, confirm_group: bool, expected_group_token: str,
    ) -> None:
        self._set_sending(True, "Sending…")
        self._send_reply_worker(thread_key, body, confirm_group, expected_group_token)

    def _set_sending(self, sending: bool, notice: str = "") -> None:
        self._sending = sending
        self.state.notice = notice
        thread = self.state.selected
        disabled = sending or thread is None or not thread.can_compose
        self.query_one("#composer", TextArea).disabled = disabled
        self.query_one("#send-reply", Button).disabled = disabled
        self._update_notice()

    @work(thread=True, group="send", exit_on_error=False)
    def _send_reply_worker(
        self, thread_key: str, body: str, confirm_group: bool,
        expected_group_token: str,
    ) -> None:
        succeeded = self.state.send_reply(
            body,
            confirm_group=confirm_group,
            thread_key=thread_key,
            expected_group_token=expected_group_token,
        )
        self.call_from_thread(self._schedule_send_finished, succeeded, body, thread_key)

    @work(thread=True, group="send", exit_on_error=False)
    def _send_new_worker(self, recipient: str, body: str) -> None:
        succeeded = self.state.send_new(recipient, body)
        self.call_from_thread(self._schedule_send_finished, succeeded, "")

    @work(thread=True, group="roster", exclusive=True, exit_on_error=False)
    def _save_group_participants_worker(
        self, thread_key: str, recipients: list[str], then_send: str = "",
    ) -> None:
        succeeded = self.state.save_group_participants(thread_key, recipients)
        self.call_from_thread(
            self._schedule_roster_finished, thread_key, succeeded, then_send,
        )

    @work(thread=True, group="delete", exclusive=True, exit_on_error=False)
    def _delete_thread_worker(self, thread_key: str) -> None:
        succeeded = self.state.delete_thread(thread_key)
        self.call_from_thread(self._schedule_delete_finished, succeeded)

    def _schedule_delete_finished(self, succeeded: bool) -> None:
        self.run_worker(
            self._delete_finished(succeeded),
            name="render-delete-result",
            group="render",
            exclusive=True,
        )

    async def _delete_finished(self, succeeded: bool) -> None:
        self._deleting = False
        await self._populate_threads()
        await self._render_conversation()
        self._update_notice()
        if not succeeded:
            self.notify(
                _one_line(self.state.error or "Could not delete conversation"),
                severity="error", markup=False,
            )

    def _schedule_roster_finished(
        self, thread_key: str, succeeded: bool, then_send: str = "",
    ) -> None:
        self.run_worker(
            self._roster_finished(thread_key, succeeded, then_send),
            name="render-roster-result",
            group="render",
            exclusive=True,
        )

    async def _roster_finished(
        self, thread_key: str, succeeded: bool, then_send: str = "",
    ) -> None:
        await self._populate_threads()
        await self._render_conversation()
        self._update_notice()
        thread = self.state.selected
        if not succeeded:
            if thread is not None:
                self.notify(
                    _one_line(self.state.error or "Could not save group participants"),
                    severity="error", markup=False,
                )
                self._open_roster_editor(thread, then_send)
            return
        composer = self.query_one("#composer", TextArea)
        if (
            then_send and thread is not None and thread.reply_ready
            # Only the group and draft that asked; the user may have moved on.
            and thread.key == thread_key and composer.text.strip() == then_send
        ):
            # Continue the reply that asked for the members.
            self.action_send_reply()

    def _schedule_send_finished(self, succeeded: bool, sent_body: str, key: str = "") -> None:
        self.run_worker(
            self._send_finished(succeeded, sent_body, key),
            name="render-send-result",
            group="render",
            exclusive=True,
        )

    async def _send_finished(self, succeeded: bool, sent_body: str, key: str) -> None:
        self._sending = False
        composer = self.query_one("#composer", TextArea)
        if succeeded and sent_body and self._drafts.sent(key, sent_body, composer.text):
            composer.load_text("")
        await self._populate_threads()
        await self._render_conversation()
        self._update_status()
        self._update_notice()


def main() -> int:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("blueferry-tui requires an interactive terminal", file=sys.stderr)
        return 2
    try:
        ensure_backend_current()
    except (BackendLifecycleError, RuntimeError) as error:
        print(f"BlueFerry backend unavailable: {_one_line(error)}", file=sys.stderr)
        print("Run 'blueferry pair-setup' first if no phone is configured.", file=sys.stderr)
        return 2

    try:
        BlueFerryApp(TuiState(BackendClient())).run()
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError) as error:
        print(f"Could not initialize terminal UI: {_one_line(error)}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
