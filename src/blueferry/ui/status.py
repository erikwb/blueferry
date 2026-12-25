"""The GTK settings dialog: one preferences page per category.

The categories mirror the Qt client's settings page (Phone, Notifications,
Calls & Audio, Network, Security, Plugins, About); see
:mod:`blueferry.ui.settings_presenter`. The Plugins page lives in
:mod:`blueferry.ui.plugin_settings`.
"""

from __future__ import annotations

import threading

from gi.repository import Adw, Gio, GLib, Gtk

from blueferry import __version__, call_audio_view, usb_charging_view
from blueferry.bluetooth_devices import PairedDevice, iphone_candidates
from blueferry.i18n import _, ngettext
from blueferry.models import BackendStatus
from blueferry.onboarding import OnboardingState, ancs_unavailable_detail
from blueferry.phone_audio_view import phone_audio
from blueferry.proximity_lock import clamp_grace
from blueferry.quick_reply_state import QUICK_REPLY
from blueferry.quirks_report import issue_report, issue_url
from blueferry.reconnect_view import ManualReconnect, reconnect_view
from blueferry.setup_client import (
    DISCOVERY_SECONDS,
    BluetoothCompatibility,
    ConfigurationState,
    SetupClient,
)
from blueferry.setup_verification import (
    CONTACTS,
    MESSAGE_NOTIFICATIONS,
    NOTIFICATION_ACCESS,
    remaining_iphone_setup_tasks,
)
from blueferry.tether_status import TetherStatus
from blueferry.ui.call_audio import DeviceRow
from blueferry.ui.doctor import DoctorSection
from blueferry.ui.feature_switches import FeatureSwitches
from blueferry.ui.notification_apps import MutedApps
from blueferry.ui.notification_rules import NotificationRules
from blueferry.ui.plugin_settings import ModelFactory, PluginSettingsPage, default_model
from blueferry.ui.quick_replies import QuickRepliesEditor
from blueferry.ui.saved_choice import SavedChoice
from blueferry.ui.settings_presenter import categories, service_state
from blueferry.ui.setup_runner import SetupRunner
from blueferry.ui.status_presenter import (
    connection_subtitle,
    map_connection_refused,
    map_connection_refused_message,
    tether_controls,
)
from blueferry.ui.ui_state import UiState


def _is_saved_device(
    configuration: ConfigurationState | None,
    device: PairedDevice | None,
) -> bool:
    if (
        configuration is None
        or not configuration.saved
        or not configuration.mac
        or device is None
    ):
        return False
    return getattr(device, "mac", "").casefold() == configuration.mac.casefold()


