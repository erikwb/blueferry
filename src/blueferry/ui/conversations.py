"""Conversations page — SMS/iMessage threads, read history + send replies.

History, group correlation, and reply recipients come from the daemon.
Live signals tell this page when to refresh that backend-owned model.
"""

from __future__ import annotations

from gi.repository import Adw, Gdk, GLib, Graphene, Gtk, Pango

from blueferry.conversation_state import (
    ConversationSnapshot,
    ConversationState,
    ParticipantDraft,
    ReplyDisposition,
    ReplyDrafts,
    ReplyPlan,
    read_status_updates,
    same_except_read,
    thread_preview,
)
from blueferry.i18n import _
from blueferry.message_links import is_safe_web_url, linkify_message
from blueferry.models import BackendStatus, Thread, ThreadMessage
from blueferry.tel_links import known_contact_name
from blueferry.time_display import inbox_timestamp
from blueferry.ui.avatars import AvatarCache
from blueferry.ui.status_presenter import (
    le_bond_suspect,
    le_bond_suspect_message,
    map_connection_refused,
    map_connection_refused_message,
)
from blueferry.ui.util import format_ts

_ELLIPSIZE_END = Pango.EllipsizeMode.END
_ENTER_KEYS = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter)
_EXPLICIT_NEWLINE_MODIFIERS = (
    Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
)
_SUBMIT_BLOCKING_MODIFIERS = (
    Gdk.ModifierType.SHIFT_MASK
    | _EXPLICIT_NEWLINE_MODIFIERS
    | Gdk.ModifierType.SUPER_MASK
    | Gdk.ModifierType.META_MASK
)


class MessageComposer(Gtk.ScrolledWindow):
    """A wrapping message editor that grows before it starts scrolling."""

    def __init__(self, placeholder: str, on_submit) -> None:
        super().__init__(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            min_content_height=36,
            max_content_height=150,
            propagate_natural_height=True,
            hexpand=True,
        )
        self._view = Gtk.TextView(
            accepts_tab=False,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            top_margin=12,
            bottom_margin=12,
            left_margin=10,
            right_margin=10,
        )
        self._placeholder = Gtk.Label(
            label=placeholder,
            css_classes=["dim-label"],
            halign=Gtk.Align.START,
            valign=Gtk.Align.START,
            margin_top=12,
            margin_start=10,
        )
        self._placeholder.set_can_target(False)
        overlay = Gtk.Overlay(child=self._view)
        overlay.add_overlay(self._placeholder)
        self.set_child(overlay)
        self._on_submit = on_submit
        self._view.get_buffer().connect("changed", self._content_changed)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key_pressed)
        self._view.add_controller(keys)

    def _content_changed(self, buffer) -> None:
        self._placeholder.set_visible(buffer.get_char_count() == 0)
        self.queue_resize()

    def _insert_newline(self) -> None:
        buffer = self._view.get_buffer()
        buffer.begin_user_action()
        try:
            buffer.delete_selection(True, True)
            buffer.insert_interactive_at_cursor("\n", -1, True)
        finally:
            buffer.end_user_action()
        self._view.scroll_mark_onscreen(buffer.get_insert())

    def _key_pressed(self, _controller, keyval, _keycode, state) -> bool:
        if keyval not in _ENTER_KEYS:
            return False
        if state & _EXPLICIT_NEWLINE_MODIFIERS:
            self._insert_newline()
            return True
        if state & Gdk.ModifierType.SHIFT_MASK:
            if keyval == Gdk.KEY_ISO_Enter:
                self._insert_newline()
                return True
            return False
        if state & _SUBMIT_BLOCKING_MODIFIERS:
            return False
        self._on_submit(self)
        return True

    def connect_changed(self, callback) -> int:
        return self._view.get_buffer().connect("changed", callback)

    def get_text(self) -> str:
        buffer = self._view.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def set_text(self, value: str) -> None:
        buffer = self._view.get_buffer()
        buffer.set_text(value)
        buffer.place_cursor(buffer.get_end_iter())

    def grab_focus(self) -> bool:
        return self._view.grab_focus()

    def release_focus(self) -> None:
        if self._view.has_focus():
            self._view.get_root().set_focus(None)


def _group_roster_banner_title(thread: Thread) -> str:
    """Describe why this named group currently needs roster review."""
    if thread.roster_changed:
        sender = thread.unexpected_sender or _("Someone new")
        template = _(
            "{sender} is not in BlueFerry's saved participant list for "
            "{group}. Review the list before replying."
        )
    else:
        sender = thread.prompt_sender or _("Someone")
        template = _(
            "{sender} has sent a message to the group {group}. "
            "BlueFerry needs its participant list before you can reply."
        )
    return template.format(sender=sender, group=thread.name)


# Groups whose participant list the user can supply: BlueFerry can't route
# them from what the iPhone reports.
_EDITABLE_GROUP_ORIGINS = ("named", "unnamed")


def _group_members_copy(thread: Thread) -> str:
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


