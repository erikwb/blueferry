"""Main application window: the phone card above the Messages, Contacts,
Calls, Notifications and Photos tabs, and the global search.

GTK counterpart of the Qt client's main page (``Main.qml`` with
``PhoneCard.qml``). The tabs live in an ``AdwViewStack``; the switcher sits
in the header bar and moves to a bottom bar on narrow windows. Opt-in data
is read only while its tab is visible to the user (see
:meth:`MainWindow.sync_watches`); tabs are added with
:meth:`MainWindow.add_tab`. What the Qt card shows below its switches,
"From Plugins" and "Tools", unfolds below the card strip with
**Plugins & Tools**; the plugins' glance chips (ApiVersion 1.7) sit next to
the phone's battery in the card strip either way. Files dropped anywhere on
the window go to a "Send to…" target (``ui/file_drop.py``).
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, Gio, Gtk

from blueferry.client_tasks import TaskRunner
from blueferry.gio_dbus import GioBus
from blueferry.i18n import _
from blueferry.plugin_surfaces_model import SendGate
from blueferry.reconnect_view import reconnect_view, result_text
from blueferry.setup_client import SetupClient
from blueferry.tel_links import dial_request
from blueferry.ui.calls import CallsPage
from blueferry.ui.companion_tools import CompanionToolsSection, ToolsFactory, default_tools
from blueferry.ui.contacts import ContactsPage
from blueferry.ui.conversations import ConversationsPage
from blueferry.ui.dial_presenter import dial_prompt
from blueferry.ui.file_drop import FileDropFactory, FileDropZone, default_file_drop
from blueferry.ui.notifications import NotificationsPage
from blueferry.ui.phone_card import PhoneCard, load_phone_name
from blueferry.ui.photos import PhotosPage
from blueferry.ui.plugin_cards import (
    FileChooser,
    PluginCardSection,
    SurfacesFactory,
    choose_files,
    default_surfaces,
)
from blueferry.ui.search import SearchDialog
from blueferry.ui.status import SettingsDialog
from blueferry.ui.ui_state import EXTRAS_EXPANDED, UiState

COMPACT_WIDTH = "max-width: 650px"
# Below this the phone card's parts do not fit on one line with their text.
TWO_ROW_WIDTH = "max-width: 1100px"


class MainWindow(Adw.ApplicationWindow):
    def __init__(
        self, application, client, *, name_loader=load_phone_name, timer=None,
        surfaces: SurfacesFactory | None = None, tools: ToolsFactory | None = None,
        photo_runners: tuple[TaskRunner, TaskRunner] | None = None,
        card_bus: GioBus | None = None, files: FileChooser = choose_files,
        opener: Callable[[str], None] | None = None,
        open_file: Callable[[object], None] | None = None,
        ui_state: UiState | None = None,
        file_drop: FileDropFactory | None = None,
    ) -> None:
        super().__init__(application=application, title=_("BlueFerry"))
        self._client = client
        self._dial_request_serial = 0
        self._dial_dialog: Adw.AlertDialog | None = None
        self._closed = False
        # name -> set_watched(bool) of every tab that reads while shown.
        self._watchers: dict[str, Callable[[bool], None]] = {}
        self.set_default_size(940, 660)

        self._toasts = Adw.ToastOverlay()
        self._configured = SetupClient().configuration().configured
        self._initial_setup_pending = not self._configured
        self._ui_state = ui_state or UiState(client.task_runner("ui-state"))
        self.settings = SettingsDialog(client, ui_state=self._ui_state)

        self.stack = Adw.ViewStack(vexpand=True)
        self.messages = ConversationsPage(client, self.toast)
        self.add_tab("messages", _("Messages"), "chat-message-new-symbolic", self.messages)
        self.contacts = ContactsPage(
            client, self.toast, dial=self.request_dial, message=self.message_address,
            timer=timer,
        )
        self.add_tab("contacts", _("Contacts"), "avatar-default-symbolic", self.contacts,
                     self.contacts.set_watched)
        self.calls = CallsPage(
            client, self.toast, dial=self.request_dial,
            compose=self.compose_message, open_settings=self.present_phone_settings,
            timer=timer,
        )
        self.add_tab("calls", _("Calls"), "call-start-symbolic", self.calls,
                     self.calls.set_watched)
        # During an active call the keyboard's 0-9, * and # are keypad tones
        # (outside text fields, which consume them first in this phase).
        tone_keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.BUBBLE)
        tone_keys.connect(
            "key-pressed",
            lambda _controller, keyval, _code, state: self.calls.tone_key(keyval, state),
        )
        self.add_controller(tone_keys)
        self.notifications = NotificationsPage(
            client, open_settings=self.present_phone_settings, timer=timer,
            toast=self.toast,
        )
        self.add_tab(
            "notifications", _("Notifications"),
            "preferences-system-notifications-symbolic", self.notifications,
            self.notifications.set_watched,
        )
        list_runner, original_runner = photo_runners or (
            client.task_runner("photos"), client.task_runner("photo-originals"))
        self.photos = PhotosPage(
            list_runner, original_runner, open_file=open_file, on_error=self.toast,
        )
        self.add_tab("photos", _("Photos"), "folder-pictures-symbolic", self.photos,
                     self.photos.set_watched)
        self.stack.connect("notify::visible-child-name", lambda *_args: self.sync_watches())

        self.phone_card = PhoneCard(client, self.toast, name_loader=name_loader)
        self.phone_card.add_status_listener(self.calls.apply_status)
        self.phone_card.add_status_listener(self.notifications.apply_status)
        self.search = SearchDialog(client, activate=self.open_search_target, timer=timer)
        # Every GetStatus answer, not only the card's: the contact book drops
        # photos and cards, and the search its answer, as soon as one says so.
        client.connect("status-read", self._status_read)
        # A shown search answer may name deleted messages or calls.
        client.connect("history-changed", lambda *_args: self.search.invalidate())
        client.connect("call-history-changed", lambda *_args: self.search.invalidate())

        # "From Plugins" and "Tools": below the card strip, on demand.
        self._auto_extras = False
        # One SendFiles at a time across "Send to…", card sends and drops.
        self.send_gate = SendGate()
        self.plugin_cards = PluginCardSection(
            surfaces or default_surfaces(client), bus=card_bus, files=files, opener=opener,
            on_new_items=self._new_plugin_items, gate=self.send_gate,
        )
        self.tools = CompanionToolsSection(tools or default_tools(client), timer=timer)
        self.extras_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=18, homogeneous=True,
            margin_top=6, margin_bottom=12, margin_start=12, margin_end=12,
        )
        self.extras_box.append(self.plugin_cards)
        self.extras_box.append(self.tools)
        self.extras = Gtk.Revealer(child=Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
            max_content_height=300, child=self.extras_box,
        ))
        self.extras_button = Gtk.ToggleButton(
            icon_name="application-x-addon-symbolic",
            valign=Gtk.Align.CENTER, css_classes=["flat"],
            tooltip_text=_("Show what plugins offer and the companion tools"),
        )
        self.extras_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Plugins & Tools")],
        )
        self.extras_button.connect("toggled", self._extras_toggled)
        self.phone_card.actions.append(self.extras_button)
        # Levels plugins offer at a glance (AirPods, a watch): in the card
        # strip next to the battery, also while the panel is folded.
        self.phone_card.add_accessories(self.plugin_cards.glances)
        # The unfolded state is remembered; new card items unfold it too.
        self._ui_state.load(self._ui_state_loaded)
        self._plugin_set: tuple | None = None
        self.settings.plugins.add_listener(self._plugins_changed)

        self.switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        self.header = Adw.HeaderBar(title_widget=self.switcher)
        menu = Gio.Menu()
        menu.append(_("Settings"), "win.phone")
        menu.append(_("Keyboard Shortcuts"), "app.shortcuts")
        menu.append(_("About BlueFerry"), "app.about")
        menu_button = Gtk.MenuButton(
            icon_name="open-menu-symbolic",
            menu_model=menu,
            tooltip_text=_("Main Menu"),
        )
        menu_button.update_property([Gtk.AccessibleProperty.LABEL], [_("Main Menu")])
        self.header.pack_end(menu_button)
        self.search_button = Gtk.Button(
            icon_name="system-search-symbolic", tooltip_text=_("Search"),
            action_name="win.search",
        )
        self.search_button.update_property([Gtk.AccessibleProperty.LABEL], [_("Search")])
        self.header.pack_start(self.search_button)

        phone_action = Gio.SimpleAction.new("phone", None)
        phone_action.connect("activate", lambda *_args: self.present_phone_settings())
        self.add_action(phone_action)
        search_action = Gio.SimpleAction.new("search", None)
        search_action.connect("activate", lambda *_args: self.open_search())
        self.add_action(search_action)

        self._banner = Adw.Banner(
            title=_("Background service unavailable — open Settings to repair it"),
            button_label=_("Open Settings"),
        )
        self._banner.connect(
            "button-clicked",
            lambda _banner: self.present_phone_settings(),
        )

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(self._banner)
        self._retrying = False
        self._recovery = Adw.Banner(use_markup=False)
        self._recovery.connect("button-clicked", self._retry_connection)
        self.phone_card.add_status_listener(self._show_recovery)
        content.append(self._recovery)
        content.append(self.phone_card)
        content.append(self.extras)
        content.append(Gtk.Separator())
        content.append(self.stack)
        # Files dropped anywhere on the window go to a "Send to…" target.
        self.file_drop = FileDropZone(
            self, file_drop or default_file_drop(client), toast=self.toast,
            open_plugin_settings=lambda: self.present_phone_settings("plugins"),
            on_sent=self.plugin_cards.schedule_reload, gate=self.send_gate,
        )
        drop_overlay = Gtk.Overlay(child=content)
        self.file_drop.attach(drop_overlay)
        self._toasts.set_child(drop_overlay)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.stack)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(self.header)
        toolbar.set_content(self._toasts)
        toolbar.add_bottom_bar(self.switcher_bar)
        self.set_content(toolbar)

        # Medium (the default size, half a screen): the card puts now
        # playing on a second line instead of cutting every label short.
        two_rows = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(TWO_ROW_WIDTH))
        two_rows.add_setter(self.phone_card, "orientation", Gtk.Orientation.VERTICAL)
        two_rows.add_setter(self.phone_card, "spacing", 6)
        self.add_breakpoint(two_rows)

        # Narrow: the conversations collapse, the switcher moves to the
        # bottom, and the card and Calls tab stack their parts vertically.
        # Added last, so it wins over the medium breakpoint when both match.
        compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(COMPACT_WIDTH))
        compact.add_setter(self.messages.split_view, "collapsed", True)
        compact.add_setter(self.messages.back_button, "visible", True)
        compact.add_setter(self.contacts.split_view, "collapsed", True)
        compact.add_setter(self.contacts.back_button, "visible", True)
        compact.add_setter(self.header, "title-widget", Adw.WindowTitle(title=_("BlueFerry")))
        compact.add_setter(self.switcher_bar, "reveal", True)
        compact.add_setter(self.phone_card, "orientation", Gtk.Orientation.VERTICAL)
        compact.add_setter(self.phone_card, "spacing", 6)
        compact.add_setter(self.extras_box, "orientation", Gtk.Orientation.VERTICAL)
        compact.add_setter(self.calls.running, "compact", True)
        compact.add_setter(self.calls.columns, "orientation", Gtk.Orientation.VERTICAL)
        compact.add_setter(self.calls.separator, "orientation", Gtk.Orientation.HORIZONTAL)
        # One scrolled page: the recent calls follow the dial pad.
        compact.add_setter(self.calls.recent_scroll, "vscrollbar-policy", Gtk.PolicyType.NEVER)
        self.add_breakpoint(compact)

        for signal in ("notify::visible", "notify::suspended", "notify::is-active"):
            self.connect(signal, lambda *_args: self.sync_watches())
        self.connect("close-request", self._on_close_request)
        client.connect("availability-changed", self._on_availability)
        client.connect("open-message-requested", self._on_open_message_requested)
        self._on_availability(client, client.available)

    # ---- tabs -----------------------------------------------------------

    def add_tab(
        self, name: str, title: str, icon: str, widget: Gtk.Widget,
        set_watched: Callable[[bool], None] | None = None,
    ) -> Adw.ViewStackPage:
        """Add a tab; ``set_watched(shown)`` follows its visibility."""
        page = self.stack.add_titled_with_icon(widget, name, title, icon)
        if set_watched is not None:
            self._watchers[name] = set_watched
            self.sync_watches()
        return page

    def show_tab(self, name: str) -> None:
        self.stack.set_visible_child_name(name)

    @property
    def shown(self) -> bool:
        """The window can be seen: mapped, not minimized or covered (suspended)."""
        return not self._closed and self.get_visible() and not self.is_suspended()

    def sync_watches(self) -> None:
        """Let only the visible tab of a shown window read its private data."""
        shown = self.shown
        visible = self.stack.get_visible_child_name()
        if hasattr(self, "phone_card"):
            self.phone_card.set_watched(shown)
            self.calls.set_shown(shown)
        if hasattr(self, "extras"):
            # Each look runs idevice_id: only while someone sees the section.
            self.tools.set_watched(
                shown and self.is_active() and self.extras.get_reveal_child())
        for name, set_watched in self._watchers.items():
            set_watched(shown and name == visible)
        if hasattr(self, "search") and not shown:
            # Like the tabs: no query or hits kept for a window nobody sees.
            self.search.dismiss()

    def _extras_toggled(self, button: Gtk.ToggleButton) -> None:
        self.extras.set_reveal_child(button.get_active())
        if not self._auto_extras:
            self._ui_state.save(**{EXTRAS_EXPANDED: button.get_active()})
        self.sync_watches()

    def _unfold_extras(self) -> None:
        if self._closed or self.extras_button.get_active():
            return
        self._auto_extras = True
        try:
            self.extras_button.set_active(True)
        finally:
            self._auto_extras = False

    def _ui_state_loaded(self, values: dict) -> None:
        if values.get(EXTRAS_EXPANDED) is True:
            self._unfold_extras()

    def _new_plugin_items(self) -> None:
        # Not remembered: the user's own choice stays what was saved.
        if hasattr(self, "extras_button"):
            self._unfold_extras()

    def _plugins_changed(self, state: dict) -> None:
        """Enabling, installing or removing a plugin changes the card and
        may take the photo plugin away (as in the Qt controller)."""
        if not state.get("loaded"):
            return
        current = tuple((row.get("id"), row.get("enabled")) for row in state.get("plugins", []))
        if current == self._plugin_set:
            return
        known = self._plugin_set is not None
        self._plugin_set = current
        if known:
            self.plugin_cards.schedule_reload()
            self.photos.model.plugins_changed()

    def _on_close_request(self, _window) -> bool:
        # The window is destroyed after this: stop reading, cancel timers.
        self._closed = True
        self.sync_watches()
        self.plugin_cards.stop()
        return False

    # ---- feedback -------------------------------------------------------

    def toast(self, text: str, long: bool = False) -> None:
        """A short notice; ``long`` (a failure) stays twice as long."""
        toast = Adw.Toast(title=text, use_markup=False)
        if long:
            toast.set_timeout(toast.get_timeout() * 2)
            toast.set_priority(Adw.ToastPriority.HIGH)
        self._toasts.add_toast(toast)

    def compose_message(self, address: str) -> None:
        self.show_tab("messages")
        self.messages.compose_to(address)

    def message_address(self, address: str) -> None:
        """The conversation with ``address``, or a new message to it."""
        self.show_tab("messages")
        self.messages.open_or_compose(address)

    def _show_recovery(self, status: dict) -> None:
        view = reconnect_view(status)
        actionable = view.offered and status.get("bluez_unresponsive") is not True
        self._recovery.set_revealed(view.attention and self._configured)
        self._recovery.set_title(view.hint)
        self._recovery.set_button_label(
            _("Reconnect") if actionable and not self._retrying else None
        )

    def _retry_connection(self, _banner) -> None:
        if self._retrying or not self._recovery.get_button_label():
            return
        self._retrying = True
        self._recovery.set_button_label(None)

        def finished(text: str) -> None:
            self._retrying = False
            if not self._closed:
                self.toast(text)
                self._show_recovery(self.phone_card.status)
                self.phone_card.refresh()

        self._client.reconnect_phone_async(lambda result: finished(result_text(result)), finished)

    def _status_read(self, _client, status: dict) -> None:
        self.contacts.apply_status(status)
        self.search.apply_status(status)

    # ---- global search --------------------------------------------------

    def open_search(self) -> None:
        self.search.open(self)

    def open_search_target(self, target: dict) -> None:
        """Open a search hit: conversation, message, contact card or call."""
        kind = target.get("kind")
        if kind in ("conversation", "message"):
            self.show_tab("messages")
            self.messages.open_search_hit(
                str(target.get("thread_key") or ""), str(target.get("handle") or ""),
            )
        elif kind == "contact":
            self.show_tab("contacts")
            self.contacts.open_contact(str(target.get("contact_id") or ""))
        elif kind == "call":
            self.show_tab("calls")
            self.calls.focus_call(str(target.get("call_id") or ""))

    def present_phone_settings(self, category: str = "") -> None:
        self.settings.open(self, category)

    def present_initial_setup(self) -> None:
        if not self._initial_setup_pending:
            return
        self._initial_setup_pending = False
        self.present_phone_settings("phone")

    def _on_open_message_requested(self, _client, handle: str) -> None:
        self.open_message(handle)

    def open_message(self, handle: str, draft: str = "") -> None:
        self.settings.close()
        self.show_tab("messages")
        self.present()
        self.messages.open_message(handle, draft)

    def request_dial(self, link: str) -> None:
        """Confirm a clicked phone link; only the Call response dials."""
        self._dial_request_serial += 1
        serial = self._dial_request_serial
        if self._dial_dialog is not None:
            old_dialog, self._dial_dialog = self._dial_dialog, None
            old_dialog.force_close()
        number, problem = dial_request(link)

        def present(status) -> None:
            # A second link supersedes both an open dialog and an outstanding
            # status read. Late success/error replies must not revive it.
            if serial == self._dial_request_serial:
                self._show_dial_prompt(number, problem, status)

        if problem:
            present(None)
            return
        self._client.get_status_async(
            present, lambda _message: present(None),
        )

    def _show_dial_prompt(self, number: str, problem: str, status) -> None:
        name = self.messages.contact_name_for(number) if number else ""
        prompt = dial_prompt(number, problem, name, status)
        dialog = Adw.AlertDialog(heading=prompt.heading, body=prompt.body)
        self._dial_dialog = dialog
        if prompt.offer == "none":
            dialog.add_response("close", _("Close"))
            dialog.set_default_response("close")
            dialog.set_close_response("close")
        else:
            dialog.add_response("cancel", _("Cancel"))
            dialog.set_close_response("cancel")
            if prompt.offer == "call":
                dialog.add_response("call", _("Call"))
                dialog.set_response_appearance("call", Adw.ResponseAppearance.SUGGESTED)
            else:
                dialog.add_response("settings", _("Open iPhone Settings"))
            # Enter must not place a call on its own.
            dialog.set_default_response("cancel")

        def responded(_dialog, response: str) -> None:
            if self._dial_dialog is not dialog:
                return
            self._dial_dialog = None
            if response == "call" and prompt.offer == "call":
                self._client.dial_async(
                    number,
                    lambda _call_id: self.toast(_("Calling {number}…").format(number=number)),
                    lambda message: self.toast(message),
                )
            elif response == "settings" and prompt.offer == "settings":
                self.present_phone_settings("calls")

        dialog.connect("response", responded)
        dialog.present(self)

    def _on_availability(self, _client, available: bool) -> None:
        if available:
            self._configured = True
        self._banner.set_revealed(self._configured and not available)
        if not available:
            self._recovery.set_revealed(False)