class SettingsDialog(Adw.PreferencesDialog):
    def __init__(
        self, client, toast=None, *, doctor_runner=None, timer=None,
        plugin_settings: ModelFactory | None = None,
        ui_state: UiState | None = None,
    ) -> None:
        super().__init__(
            title=_("Settings"), search_enabled=True, content_width=680, content_height=640,
        )
        self._client = client
        self._toast = toast or self.show_toast
        self._setup = SetupClient()
        self._setup_runner = SetupRunner(GLib.idle_add)
        self._compatibility: BluetoothCompatibility | None = None
        self._configuration: ConfigurationState | None = None
        self._last_status = BackendStatus()
        self._setup_loaded = False
        self._onboarding = OnboardingState()
        self._applying_notification_policy = False
        self._applying_contacts_only_notifications = False
        self._applying_ancs_actions = False
        self._applying_mirror_removals = False
        self._applying_battery_warning = False
        self._mirror_removals_choice = SavedChoice()
        self._battery_warning_choice = SavedChoice()
        self._applying_saved_switches = False
        self._media_control_choice = SavedChoice()
        self._auto_profile_reset_choice = SavedChoice()
        self._mpris_player_choice = SavedChoice()
        self._call_history_choice = SavedChoice()
        self._missed_call_popups_choice = SavedChoice()
        self._applying_proximity_lock = False
        self._applying_phone_audio = False
        self._proximity_lock_choice = SavedChoice()
        self._applying_calls_enabled = False
        self._calls_enabled_choice = SavedChoice()
        self._photos_choice = SavedChoice()
        self._otp_choice = SavedChoice()
        self._applying_storage_policy = False
        self._storage_unlock_attempted = False
        self._pairing_issue_report = ""
        self._compatibility_override = False
        self._explicit_pairing_overrides: dict[str, bool] = {}
        self._applying_pairing_mode = False
        self._tether: TetherStatus | None = None
        self._tether_pending = False
        self._applying_tether = False

        self.features = FeatureSwitches(
            client, self._toast, self._refresh, timer, is_open=self.get_mapped,
        )
        self.pages: dict[str, Adw.PreferencesPage] = {}
        for category in categories():
            page = Adw.PreferencesPage(
                name=category.key, title=category.title, icon_name=category.icon,
            )
            # Every page leads with the notice while a restart is pending.
            page.add(self.features.notice_group())
            self.pages[category.key] = page
            self.add(page)

        self._hardware_group = Adw.PreferencesGroup()
        self._pairing_group = Adw.PreferencesGroup(
            title=_("Connect an iPhone"),
            description=_(
                "Keep your iPhone unlocked with Settings → Bluetooth open. "
                "For system notifications, tap Allow when prompted."
            ),
        )
        self._pairing_options = Adw.ExpanderRow(
            title=_("Pairing Options"),
            subtitle=_("Older iPhones and Bluetooth adapter settings"),
        )
        self._device_model = Gtk.StringList()
        self._devices: list[PairedDevice] = []
        self._device_row = Adw.ComboRow(
            title=_("Found iPhone"),
            subtitle=_("Choose the phone to pair"),
            model=self._device_model,
            use_markup=False,
        )
        self._device_row.connect("notify::selected", lambda *_args: self._selection_changed())
        self._hardware_row = Adw.ActionRow(
            title=_("Adapter Compatibility"),
            subtitle=_("Checking compatibility…"),
            subtitle_lines=0,
            use_markup=False,
        )
        self._adapter_model = Gtk.StringList()
        self._adapter_row = Adw.ComboRow(
            title=_("Bluetooth Controller"),
            subtitle=_("Choose which radio to pair with"),
            model=self._adapter_model,
            use_markup=False,
        )
        self._adapter_row.set_visible(False)
        self._adapter_row.connect("notify::selected", self._adapter_changed)
        self._applying_adapter = False
        self._bluez_row = Adw.ActionRow(
            title=_("Bluetooth Support"),
            subtitle=_("Checking system configuration…"),
        )
        self._activate_button = Gtk.Button(
            label=_("Activate"),
            valign=Gtk.Align.CENTER,
        )
        self._activate_button.connect("clicked", self._confirm_activate_bluez)
        self._bluez_row.add_suffix(self._activate_button)
        self._hardware_group.add(self._hardware_row)
        self._pairing_group.add(self._adapter_row)
        self._pairing_group.add(self._bluez_row)

        scan = Adw.ActionRow(
            title=_("1. Find Your iPhone"),
            subtitle=_("Scan for nearby phones, then select yours"),
        )
        self._scan_button = Gtk.Button(
            label=_("Scan for iPhone"),
            valign=Gtk.Align.CENTER,
        )
        self._scan_button.connect("clicked", lambda _button: self._load_devices(scan=True))
        scan.add_suffix(self._scan_button)
        self._pairing_group.add(scan)
        self._pairing_group.add(self._device_row)

        self._compatibility_row = Adw.ActionRow(
            title=_("Compatibility pairing"),
            subtitle=_(
                "For iOS 18 or earlier. Connect messages and contacts without "
                "iPhone notifications."
            ),
        )
        self._compatibility_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._compatibility_switch.connect(
            "notify::active", self._pairing_mode_changed
        )
        self._compatibility_row.add_suffix(self._compatibility_switch)
        self._compatibility_row.set_activatable_widget(self._compatibility_switch)
        self._pairing_options.add_row(self._compatibility_row)

        self._explicit_pairing_row = Adw.ActionRow(
            title=_("Use explicit Bluetooth pairing"),
            subtitle=_(
                "Skip the initial connection attempt for controllers that "
                "cancel normal pairing"
            ),
        )
        self._explicit_pairing_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._explicit_pairing_switch.connect(
            "notify::active", self._explicit_pairing_changed
        )
        self._explicit_pairing_row.add_suffix(self._explicit_pairing_switch)
        self._explicit_pairing_row.set_activatable_widget(
            self._explicit_pairing_switch
        )
        self._pairing_options.add_row(self._explicit_pairing_row)

        pair = Adw.ActionRow(
            title=_("2. Confirm the Pairing Code"),
            subtitle=_("Check that the codes match on both devices. This can take 15 seconds."),
        )
        self._setup_spinner = Gtk.Spinner(valign=Gtk.Align.CENTER)
        pair.add_suffix(self._setup_spinner)
        self._pair_button = Gtk.Button(
            label=_("Pair Selected iPhone"),
            valign=Gtk.Align.CENTER,
            css_classes=["suggested-action"],
        )
        self._pair_button.connect("clicked", self._complete_pairing)
        pair.add_suffix(self._pair_button)
        self._pairing_group.add(pair)

        forget = Adw.ActionRow(
            title=_("Forget This Device"),
            subtitle=_("Use before a clean re-pair on both devices"),
        )
        self._forget_button = Gtk.Button(
            label=_("Forget"),
            valign=Gtk.Align.CENTER,
            css_classes=["destructive-action"],
        )
        self._forget_button.connect("clicked", self._confirm_forget)
        forget.add_suffix(self._forget_button)
        self._forget_row = forget
        self._pairing_options.add_row(forget)
        self._pairing_group.add(self._pairing_options)

        self._issue_row = Adw.ActionRow(
            title=_("Pairing Report"),
            subtitle=_("Attach the last pairing report if notifications stay unavailable"),
            use_markup=False,
        )
        self._issue_button = Gtk.Button(
            label=_("Report Pairing Issue"),
            valign=Gtk.Align.CENTER,
        )
        self._issue_button.connect("clicked", self._file_pairing_issue)
        self._issue_row.add_suffix(self._issue_button)
        self._issue_row.set_visible(False)

        self._paired_group = Adw.PreferencesGroup(title=_("Paired Phone"))
        self._paired_row = Adw.ActionRow(
            title=_("Paired iPhone"),
            subtitle=_("Checking device name…"),
            use_markup=False,
        )
        self._unpair_button = Gtk.Button(
            label=_("Unpair"),
            valign=Gtk.Align.CENTER,
            css_classes=["destructive-action"],
        )
        self._unpair_button.connect("clicked", self._confirm_forget)
        self._remove_group = Adw.PreferencesGroup()
        remove = Adw.ActionRow(
            title=_("Remove Pairing"), subtitle=_("Disconnect and forget this phone"),
        )
        remove.add_suffix(self._unpair_button)
        self._remove_group.add(remove)
        self._paired_group.add(self._paired_row)
        self._paired_row.add_prefix(
            Gtk.Image(icon_name="phone-apple-iphone-symbolic", pixel_size=28)
        )
        self._paired_group.set_visible(False)

        self._iphone_setup_group = Adw.PreferencesGroup(
            title=_("Finish Setup on the iPhone"),
            description=_(
                "Open Settings → Bluetooth on the iPhone and tap ⓘ next to this computer. "
                "If a switch is missing, reopen the entry. Check both entries if listed twice."
            ),
        )
        self._iphone_setup_rows = {}
        for key, item, sub in (
            # ActionRow subtitles are parsed as Pango markup.
            (
                MESSAGE_NOTIFICATIONS,
                _("Show Message Notifications"),
                GLib.markup_escape_text(_("Required for SMS & iMessage")),
            ),
            (
                CONTACTS,
                _("Sync Contacts"),
                _("Required for contact names and Apple IDs"),
            ),
            (
                NOTIFICATION_ACCESS,
                _("Notification Access"),
                _(
                    "Required for system notifications and group text identification; "
                    "without it, groups look like individual conversations"
                ),
            ),
        ):
            row = Adw.ActionRow(title=item, subtitle=sub)
            self._iphone_setup_rows[key] = row
            self._iphone_setup_group.add(row)
        self._iphone_setup_group.set_visible(False)

        self._connection_group = daemon_group = Adw.PreferencesGroup(title=_("Connection Health"))
        recheck = Gtk.Button(label=_("Recheck"), valign=Gtk.Align.CENTER)
        recheck.connect(
            "clicked",
            lambda _b: (self._load_setup_state(), self._refresh()),
        )
        daemon_group.set_header_suffix(recheck)
        self._daemon_row = Adw.ActionRow(
            title=_("Background Service"), use_markup=False
        )
        self._daemon_icon = Gtk.Image()
        self._daemon_row.add_suffix(self._daemon_icon)
        self._map_row = Adw.ActionRow(
            title=_("Messages"), subtitle=_("Checking…"), use_markup=False
        )
        self._map_icon = Gtk.Image()
        self._map_row.add_suffix(self._map_icon)
        daemon_group.add(self._daemon_row)
        daemon_group.add(self._map_row)
        self._pbap_row = Adw.ActionRow(title=_("Contacts"), use_markup=False)
        self._pbap_icon = Gtk.Image()
        self._pbap_row.add_suffix(self._pbap_icon)
        self._ancs_row = Adw.ActionRow(
            title=_("iPhone Notifications"), use_markup=False
        )
        self._ancs_icon = Gtk.Image()
        self._ancs_row.add_suffix(self._ancs_icon)
        self._ancs_recovery_label = Gtk.Label(
            label=ancs_unavailable_detail(),
            selectable=True,
            wrap=True,
            xalign=0,
        )
        self._ancs_recovery_label.set_margin_start(12)
        self._ancs_recovery_label.set_margin_end(12)
        self._ancs_recovery_label.set_margin_top(6)
        self._ancs_recovery_label.set_margin_bottom(6)
        self._ancs_recovery_label.set_visible(False)
        daemon_group.add(self._pbap_row)
        daemon_group.add(self._ancs_row)
        self._contacts_row = Adw.ActionRow(title=_("Contact Destinations"))
        daemon_group.add(self._contacts_row)
        # Manual reconnect: the automatic Classic backoff can wait up to ten
        # minutes, and a stuck profile needs a device reset.
        self._manual_reconnect = ManualReconnect()
        self._reconnect_button = Gtk.Button(label=_("Reconnect"), valign=Gtk.Align.CENTER)
        self._reconnect_button.connect("clicked", self._reconnect_phone)
        self._reconnect_button.set_visible(False)
        self._paired_row.add_suffix(self._reconnect_button)

        self.doctor = DoctorSection(client, self, doctor_runner)
        self.doctor.group.add(self._issue_row)

        self._contacts_group = contacts_group = Adw.PreferencesGroup(title=_("Contacts"))
        sync_row = Adw.ActionRow(
            title=_("Refresh Contacts"),
            subtitle=_("Pull the current contact list from the iPhone"),
        )
        sync_button = Gtk.Button(label=_("Sync"), valign=Gtk.Align.CENTER)
        sync_button.connect("clicked", self._sync_contacts)
        sync_row.add_suffix(sync_button)
        sync_row.set_activatable_widget(sync_button)
        contacts_group.add(sync_row)

        notification_group = Adw.PreferencesGroup(
            title=_("Desktop Notifications"),
            description=_("Choose which iPhone events create desktop popups."),
        )
        policy_model = Gtk.StringList.new(
            [
                _("All iPhone Notifications"),
                _("Messages Only"),
                _("None"),
            ]
        )
        self._notification_policy_row = Adw.ComboRow(
            title=_("Show Popups"),
            subtitle=_("Messages only is the default"),
            model=policy_model,
        )
        self._notification_policy_row.set_selected(1)
        self._notification_policy_row.connect("notify::selected", self._notification_policy_changed)
        notification_group.add(self._notification_policy_row)
        self._contacts_only_row = Adw.ActionRow(
            title=_("Only Notify for Contacts"),
            subtitle=_(
                "Unknown senders remain available in message history"
            ),
        )
        self._contacts_only_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._contacts_only_switch.connect(
            "notify::active", self._contacts_only_notifications_changed
        )
        self._contacts_only_row.add_suffix(self._contacts_only_switch)
        self._contacts_only_row.set_activatable_widget(
            self._contacts_only_switch
        )
        notification_group.add(self._contacts_only_row)
        # Opt-in; shown only when the daemon reports the saved preference.
        self._ancs_actions_row = Adw.ActionRow(
            title=_("Show iPhone Action Buttons"),
        )
        self._ancs_actions_row.set_visible(False)
        self._ancs_actions_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._ancs_actions_switch.connect(
            "notify::active", self._ancs_actions_changed
        )
        self._ancs_actions_row.add_suffix(self._ancs_actions_switch)
        self._ancs_actions_row.set_activatable_widget(self._ancs_actions_switch)

        self.notification_rules = NotificationRules(client, self._toast)
        self.muted_apps = MutedApps(client, self._toast, is_open=self.get_mapped)

        content_group = Adw.PreferencesGroup(title=_("Content and Actions"))
        content_group.add(self.features.row(
            "show_notification_content",
            _("Show Message Content in Popups"),
            _("Off: popups name the sender only."),
        ))
        content_group.add(self._ancs_actions_row)
        # Opt-in; shown only when the daemon reports mirror_iphone_removals.
        self._mirror_removals_row = Adw.SwitchRow(
            title=_("Sync Notifications with iPhone"),
            subtitle=_(
                "A notification removed or dismissed on the iPhone also closes "
                "its popup here. Applies to All iPhone Notifications."
            ),
            use_markup=False,
        )
        self._mirror_removals_row.set_visible(False)
        self._mirror_removals_row.connect("notify::active", self._mirror_removals_changed)
        content_group.add(self._mirror_removals_row)
        content_group.add(self.features.row(
            "mark_read_on_dismiss", _("Mark Read When a Popup Is Dismissed"),
        ))
        # This window's own preference (gtk-ui.json), not a daemon feature.
        self._ui_state = ui_state
        self._applying_quick_reply = False
        self.quick_reply_row = Adw.SwitchRow(
            title=_("Quick Reply from Message Popups"),
            subtitle=_("Clicking a message popup opens a small reply box instead of BlueFerry"),
            use_markup=False, visible=ui_state is not None,
        )
        content_group.add(self.quick_reply_row)
        if ui_state is not None:
            self.quick_reply_row.connect("notify::active", self._quick_reply_toggled)
            ui_state.load(self._quick_reply_loaded)
        history_group = Adw.PreferencesGroup(title=_("History"))
        history_group.add(self.features.row(
            "notification_history",
            _("Keep Recent iPhone Notifications"),
            _("Lists other apps' notifications in the Notifications tab (memory only)."),
        ))

        # Shown only when the backend reports the media-control keys.
        self._media_group = Adw.PreferencesGroup(title=_("Media Control"))
        self._media_group.set_visible(False)
        self._media_control_row = Adw.ActionRow(
            title=_("Show and Control What the iPhone Is Playing"),
            subtitle=_("Uses the Bluetooth LE link that also carries notifications."),
        )
        self._media_control_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._media_control_switch.connect(
            "notify::active", self._media_control_changed
        )
        self._media_control_row.add_suffix(self._media_control_switch)
        self._media_control_row.set_activatable_widget(self._media_control_switch)
        self._media_group.add(self._media_control_row)
        self._mpris_player_row = Adw.ActionRow(
            title=_("Also Show It in the Desktop Media Controls (MPRIS)"),
            subtitle=_(
                "Like any desktop music player, every application in your "
                "session can then read the title, artist and album."
            ),
        )
        self._mpris_player_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._mpris_player_switch.connect(
            "notify::active", self._mpris_player_changed
        )
        self._mpris_player_row.add_suffix(self._mpris_player_switch)
        self._mpris_player_row.set_activatable_widget(self._mpris_player_switch)
        self._media_group.add(self._mpris_player_row)

        # Shown only when the backend reports the audio-route keys. An
        # action, not a saved preference: the switch follows bluetoothd.
        self._phone_audio_group = Adw.PreferencesGroup(title=_("iPhone Sound"))
        self._phone_audio_group.set_visible(False)
        self._phone_audio_row = Adw.ActionRow(
            title=_("Play the iPhone's Sound on This Computer"),
            use_markup=False,
        )
        self._phone_audio_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._phone_audio_switch.connect("notify::active", self._phone_audio_changed)
        self._phone_audio_row.add_suffix(self._phone_audio_switch)
        self._phone_audio_row.set_activatable_widget(self._phone_audio_switch)
        self._phone_audio_group.add(self._phone_audio_row)
        # Shown only when the backend reports the profile reset state.
        self._auto_profile_reset_row = Adw.ActionRow(
            title=_("Reset a Stuck iPhone Connection Automatically"),
            subtitle=_(
                "Briefly disconnects the iPhone when call audio or notifications "
                "stay stuck, at most every ten minutes."
            ),
        )
        self._auto_profile_reset_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._auto_profile_reset_switch.connect(
            "notify::active", self._auto_profile_reset_changed
        )
        self._auto_profile_reset_row.add_suffix(self._auto_profile_reset_switch)
        self._auto_profile_reset_row.set_activatable_widget(
            self._auto_profile_reset_switch
        )
        self._auto_profile_reset_row.set_visible(False)
        daemon_group.add(self._auto_profile_reset_row)
        # Not a row: AdwPreferencesGroup shows it below all the rows.
        daemon_group.add(self._ancs_recovery_label)

        # Shown only when the backend reports the call-history keys.
        self._call_history_group = Adw.PreferencesGroup(
            title=_("Call History"),
            description=_(
                "Keeps the iPhone's recent calls (who called and when) under "
                "your local storage setting and can notify you about missed "
                "calls. It uses the iPhone's Sync Contacts permission and "
                "never places, answers, or listens to calls. Turning it off "
                "erases the retained calls."
            ),
        )
        self._call_history_group.set_visible(False)
        self._call_history_row = Adw.ActionRow(
            title=_("Keep the iPhone's Recent Calls"),
        )
        self._call_history_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._call_history_switch.connect(
            "notify::active", self._call_history_changed
        )
        self._call_history_row.add_suffix(self._call_history_switch)
        self._call_history_row.set_activatable_widget(self._call_history_switch)
        self._call_history_group.add(self._call_history_row)
        self._missed_call_popups_row = Adw.ActionRow(
            title=_("Notify Me About Missed Calls"),
        )
        self._missed_call_popups_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._missed_call_popups_switch.connect(
            "notify::active", self._missed_call_popups_changed
        )
        self._missed_call_popups_row.add_suffix(self._missed_call_popups_switch)
        self._missed_call_popups_row.set_activatable_widget(
            self._missed_call_popups_switch
        )
        self._call_history_group.add(self._missed_call_popups_row)

        self._battery_group = Adw.PreferencesGroup(title=_("Battery"))
        self._battery_warning_row = Adw.SwitchRow(
            title=_("Warn When the iPhone's Battery Runs Low"), use_markup=False,
        )
        self._battery_warning_row.connect("notify::active", self._battery_warning_changed)
        self._battery_group.add(self._battery_warning_row)
        self._battery_group.set_visible(False)
        # A feature switch: shown even when the Battery group above is not.
        self._usb_charging_group = Adw.PreferencesGroup(title=_("Charging"))
        self._usb_charging_group.add(self.features.row(
            usb_charging_view.FEATURE, usb_charging_view.title(),
            usb_charging_view.description(),
        ))

        # Shown only when the backend reports the away-lock keys.
        self._proximity_lock_group = Adw.PreferencesGroup(
            title=_("Away Lock"),
            description=_(
                "A convenience, not a security feature: Bluetooth presence can "
                "be spoofed. BlueFerry never unlocks the desktop."
            ),
        )
        self._proximity_lock_group.set_visible(False)
        self._proximity_lock_row = Adw.ActionRow(
            title=_("Lock the Desktop When My iPhone Goes Away"),
        )
        self._proximity_lock_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._proximity_lock_switch.connect(
            "notify::active", self._proximity_lock_changed
        )
        self._proximity_lock_row.add_suffix(self._proximity_lock_switch)
        self._proximity_lock_row.set_activatable_widget(
            self._proximity_lock_switch
        )
        self._proximity_lock_group.add(self._proximity_lock_row)

        # Shown only when the status carries calls_enabled, as in the Qt client.
        self._calls_group = Adw.PreferencesGroup(
            title=_("Phone Calls"),
            description=_(
                "Experimental. While this is on, the iPhone's hands-free "
                "link stays connected to this computer, so calls can ring "
                "and be answered here and their audio plays here. Music "
                "stays on the iPhone. Working calls also need oFono set as "
                "the hands-free backend and BlueZ's own HFP plugin disabled; "
                "see \"Phone calls\" in the BlueFerry documentation. Make "
                "emergency calls on the iPhone itself."
            ),
        )
        self._calls_group.set_visible(False)
        self._calls_enabled_row = Adw.ActionRow(
            title=_("Enable Phone Calls Through This Computer"),
        )
        self._calls_enabled_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._calls_enabled_switch.connect(
            "notify::active", self._calls_enabled_changed
        )
        self._calls_enabled_row.add_suffix(self._calls_enabled_switch)
        self._calls_enabled_row.set_activatable_widget(
            self._calls_enabled_switch
        )
        self._calls_group.add(self._calls_enabled_row)


        # Opt-in Bluetooth tethering, shown only when the daemon offers
        # Tether1. Until it is enabled the daemon ignores PAN links.
        self._tether_group = Adw.PreferencesGroup(title=_("Internet Sharing"))
        self._tether_group.set_visible(False)
        self._tether_enable_row, self._tether_enable_switch = self._switch_row(
            _("Enable Bluetooth tethering"), self._tether_enable_changed
        )
        self._tether_connect_row, self._tether_connect_switch = self._switch_row(
            _("Share iPhone Internet"), self._tether_connect_changed
        )
        self._tether_connect_row.set_subtitle(
            _("Turn on Personal Hotspot on the iPhone first")
        )
        self._tether_auto_row, self._tether_auto_switch = self._switch_row(
            _("Connect automatically when the iPhone is connected"),
            self._tether_auto_changed,
        )
        self._tether_summary = Gtk.Label(wrap=True, xalign=0)
        self._tether_summary.set_margin_start(12)
        self._tether_summary.set_margin_end(12)
        self._tether_summary.set_margin_top(6)
        self._tether_summary.set_margin_bottom(6)
        for widget in (
            self._tether_enable_row, self._tether_connect_row,
            self._tether_auto_row, self._tether_summary,
        ):
            self._tether_group.add(widget)

        # Speaker and microphone for calls; only while calls are on and the
        # daemon reports the saved choices (calls_audio_output).
        self._call_audio_group = Adw.PreferencesGroup(
            description=call_audio_view.settings_hint(),
        )
        self._call_audio_group.set_visible(False)
        self._call_audio_devices: dict = {}
        self._call_audio_saving = False
        self.call_audio_rows = {
            direction: DeviceRow(self._call_audio_chosen)
            for direction in call_audio_view.DIRECTIONS
        }
        for row in self.call_audio_rows.values():
            self._call_audio_group.add(row.row)
        # Replies offered when declining a call with a message; only for
        # daemons that report calls_quick_replies (calls on).
        self.quick_replies = QuickRepliesEditor(client, self._toast, on_saved=self._refresh)

        # Shown only for daemons that report the contact-photo opt-in.
        self._photos_group = Adw.PreferencesGroup(
            title=_("Contact Photos"),
            description=_(
                "Photos are kept with your contacts and arrive with the next "
                "contact sync. Turning this off erases them."
            ),
        )
        self._photos_row = Adw.ActionRow(title=_("Show Contact Photos"))
        self._photos_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._photos_switch.connect("notify::active", self._contact_photos_changed)
        self._photos_row.add_suffix(self._photos_switch)
        self._photos_row.set_activatable_widget(self._photos_switch)
        self._photos_group.add(self._photos_row)
        self._photos_group.set_visible(False)

        # Shown only for daemons that report the one-time code opt-in.
        self._otp_group = Adw.PreferencesGroup(
            title=_("One-Time Codes"),
            description=_(
                "Codes are not stored or logged. Turning this off clears a copied "
                "code that is still on the clipboard."
            ),
        )
        self._otp_row = Adw.ActionRow(
            title=_("Copy One-Time Codes"),
            subtitle=_(
                "From new messages of senders not in your contacts, never group chats"
            ),
        )
        self._otp_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._otp_switch.connect("notify::active", self._otp_autocopy_changed)
        self._otp_row.add_suffix(self._otp_switch)
        self._otp_row.set_activatable_widget(self._otp_switch)
        self._otp_group.add(self._otp_row)
        self._otp_group.set_visible(False)

        data_group = Adw.PreferencesGroup(title=_("Local Data"))
        history_model = Gtk.StringList.new(
            [
                _("Encrypted with Desktop Keyring"),
                _("Unencrypted Local Data"),
                _("Do Not Retain Local Data"),
            ]
        )
        self._storage_policy_row = Adw.ComboRow(
            title=_("Storage"), use_markup=False,
            subtitle=_("Protects message history and cached contacts"),
            model=history_model,
        )
        self._storage_policy_row.connect("notify::selected", self._storage_policy_changed)
        data_group.add(self._storage_policy_row)
        self._events_row = Adw.ActionRow(title=_("History Events"))
        data_group.add(self._events_row)
        clear_row = Adw.ActionRow(
            title=_("Clear Local History"),
            subtitle=_("Does not delete contacts or messages from the iPhone"),
        )
        clear_button = Gtk.Button(
            label=_("Clear"),
            valign=Gtk.Align.CENTER,
            css_classes=["destructive-action"],
        )
        clear_button.connect("clicked", self._confirm_clear_history)
        clear_row.add_suffix(clear_button)
        data_group.add(clear_row)
        # Shown while saved data cannot be opened, e.g. after its keyring
        # key was lost; the subtitle carries the backend's explanation.
        self._storage_reset_row = Adw.ActionRow(
            title=_("Reset Local Storage"), use_markup=False, visible=False,
        )
        self._storage_reset_button = Gtk.Button(
            label=_("Reset"),
            valign=Gtk.Align.CENTER,
            css_classes=["destructive-action"],
        )
        self._storage_reset_button.connect("clicked", self._confirm_storage_reset)
        self._storage_reset_row.add_suffix(self._storage_reset_button)
        data_group.add(self._storage_reset_row)

        about_group = Adw.PreferencesGroup()
        version_row = Adw.ActionRow(
            title=_("Version"), subtitle=__version__, use_markup=False,
            css_classes=["property"],
        )
        about_group.add(version_row)
        self._service_row = Adw.ActionRow(
            title=_("Background Service"), subtitle=service_state(False),
            use_markup=False, css_classes=["property"],
        )
        about_group.add(self._service_row)
        self._service_row.add_suffix(self.features.restart_button())
        about_links = Adw.PreferencesGroup()
        for title, action in (
            (_("About BlueFerry"), "app.about"),
            (_("Keyboard Shortcuts"), "app.shortcuts"),
            (_("Quit"), "app.quit"),
        ):
            row = Adw.ActionRow(title=title, activatable=True, action_name=action)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            about_links.add(row)

        for key, groups in (
            ("phone", (
                self._hardware_group, self._pairing_group, self._paired_group,
                self._iphone_setup_group, daemon_group, self.doctor.group,
                contacts_group, self._photos_group, self._remove_group,
            )),
            ("notifications", (
                notification_group, self.muted_apps.group,
                *self.notification_rules.groups, content_group, history_group,
            )),
            ("calls", (
                self._calls_group, self._call_audio_group, self.quick_replies.group,
                self._call_history_group,
                self._battery_group, self._usb_charging_group,
                self._phone_audio_group, self._media_group,
            )),
            ("network", (self._tether_group,)),
            ("security", (self._otp_group, self._proximity_lock_group, data_group)),
            ("about", (about_group, about_links)),
        ):
            for group in groups:
                self.pages[key].add(group)
        self.plugins = PluginSettingsPage(
            self, self.pages["plugins"], plugin_settings or default_model(client),
        )
        self.connect("notify::visible-page-name", lambda *_args: self._plugins_shown())
        self.connect("map", lambda _dialog: self._plugins_shown())
        self.connect("closed", self._closed)

        client.connect("availability-changed", lambda *_: self._refresh_all())
        client.connect("status-invalidated", self._status_invalidated)
        client.connect("tether-invalidated", lambda *_: self._refresh_tether())
        self._load_setup_state()
        if self._setup.configuration().configured:
            self._refresh_all()

    def _refresh_all(self) -> None:
        self._refresh()
        self._refresh_tether()

    @staticmethod
    def _switch_row(title: str, changed) -> tuple[Adw.ActionRow, Gtk.Switch]:
        row = Adw.ActionRow(title=title)
        switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        switch.connect("notify::active", changed)
        row.add_suffix(switch)
        row.set_activatable_widget(switch)
        return row, switch

    def _plugins_shown(self) -> None:
        # Like the Qt page: the plugins are read whenever the category opens.
        if self.get_mapped() and self.get_visible_page_name() == "plugins":
            self.plugins.shown()

    def _closed(self, _dialog) -> None:
        self.features.stop()
        self.plugins.stop()

    def show_toast(self, text: str) -> None:
        self.add_toast(Adw.Toast(title=text, use_markup=False))

    def open(self, parent: Gtk.Widget, category: str = "") -> None:
        """Present on ``category`` (or the last page) with fresh switches."""
        if category:
            self.set_visible_page_name(category)
        self.features.load()
        self.muted_apps.load()
        self._load_call_audio_devices()
        self.present(parent)

    def _selected_device(self) -> PairedDevice | None:
        selected = self._device_row.get_selected()
        return self._devices[selected] if selected < len(self._devices) else None

    def _configured_device(self) -> PairedDevice | None:
        mac = self._configuration.mac if self._configuration else ""
        return next(
            (device for device in self._devices if device.mac.casefold() == mac.casefold()),
            None,
        )

    def _update_phone_controls(self) -> None:
        configured = bool(self._configuration and self._configuration.configured)
        capabilities = self._compatibility
        self._hardware_group.set_visible(
            capabilities is None or not capabilities.available or not capabilities.pairing_ready
        )
        self._connection_group.set_visible(configured)
        self._contacts_group.set_visible(configured)
        self._remove_group.set_visible(configured)
        self._device_row.set_visible(bool(self._devices))
        selected = self._selected_device()
        self._forget_row.set_visible(
            bool(selected and selected.paired and _is_saved_device(self._configuration, selected))
        )
        self._scan_button.set_label(_("Scan Again") if self._devices else _("Scan for iPhone"))
        if self._devices:
            self._scan_button.remove_css_class("suggested-action")
        else:
            self._scan_button.add_css_class("suggested-action")
        self._pairing_group.set_visible(not configured)
        self._paired_group.set_visible(configured)
        device = self._configured_device()
        self._paired_row.set_title(device.name if device else _("Paired iPhone"))
        self._render_reconnect(self._last_status.to_dict())
        self._unpair_button.set_sensitive(configured and not self._setup_spinner.get_spinning())
        self._update_iphone_setup_tasks()

    def _update_iphone_setup_tasks(self) -> None:
        configured = bool(self._configuration and self._configuration.configured)
        notifications_supported = bool(
            self._compatibility and self._compatibility.notifications_supported
        )
        if self._configuration and self._configuration.saved:
            notifications_supported = (
                notifications_supported and self._configuration.ancs_enabled
            )
        limited_ancs = bool(
            self._last_status.ancs_limited_controller
            or (self._compatibility and self._compatibility.ancs_limited_controller)
        )
        if (
            limited_ancs
            and NOTIFICATION_ACCESS not in self._last_status.verified_iphone_setup
        ):
            notifications_supported = False
        remaining = set(
            remaining_iphone_setup_tasks(
                self._last_status.verified_iphone_setup,
                live=self._last_status.to_dict(),
                notifications_supported=notifications_supported,
            )
        ) if configured and self._compatibility and self._compatibility.pairing_ready else set()
        for key, row in self._iphone_setup_rows.items():
            row.set_visible(key in remaining)
            if key == MESSAGE_NOTIFICATIONS and key in remaining:
                delivery_pending = (
                    self._last_status.map and self._last_status.extra.get("mns_connected") is False
                )
                row.set_subtitle(GLib.markup_escape_text(
                    _("Waiting for incoming messages to connect. If this persists, "
                      "run blueferry doctor to check the notification server.")
                    if delivery_pending else _("Required for SMS & iMessage")
                ))
            if key == NOTIFICATION_ACCESS and key in remaining:
                row.set_subtitle(GLib.markup_escape_text(
                    ancs_unavailable_detail(status=self._last_status.to_dict())
                ))
        self._iphone_setup_group.set_visible(
            configured and bool(remaining)
            and not reconnect_view(self._last_status.to_dict()).attention
        )

    def _set_pairing_busy(self, busy: bool) -> None:
        self._setup_spinner.set_spinning(busy)
        self._activate_button.set_sensitive(not busy)
        self._scan_button.set_sensitive(not busy)
        self._adapter_row.set_sensitive(not busy)
        automatic_compatibility = bool(
            self._compatibility
            and not self._compatibility.notifications_supported
        )
        self._compatibility_switch.set_sensitive(
            not busy and not automatic_compatibility
        )
        self._explicit_pairing_switch.set_sensitive(not busy)
        selected = self._selected_device()
        self._pair_button.set_sensitive(
            not busy and bool(selected)
            and bool(self._compatibility and self._compatibility.pairing_ready)
        )
        self._pair_button.set_label(
            _("Use Existing Pairing") if selected and selected.paired else _("Pair Selected iPhone")
        )
        self._forget_button.set_sensitive(
            not busy
            and bool(
                selected
                and selected.paired
                and _is_saved_device(getattr(self, "_configuration", None), selected)
            )
        )
        self._update_phone_controls()

    def _selection_changed(self) -> None:
        self._set_pairing_busy(False)
        self._update_onboarding()

    def _pairing_mode_changed(self, *_args) -> None:
        if self._applying_pairing_mode:
            return
        self._compatibility_override = self._compatibility_switch.get_active()
        self._set_pairing_busy(False)
        if self._compatibility is not None:
            self._apply_bluetooth_support_status(self._compatibility)
        self._update_onboarding()

    def _explicit_pairing_changed(self, *_args) -> None:
        if not self._applying_pairing_mode and self._compatibility is not None:
            self._explicit_pairing_overrides[self._compatibility.adapter] = (
                self._explicit_pairing_switch.get_active()
            )

    def _apply_bluetooth_support_status(self, compatibility) -> None:
        active = compatibility.notifications_active
        compatibility_mode = self._compatibility_switch.get_active()
        if compatibility_mode:
            self._bluez_row.set_subtitle(
                _("Not required in compatibility mode")
            )
        elif not compatibility.notifications_supported:
            self._bluez_row.set_subtitle(
                getattr(compatibility, "bluez_activation_hint", "")
                or _("Not required; per-app notifications are unsupported")
            )
        else:
            self._bluez_row.set_subtitle(
                _("Active") if active else _("A one-time Bluetooth restart is required")
            )
        self._bluez_row.set_visible(not active and not compatibility_mode)
        self._activate_button.set_visible(
            not compatibility_mode
            and compatibility.notifications_supported
            and not active
        )

    def _selected_adapter_name(self) -> str:
        if self._compatibility is None:
            return ""
        return self._compatibility.adapter

    def _apply_compatibility(self, compatibility) -> None:
        self._compatibility = compatibility
        adapters = list(compatibility.adapters)
        self._applying_adapter = True
        if len(adapters) > 1:
            self._adapter_row.set_visible(True)
            labels = [option.label for option in adapters]
            self._adapter_model.splice(0, self._adapter_model.get_n_items(), labels)
            selected = next(
                (index for index, option in enumerate(adapters)
                 if option.name == compatibility.adapter),
                0,
            )
            self._adapter_row.set_selected(selected)
        else:
            self._adapter_row.set_visible(False)
        self._hardware_row.set_visible(True)
        if not compatibility.available:
            hardware = _("Capabilities could not be verified; pairing is still available")
        elif not compatibility.hardware_supported:
            hardware = compatibility.issue
        elif compatibility.notifications_supported:
            hardware = _("Compatible")
        else:
            hardware = _("Compatible for Messages and Contacts")
        self._hardware_row.set_subtitle(
            _("{adapter} — {status}").format(
                adapter=compatibility.adapter or _("No Adapter"),
                status=hardware,
            )
        )
        self._applying_adapter = False
        self._applying_pairing_mode = True
        self._compatibility_switch.set_active(
            self._compatibility_override
            or not compatibility.notifications_supported
        )
        self._explicit_pairing_switch.set_active(
            self._explicit_pairing_overrides.get(
                compatibility.adapter, compatibility.explicit_pairing_default,
            )
        )
        self._applying_pairing_mode = False
        self._apply_bluetooth_support_status(compatibility)

    def _adapter_changed(self, *_args) -> None:
        if self._applying_adapter or self._compatibility is None:
            return
        adapters = list(self._compatibility.adapters)
        index = self._adapter_row.get_selected()
        if index >= len(adapters):
            return
        name = adapters[index].name
        if name == self._compatibility.adapter:
            return

        def loaded(compatibility) -> None:
            had_devices = bool(self._devices)
            self._apply_compatibility(compatibility)
            self._set_pairing_busy(False)
            self._update_onboarding()
            self._load_devices(scan=False)
            if had_devices:
                self._toast(_("Scan again to find an iPhone on this controller"))

        self._run_setup(lambda: self._setup.compatibility(name), loaded)

    def _run_setup(self, operation, on_done) -> None:
        """Run blocking BlueZ setup work away from GTK's main loop."""
        self._set_pairing_busy(True)

        self._setup_runner.run(
            operation,
            lambda value: self._setup_completed(on_done, value),
            self._setup_failed,
        )

    def _refresh_issue_offer(self, report_path: str = "") -> None:
        path = report_path.strip()
        if not path:
            found = issue_report()
            path = str(found) if found is not None else ""
        self._pairing_issue_report = path
        self._issue_row.set_visible(bool(path))

    def _file_pairing_issue(self, _button) -> None:
        path = self._pairing_issue_report
        if not path:
            return
        dialog = Adw.AlertDialog(
            heading=_("Report Pairing Issue"),
            body=_(
                "A pairing report was saved at {path}. Attach that file to a "
                "GitHub issue and include the iPhone model and iOS version."
            ).format(path=path),
            heading_use_markup=False,
            body_use_markup=False,
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("open", _("Open GitHub"))
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)

        def responded(_current, response: str) -> None:
            if response != "open":
                return
            try:
                Gio.AppInfo.launch_default_for_uri(issue_url(path), None)
            except Exception:
                self._toast(_("Could not open GitHub. The report is at {path}.").format(path=path))

        dialog.connect("response", responded)
        dialog.present(self.get_root())

    def _setup_failed(self, message: str) -> bool:
        self._set_pairing_busy(False)
        self._refresh_issue_offer()
        self._toast(_("Setup failed: {error}").format(error=message))
        return False

    def _setup_completed(self, on_done, value) -> bool:
        self._set_pairing_busy(False)
        on_done(value)
        return False

    def _load_setup_state(self, *, scan_after: bool = False) -> None:
        def operation():
            adapter = self._selected_adapter_name() or None
            return self._setup.compatibility(adapter), self._setup.configuration()

        def loaded(value) -> None:
            compatibility, configuration = value
            self._configuration = configuration
            self._setup_loaded = True
            self._apply_compatibility(compatibility)
            self._set_pairing_busy(False)
            self._update_phone_controls()
            # Configuration and daemon status load independently. Re-render
            # status-dependent setup guidance after both sides are available.
            self._apply_status(self._last_status)
            self._update_onboarding()
            self._refresh_issue_offer(configuration.pairing_issue_report)
            if scan_after or not self._devices:
                self._load_devices(scan=scan_after)

        self._run_setup(operation, loaded)

    def _confirm_activate_bluez(self, _button) -> None:
        dialog = Adw.AlertDialog(
            heading=_("Restart Bluetooth?"),
            body=_(
                "This restarts Bluetooth once and briefly disconnects headphones, "
                "keyboards, and other Bluetooth devices. Polkit may ask for authentication."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("restart", _("Restart Bluetooth"))
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("restart", Adw.ResponseAppearance.SUGGESTED)

        def responded(_current, response: str) -> None:
            if response != "restart":
                return

            def activated(_value) -> None:
                self._toast(_("Bluetooth support activated"))
                self._load_setup_state(scan_after=True)

            self._run_setup(self._setup.activate_bluez, activated)

        dialog.connect("response", responded)
        dialog.present(self.get_root())

    def _load_devices(self, *, scan: bool) -> None:
        def loaded(devices: list[PairedDevice]) -> None:
            selected_adapter = self._compatibility.adapter if self._compatibility else ""
            self._devices = iphone_candidates(
                devices,
                adapter=selected_adapter,
                configured_mac=(self._configuration.mac if self._configuration else ""),
                include_unpaired=scan,
            )
            labels = []
            for item in self._devices:
                if item.paired:
                    template = _("{name} — {mac} (paired)")
                else:
                    template = _("{name} — {mac}")
                labels.append(template.format(name=item.name, mac=item.mac))
            self._device_model.splice(
                0,
                self._device_model.get_n_items(),
                labels,
            )
            self._device_row.set_selected(0 if self._devices else Gtk.INVALID_LIST_POSITION)
            self._set_pairing_busy(False)
            self._update_phone_controls()
            self._update_onboarding()
            if scan and not self._devices:
                self._toast(
                    _(
                        "No Bluetooth devices found; unlock the iPhone and keep "
                        "Bluetooth settings open"
                    )
                )

        adapter = self._selected_adapter_name() or None
        self._run_setup(
            lambda: self._setup.devices(
                scan_seconds=DISCOVERY_SECONDS if scan else 0, adapter=adapter,
            ),
            loaded,
        )

    def _complete_pairing(self, _button) -> None:
        device = self._selected_device()
        if not device:
            self._toast(_("Scan for and select an iPhone first"))
            return
        # Capture choices on the GTK thread before confirmation or worker
        # dispatch, so a later refresh cannot change this pairing request.
        compatibility_mode = self._compatibility_switch.get_active()
        explicit_pairing = self._explicit_pairing_switch.get_active()
        configuration = self._configuration
        if device.paired or configuration is None or not configuration.saved:
            self._start_pairing(
                device,
                compatibility_mode=compatibility_mode,
                explicit_pairing=explicit_pairing,
            )
            return

        dialog = Adw.AlertDialog(
            heading=_("Replace the Saved iPhone?"),
            body=_(
                "Pairing this iPhone will remove BlueFerry's saved phone and "
                "its local Bluetooth bond. Before continuing, also forget this "
                "computer in the old iPhone's Bluetooth settings."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("replace", _("Replace and Pair"))
        dialog.set_close_response("cancel")
        dialog.set_response_appearance(
            "replace", Adw.ResponseAppearance.DESTRUCTIVE
        )

        def responded(_current, response: str) -> None:
            if response == "replace":
                self._start_pairing(
                    device,
                    replace_saved_mac=configuration.mac,
                    compatibility_mode=compatibility_mode,
                    explicit_pairing=explicit_pairing,
                )

        dialog.connect("response", responded)
        dialog.present(self.get_root())

    def _start_pairing(
        self,
        device: PairedDevice,
        *,
        compatibility_mode: bool,
        explicit_pairing: bool,
        replace_saved_mac: str = "",
    ) -> None:
        self._toast(_("Activating Bluetooth, then starting secure pairing…"))

        def completed(result) -> None:
            self._configuration = ConfigurationState(
                configured=True,
                mac=device.mac,
                adapter=device.adapter_path.rsplit("/", 1)[-1],
                path="",
                saved=True,
                bonded=True,
                ancs_enabled=result.ancs_enabled,
            )
            if result.ancs_enabled and not result.ancs_ready:
                message = _(
                    "Paired. iPhone notification access is still "
                    "settling. Keep Bluetooth settings open."
                )
            else:
                message = _("Paired. Checking iPhone services…")
            self._toast(message)
            self._refresh_issue_offer()
            self._load_devices(scan=False)
            self._update_onboarding()
            self._refresh()

        def confirm(passkey: int | None) -> bool:
            decided = threading.Event()
            accepted = False

            def present_confirmation() -> bool:
                dialog = Adw.AlertDialog(
                    heading=(
                        _("Do the Bluetooth codes match?")
                        if passkey is not None
                        else _("Approve Bluetooth pairing?")
                    ),
                    body=(
                        _("Confirm that {passkey} is shown on both this computer "
                          "and the iPhone.").format(passkey=f"{passkey:06d}")
                        if passkey is not None
                        else _("Approve only if you started this pairing from BlueFerry.")
                    ),
                )
                dialog.add_response("reject", _("Cancel Pairing"))
                dialog.add_response(
                    "accept",
                    _("Codes Match") if passkey is not None else _("Approve Pairing"),
                )
                dialog.set_close_response("reject")
                dialog.set_response_appearance(
                    "accept", Adw.ResponseAppearance.SUGGESTED
                )

                def responded(_current, response: str) -> None:
                    nonlocal accepted
                    accepted = response == "accept"
                    decided.set()

                dialog.connect("response", responded)
                dialog.present(self.get_root())
                return GLib.SOURCE_REMOVE

            GLib.idle_add(present_confirmation)
            # BlueZ's agent request timeout is 60 seconds. Return a secure
            # rejection if the window disappears or the UI never answers.
            return decided.wait(60.0) and accepted

        def display(passkey: int) -> None:
            GLib.idle_add(
                self._toast,
                _("Bluetooth pairing code: {passkey}").format(
                    passkey=f"{passkey:06d}"
                ),
            )

        self._run_setup(
            lambda: self._setup.complete_isolated(
                device.mac,
                confirmation=confirm,
                display=display,
                adapter=device.adapter_path.rsplit("/", 1)[-1],
                replace_saved_mac=replace_saved_mac,
                compatibility_mode=compatibility_mode,
                explicit_pairing=explicit_pairing,
            ),
            completed,
        )

    def _confirm_forget(self, _button) -> None:
        if not (self._configuration and self._configuration.saved and self._configuration.mac):
            return
        mac = self._configuration.mac
        device = self._configured_device()
        if device is None:
            selected = self._selected_device()
            if _is_saved_device(self._configuration, selected):
                device = selected
        dialog = Adw.AlertDialog(
            heading=_("Unpair {name}?").format(name=device.name if device else _("this iPhone")),
            body=_(
                "This removes the Bluetooth pairing from this computer. "
                "For a clean re-pair, also forget this computer in the iPhone's Bluetooth settings."
            ),
            heading_use_markup=False,
            body_use_markup=False,
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("forget", _("Unpair"))
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("forget", Adw.ResponseAppearance.DESTRUCTIVE)

        def responded(_current, response: str) -> None:
            if response == "forget":

                def forgotten(_value) -> None:
                    self._configuration = ConfigurationState(
                        configured=False,
                        mac="",
                        adapter=(self._compatibility.adapter if self._compatibility else ""),
                        path="",
                    )
                    self._apply_status(BackendStatus())
                    self._refresh_issue_offer()
                    self._load_devices(scan=False)
                    self._update_phone_controls()

                self._run_setup(
                    lambda: self._setup.forget(
                        mac,
                        adapter=(
                            self._configuration.adapter
                            if self._configuration
                            else None
                        ) or None,
                    ),
                    forgotten,
                )

        dialog.connect("response", responded)
        dialog.present(self.get_root())

    def _refresh(self) -> None:
        self._client.get_status_async(self._apply_status, self._status_failed)

    def _status_invalidated(self, _client) -> None:
        self._refresh()

    # ---- opt-in tethering ------------------------------------------------

    def _refresh_tether(self) -> None:
        # A transient read failure keeps the last known state.
        self._client.get_tether_async(self._apply_tether, lambda _message: None)

    def _apply_tether(self, tether: TetherStatus | None) -> bool:
        self._tether = tether
        controls = tether_controls(
            tether, reachable=self._last_status.daemon, pending=self._tether_pending,
        )
        self._applying_tether = True
        self._tether_group.set_visible(controls.group_visible)
        self._tether_enable_switch.set_active(controls.enable_active)
        self._tether_enable_row.set_sensitive(controls.enable_sensitive)
        self._tether_connect_row.set_visible(controls.connect_visible)
        self._tether_connect_switch.set_active(controls.connect_active)
        self._tether_connect_row.set_sensitive(controls.connect_sensitive)
        self._tether_auto_row.set_visible(controls.auto_visible)
        self._tether_auto_switch.set_active(controls.auto_active)
        self._tether_auto_row.set_sensitive(controls.auto_sensitive)
        self._applying_tether = False
        self._tether_summary.set_label(controls.summary)
        if controls.warning:
            self._tether_summary.add_css_class("warning")
        else:
            self._tether_summary.remove_css_class("warning")
        return False

    def _tether_request(self, start) -> None:
        if self._tether_pending:
            # One request at a time; snap the switch back to the daemon state.
            self._apply_tether(self._tether)
            return
        self._tether_pending = True
        self._apply_tether(self._tether)

        def done(value: TetherStatus | None) -> None:
            self._tether_pending = False
            self._apply_tether(value)

        def failed(error: str) -> None:
            self._tether_pending = False
            self._toast(_("Tethering request failed: {error}").format(error=error))
            self._apply_tether(self._tether)
            self._refresh_tether()

        start(done, failed)

    def _tether_enable_changed(self, _switch, _property) -> None:
        if self._applying_tether:
            return
        enabled = self._tether_enable_switch.get_active()
        autoconnect = bool(self._tether and self._tether.autoconnect)
        self._tether_request(
            lambda done, failed: self._client.configure_tether_async(
                enabled, autoconnect, done, failed
            )
        )

    def _tether_connect_changed(self, _switch, _property) -> None:
        if self._applying_tether:
            return
        connected = self._tether_connect_switch.get_active()
        self._tether_request(
            lambda done, failed: self._client.set_tether_connected_async(
                connected, done, failed
            )
        )

    def _tether_auto_changed(self, _switch, _property) -> None:
        if self._applying_tether:
            return
        autoconnect = self._tether_auto_switch.get_active()
        self._tether_request(
            lambda done, failed: self._client.configure_tether_async(
                True, autoconnect, done, failed
            )
        )

    def _status_failed(self, message: str) -> bool:
        self._apply_status(BackendStatus(extra={"error": message}))
        return False

    def _apply_status(self, status: BackendStatus) -> bool:
        # Re-rendering the last status after a failed save is not news: only
        # a new status can end a manual reconnect.
        fresh = status is not self._last_status
        self._last_status = status
        values = status.to_dict()
        if fresh:
            error = self._manual_reconnect.follow(values)
            if error:
                self._toast(error)
        self._render_reconnect(values)
        reachable = status.daemon
        self._client.record_status(status)
        self.features.set_daemon(reachable)
        self._service_row.set_subtitle(service_state(reachable))
        self._daemon_row.set_subtitle(connection_subtitle(values, reachable=reachable))
        self._daemon_icon.set_from_icon_name(
            "emblem-ok-symbolic" if reachable else "dialog-warning-symbolic"
        )

        healthy = status.map and values.get("mns_connected") is not False
        if map_connection_refused(values):
            map_subtitle = map_connection_refused_message()
        elif status.map and not healthy:
            map_subtitle = _("Connected for sending. Waiting for incoming messages.")
        elif healthy:
            map_subtitle = _("Connected")
        else:
            map_subtitle = _("Waiting for iPhone")
        self._map_row.set_subtitle(map_subtitle)
        self._map_icon.set_from_icon_name(
            "emblem-ok-symbolic" if healthy else "dialog-warning-symbolic"
        )

        pbap_connected = bool(values.get("pbap"))
        self._pbap_row.set_subtitle(_("Connected") if pbap_connected else _("Unavailable"))
        self._pbap_icon.set_from_icon_name(
            "emblem-ok-symbolic" if pbap_connected else "dialog-warning-symbolic"
        )

        ancs_connected = bool(values.get("ancs"))
        ancs_expected = bool(
            self._configuration
            and self._configuration.configured
            and self._configuration.ancs_enabled
            and (
                self._compatibility is None
                or self._compatibility.notifications_supported
            )
        )
        self._update_iphone_setup_tasks()
        show_ancs_recovery = bool(
            status.map and status.pbap and not ancs_connected and ancs_expected
            and not self._iphone_setup_group.get_visible()
            and not reconnect_view(values).attention
        )
        limited_ancs = bool(
            status.ancs_limited_controller
            or (self._compatibility and self._compatibility.ancs_limited_controller)
        )
        controller_vendor = status.controller_vendor or (
            self._compatibility.controller_vendor if self._compatibility else ""
        )
        if ancs_connected:
            ancs_subtitle = _("Connected")
        elif limited_ancs:
            ancs_subtitle = _("Expected on this adapter")
        else:
            ancs_subtitle = _("Unavailable")
        self._ancs_row.set_subtitle(ancs_subtitle)
        if ancs_connected or limited_ancs:
            self._ancs_icon.set_from_icon_name("emblem-ok-symbolic")
        else:
            self._ancs_icon.set_from_icon_name("dialog-warning-symbolic")
        self._ancs_recovery_label.set_label(
            ancs_unavailable_detail(
                status=values,
                limited=limited_ancs,
                vendor=controller_vendor,
            )
        )
        self._ancs_recovery_label.set_visible(show_ancs_recovery)
        self._contacts_row.set_subtitle(str(status.contacts))
        self._events_row.set_subtitle(str(status.events))
        policy = status.notification_policy
        selected = {"all": 0, "messages": 1, "none": 2}.get(policy, 1)
        self._applying_notification_policy = True
        self._notification_policy_row.set_selected(selected)
        self._notification_policy_row.set_sensitive(reachable)
        self._applying_notification_policy = False
        self._applying_contacts_only_notifications = True
        self._contacts_only_switch.set_active(
            status.contacts_only_notifications
        )
        self._contacts_only_row.set_sensitive(
            reachable and policy != "none"
        )
        self._applying_contacts_only_notifications = False
        self._apply_ancs_actions(status, reachable)
        self.notification_rules.apply(status, reachable)
        self.muted_apps.apply(status, reachable)
        self._apply_mirror_removals(status, reachable)
        self._apply_battery_warning(status, values, reachable)
        self._apply_media_switches(status, reachable)
        self._apply_phone_audio(status, reachable)
        self._apply_connection_switches(status, reachable)
        self._apply_call_history_switches(status, reachable)
        self._proximity_lock_group.set_visible("proximity_lock" in status.extra)
        self._applying_proximity_lock = True
        self._show_saved_choice(
            self._proximity_lock_switch,
            self._proximity_lock_choice,
            status.extra.get("proximity_lock_enabled") is True,
        )
        grace = clamp_grace(status.extra.get("proximity_lock_grace_sec"))
        self._proximity_lock_row.set_subtitle(
            ngettext(
                "Locks after {seconds} second away",
                "Locks after {seconds} seconds away",
                grace,
            ).format(seconds=grace)
        )
        self._proximity_lock_row.set_sensitive(
            reachable and not self._proximity_lock_choice.saving
        )
        self._applying_proximity_lock = False
        self._calls_group.set_visible("calls_enabled" in values)
        self._applying_calls_enabled = True
        self._show_saved_choice(
            self._calls_enabled_switch,
            self._calls_enabled_choice,
            status.calls_enabled is True,
        )
        self._calls_enabled_row.set_sensitive(
            reachable and not self._calls_enabled_choice.saving
        )
        self._applying_calls_enabled = False
        self._apply_call_audio(values, reachable)
        self.quick_replies.apply(values, reachable)
        self._apply_contact_photos(status, reachable=reachable)
        self._apply_otp_autocopy(status, reachable=reachable)
        self._applying_storage_policy = True
        selected_storage = {
            "encrypted": 0,
            "plaintext": 1,
            "none": 2,
        }.get(status.storage_policy, 0)
        self._storage_policy_row.set_selected(selected_storage)
        self._storage_policy_row.set_sensitive(reachable)
        self._applying_storage_policy = False
        locked = status.storage_policy == "encrypted" and status.storage_state != "ready"
        offered = status.extra.get("storage_reset") is True
        # Why local data is unavailable, such as an unreadable settings file;
        # the reset row carries it when it is shown.
        unavailable = reachable and status.storage_state not in {"ready", "disabled"}
        self._storage_policy_row.set_subtitle(
            status.storage_detail if unavailable and status.storage_detail and not offered
            else _("Protects message history and cached contacts")
        )
        self._storage_reset_row.set_visible(offered)
        self._storage_reset_row.set_subtitle(status.storage_detail)
        self._storage_reset_button.set_sensitive(reachable)
        if reachable and locked and not self._storage_unlock_attempted:
            self._storage_unlock_attempted = True
            self._unlock_storage()
        self._update_onboarding()
        self._refresh_issue_offer()
        if self._tether is not None:
            # Sensitivity follows daemon reachability.
            self._apply_tether(self._tether)
        return False

    def _render_reconnect(self, values: dict) -> None:
        view = reconnect_view(values)
        if view.available:
            subtitle = self._manual_reconnect.hint(view)
        else:
            subtitle = _("Connected") if values.get("map") else _("Waiting for iPhone")
        self._paired_row.set_subtitle(subtitle)
        if view.attention:
            self._reconnect_button.add_css_class("suggested-action")
        else:
            self._reconnect_button.remove_css_class("suggested-action")
        self._reconnect_button.set_visible(
            view.offered and values.get("bluez_unresponsive") is not True
        )

    def _reconnect_phone(self, button) -> None:
        button.set_sensitive(False)

        def answered(result: object) -> None:
            button.set_sensitive(True)
            error = self._manual_reconnect.answered(result)
            if error:
                self._toast(error)
            self._render_reconnect(self._last_status.to_dict())
            self._refresh()

        def failed(error: str) -> None:
            button.set_sensitive(True)
            self._toast(error)

        self._client.reconnect_phone_async(answered, failed)

    def _notification_policy_changed(self, _row, _property) -> None:
        if self._applying_notification_policy:
            return
        selected = self._notification_policy_row.get_selected()
        policy = {0: "all", 1: "messages", 2: "none"}.get(selected)
        if policy is None:
            return
        self._notification_policy_row.set_sensitive(False)

        def saved(_value: str) -> None:
            self._toast(_("Desktop notification preference saved"))
            self._refresh()

        def failed(error: str) -> None:
            self._toast(_("Could not save notification preference: {error}").format(error=error))
            self._apply_status(self._last_status)

        self._client.set_notification_policy_async(policy, saved, failed)

    def _contacts_only_notifications_changed(
        self, _switch, _property
    ) -> None:
        if self._applying_contacts_only_notifications:
            return
        enabled = self._contacts_only_switch.get_active()
        self._contacts_only_row.set_sensitive(False)

        def saved(_value: bool) -> None:
            self._toast(_("Message notification preference saved"))
            self._refresh()

        def failed(error: str) -> None:
            self._toast(
                _("Could not save notification preference: {error}").format(
                    error=error
                )
            )
            self._apply_status(self._last_status)

        self._client.set_contacts_only_notifications_async(
            enabled, saved, failed
        )

    def _apply_ancs_actions(self, status: BackendStatus, reachable: bool) -> None:
        preference = status.extra.get("ancs_actions_preference")
        self._ancs_actions_row.set_visible(isinstance(preference, bool))
        content_hidden = status.extra.get("notification_content_shown") is False
        if content_hidden:
            subtitle = _("Unavailable while notification content is hidden")
        elif status.notification_policy != "all":
            subtitle = _("Applies only to All iPhone Notifications")
        else:
            subtitle = _(
                "A click runs the action on the iPhone, for example answering "
                "or declining a call"
            )
        self._ancs_actions_row.set_subtitle(subtitle)
        self._applying_ancs_actions = True
        self._ancs_actions_switch.set_active(preference is True)
        # A saved "on" can always be switched off; switching on needs All
        # iPhone Notifications with content shown.
        self._ancs_actions_row.set_sensitive(
            reachable
            and (
                preference is True
                or (status.notification_policy == "all" and not content_hidden)
            )
        )
        self._applying_ancs_actions = False

    def _ancs_actions_changed(self, _switch, _property) -> None:
        if self._applying_ancs_actions:
            return
        enabled = self._ancs_actions_switch.get_active()
        self._ancs_actions_row.set_sensitive(False)

        def saved(_value: bool) -> None:
            self._toast(_("Action button preference saved"))
            self._refresh()

        def failed(error: str) -> None:
            self._toast(
                _("Could not save action button preference: {error}").format(
                    error=error
                )
            )
            self._apply_status(self._last_status)

        self._client.set_ancs_notification_actions_async(
            enabled, saved, failed
        )

    def _apply_mirror_removals(self, status: BackendStatus, reachable: bool) -> None:
        preference = status.extra.get("mirror_iphone_removals")
        self._mirror_removals_row.set_visible(isinstance(preference, bool))
        self._applying_mirror_removals = True
        self._show_saved_choice(
            self._mirror_removals_row, self._mirror_removals_choice, preference is True,
        )
        self._applying_mirror_removals = False
        self._mirror_removals_row.set_sensitive(
            reachable and not self._mirror_removals_choice.saving
        )

    def _quick_reply_loaded(self, values: dict) -> None:
        self._applying_quick_reply = True
        try:
            self.quick_reply_row.set_active(values.get(QUICK_REPLY) is True)
        finally:
            self._applying_quick_reply = False

    def _quick_reply_toggled(self, row, _property) -> None:
        if self._applying_quick_reply or self._ui_state is None:
            return
        self._ui_state.save(**{QUICK_REPLY: row.get_active()})

    def _mirror_removals_changed(self, row, _property) -> None:
        if self._applying_mirror_removals:
            return
        enabled = row.get_active()
        self._mirror_removals_choice.begin(enabled)
        row.set_sensitive(False)

        def saved(_value: bool) -> None:
            self._mirror_removals_choice.saved(enabled)
            self._toast(_("Notification sync preference saved"))
            self._refresh()

        def failed(error: str) -> None:
            self._mirror_removals_choice.failed()
            self._toast(
                _("Could not save notification sync preference: {error}").format(error=error)
            )
            self._apply_status(self._last_status)

        self._client.set_mirror_notification_removals_async(enabled, saved, failed)

    def _apply_battery_warning(self, status: BackendStatus, values: dict, reachable: bool) -> None:
        # As in the Qt client: shown only for daemons that report the setting.
        # BackendStatus always fills phone_battery_warning, so look for the
        # threshold the daemon sends along with it.
        self._battery_group.set_visible("phone_battery_warning_percent" in status.extra)
        percent = status.extra.get("phone_battery_warning_percent", 20)
        self._battery_warning_row.set_subtitle(
            _("One desktop notification per discharge, at {percent} % or less.").format(
                percent=percent,
            )
        )
        self._applying_battery_warning = True
        self._show_saved_choice(
            self._battery_warning_row, self._battery_warning_choice, status.phone_battery_warning,
        )
        self._applying_battery_warning = False
        self._battery_warning_row.set_sensitive(
            reachable and not self._battery_warning_choice.saving
        )

    def _battery_warning_changed(self, row, _property) -> None:
        if self._applying_battery_warning:
            return
        enabled = row.get_active()
        self._battery_warning_choice.begin(enabled)
        row.set_sensitive(False)

        def saved(_value: bool) -> None:
            self._battery_warning_choice.saved(enabled)
            self._toast(_("Battery warning preference saved"))
            self._refresh()

        def failed(error: str) -> None:
            self._battery_warning_choice.failed()
            self._toast(
                _("Could not save battery warning preference: {error}").format(error=error)
            )
            self._apply_status(self._last_status)

        self._client.set_phone_battery_warning_async(enabled, saved, failed)

    def _show_saved_choice(self, switch, choice: SavedChoice, reported: bool) -> None:
        """Set ``switch`` for a status reporting ``reported``."""
        shown, stale = choice.resolve(reported)
        switch.set_active(shown)
        if stale:
            self._refresh()

    def _apply_connection_switches(self, status: BackendStatus, reachable: bool) -> None:
        self._auto_profile_reset_row.set_visible("profile_reset_auto" in status.extra)
        self._applying_saved_switches = True
        self._show_saved_choice(
            self._auto_profile_reset_switch,
            self._auto_profile_reset_choice,
            status.extra.get("profile_reset_auto") is True,
        )
        self._applying_saved_switches = False
        self._auto_profile_reset_row.set_sensitive(
            reachable and not self._auto_profile_reset_choice.saving
        )

    def _apply_media_switches(self, status: BackendStatus, reachable: bool) -> None:
        # Older daemons report neither key; one before the MPRIS player
        # reports only the first.
        self._media_group.set_visible("media_control_enabled" in status.extra)
        self._mpris_player_row.set_visible("media_mpris_enabled" in status.extra)
        self._applying_saved_switches = True
        self._show_saved_choice(
            self._media_control_switch,
            self._media_control_choice,
            status.extra.get("media_control_enabled") is True,
        )
        self._show_saved_choice(
            self._mpris_player_switch,
            self._mpris_player_choice,
            status.extra.get("media_mpris_enabled") is True,
        )
        self._applying_saved_switches = False
        self._media_control_row.set_sensitive(
            reachable and not self._media_control_choice.saving
        )
        # The player needs media control, as in the Qt client.
        self._mpris_player_row.set_sensitive(
            reachable
            and not self._mpris_player_choice.saving
            and self._media_control_switch.get_active()
        )

    def _apply_phone_audio(self, status: BackendStatus, reachable: bool) -> None:
        # to_dict(): phone_audio_playing is a typed field, not in .extra.
        audio = phone_audio(status.to_dict())
        self._phone_audio_group.set_visible(audio["supported"])
        self._applying_phone_audio = True
        self._phone_audio_switch.set_active(audio["on_pc"])
        self._applying_phone_audio = False
        # The A/V sync line follows the route wording while a stream is open.
        self._phone_audio_row.set_subtitle(
            "\n".join(line for line in (audio["hint"], audio["sync"]) if line)
        )
        self._phone_audio_row.set_sensitive(reachable and audio["available"])

    def _phone_audio_changed(self, switch, _property) -> None:
        if self._applying_phone_audio:
            return
        route = "pc" if switch.get_active() else "phone"
        self._phone_audio_row.set_sensitive(False)

        def switched(_value) -> None:
            self._refresh()

        def failed(error: str) -> None:
            self._toast(_("Could not switch the iPhone's sound: {error}").format(error=error))
            self._apply_status(self._last_status)

        self._client.set_phone_audio_route_async(route, switched, failed)

    def _apply_call_history_switches(
        self, status: BackendStatus, reachable: bool
    ) -> None:
        self._call_history_group.set_visible("call_history_enabled" in status.extra)
        self._applying_saved_switches = True
        self._show_saved_choice(
            self._call_history_switch,
            self._call_history_choice,
            status.extra.get("call_history_enabled") is True,
        )
        # On unless the daemon says otherwise, as in the Qt client.
        self._show_saved_choice(
            self._missed_call_popups_switch,
            self._missed_call_popups_choice,
            status.extra.get("missed_call_notifications") is not False,
        )
        self._applying_saved_switches = False
        saving = (
            self._call_history_choice.saving
            or self._missed_call_popups_choice.saving
        )
        self._call_history_row.set_sensitive(reachable and not saving)
        self._missed_call_popups_row.set_sensitive(
            reachable and not saving and self._call_history_switch.get_active()
        )

    def _call_history_changed(self, switch, _property) -> None:
        popups = self._missed_call_popups_switch.get_active()
        self._save_switch(
            switch,
            self._call_history_row,
            self._call_history_choice,
            "call_history_enabled",
            lambda enabled, saved, failed: self._client.set_call_history_async(
                enabled, popups, saved, failed
            ),
            _("Call history preference saved"),
            _("Could not save call history preference: {error}"),
        )

    def _missed_call_popups_changed(self, switch, _property) -> None:
        # Only offered while call history is on.
        self._save_switch(
            switch,
            self._missed_call_popups_row,
            self._missed_call_popups_choice,
            "missed_call_notifications",
            lambda popups, saved, failed: self._client.set_call_history_async(
                True, popups, saved, failed
            ),
            _("Missed call notification preference saved"),
            _("Could not save missed call notification preference: {error}"),
        )

    def _media_control_changed(self, switch, _property) -> None:
        self._save_switch(
            switch,
            self._media_control_row,
            self._media_control_choice,
            "media_control_enabled",
            self._client.set_media_control_async,
            _("Media control preference saved"),
            _("Could not save media control preference: {error}"),
        )

    def _auto_profile_reset_changed(self, switch, _property) -> None:
        self._save_switch(
            switch,
            self._auto_profile_reset_row,
            self._auto_profile_reset_choice,
            "profile_reset_auto",
            self._client.set_auto_profile_reset_async,
            _("Connection reset preference saved"),
            _("Could not save connection reset preference: {error}"),
        )

    def _mpris_player_changed(self, switch, _property) -> None:
        self._save_switch(
            switch,
            self._mpris_player_row,
            self._mpris_player_choice,
            "media_mpris_enabled",
            self._client.set_mpris_player_async,
            _("Desktop media controls preference saved"),
            _("Could not save desktop media controls preference: {error}"),
        )

    def _save_switch(
        self, switch, row, choice: SavedChoice, key: str, save,
        saved_text: str, failed_text: str,
    ) -> None:
        if self._applying_saved_switches:
            return
        choice.begin(switch.get_active())
        row.set_sensitive(False)

        def saved(status: dict) -> None:
            choice.saved(status.get(key) is True)
            self._toast(saved_text)
            self._refresh()

        def failed(error: str) -> None:
            choice.failed()
            self._toast(failed_text.format(error=error))
            self._apply_status(self._last_status)

        save(switch.get_active(), saved, failed)

    def _proximity_lock_changed(self, _switch, _property) -> None:
        if self._applying_proximity_lock:
            return
        enabled = self._proximity_lock_switch.get_active()
        # The switch only opts in or out; the saved grace period is kept.
        grace = clamp_grace(self._last_status.extra.get("proximity_lock_grace_sec"))
        self._proximity_lock_choice.begin(enabled)
        self._proximity_lock_row.set_sensitive(False)

        def saved(status: dict) -> None:
            self._proximity_lock_choice.saved(
                status.get("proximity_lock_enabled") is True
            )
            self._toast(_("Away lock preference saved"))
            self._refresh()

        def failed(error: str) -> None:
            self._proximity_lock_choice.failed()
            self._toast(
                _("Could not save away lock preference: {error}").format(
                    error=error
                )
            )
            self._apply_status(self._last_status)

        self._client.set_proximity_lock_async(enabled, grace, saved, failed)

    def _apply_call_audio(self, values: dict, reachable: bool) -> None:
        supported = call_audio_view.supported(values)
        was_visible = self._call_audio_group.get_visible()
        if was_visible != supported:
            self._call_audio_group.set_visible(supported)
        if supported and not was_visible and not self._call_audio_devices:
            self._load_call_audio_devices()
        view = call_audio_view.settings_view(values, self._call_audio_devices)
        for item in view["rows"]:
            row = self.call_audio_rows[item["direction"]]
            if not self._call_audio_saving:
                row.show(item)  # changes only what differs
            sensitive = reachable and not self._call_audio_saving
            if row.row.get_sensitive() != sensitive:
                row.row.set_sensitive(sensitive)

    def _load_call_audio_devices(self) -> None:
        """Read the speakers and microphones; devices come and go."""
        if not call_audio_view.supported(self._last_status.to_dict()):
            return

        def loaded(devices: object) -> None:
            if isinstance(devices, dict) and devices != self._call_audio_devices:
                self._call_audio_devices = devices
                self._apply_call_audio(
                    self._last_status.to_dict(), self._last_status.daemon,
                )

        self._client.call_audio_devices_async(loaded, lambda _message: None)

    def _call_audio_chosen(self, direction: str, name: str) -> None:
        self._call_audio_saving = True
        for row in self.call_audio_rows.values():
            row.row.set_sensitive(False)

        def saved(_status: dict) -> None:
            self._call_audio_saving = False
            self._refresh()

        def failed(error: str) -> None:
            self._call_audio_saving = False
            self._toast(
                _("Could not save the call audio device: {error}").format(error=error)
            )
            self._apply_status(self._last_status)

        self._client.set_call_audio_device_async(direction, name, saved, failed)

    def _calls_enabled_changed(self, _switch, _property) -> None:
        if self._applying_calls_enabled:
            return
        enabled = self._calls_enabled_switch.get_active()
        self._calls_enabled_choice.begin(enabled)
        self._calls_enabled_row.set_sensitive(False)

        def saved(status: dict) -> None:
            self._calls_enabled_choice.saved(status.get("calls_enabled") is True)
            self._toast(_("Phone calls preference saved"))
            self._refresh()

        def failed(error: str) -> None:
            self._calls_enabled_choice.failed()
            self._toast(
                _("Could not save phone calls preference: {error}").format(
                    error=error
                )
            )
            self._apply_status(self._last_status)

        self._client.set_calls_enabled_async(enabled, saved, failed)

    def _apply_contact_photos(self, status, *, reachable: bool) -> None:
        self._photos_group.set_visible(
            status.saved_opt_ins and status.contact_photos is not None,
        )
        self._applying_saved_switches = True
        self._show_saved_choice(
            self._photos_switch, self._photos_choice, status.contact_photos is True,
        )
        self._applying_saved_switches = False
        # While settings.json can't be read the saved choice is unknown.
        unknown = status.contact_photos_state == "unknown"
        self._photos_row.set_subtitle(
            _("Unavailable while settings.json cannot be read") if unknown
            else _("Avatars in notifications and conversations")
        )
        self._photos_row.set_sensitive(
            reachable and not unknown and not self._photos_choice.saving
        )

    def _contact_photos_changed(self, switch, _property) -> None:
        self._save_switch(
            switch,
            self._photos_row,
            self._photos_choice,
            "contact_photos",
            self._client.set_contact_photos_async,
            _("Contact photo preference saved"),
            _("Could not save the contact photo preference: {error}"),
        )

    def _apply_otp_autocopy(self, status, *, reachable: bool) -> None:
        self._otp_group.set_visible(
            status.saved_opt_ins and status.otp_autocopy is not None,
        )
        self._applying_saved_switches = True
        self._show_saved_choice(
            self._otp_switch, self._otp_choice, status.otp_autocopy is True,
        )
        self._applying_saved_switches = False
        self._otp_row.set_sensitive(reachable and not self._otp_choice.saving)

    def _otp_autocopy_changed(self, switch, _property) -> None:
        self._save_switch(
            switch,
            self._otp_row,
            self._otp_choice,
            "otp_autocopy",
            self._client.set_otp_autocopy_async,
            _("One-time code preference saved"),
            _("Could not save the one-time code preference: {error}"),
        )

    def _storage_policy_changed(self, _row, _property) -> None:
        if self._applying_storage_policy:
            return
        policy = {
            0: "encrypted",
            1: "plaintext",
            2: "none",
        }.get(self._storage_policy_row.get_selected())
        if policy is None or policy == self._last_status.storage_policy:
            return
        prompts = {
            "encrypted": (
                _("Use Encrypted Local Storage?"),
                _(
                    "Changing storage protection clears existing local message "
                    "history and cached contacts. New local data will be encrypted "
                    "with your desktop keyring. Nothing on the iPhone is deleted."
                ),
                _("Clear and Use Encryption"),
            ),
            "plaintext": (
                _("Store Local Data Without Encryption?"),
                _(
                    "This clears existing local message history and cached contacts. "
                    "New local data will be stored unencrypted and can be read by "
                    "anyone with access to your files. Nothing on the iPhone is deleted."
                ),
                _("Clear and Store Unencrypted"),
            ),
            "none": (
                _("Stop Retaining Local Data?"),
                _(
                    "This clears message history and cached contacts, then removes "
                    "BlueFerry's storage key. Nothing on the iPhone is deleted."
                ),
                _("Clear and Stop Retaining"),
            ),
        }
        heading, body, confirm_label = prompts[policy]
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("confirm", confirm_label)
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect(
            "response",
            lambda _dialog, response: (
                self._save_storage_policy(policy)
                if response == "confirm"
                else self._apply_status(self._last_status)
            ),
        )
        dialog.present(self.get_root())

    def _save_storage_policy(self, policy: str) -> None:
        self._storage_policy_row.set_sensitive(False)

        def saved(_value: dict) -> None:
            self._toast(
                _(
                    "Local data will not be retained"
                    if policy == "none"
                    else "Unencrypted local storage enabled"
                    if policy == "plaintext"
                    else "Encrypted local storage enabled"
                )
            )
            self._refresh()

        def failed(error: str) -> None:
            self._toast(_("Could not change local storage: {error}").format(error=error))
            self._apply_status(self._last_status)

        self._client.set_storage_policy_async(policy, saved, failed)

    def _unlock_storage(self) -> None:
        self._client.unlock_storage_async(
            lambda _value: self._refresh(),
            lambda error: (
                self._toast(_("Could not unlock storage: {error}").format(error=error)),
                self._refresh(),
            ),
        )

    def _confirm_storage_reset(self, _button) -> None:
        dialog = Adw.AlertDialog(
            heading=_("Reset Local Storage?"),
            body=_(
                "This permanently deletes local message history, cached "
                "contacts, call history and conversation preferences, and "
                "replaces BlueFerry's keyring key. Nothing on the iPhone is "
                "deleted."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("reset", _("Erase and Start Over"))
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)

        def responded(_dialog, response: str) -> None:
            if response != "reset":
                return
            # The reset obtains its own key; skip the automatic unlock.
            self._storage_unlock_attempted = True
            self._storage_reset_button.set_sensitive(False)
            self._client.reset_storage_async(
                lambda _value: (self._toast(_("Local storage reset")), self._refresh()),
                lambda error: (
                    self._toast(_("Could not reset local storage: {error}").format(
                        error=error,
                    )),
                    self._refresh(),
                ),
            )

        dialog.connect("response", responded)
        dialog.present(self.get_root())

    def _update_onboarding(self) -> None:
        transition = self._onboarding.update(
            setup_loaded=self._setup_loaded,
            compatibility=self._compatibility,
            configuration=self._configuration,
            status=self._last_status,
            compatibility_mode=self._compatibility_switch.get_active(),
        )
        if transition.became_ready:
            self._toast(_("BlueFerry is connected and ready"))

    def _sync_contacts(self, _button) -> None:
        self._client.sync_contacts(
            on_ok=lambda count: (
                self._toast(_("Synced {count} contact destinations").format(count=count)),
                self._refresh(),
            ),
            on_err=lambda error: self._toast(_("Contact sync failed: {error}").format(error=error)),
        )

    def _confirm_clear_history(self, _button) -> None:
        dialog = Adw.AlertDialog(
            heading=_("Clear Local History?"),
            body=_(
                "This permanently deletes local message history and group "
                "metadata. It does not delete anything from the iPhone."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("clear", _("Clear"))
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)

        def responded(_dialog, response: str) -> None:
            if response != "clear":
                return
            self._client.clear_history_async(
                lambda: (self._toast(_("Local history cleared")), self._refresh()),
                lambda error: self._toast(_("Clear failed: {error}").format(error=error)),
            )

        dialog.connect("response", responded)
        dialog.present(self.get_root())