class GroupMembersDialog(Adw.Dialog):
    """Confirm who is in a group, suggesting contacts as the user types."""

    def __init__(self, thread: Thread, state: ConversationState, find_contacts, on_save) -> None:
        title = _("Who is in {group}?").format(group=thread.name)
        super().__init__(title=title, content_width=440, follows_content_size=True)
        self._draft = ParticipantDraft(thread)
        self._state = state
        self._find_contacts = find_contacts
        self._on_save = on_save
        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=18,
            margin_bottom=18,
            margin_start=18,
            margin_end=18,
        )
        content.append(Gtk.Label(
            label=_group_members_copy(thread), xalign=0, wrap=True, max_width_chars=50,
        ))
        self.members = Gtk.ListBox(
            css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE,
        )
        content.append(self.members)
        self.hint = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        content.append(self.hint)
        self.entry = Gtk.SearchEntry(
            placeholder_text=_("Add a contact, phone number, or email"),
        )
        self.entry.connect("search-changed", self._search_changed)
        self.entry.connect("activate", self._add_typed)
        content.append(self.entry)
        self.problem = Gtk.Label(xalign=0, wrap=True, css_classes=["error"], visible=False)
        content.append(self.problem)
        self.suggestions = Gtk.ListBox(css_classes=["boxed-list"], visible=False)
        self.suggestions.connect("row-activated", self._suggestion_chosen)
        content.append(
            Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                max_content_height=220,
                propagate_natural_height=True,
                child=self.suggestions,
            )
        )
        content.append(Gtk.Label(
            label=_("This changes only BlueFerry, not the group on your iPhone."),
            xalign=0, wrap=True, css_classes=["dim-label", "caption"],
        ))

        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda _button: self.close())
        self.save_button = Gtk.Button(label=_("Save"), css_classes=["suggested-action"])
        self.save_button.connect("clicked", self._save)
        header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title=title))
        header.pack_start(cancel)
        header.pack_end(self.save_button)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(content)
        self.set_child(toolbar)
        # A late answer for a closed dialog must not reach the next search.
        self.connect("closed", lambda _dialog: self._state.begin_contact_search(""))
        self._state.begin_contact_search("")
        self._render()

    @property
    def recipients(self) -> list[str]:
        return self._draft.recipients

    def _render(self) -> None:
        self.members.remove_all()
        for name, address in self._draft.entries:
            row = Adw.ActionRow(
                title=name or address, subtitle=address if name else "", use_markup=False,
            )
            remove = Gtk.Button(
                icon_name="list-remove-symbolic",
                css_classes=["flat"],
                valign=Gtk.Align.CENTER,
                tooltip_text=_("Remove"),
            )
            remove.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [_("Remove {name}").format(name=name or address)],
            )
            remove.connect("clicked", self._remove, address)
            row.add_suffix(remove)
            self.members.append(row)
        self.members.set_visible(bool(self._draft.entries))
        self.hint.set_label(self._draft.hint)
        self.hint.set_visible(bool(self._draft.hint))
        self.save_button.set_sensitive(self._draft.can_save)
        self._render_suggestions()

    def _render_suggestions(self) -> None:
        self.suggestions.remove_all()
        rows = self._draft.suggestions(self._state.contact_results)
        for name, address in rows:
            row = Adw.ActionRow(title=name, subtitle=address, use_markup=False, activatable=True)
            row.contact = (name, address)
            self.suggestions.append(row)
        self.suggestions.set_visible(bool(rows))

    def _remove(self, _button, address: str) -> None:
        self._draft.remove(address)
        self._render()

    def _search_changed(self, entry) -> None:
        self.problem.set_visible(False)
        request = self._state.begin_contact_search(entry.get_text())
        self._render_suggestions()
        if request is None:
            return

        def apply(matches) -> None:
            if self._state.apply_contact_results(request, list(matches)):
                self._render_suggestions()

        self._find_contacts(request.query, apply, lambda _message: None)

    def _added(self) -> None:
        self.entry.set_text("")
        self._state.begin_contact_search("")
        self._render()
        self.entry.grab_focus()

    def _suggestion_chosen(self, _list, row) -> None:
        name, address = getattr(row, "contact", ("", ""))
        if address and self._draft.add(address, name):
            self._added()

    def _add_typed(self, entry) -> None:
        text = entry.get_text().strip()
        if not text:
            return
        if self._draft.add(text):
            self._added()
            return
        self.problem.set_label(_("Enter a phone number or email address"))
        self.problem.set_visible(True)

    def _save(self, _button) -> None:
        if not self._draft.can_save:
            return
        self._on_save(self._draft.recipients)
        self.close()


class ConversationsPage(Gtk.Box):
    def __init__(self, client, toast) -> None:
        super().__init__(
            orientation=Gtk.Orientation.VERTICAL,
            hexpand=True,
            vexpand=True,
        )
        self.connect("map", lambda _page: self._mark_selected_read())
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda _focus: self._mark_selected_read())
        self.add_controller(focus)
        self._client = client
        self._toast = toast
        self._state = ConversationState(select_first=False)
        self._drafts = ReplyDrafts()
        self._draft_labels: dict[str, Gtk.Label] = {}
        self._avatars = AvatarCache(client.contact_photo_async, self._refresh_avatars)
        self._pending_open_handle: str | None = None
        # Text typed elsewhere (the quick reply box) for that message's composer.
        self._pending_draft = ""
        # A conversation picked in the global search that was not loaded
        # yet, and the message a search hit pointed at: marked while its
        # conversation is shown, scrolled to once (_focus_pending).
        self._pending_thread_key = ""
        self._focused_handle = ""
        self._focused_thread = ""
        self._focus_pending = False
        self._reload_pending = False
        self._reload_again = False
        self._backend_error_banner = Adw.Banner(use_markup=False)
        self.append(self._backend_error_banner)
        self._new_destination: str | None = None
        self._deleting_threads = False
        self._map_refused_banner = Adw.Banner(
            title=map_connection_refused_message(),
        )
        self._map_refused_banner.set_revealed(False)
        self.append(self._map_refused_banner)
        self._le_bond_banner = Adw.Banner(title=le_bond_suspect_message())
        self._le_bond_banner.set_revealed(False)
        self.append(self._le_bond_banner)

        # ---- left: thread list ----------------------------------------
        self._thread_list = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self._thread_selected_handler = self._thread_list.connect(
            "row-selected", self._on_thread_selected
        )
        sidebar_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            width_request=240,
            hexpand=True,
            vexpand=True,
            child=self._thread_list,
        )
        sidebar_header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
            margin_top=6,
            margin_bottom=6,
            margin_start=10,
            margin_end=6,
        )
        sidebar_header.append(
            Gtk.Label(
                label=_("Conversations"),
                css_classes=["heading"],
                hexpand=True,
                xalign=0,
            )
        )
        self._new_message_button = Gtk.Button(
            icon_name="list-add-symbolic",
            tooltip_text=_("New Message"),
            css_classes=["flat"],
        )
        self._new_message_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("New Message")]
        )
        self._new_message_button.connect("clicked", self._open_new_message)
        sidebar_header.append(self._new_message_button)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        sidebar.append(sidebar_header)
        self._filter = Gtk.SearchEntry(
            placeholder_text=_("Find a conversation"), margin_start=10, margin_end=10,
            margin_bottom=8, hexpand=True,
        )
        self._filter_words: list[str] = []
        self._filter.connect("search-changed", self._filter_changed)
        self._filter.connect("activate", self._activate_match)
        self._filter.connect("stop-search", lambda entry: entry.set_text(""))
        self._thread_list.set_filter_func(self._matches_filter)
        self._no_matches = Adw.StatusPage(
            title=_("No matching conversations"), css_classes=["compact"],
            icon_name="system-search-symbolic",
        )
        clear = Gtk.Button(label=_("Clear Search"), halign=Gtk.Align.CENTER, css_classes=["pill"])
        clear.connect("clicked", self._clear_filter)
        self._no_matches.set_child(clear)
        self._no_threads = Gtk.Label(
            label=_("New iPhone messages will appear here."), wrap=True,
            justify=Gtk.Justification.CENTER,
            css_classes=["dim-label"], margin_top=24, margin_start=16, margin_end=16,
        )
        self._thread_list.set_placeholder(self._no_threads)
        sidebar.append(self._filter)
        sidebar.append(sidebar_scroll)
        sidebar_page = Adw.NavigationPage(
            child=sidebar,
            title=_("Conversations"),
        )

        # ---- right: message view + compose ----------------------------
        right = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            hexpand=True,
            vexpand=True,
        )
        self._msg_list = Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.NONE,
            css_classes=["background"],
            hexpand=True,
        )
        self._msg_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            hexpand=True,
            vexpand=True,
            child=self._msg_list,
        )
        # The scroll range may be allocated after the selection's idle callback.
        self._follow_messages = True
        adjustment = self._msg_scroll.get_vadjustment()
        adjustment.connect("changed", self._message_range_changed)
        adjustment.connect("value-changed", self._message_position_changed)
        self._placeholder = Adw.StatusPage(
            title=_("Start a Conversation"), icon_name="mail-message-new-symbolic",
            css_classes=["compact"], vexpand=True,
        )
        start = Gtk.Button(
            label=_("New Message"), halign=Gtk.Align.CENTER,
            css_classes=["suggested-action", "pill"],
        )
        start.connect("clicked", self._open_new_message)
        self._placeholder.set_child(start)
        self._stack = Gtk.Stack(hexpand=True, vexpand=True)
        self._stack.add_named(self._placeholder, "empty")
        self._stack.add_named(self._msg_scroll, "messages")
        conversation_header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            margin_top=9,
            margin_bottom=9,
            margin_start=16,
            margin_end=14,
        )
        self.back_button = Gtk.Button(
            icon_name="go-previous-symbolic",
            tooltip_text=_("Back to Conversations"),
            visible=False,
        )
        self.back_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Back to Conversations")]
        )
        self.back_button.connect("clicked", lambda _button: self.split_view.set_show_content(False))
        self._conversation_title = Gtk.Label(
            label=_("Messages"),
            css_classes=["heading"],
            hexpand=True,
            xalign=0,
            ellipsize=_ELLIPSIZE_END,
        )
        self._group_roster_button = Gtk.Button(
            icon_name="system-users-symbolic",
            tooltip_text=_("Edit Group Participants"),
            css_classes=["flat"],
            visible=False,
        )
        self._group_roster_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Edit Group Participants")]
        )
        self._group_roster_button.connect(
            "clicked", self._open_group_roster_dialog
        )
        conversation_header.append(self.back_button)
        self._conversation_avatar = Adw.Avatar(size=38, visible=False)
        conversation_header.append(self._conversation_avatar)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        titles.append(self._conversation_title)
        self._reply_destination = Gtk.Label(
            xalign=0, ellipsize=_ELLIPSIZE_END, css_classes=["dim-label", "caption"], visible=False,
        )
        titles.append(self._reply_destination)
        conversation_header.append(titles)
        conversation_header.append(self._group_roster_button)
        right.append(conversation_header)
        right.append(Gtk.Separator())
        self._group_roster_banner = Adw.Banner()
        self._group_roster_banner.set_button_label(_("Add Participants"))
        self._group_roster_banner.set_revealed(False)
        self._group_roster_banner.connect(
            "button-clicked", self._open_group_roster_dialog
        )
        right.append(self._group_roster_banner)
        self._history_banner = Adw.Banner(
            title=_("Showing recent messages. Older messages remain in local history.")
        )
        right.append(self._history_banner)
        right.append(self._stack)

        compose = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            margin_top=9,
            margin_bottom=9,
            margin_start=16,
            margin_end=14,
        )
        self._entry = MessageComposer(
            _("Write a Message"), self._on_send
        )
        self._entry.set_sensitive(False)
        self._send_btn = Gtk.Button(
            icon_name="document-send-symbolic",
            sensitive=False,
            valign=Gtk.Align.CENTER,
            css_classes=["suggested-action", "circular"],
            width_request=44, height_request=44,
            tooltip_text=_("Send Message"),
        )
        self._send_btn.update_property([Gtk.AccessibleProperty.LABEL], [_("Send Message")])
        self._send_btn.connect("clicked", self._on_send)
        self._entry.add_css_class("reply-composer")
        compose.append(self._entry)
        compose.append(self._send_btn)
        divider = Gtk.Separator()
        right.append(divider)
        right.append(compose)

        def sync_composer(*_args) -> None:
            selected = self._stack.get_visible_child_name() == "messages"
            compose.set_visible(selected)
            divider.set_visible(selected)

        self._stack.connect("notify::visible-child-name", sync_composer)
        sync_composer()
        content_page = Adw.NavigationPage(child=right, title=_("Messages"))
        self.split_view = Adw.NavigationSplitView(
            sidebar=sidebar_page,
            content=content_page,
            min_sidebar_width=240,
            max_sidebar_width=360,
            sidebar_width_fraction=0.34,
            hexpand=True,
            vexpand=True,
        )
        self.append(self.split_view)

        self._build_new_message_dialog()

        self._reload_threads()
        client.connect("history-changed", self._on_history_changed)
        client.connect("status-invalidated", self._on_status_invalidated)
        self._refresh_status()

    def _build_new_message_dialog(self) -> None:
        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=18,
            margin_bottom=18,
            margin_start=18,
            margin_end=18,
        )

        content.append(Gtk.Label(label=_("To"), xalign=0, css_classes=["heading"]))
        self._new_recipient = Gtk.SearchEntry(
            placeholder_text=_("Contact, phone number, or email address"),
        )
        self._new_recipient.connect("search-changed", self._on_contact_search_changed)
        self._new_recipient.connect("activate", lambda _entry: self._new_body.grab_focus())
        content.append(self._new_recipient)

        self._contact_results = Gtk.ListBox(css_classes=["boxed-list"])
        self._contact_results.connect("row-activated", self._on_contact_selected)
        content.append(
            Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                min_content_height=150,
                max_content_height=220,
                propagate_natural_height=True,
                child=self._contact_results,
            )
        )

        content.append(Gtk.Label(label=_("Message"), xalign=0, css_classes=["heading"]))
        self._new_body = MessageComposer(
            _("Write a Message"), self._send_new_message
        )
        self._new_body.connect_changed(
            lambda _buffer: self._update_new_send_button()
        )
        content.append(self._new_body)

        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda _button: self._new_message_dialog.close())
        self._new_send_button = Gtk.Button(
            label=_("Send"),
            css_classes=["suggested-action"],
            sensitive=False,
        )
        self._new_send_button.connect("clicked", self._send_new_message)
        header = Adw.HeaderBar(
            title_widget=Adw.WindowTitle(title=_("New Message")),
        )
        header.pack_start(cancel)
        header.pack_end(self._new_send_button)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(content)
        self._new_message_dialog = Adw.Dialog(
            title=_("New Message"),
            content_width=440,
            follows_content_size=True,
            child=toolbar,
        )

    # ---- data ----------------------------------------------------------

    def contact_name_for(self, number: str) -> str:
        """Name of a known direct conversation with ``number``, else ``""``."""
        return known_contact_name(self._state, number)

    def open_message(self, handle: str, draft: str = "") -> None:
        """Select a notification's message, refreshing if it is not loaded.

        A non-empty ``draft`` replaces the composer's text once it is selected.
        """
        self._pending_thread_key = ""
        self._pending_open_handle = handle
        self._pending_draft = draft
        if not self._select_pending_message():
            self._entry.release_focus()
            self._reload_threads()

    def open_thread(self, thread_key: str) -> None:
        """Select a conversation by key, reloading once if it is not loaded."""
        self._pending_thread_key = thread_key
        if not self._select_pending_thread():
            self._reload_threads()

    def _select_pending_thread(self) -> bool:
        key = self._pending_thread_key
        if not key or self._state.thread(key) is None:
            return False
        row = self._thread_list.get_first_child()
        while row is not None and getattr(row, "thread_key", None) != key:
            row = row.get_next_sibling()
        if row is None:
            return False
        self._pending_thread_key = ""
        self._state.selected_key = key
        if self._thread_list.get_selected_row() is row:
            self._on_thread_selected(self._thread_list, row)
        else:
            self._thread_list.select_row(row)
        return True

    def open_search_hit(self, thread_key: str, handle: str = "") -> None:
        """A global search hit: the conversation, at ``handle`` when given."""
        self._focused_handle = handle
        self._focused_thread = thread_key if handle else ""
        self._focus_pending = bool(handle)
        if handle and self._state.select_message(handle):
            self.open_message(handle)
        elif thread_key:
            self.open_thread(thread_key)

    def open_or_compose(self, address: str) -> None:
        """The direct conversation with ``address``, else New Message to it."""
        for thread in self._state.threads:
            if not thread.is_group and tuple(thread.recipients) == (address,):
                self._forget_focused_message()
                self.open_thread(thread.key)
                return
        self.compose_to(address)

    def _select_pending_message(self) -> bool:
        handle = self._pending_open_handle
        if not handle:
            return False
        if not self._state.select_message(handle):
            return False

        row = self._thread_list.get_first_child()
        while (
            row is not None
            and getattr(row, "thread_key", None) != self._state.selected_key
        ):
            row = row.get_next_sibling()
        if row is None:
            return False
        self._pending_open_handle = None
        if self._thread_list.get_selected_row() is row:
            self._on_thread_selected(self._thread_list, row)
        else:
            self._thread_list.select_row(row)
        if self._pending_draft:
            self._entry.set_text(self._pending_draft)
            self._pending_draft = ""
        if self._entry.get_sensitive():
            self._entry.grab_focus()
        return True

    def _reload_threads(self) -> None:
        """Refresh the canonical backend model while preserving selection."""
        if self._reload_pending:
            self._reload_again = True
            return
        self._reload_pending = True
        self._client.list_threads_async(self._apply_threads, self._reload_failed)

    def _reload_failed(self, message: str) -> bool:
        self._state.apply_snapshot(ConversationSnapshot(thread_error=message))
        self._update_backend_error_banner()
        self._reload_finished()
        return False

    def _update_backend_error_banner(self) -> None:
        message = self._state.error
        self._backend_error_banner.set_title(message)
        self._backend_error_banner.set_revealed(bool(message))

    def _reload_finished(self) -> None:
        self._reload_pending = False
        if self._reload_again:
            self._reload_again = False
            self._reload_threads()

    def _refresh_status(self) -> None:
        self._client.get_status_async(self._apply_status, self._status_failed)

    def _apply_status(self, status: BackendStatus) -> bool:
        self._state.apply_snapshot(ConversationSnapshot(status, None))
        self._update_backend_error_banner()
        values = status.to_dict()
        self._map_refused_banner.set_revealed(map_connection_refused(values))
        self._le_bond_banner.set_revealed(le_bond_suspect(values))
        self._avatars.update_status(values)
        return False

    def _status_failed(self, message: str) -> bool:
        self._state.apply_snapshot(ConversationSnapshot(status_error=message))
        self._update_backend_error_banner()
        self._map_refused_banner.set_revealed(False)
        self._le_bond_banner.set_revealed(False)
        self._avatars.update_status({})
        return False

    def _on_status_invalidated(self, _client) -> None:
        self._refresh_status()

    # ---- new message ---------------------------------------------------

    def _open_new_message(self, _button) -> None:
        self._new_destination = None
        self._state.begin_contact_search("")
        self._new_recipient.set_text("")
        self._new_body.set_text("")
        self._contact_results.remove_all()
        self._update_new_send_button()
        self._new_message_dialog.present(self.get_root())
        self._new_recipient.grab_focus()

    def compose_to(self, address: str) -> None:
        """Open New Message addressed to ``address`` (from the Calls tab)."""
        self._open_new_message(None)
        self._new_recipient.set_text(address)
        self._new_destination = address
        self._new_body.grab_focus()

    def _on_contact_search_changed(self, entry) -> None:
        query = entry.get_text().strip()
        self._new_destination = None
        self._update_new_send_button()
        request = self._state.begin_contact_search(query)
        self._contact_results.remove_all()
        if request is None:
            return

        def apply(matches) -> None:
            if not self._state.apply_contact_results(request, list(matches)):
                return
            self._contact_results.remove_all()
            for name, address in self._state.contact_results:
                row = Gtk.ListBoxRow()
                row.contact_address = address
                item = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=2,
                    margin_top=6,
                    margin_bottom=6,
                    margin_start=10,
                    margin_end=10,
                )
                item.append(
                    Gtk.Label(
                        label=name,
                        xalign=0,
                        ellipsize=_ELLIPSIZE_END,
                    )
                )
                item.append(
                    Gtk.Label(
                        label=address,
                        xalign=0,
                        ellipsize=_ELLIPSIZE_END,
                        css_classes=["dim-label", "caption"],
                    )
                )
                row.set_child(item)
                self._contact_results.append(row)

        self._client.find_contacts_async(
            request.query,
            apply,
            lambda _message: None,
        )

    def _on_contact_selected(self, _list, row) -> None:
        address = str(row.contact_address)
        self._new_recipient.set_text(address)
        self._new_destination = address
        self._state.begin_contact_search("")
        self._contact_results.remove_all()
        self._update_new_send_button()
        self._new_body.grab_focus()

    def _update_new_send_button(self) -> None:
        if not hasattr(self, "_new_send_button"):
            return
        self._new_send_button.set_sensitive(
            bool(self._new_recipient.get_text().strip() and self._new_body.get_text().strip())
        )

    def _send_new_message(self, _widget) -> None:
        recipient = self._new_destination or self._new_recipient.get_text().strip()
        body = self._new_body.get_text().strip()
        if not recipient or not body:
            return
        self._new_recipient.set_sensitive(False)
        self._new_body.set_sensitive(False)
        self._new_send_button.set_sensitive(False)

        def done(_transfer: str) -> None:
            self._new_recipient.set_sensitive(True)
            self._new_body.set_sensitive(True)
            self._new_message_dialog.close()

        def failed(text: str) -> None:
            self._new_recipient.set_sensitive(True)
            self._new_body.set_sensitive(True)
            self._update_new_send_button()
            self._toast(_("Send: {error}").format(error=text))

        self._client.send_message(recipient, body, done, failed)

    def _apply_threads(self, loaded) -> bool:
        previous = self._state.selected
        adjustment = self._msg_scroll.get_vadjustment()
        position = adjustment.get_value()
        following = adjustment.get_upper() - adjustment.get_page_size() - position <= 32
        threads = tuple(
            thread
            for thread in loaded
            if isinstance(thread, Thread) and thread.key
        )
        updates = read_status_updates(self._state.threads, threads)
        self._state.apply_snapshot(ConversationSnapshot(None, threads))
        self._update_backend_error_banner()
        current = self._state.selected
        self._switch_draft(current)
        self._drafts.retain(self._state.threads)
        if updates is not None and threads:
            for index, thread in updates.items():
                row = self._thread_list.get_row_at_index(index)
                row.name_label.set_css_classes(["heading"] if thread.unread else [])
                row.preview_label.set_css_classes([] if thread.unread else ["dim-label"])
                if row.stamp_label is not None:
                    row.stamp_label.set_css_classes([
                        "caption", "accent" if thread.unread else "dim-label",
                    ])
        else:
            self._rebuild_thread_list()
        if current is not None:
            switched = previous is None or previous.key not in {
                current.key, *current.extra.get("aliases", []),
            }
            if switched or (previous.messages != current.messages
                            and not same_except_read(previous, current)):
                self._msg_list.remove_all()
                for message, day, clock in current.timeline():
                    self._append_bubble(message, is_group=current.is_group, day=day, clock=clock)
                self._scroll_to(None if switched or following else position)
            self._update_conversation_title(current)
            can_reply = current.can_compose
            self._entry.set_sensitive(can_reply)
            self._send_btn.set_sensitive(can_reply)
            self._update_group_roster_banner(current)
            self._stack.set_visible_child_name("messages")
        else:
            self._set_avatar(self._conversation_avatar, None)
            self._entry.set_sensitive(False)
            self._send_btn.set_sensitive(False)
            self._update_group_roster_banner(None)
            self._placeholder.set_title(
                _("Select a Conversation") if threads else _("Start a Conversation")
            )
            self._stack.set_visible_child_name("empty")
        self._reload_finished()
        self._select_pending_message()
        self._select_pending_thread()
        self._maybe_warn_roster_change()
        self._mark_selected_read()
        return False

    # ---- thread list ---------------------------------------------------

    def _switch_draft(self, thread: Thread | None) -> None:
        key = thread.key if thread else ""
        old = self._drafts.active
        if key == old:
            return
        self._entry.set_text(self._drafts.switch(key, self._entry.get_text()))
        for changed in (old, key):
            if changed in self._draft_labels:
                self._draft_labels[changed].set_visible(self._drafts.has(changed))

    def _clear_filter(self, _button) -> None:
        self._filter.set_text("")
        self._filter.grab_focus()

    def _filter_changed(self, entry: Gtk.SearchEntry) -> None:
        self._filter_words = entry.get_text().casefold().split()
        self._update_list_placeholder()
        self._thread_list.invalidate_filter()

    def _update_list_placeholder(self) -> None:
        placeholder = self._no_matches if self._filter_words else self._no_threads
        self._thread_list.set_placeholder(placeholder)

    def _matches_filter(self, row: Gtk.ListBoxRow) -> bool:
        return all(word in row.search_text for word in self._filter_words)

    def _activate_match(self, entry: Gtk.SearchEntry) -> None:
        # Enter can precede the delayed search-changed signal.
        self._filter_changed(entry)
        row = self._thread_list.get_first_child()
        while row is not None:
            if isinstance(row, Gtk.ListBoxRow) and row.get_child_visible():
                self.open_thread(row.thread_key)
                self._entry.grab_focus()
                return
            row = row.get_next_sibling()

    def _rebuild_thread_list(self) -> None:
        selected = self._state.selected_key
        # Removing/recreating rows changes the ListBox selection. Without
        # blocking this handler, re-selecting the current row synchronously
        # redraws the conversation during the list rebuild. User-initiated
        # selections remain unblocked.
        self._thread_list.handler_block(self._thread_selected_handler)
        try:
            # remove_all() also removes the placeholder on some GTK versions.
            self._thread_list.set_placeholder(None)
            self._thread_list.remove_all()
            self._draft_labels.clear()
            for thread in self._state.threads:
                row = Gtk.ListBoxRow()
                row.thread_key = thread.key
                last = thread.messages[-1] if thread.messages else None
                row.search_text = " ".join((
                    thread.name, *thread.recipients, last.sender if last else "",
                    last.body if last else "",
                )).casefold()
                heading = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=8,
                    margin_top=8,
                    margin_bottom=8,
                    margin_start=10,
                    margin_end=10,
                )
                row.avatar = Adw.Avatar(size=40)
                heading.append(row.avatar)
                self._set_avatar(row.avatar, thread)
                copy = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=2,
                    hexpand=True,
                )
                title = Gtk.Box(spacing=6)
                row.name_label = Gtk.Label(
                    label=thread.name,
                    xalign=0,
                    hexpand=True,
                    css_classes=["heading"] if thread.unread else [],
                    ellipsize=_ELLIPSIZE_END,
                )
                title.append(row.name_label)
                stamp = inbox_timestamp(thread.last_ts)
                row.stamp_label = None
                if stamp:
                    row.stamp_label = Gtk.Label(
                        label=stamp,
                        css_classes=["caption", "accent" if thread.unread else "dim-label"],
                        tooltip_text=format_ts(thread.last_ts), ellipsize=_ELLIPSIZE_END,
                        max_width_chars=11,
                    )
                    title.append(row.stamp_label)
                copy.append(title)
                preview = Gtk.Box(spacing=5)
                draft = Gtk.Label(
                    label=_("Draft"), css_classes=["accent", "heading"],
                    visible=self._drafts.has(thread.key),
                )
                self._draft_labels[thread.key] = draft
                preview.append(draft)
                row.preview_label = Gtk.Label(
                    label=thread_preview(thread), xalign=0, hexpand=True,
                    ellipsize=_ELLIPSIZE_END, css_classes=[] if thread.unread else ["dim-label"],
                )
                preview.append(row.preview_label)
                copy.append(preview)
                heading.append(copy)
                star = Gtk.Button(
                    icon_name=(
                        "starred-symbolic" if thread.starred
                        else "non-starred-symbolic"
                    ),
                    css_classes=["flat"],
                    valign=Gtk.Align.CENTER,
                    tooltip_text=(
                        _("Unstar Conversation") if thread.starred
                        else _("Star Conversation")
                    ),
                )
                star.connect(
                    "clicked",
                    self._toggle_star,
                    thread.key,
                    not thread.starred,
                )
                heading.append(star)
                row.set_child(heading)
                context_click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
                context_click.connect(
                    "pressed", self._show_thread_context_menu, row
                )
                row.add_controller(context_click)
                self._thread_list.append(row)
                if thread.key == selected:
                    self._thread_list.select_row(row)
        finally:
            self._update_list_placeholder()
            self._thread_list.handler_unblock(self._thread_selected_handler)

    def _on_thread_selected(self, _list, row) -> None:
        if row is None:
            return
        if self._pending_open_handle:
            self._pending_open_handle = None
            self._pending_draft = ""
        self._state.selected_key = row.thread_key
        self._switch_draft(self._state.selected)
        if self._focused_handle and row.thread_key != self._focused_thread:
            self._forget_focused_message()
        thread = self._state.selected
        if thread is None:
            return
        can_reply = thread.can_compose
        self._entry.set_sensitive(can_reply)
        self._send_btn.set_sensitive(can_reply)
        self._update_group_roster_banner(thread)
        self._stack.set_visible_child_name("messages")
        self._update_conversation_title(thread)
        self.split_view.set_show_content(True)
        self._msg_list.remove_all()
        focused = None
        for message, day, clock in thread.timeline():
            marked = bool(self._focused_handle) and message.handle == self._focused_handle
            row = self._append_bubble(
                message, is_group=thread.is_group, focused=marked, day=day, clock=clock,
            )
            if marked:
                focused = row
        # The hit is centred once; a later re-render (a new message) shows
        # the newest message again and leaves the hit only marked.
        if focused is not None and self._focus_pending:
            self._focus_pending = False
            self._scroll_to_row(focused)
        else:
            self._scroll_to()
        self._mark_selected_read()

    def _forget_focused_message(self) -> None:
        self._focused_handle, self._focused_thread, self._focus_pending = "", "", False

    def _update_conversation_title(self, thread: Thread) -> None:
        self._set_avatar(self._conversation_avatar, thread)
        self._conversation_title.set_label(thread.name)
        self._reply_destination.set_visible(not thread.is_group)
        self._reply_destination.set_label(
            _("Reply to: {address}").format(address=", ".join(thread.recipients))
        )

    def _set_avatar(self, image, thread: Thread | None) -> None:
        image.set_visible(thread is not None)
        if thread is None:
            image.set_custom_image(None)
            image.set_text("")
            return
        address = (
            thread.recipients[0]
            if thread.reply_ready and not thread.is_group and len(thread.recipients) == 1 else ""
        )
        image.set_text(thread.name)
        image.set_show_initials(not thread.is_group and bool(address))
        image.set_icon_name(
            "system-users-symbolic" if thread.is_group else "avatar-default-symbolic"
        )
        image.set_custom_image(self._avatars.get(address))

    def _refresh_avatars(self) -> None:
        self._set_avatar(self._conversation_avatar, self._state.selected)
        row = self._thread_list.get_first_child()
        while row is not None:
            if isinstance(row, Gtk.ListBoxRow):
                self._set_avatar(row.avatar, self._state.thread(row.thread_key))
            row = row.get_next_sibling()

    def _mark_selected_read(self) -> None:
        window = self.get_root()
        if not self.get_mapped() or window is None or not window.is_active():
            return
        thread = self._state.selected
        if thread is None or not thread.unread:
            return
        self._client.mark_thread_read_async(thread.key)

    def _toggle_star(self, _button, thread_key: str, starred: bool) -> None:
        if not thread_key:
            return
        self._client.set_thread_starred_async(thread_key, bool(starred))

    def _show_thread_context_menu(
        self, _gesture, _press_count, x, y, row
    ) -> None:
        thread_key = str(getattr(row, "thread_key", ""))
        if not thread_key:
            return
        popover = Gtk.Popover(
            autohide=True,
            has_arrow=True,
        )
        popover.set_parent(row)
        pointing = Gdk.Rectangle()
        pointing.x = int(x)
        pointing.y = int(y)
        pointing.width = 1
        pointing.height = 1
        popover.set_pointing_to(pointing)
        thread = self._state.thread(thread_key)
        starred = bool(thread and thread.starred)
        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        star = Gtk.Button(
            label=_("Unstar Conversation") if starred else _("Star Conversation"),
            css_classes=["flat"],
        )

        def toggle(_button) -> None:
            popover.popdown()
            self._toggle_star(None, thread_key, not starred)

        star.connect("clicked", toggle)
        delete = Gtk.Button(
            label=_("Delete Conversation"),
            css_classes=["flat", "destructive-action"],
        )

        def selected(_button) -> None:
            popover.popdown()
            self._confirm_delete_thread(thread_key)

        delete.connect("clicked", selected)
        actions.append(star)
        actions.append(delete)
        popover.set_child(actions)
        popover.connect("closed", lambda widget: widget.unparent())
        popover.popup()

    def _confirm_delete_thread(self, thread_key: str) -> None:
        if not thread_key or self._deleting_threads:
            return
        dialog = Adw.AlertDialog(
            heading=_("Delete Conversation?"),
            body=_(
                "This permanently deletes this local message history "
                "and group metadata. Nothing is deleted from your iPhone. "
                "A new message can create the conversation again."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete Locally"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")
        dialog.set_response_appearance(
            "delete", Adw.ResponseAppearance.DESTRUCTIVE
        )

        def responded(_dialog, response: str) -> None:
            if response != "delete":
                return
            self._deleting_threads = True

            def deleted(removed: int) -> None:
                self._deleting_threads = False
                if self._state.selected_key == thread_key:
                    self._state.selected_key = ""
                self._reload_threads()
                if removed:
                    self._toast(_("Conversation deleted locally"))

            def failed(error: str) -> None:
                self._deleting_threads = False
                self._toast(
                    _("Could not delete conversation: {error}").format(
                        error=error
                    )
                )

            self._client.delete_threads_async(
                [thread_key], deleted, failed
            )

        dialog.connect("response", responded)
        dialog.present(self.get_root())

    def _update_group_roster_banner(self, thread: Thread | None) -> None:
        self._history_banner.set_revealed(bool(thread and thread.extra.get("messages_truncated")))
        required = bool(thread and thread.participants_required)
        self._group_roster_button.set_visible(
            bool(thread and thread.group_origin in _EDITABLE_GROUP_ORIGINS)
        )
        self._group_roster_banner.set_revealed(required)
        if not required or thread is None:
            return
        self._group_roster_banner.set_title(_group_roster_banner_title(thread))

    def _maybe_warn_roster_change(self) -> None:
        if self.get_root() is None:
            return
        thread = self._state.next_roster_warning()
        if thread is None:
            return
        sender = thread.unexpected_sender or _("Someone new")
        dialog = Adw.AlertDialog(
            heading=_("Group Membership May Have Changed"),
            body=_(
                "{sender} sent a message to {group}, but is not in BlueFerry's "
                "saved participant list. Replies are disabled until you review "
                "the list. This can also happen if you have multiple groups "
                "named {group}, because BlueFerry cannot distinguish them."
            ).format(sender=sender, group=thread.name),
        )
        dialog.add_response("later", _("Not Now"))
        dialog.add_response("review", _("Review Participants"))
        dialog.set_default_response("review")
        dialog.set_response_appearance(
            "review", Adw.ResponseAppearance.SUGGESTED
        )

        def response(_dialog, selected: str) -> None:
            if selected == "review":
                self._open_group_roster_dialog(None, thread)

        dialog.connect("response", response)
        dialog.present(self.get_root())

    def _open_group_roster_dialog(
        self, _source, selected_thread: Thread | None = None, *, then_send: bool = False,
    ) -> None:
        """Ask who is in a group; ``then_send`` continues the composer's reply."""
        thread = selected_thread or self._state.selected
        if not thread or thread.group_origin not in _EDITABLE_GROUP_ORIGINS:
            return

        def save(recipients: list[str]) -> None:
            draft = self._entry.get_text().strip() if then_send else ""

            def saved(updated: Thread) -> None:
                # Only the group and draft that asked; the user may have moved on.
                resume = bool(draft) and self._state.selected_key == thread.key and (
                    self._entry.get_text().strip() == draft
                )
                self._state.group_participants_saved(updated)
                self._reload_threads()
                if resume and updated.reply_ready:
                    self._on_send(None)

            self._client.set_group_participants_async(
                thread.key,
                recipients,
                saved,
                lambda error: self._toast(
                    _("Could not save participants: {error}").format(error=error)
                ),
            )

        dialog = GroupMembersDialog(
            thread, self._state, self._client.find_contacts_async, save,
        )
        dialog.present(self.get_root())
        dialog.entry.grab_focus()

    # ---- message bubbles ----------------------------------------------

    def _append_bubble(
        self, message: ThreadMessage, *, is_group: bool, focused: bool = False,
        day: str = "", clock: str = "",
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow(activatable=False, selectable=False)
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            margin_top=3,
            margin_bottom=3,
            margin_start=16,
            margin_end=16,
        )
        if day:
            outer.append(Gtk.Label(
                label=day, css_classes=["caption", "heading", "dim-label"],
                margin_top=10, margin_bottom=12,
            ))
        bubble = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=2, css_classes=["card", "msg-bubble"]
        )
        bubble.set_halign(
            Gtk.Align.END if message.outgoing else Gtk.Align.START
        )
        if message.outgoing:
            bubble.add_css_class("msg-out")
        if focused:  # the message a search hit points at
            bubble.add_css_class("msg-focused")
        if is_group:
            bubble.append(
                Gtk.Label(
                    label=_("You") if message.outgoing else message.sender,
                    xalign=0,
                    wrap=True,
                    wrap_mode=Pango.WrapMode.WORD_CHAR,
                    max_width_chars=46,
                    css_classes=["dim-label", "caption", "heading"],
                )
            )
        body = Gtk.Label(
            label=linkify_message(message.body),
            use_markup=True,
            xalign=0,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            selectable=True,
            max_width_chars=46,
        )
        # Returning True consumes a rejected link before GTK's URI launcher.
        body.connect("activate-link", lambda _label, url: not is_safe_web_url(url))
        bubble.append(body)
        ts = clock or format_ts(message.timestamp)
        if ts:
            bubble.append(Gtk.Label(label=ts, xalign=1, css_classes=["dim-label", "caption"]))
        outer.append(bubble)
        row.set_child(outer)
        self._msg_list.append(row)
        return row

    def _message_range_changed(self, adjustment) -> None:
        if self._follow_messages:
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())

    def _message_position_changed(self, adjustment) -> None:
        end = adjustment.get_upper() - adjustment.get_page_size()
        self._follow_messages = adjustment.get_value() >= end - 1

    def _scroll_to(self, position: float | None = None) -> None:
        self._follow_messages = position is None
        selected = self._state.selected_key

        def _scroll() -> bool:
            if self._state.selected_key != selected:
                return False
            adj = self._msg_scroll.get_vadjustment()
            adj.set_value(adj.get_upper() if position is None else position)
            return False

        GLib.idle_add(_scroll)

    def _scroll_to_row(self, row: Gtk.ListBoxRow) -> None:
        """Show a message (a search hit) in the middle of the view."""
        self._follow_messages = False
        selected = self._state.selected_key

        def _scroll() -> bool:
            if self._state.selected_key != selected:
                return False
            found, point = row.compute_point(self._msg_list, Graphene.Point())
            if found:
                adj = self._msg_scroll.get_vadjustment()
                adj.set_value(max(0.0, point.y - adj.get_page_size() / 2))
            return False

        GLib.idle_add(_scroll)

    # ---- send ----------------------------------------------------------

    def _on_send(self, _widget) -> None:
        body = self._entry.get_text().strip()
        plan = self._state.plan_reply(body)
        if (
            plan.disposition is ReplyDisposition.NEEDS_PARTICIPANTS
            and plan.thread is not None
        ):
            # The draft stays in the composer whether or not they save.
            self._open_group_roster_dialog(None, plan.thread, then_send=True)
            return
        if (
            plan.disposition is ReplyDisposition.CONFIRM_GROUP
            and plan.thread is not None
        ):
            self._confirm_group_send(plan.thread, plan.body)
            return
        if (
            plan.disposition is ReplyDisposition.CONFIRM_SENDER
            and plan.thread is not None
        ):
            self._confirm_sender_send(plan.thread, plan.body)
            return
        if plan.ready:
            self._dispatch_send(plan)

    def _confirm_group_send(self, thread: Thread, body: str) -> None:
        recipients = "\n".join(f"• {value}" for value in thread.recipients)
        dialog = Adw.AlertDialog(
            heading=_("Reply to {name}?").format(name=thread.name),
            body=_(
                "The iPhone identifies this group by this participant set:\n\n{recipients}"
            ).format(recipients=recipients),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("send", _("Send"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("send")
        dialog.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED)

        def responded(_dialog, response: str) -> None:
            if response == "send":
                plan = self._state.plan_reply(
                    body,
                    thread_key=thread.key,
                    confirm_group=True,
                    expected_group_token=thread.confirmation_token,
                )
                if plan.ready:
                    self._dispatch_send(plan)
                elif plan.disposition.message:
                    self._toast(plan.disposition.message)

        dialog.connect("response", responded)
        dialog.present(self.get_root())

    def _confirm_sender_send(self, thread: Thread, body: str) -> None:
        dialog = Adw.AlertDialog(
            heading=_("Reply to {name} only?").format(name=thread.name),
            body=_(
                "The latest message may have been sent in a group. "
                "Your reply goes only to {address}."
            ).format(address=", ".join(thread.recipients)),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("send", _("Reply Only to {name}").format(name=thread.name))
        dialog.set_close_response("cancel")
        dialog.set_default_response("send")
        dialog.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED)

        def responded(_dialog, response: str) -> None:
            if response != "send":
                return
            plan = self._state.plan_reply(
                body,
                thread_key=thread.key,
                confirm_group=True,
                expected_group_token=thread.confirmation_token,
            )
            if plan.ready:
                self._dispatch_send(plan)
            elif plan.disposition.message:
                self._toast(plan.disposition.message)

        dialog.connect("response", responded)
        dialog.present(self.get_root())

    def _dispatch_send(self, plan: ReplyPlan) -> None:
        if not plan.ready or plan.thread is None:
            return
        thread = plan.thread
        self._entry.set_sensitive(False)
        self._send_btn.set_sensitive(False)

        def done(_transfer: str) -> None:
            # The daemon persists the outgoing event before emitting its
            # content-free HistoryChanged invalidation. Avoid an optimistic
            # append so the same bubble cannot appear twice.
            if self._drafts.sent(thread.key, plan.body, self._entry.get_text()):
                self._entry.set_text("")
            if thread.key in self._draft_labels:
                self._draft_labels[thread.key].set_visible(self._drafts.has(thread.key))
            self._state.reply_sent(plan, preserve_selection=True)
            if self._drafts.active == thread.key:
                restore_controls()
                self._entry.grab_focus()

        def restore_controls() -> None:
            current = self._state.selected
            can_reply = current is not None and current.can_compose
            self._entry.set_sensitive(can_reply)
            self._send_btn.set_sensitive(can_reply)

        def failed(text: str) -> None:
            restore_controls()
            self._toast(_("Send failed: {error}").format(error=text))

        self._client.send_to_thread(
            thread.key,
            plan.body,
            confirm_group=plan.confirm_group,
            expected_group_token=plan.expected_group_token,
            on_ok=done,
            on_err=failed,
        )

    # ---- live ----------------------------------------------------------

    def _on_history_changed(self, _client, _revision: dict) -> None:
        self._reload_threads()
