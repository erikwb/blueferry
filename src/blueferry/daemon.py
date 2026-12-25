"""Orchestrate D-Bus, Bluetooth profiles, state, and desktop sinks.

The control API is published before Bluetooth initialization. Profile failures
leave it available in degraded mode and are retried periodically.
"""

from __future__ import annotations

import logging
import math
import signal
import threading
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import dbus
from gi.repository import GLib

from blueferry import __version__, bluez_setup, config
from blueferry.adapter_class_supervisor import AdapterClassSupervisor
from blueferry.ams.client import AmsClient, AmsNotifySessions
from blueferry.ams.constants import RemoteCommandID
from blueferry.ancs.client import ACTION_DISCONNECTED, AncsClient
from blueferry.audio_activity import audio_activity
from blueferry.backend_lifecycle import installed_release
from blueferry.backend_operations import BackendDependencies
from blueferry.background_worker import BackgroundWorker
from blueferry.bearer_supervisor import BearerSupervisor
from blueferry.bluetooth_capabilities import (
    ancs_limited_vendor,
    bluetoothd_argv,
    bluez_hfp_plugin_active,
    bluez_hfp_plugin_possible,
    bluez_stack,
    controller_hardware,
)
from blueferry.bluetooth_recovery import (
    BluetoothRecovery,
    BluezRecoveryAdapter,
    RecoveryObservation,
    probe_map,
)
from blueferry.bluez_health import PING_TIMEOUT_SEC, BluezHealth, IntrospectNoReplyFilter
from blueferry.bluez_reads import observations
from blueferry.build_info import build_id, installed_build_sha, running_build_sha
from blueferry.bus import get_system_bus, main_loop
from blueferry.call_history import (
    CallRecord,
    MissedCallNotice,
    caller_match_keys,
    display_caller,
    is_floating_timestamp,
    resolve_contact_name,
)
from blueferry.call_history_repository import clear_call_history
from blueferry.call_history_settings import CallHistorySettings
from blueferry.call_history_sync import CallHistorySync
from blueferry.calls.audio_devices import CallAudioRouter
from blueferry.calls.controller import CallController
from blueferry.calls.phone_status import SOURCE_HFP, LowBatteryMonitor, PhoneStatus
from blueferry.calls.quick_replies import QuickReplySettings
from blueferry.calls.settings import CallAudioSettings, CallsSettings
from blueferry.commands import run_command
from blueferry.confirmed_groups import ConfirmedGroupsStore
from blueferry.connectivity import Connectivity
from blueferry.contact_photo_settings import ContactPhotoSettings
from blueferry.contact_photos import PhotoFiles
from blueferry.contact_repository import ContactRepository
from blueferry.contact_sync import ContactSync
from blueferry.contacts import ContactsResolver
from blueferry.cover_art import PhoneCoverArt
from blueferry.dbus_service import MessagesService, claim_bus_name
from blueferry.errors import (
    BlueFerryError,
    DeclinedNotSentError,
    NotReadyError,
    SendOutcomeUnknownError,
)
from blueferry.event_dispatcher import EventDispatcher
from blueferry.events import SmsEvent
from blueferry.features import FeatureSettings
from blueferry.gio_dbus import GioDBus
from blueferry.gio_dbus import system_bus as gio_system_bus
from blueferry.glib_timers import schedule_periodic
from blueferry.group_routes import GroupRoutesStore
from blueferry.history import (
    history_count,
    mark_event_handles_read,
)
from blueferry.le_connect_reset import LeConnectResetController
from blueferry.limits import MAX_PINNED_NOTIFICATIONS
from blueferry.media import MediaController, MediaControlSettings
from blueferry.message_backfill import (
    MessageBackfill,
    collect_history,
    history_enabled,
    store_backfill,
)
from blueferry.notification_apps import MutedAppsStore, NotificationApps
from blueferry.notification_log import NotificationLog
from blueferry.notification_pins import PinnedNotificationsStore
from blueferry.notification_policy import (
    ALL_NOTIFICATIONS,
    NotificationPolicyStore,
)
from blueferry.obex.map_events import MapEventListener
from blueferry.obex.map_query import list_inbox_since, lookup_otp_metadata
from blueferry.obex.mns_watch import MnsWatch
from blueferry.obex.sessions import SessionManager
from blueferry.obex.worker import ObexWorker
from blueferry.otp_context import OtpMetadata
from blueferry.otp_settings import OtpSettings
from blueferry.pair_setup import bond_status
from blueferry.pairing_trace import PairingTrace
from blueferry.phone_audio_preference import PhoneAudioPreference
from blueferry.phone_audio_route import PhoneAudioRoute, ResumePlayback
from blueferry.phone_audio_settings import PhoneAudioSettings
from blueferry.phone_battery import BatteryWarningSettings, PhoneBattery
from blueferry.plugin_battery import SOURCE_PLUGIN, PluginPhoneBattery
from blueferry.plugin_notify import PluginPopup, PluginPopups
from blueferry.profile_reset import (
    ProfileResetController,
    auto_reset_enabled,
    save_auto_reset,
)
from blueferry.profile_supervisor import ProfileSessions, ProfileSupervisor
from blueferry.protocol import BUS_NAME
from blueferry.proximity_lock import (
    INHIBIT_ADAPTER_OFF,
    INHIBIT_DISCOVERING,
    INHIBIT_FORGOTTEN,
    INHIBIT_RECOVERY,
    ProximityLock,
    ProximityLockSettings,
    presence_from_bearers,
)
from blueferry.read_receipts import ReadReceiptQueue
from blueferry.setup_verification import (
    CONTACTS,
    MESSAGE_NOTIFICATIONS,
    NOTIFICATION_ACCESS,
    SetupVerification,
)
from blueferry.solicitation_supervisor import SolicitationSupervisor
from blueferry.starred_threads import StarredThreadsStore
from blueferry.storage_preparation import PreparedStorage, prepare_storage
from blueferry.storage_security import StorageSecurity
from blueferry.tether import NetworkLinkWatch, TetherController, TetherSettings
from blueferry.tether_backends import choose_backend
from blueferry.usb_charging import SOURCE_USB, STATE_UNAVAILABLE, UsbChargingMonitor
from blueferry.wireplumber_policy import LegacyPhoneAudioPolicy, PhoneAudioAutoConnectPolicy

if TYPE_CHECKING:
    from blueferry.mpris import MprisPlayer, NameClaim

log = logging.getLogger(__name__)


def classic_reachable(bearers: BearerSupervisor, sessions: ProfileSessions) -> bool:
    """True when Classic is up or an OBEX session already proves it."""
    return (
        bearers.bredr_connected
        or sessions.map is not None
        or sessions.pbap is not None
    )


# Notice package replacement promptly without relying on pacman to reach into
# every logged-in user's systemd instance.
PACKAGE_RELEASE_CHECK_SEC = 10
TARGET_CONFIG_CHECK_SEC = 2
# Startup requests a fresh bond snapshot with a bounded timeout. Periodic
# checks use asynchronous cached reads and treat unavailable evidence as transient.
BOND_CHECK_TIMEOUT_SEC = 2.0
STORAGE_RETRY_SEC = 5
RESTART_AFTER_UPGRADE_EXIT = 75


class PairingRequiredError(RuntimeError):
    """Saved configuration exists, but BlueZ has no corresponding bond."""


# Battery and signal steps reach clients at most this often.
PHONE_STATUS_MIN_INTERVAL_SEC = 10
# A failed MPRIS bus connection is retried while the player is wanted.
MPRIS_RETRY_SEC = 30
# Waiting for iOS to report the handback pause before toggling play.
_RESUME_RETRIES = 4
_RESUME_RETRY_MS = 750


def _in_background(target: Callable[[], None], name: str) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()


class Daemon:
    def __init__(self) -> None:
        self.pairing_trace = PairingTrace()
        self.sessions = SessionManager(trace=self.pairing_trace.mark)
        self.obex_worker = ObexWorker()
        self.read_receipts = ReadReceiptQueue(
            self.sessions,
            submit=self.obex_worker.submit,
            schedule=GLib.timeout_add_seconds,
            cancel=GLib.source_remove,
        )
        # Claim the application bus name before touching the keyring. That
        # prevents two simultaneous first launches from creating different
        # keys for the same database.
        self.storage = StorageSecurity(initialize=False)
        self.storage.require_preparation()
        # Opt-in avatars, saved in settings.json (local.env only seeds it).
        # The cache, sync and storage preparation follow the live setting.
        self.photo_settings = ContactPhotoSettings(log_overrides=True)
        self.contacts = ContactsResolver(
            storage=self.storage, photos=self._contact_photos_enabled,
        )
        # Keep cleanup ownership across opt-outs. Sweep only after claiming
        # the bus name, so another launch cannot delete the live owner's files.
        self._avatar_files = PhotoFiles(
            photo_ref=self.contacts.photo_ref,
            load_photo=self.contacts.load_photo,
            sweep_orphans=False,
        )
        self.photo_files: PhotoFiles | None = None
        self._photo_erase_pending = False
        self._photo_erase_running = False
        self._photo_erase_generation = 0
        self._photo_cache_owed = False
        if self.photo_settings.enabled:
            self.photo_files = self._avatar_files
        elif self.photo_settings.known:
            self._photo_erase_pending = not self._erase_contact_photos()
        self.connectivity = Connectivity()
        self.notification_policy = NotificationPolicyStore()
        self.starred_threads = StarredThreadsStore(storage=self.storage)
        # Seen iPhone apps (memory only) and the saved muted ones.
        self.notification_apps = NotificationApps(
            MutedAppsStore(storage=self.storage),
            policy=lambda: self.notification_policy.value,
            on_changed=self._notification_apps_changed,
            on_muted_changed=self._emit_status,
        )
        self.confirmed_groups = ConfirmedGroupsStore(storage=self.storage)
        self.group_routes = GroupRoutesStore(storage=self.storage)
        self.setup_verification = SetupVerification(config.IPHONE_MAC)
        # The saved one-time code opt-in (local.env only seeds it).
        self.otp_settings = OtpSettings(log_overrides=True)
        # Saved texts for declining a ringing call with a message.
        self.quick_replies = QuickReplySettings(on_saved=self._emit_status)
        self.events = EventDispatcher(
            self.contacts,
            defer_mark_read=self._defer_message_read_path,
            notification_policy=lambda: self.notification_policy.value,
            contacts_only_notifications=(
                lambda: self.notification_policy.contacts_only
            ),
            notification_open_target=self.notification_policy.open_target,
            storage=self.storage,
            on_incoming_message=lambda: self._verify_setup_task(MESSAGE_NOTIFICATIONS),
            perform_ancs_action=self._perform_ancs_action,
            ancs_actions_enabled=self._ancs_actions_active,
            ancs_app_seen=self.notification_apps.observe,
            ancs_app_muted=self.notification_apps.is_muted,
            on_call_action=self._notification_call_action,
            on_message_reply=self._notification_message_reply,
            quick_replies=self._notification_quick_replies,
            # Always wired, so switching photos on needs no new sink; it
            # returns no icon while photos are off.
            contact_photo=self._contact_photo_path,
            resolve_otp_metadata=self._resolve_otp_metadata,
            plugin_action=self._plugin_popup_action,
            otp_autocopy=lambda: self.otp_settings.enabled,
        )
        # Popups from plugins with the notify capability; watched once the
        # sinks exist. Inert while no such plugin is installed and enabled.
        self.plugin_popups: PluginPopups | None = None
        # A plugin with the ``battery`` capability (plugin API 1.7); started
        # with the popups, on the daemon's own bus connection.
        self.plugin_battery: PluginPhoneBattery | None = None
        self.listener: MapEventListener | None = None
        self.mns_watch: MnsWatch | None = None
        # Missed incoming messages, listed once per MAP/MNS connection while
        # message history is on. Late-bound timers so test patches apply.
        self.backfill = MessageBackfill(
            enabled=lambda: history_enabled(self.storage),
            session_path=lambda: getattr(self.sessions.map, "path", None),
            submit=lambda *args, **kwargs: self.obex_worker.submit(*args, **kwargs),
            list_inbox=list_inbox_since,
            collect=lambda: collect_history(self.storage),
            store=lambda payloads, handles, floor: store_backfill(
                self.storage, payloads, handles, floor,
            ),
            resolve_contact=lambda raw: self.contacts.resolve(raw),
            contact_addresses=self._contact_addresses,
            on_changed=self._backfill_changed,
            schedule=lambda delay, callback: GLib.timeout_add_seconds(delay, callback),
            cancel=lambda source: GLib.source_remove(source),
        )
        # One MAP reconnect per MNS outage; seeing MNS again rearms it.
        self._mns_reconnect_spent = False
        self.ancs: AncsClient | None = None
        # Opt-in Apple Media Service. The controller exists whenever the user
        # opted in so clients can see why media is unavailable; the GATT
        # client exists only where LE is allowed (full delivery mode).
        # The opt-in can change at runtime (SetMediaControl).
        self.media_settings = MediaControlSettings()
        self.media: MediaController | None = (
            self._new_media() if self.media_settings.enabled else None
        )
        self._media_device_path: str | None = None
        # BlueZ notify sessions outlive the client that started them; this
        # remembers them so an opt-out can release them when that is safe.
        self.media_sessions = AmsNotifySessions()
        self.ams: AmsClient | None = None
        self.mpris: MprisPlayer | None = None
        self._mpris_connection: dbus.connection.Connection | None = None
        self._mpris_claim: NameClaim | None = None
        self._mpris_retry_id: int | None = None
        self.adapter_class = AdapterClassSupervisor(
            config.ADAPTER,
            read_class=lambda adapter: observations.property(
                f"/org/bluez/{adapter}", "org.bluez.Adapter1", "Class",
                on_ready=self.adapter_class.recheck,
            ),
        )
        self.solicitation = SolicitationSupervisor(config.ADAPTER)
        self.calls_settings = CallsSettings()
        self.phone_audio = LegacyPhoneAudioPolicy()
        # None until looked up, "" when it could not be determined.
        self._bluez_version: str | None = None
        self._bluez_version_requested = False
        # Opt-in convenience lock. It only reads bearer state the supervisor
        # below already polls and never unlocks anything.
        self.proximity_settings = ProximityLockSettings()
        self.proximity = ProximityLock(
            enabled=self.proximity_settings.enabled,
            grace_sec=self.proximity_settings.grace_sec,
            read_presence=self._proximity_presence,
            on_status=self._emit_status,
            schedule=GLib.timeout_add_seconds,
            cancel=GLib.source_remove,
        )
        device_path = (
            f"/org/bluez/{config.ADAPTER}/"
            f"dev_{config.IPHONE_MAC.replace(':', '_')}"
        )
        # Keep LE out of the initial post-pair window.  The first OBEX
        # attempt below either establishes ordinary Classic MAP/PBAP or gives
        # iOS a chance to reject it before ANCS is allowed to connect.
        self.bluez_health = BluezHealth(
            ping=_ping_bluez,
            owner_pid=_bluez_pid,
            on_change=self._on_bluez_health_changed,
        )
        self.bearers = BearerSupervisor(
            device_path,
            le_enabled=False,
            on_status=self._bearer_status_changed,
            on_le_state=self._observe_le_state,
            on_le_dial=self.solicitation.set_dialing,
            on_reconnect_state=self._emit_status,
            inbound_le_primed=self.solicitation.active,
            le_bond_detection=self._le_bond_detection_applies,
            # Publish the report only; a flip is not a bearer transition.
            on_le_bond_report=self._emit_status,
            bluez_blocked=lambda: self.bluez_health.unresponsive,
            profile_busy=lambda: self.phone_audio_route.busy,
            on_bluez_error=self.bluez_health.report,
            on_bluez_ok=self.bluez_health.report_success,
            on_le_connect_failed=lambda: self.le_connect_reset.le_connect_failed(),
            on_poll=lambda: self.le_connect_reset.poll(),
        )
        # Calls-state and phone-status changes often arrive in bursts (a
        # modem going away, a flapping indicator); coalesce their
        # StatusChanged into one per main-loop iteration.
        self._status_emit_pending = False
        self._idle_add: Callable[..., int] = GLib.idle_add
        # Discovery usually means someone is pairing; see _le_connect_reset_busy.
        self._adapter_discovering = False
        # Heal HFP bring-ups that bluetoothd keeps stuck with one device
        # reset, through the bearer supervisor so it never overlaps a
        # reconnect. Inert until a symptom is reported.
        self.profile_reset = ProfileResetController(
            enabled=auto_reset_enabled(),
            reset=self.bearers.reset_profiles,
            peer_connected=lambda: self.bearers.bredr_connected,
            bluez_blocked=lambda: self.bluez_health.unresponsive,
            call_active=lambda: self.calls.in_call,
            recovering=lambda: self.recovery.active,
            on_changed=self._emit_status_soon,
        )
        # Heal an outbound LE connect that bluetoothd keeps aborting while
        # Classic stays up, with the same whole-device reset and opt-out.
        self.le_connect_reset = LeConnectResetController(
            enabled=lambda: self.profile_reset.enabled,
            reset=self.bearers.reconnect_device_for_le,
            bredr_connected=lambda: self.bearers.bredr_connected,
            le_connected=lambda: self.bearers.le_connected,
            le_healthy=lambda: bool(
                self.ancs and self.ancs.connected and not self.ancs.permission_denied
            ),
            busy=self._le_connect_reset_busy,
        )
        # Optional HFP calls through oFono. Inert unless explicitly enabled;
        # construction performs no I/O. oFono is only asked to page the phone
        # (Modem.Powered) while the Classic bearer is up.
        self.calls = CallController(
            enabled=self.calls_settings.enabled,
            mac=config.IPHONE_MAC,
            adapter=config.ADAPTER,
            resolve_contact=self.contacts.resolve,
            on_calls_changed=self._calls_changed,
            on_state_changed=self._emit_status_soon,
            on_event=self.events.call,
            phone_reachable=lambda: self.bearers.bredr_connected,
            hfp_conflict=self._bluez_hfp_conflict,
            on_phone_status=lambda _status: self._phone_status_changed(),
            on_powered_failed=self.profile_reset.hfp_powered_failed,
            on_powered=self.profile_reset.hfp_powered,
        )
        # Opt-in, memory-only list of recent iPhone app notifications.
        # Pinned records persist in settings.json under the storage policy.
        # With the list off nothing is retained: stored pins are deleted,
        # by the storage retry once settings.json reads again if it can't now.
        pins = PinnedNotificationsStore(storage=self.storage)
        self._stale_pins = None if config.NOTIFICATION_HISTORY else pins
        self._stale_pins_failed = False
        self._delete_stale_pins()
        self.notification_log: NotificationLog | None = (
            NotificationLog(
                show_content=config.SHOW_NOTIFICATION_CONTENT, idle=GLib.idle_add,
                pins=pins,
            )
            if config.NOTIFICATION_HISTORY else None
        )
        # The speaker and microphone a call uses; inert while no call runs.
        # pw-dump/pw-metadata run on their own worker.
        self._call_audio_worker = BackgroundWorker("blueferry-call-audio", maximum=4)
        self.call_audio = CallAudioRouter(
            settings=CallAudioSettings(),
            mac=config.IPHONE_MAC,
            submit=self._call_audio_worker.submit,
            run=run_command,
            schedule=GLib.timeout_add_seconds,
            cancel=GLib.source_remove,
            on_changed=self._emit_calls_changed,
            on_saved=self._emit_status,
        )
        # Where the iPhone's media playback goes, using the desktop's roles.
        self.phone_audio_route = PhoneAudioRoute(
            GioDBus(gio_system_bus),
            device_path,
            allowed=True,
            on_changed=self._emit_status_soon,
            schedule=GLib.timeout_add_seconds,
            cancel=GLib.source_remove,
            prepare_resume=self._prepare_iphone_resume,
            media_state=self._iphone_playback_state,
            change_blocked=lambda: (
                not self.bearers.can_change_profiles or self.recovery.active
            ),
            bluez_blocked=lambda: self.bluez_health.unresponsive,
        )
        # AVRCP cover art over BIP; follows the media-control opt-in.
        self.cover_art = PhoneCoverArt(
            GioDBus(gio_system_bus),
            device_path,
            config.IPHONE_MAC,
            on_cover=self._cover_changed,
            schedule=GLib.timeout_add_seconds,
            cancel=GLib.source_remove,
            enabled=self.media is not None,
        )
        self.audio_autoconnect = PhoneAudioAutoConnectPolicy()
        self.audio_preference = PhoneAudioPreference(
            self.phone_audio_route, PhoneAudioSettings(config.IPHONE_MAC),
            configure=self._configure_phone_audio_policy,
            connected=lambda: self.bearers.bredr_state,
            safe=lambda: (
                not self._initializing and not self.recovery.active
                and not self.bearers.busy and not self.bluez_health.unresponsive
                and not self.calls.in_call
            ),
            automatic_ready=lambda: (
                self.bearers.can_change_profiles and self.profiles.ready
                and (not config.ANCS_ENABLED or bool(self.ancs and self.ancs.connected))
            ),
            schedule=GLib.timeout_add_seconds, cancel=GLib.source_remove,
            on_changed=self._emit_status_soon,
            policy_present=self.audio_autoconnect.path.exists(),
        )
        # The phone's battery over LE (GATT Battery Service or BlueZ's
        # Battery1), independent of calls and HFP. Construction does no I/O.
        self.phone_battery = PhoneBattery(device_path, on_change=self._phone_status_changed)
        # Opt-in: whether the phone charges while it is on this computer's
        # USB (libimobiledevice). sysfs reads and tool runs stay on its worker.
        self._usb_charging_worker = BackgroundWorker("blueferry-usb-charging", maximum=1)
        self.usb_charging = UsbChargingMonitor(
            enabled=config.USB_CHARGING_STATE,
            mac=config.IPHONE_MAC,
            submit=self._usb_charging_worker.submit,
            schedule=GLib.timeout_add_seconds,
            cancel=GLib.source_remove,
            on_change=self._phone_status_changed,
        )
        # Opt-in: one low-battery warning per discharge cycle.
        self.battery_warning = BatteryWarningSettings()
        self.low_battery = LowBatteryMonitor(config.PHONE_BATTERY_LOW_PERCENT)
        # Set once the exact LE level was seen while the phone is present;
        # the 20 % HFP steps then no longer decide the low-battery warning.
        self._exact_battery_seen = False
        # Battery and signal steps would otherwise make every client refetch
        # its whole status; publish them at most every few seconds.
        self._published_phone: dict[str, object] | None = None
        self._phone_emit_id: int | None = None
        self._phone_emitted_at = float("-inf")
        self._clock: Callable[[], float] = time.monotonic
        self._schedule_seconds: Callable[..., int] = GLib.timeout_add_seconds
        self._battery_link_seen = False
        # Tethering is an explicit user action layered on the Classic link the
        # bearer supervisor keeps; it never connects or drops that link itself.
        # Until the user enables it, the controller does nothing at all: no
        # PAN watch, no adoption, no recovery hold, and Connect is refused.
        self.tether_settings = TetherSettings()
        self.tether = TetherController(
            choose_backend(
                get_system_bus, device_path, config.IPHONE_MAC, config.TETHER_BACKEND,
            ),
            link_watch=NetworkLinkWatch(
                get_system_bus,
                device_path,
                lambda connected, interface: self.tether.observe_link(connected, interface),
                schedule=GLib.timeout_add_seconds,
                cancel=GLib.source_remove,
            ),
            classic_ready=lambda: classic_reachable(self.bearers, self.sessions),
            autoconnect_ready=lambda: (
                self.profiles.ready and not self.recovery.active
            ),
            on_changed=self._emit_tether_changed,
            enabled=self.tether_settings.enabled,
            autoconnect=self.tether_settings.autoconnect,
            auto_suppressed=self.tether_settings.auto_suppressed,
            on_auto_suppressed=self.tether_settings.set_auto_suppressed,
            schedule=GLib.timeout_add_seconds,
            cancel=GLib.source_remove,
        )
        self.contact_sync = ContactSync(
            sessions=self.sessions,
            storage=self.storage,
            contacts=self.contacts,
            submit=lambda *args, **kwargs: self.obex_worker.submit(*args, **kwargs),
            on_refreshed=self._contacts_refreshed,
            photos=lambda: self.photo_settings.saved,
        )
        # Opt-in: until the user turns it on nothing is pulled, stored, or
        # scheduled, and no CallHistorySync exists.
        self.call_history_settings = CallHistorySettings(log_overrides=True)
        self.call_history: CallHistorySync | None = (
            self._new_call_history() if self.call_history_settings.enabled else None
        )
        self._bus_name = None
        self._dbus_service: MessagesService | None = None
        self._sleep_match = None
        self._power_match = None
        self._disconnect_match = None
        self._bluez_owner_match = None
        self._bluez_owner_generation = 0
        packaged_release = installed_release()
        self._packaged = packaged_release is not None
        self._running_release = packaged_release or __version__
        self._running_build_sha = (
            installed_build_sha() if self._packaged else running_build_sha()
        )
        self._running_build_id = build_id(
            self._running_release,
            self._running_build_sha,
        )
        self._release_check_id: int | None = None
        self._target_config_check_id: int | None = None
        self._storage_retry_id: int | None = None
        self._restart_after_upgrade = False
        self._release_missing_checks = 0
        self._startup_id: int | None = None
        self._initialization_retry_id: int | None = None
        self._initializing = True
        self._bluetooth_initialized = False
        self._target_bond_status: bool | None = None
        self.profiles = ProfileSupervisor(
            self.sessions,
            self.obex_worker,
            self.connectivity,
            trace=self.pairing_trace.mark,
            on_ready=self._post_sessions_setup,
            on_lost=self._profiles_lost,
            on_status=self._emit_status,
            on_partial_ready=self._post_available_sessions_setup,
            on_attempt_pending=(
                self.bearers.hold_le if config.ANCS_ENABLED else None
            ),
            on_first_attempt_complete=(
                self.bearers.enable_le if config.ANCS_ENABLED else None
            ),
            attempt_ready=lambda: classic_reachable(self.bearers, self.sessions),
        )
        recovery_adapter = BluezRecoveryAdapter(
            config.ADAPTER, config.IPHONE_MAC,
        )
        self.recovery = BluetoothRecovery(
            config.IPHONE_MAC,
            recovery_adapter,
            self.obex_worker,
            read_async=recovery_adapter.read_async,
            observe=self._recovery_observation,
            probe=lambda: probe_map(self.sessions.map_path),
            probe_health=lambda: self.ancs.probe_health() if self.ancs else None,
            reset_le=lambda since: self.bearers.recover_le_transport(
                allow_disconnected=True, since=since,
            ),
            pause=self._pause_for_recovery,
            resume=self._resume_after_recovery,
            blocked=lambda: self.bluez_health.unresponsive,
        )

    def _recovery_observation(self) -> RecoveryObservation:
        ancs = self.ancs
        # Re-check the tether link so a stale "connected" cannot keep holding
        # recovery back; the answer arrives before the next observation.
        self.tether.probe_link()
        self.bearers.observe_ancs_health(
            bool(ancs and ancs.connected and not ancs.permission_denied),
            ancs.health_proof if ancs else None,
        )
        return RecoveryObservation(
            healthy=bool(ancs and ancs.connected and not ancs.permission_denied),
            health_proof=ancs.health_proof if ancs else None,
            eligible=bool(
                config.ANCS_ENABLED and ancs and not ancs.permission_denied
                and not self._initializing and self.profiles.ready
                and self.bearers.bredr_connected and self.bearers.le_state is not None
                and self.solicitation.active()
            ),
            # A recovery power cycle would drop call audio and tethered internet.
            # Only a tether link that demonstrably exists may hold it back.
            busy=self.bearers.busy or self.calls.in_call or self.tether.link_alive(),
        )

    def _le_connect_reset_busy(self) -> str:
        """Why a whole-device reconnect for LE must wait now ("" when idle)."""
        if self._initializing:
            return "starting-up"
        if self._adapter_discovering:
            return "discovering"
        if self.bluez_health.unresponsive:
            return "bluez-unresponsive"
        if self.recovery.active:
            return "recovery"
        if self.calls.in_call:
            return "call-active"
        if self.obex_worker.busy:
            return "obex-transfer"
        # The reconnect drops the whole device, tethered internet included.
        # Same check as adapter recovery: re-read the link from BlueZ (the
        # answer arrives before the next poll) and defer only while the link
        # demonstrably exists, so a stale "connected" cannot hold it back.
        self.tether.probe_link()
        if self.tether.link_alive():
            return "tethering"
        if self.bearers.le_outbound_held:
            return "profile-attempt"
        return ""

    def _pause_for_recovery(self) -> None:
        # The recovery power cycle drops the link on purpose.
        self.proximity.inhibit(INHIBIT_RECOVERY)
        if not self._bluetooth_initialized:
            return  # Startup restoration precedes all Bluetooth supervision.
        self.adapter_class.stop()
        self.bearers.stop()
        self.profiles.pause()
        self.solicitation.stop()
        self.sessions.close_all(remove_remote=False)
        if self.ancs is not None:
            self.ancs.observe_bearer_state(False)
        self.media_sessions.observe_bearer_state(False)
        if self.ams is not None:
            self.ams.observe_bearer_state(False)

    def _resume_after_recovery(self) -> None:
        if not self._bluetooth_initialized:
            # Startup restoration must finish before creating profile sessions
            # or advertisements on a radio whose power-off may still be pending.
            if self._initialization_retry_id is None:
                self._initialization_retry_id = GLib.idle_add(self._initialize)
            self.proximity.inhibit(INHIBIT_RECOVERY, False)
            return
        self.adapter_class.start()
        self.solicitation.start()
        self.bearers.hold_le()
        self.bearers.reset_after_bluez_restart()
        self.profiles.resume()
        self.bearers.start()
        self.proximity.inhibit(INHIBIT_RECOVERY, False)

    def _emit_status(self) -> None:
        self.audio_preference.poke()
        emit = getattr(self._dbus_service, "emit_status", None)
        if emit is not None:
            emit()

    def _reconnect_phone(self) -> str:
        result = self.bearers.reconnect_now()
        if result == "connected" and self.profile_reset.suggested:
            # The link is up but a profile is stuck: "Reconnect" then means
            # the same device reset the automatic path would do.
            reset = self.profile_reset.manual_reset()
            if reset == "started":
                result = "profile-reset"
            elif reset == "call-active":
                # Not "connected": the stuck profile stays until the call ends.
                result = "call-active"
        if result == "bluez-unresponsive" and (
            self.bluez_health.snapshot()["bluez_unresponsive_reason"] == "kernel"
        ):
            result = "bluez-kernel"
        log.info("manual iPhone reconnect: %s", result)
        if result == "unavailable":
            raise NotReadyError("no iPhone is being supervised")
        return result

    def _on_bluez_health_changed(self) -> None:
        self._emit_status()
        if not self.bluez_health.unresponsive:
            # Not re-entrantly from a ping reply or owner-change handler.
            def resume() -> bool:
                self.bearers.poke()
                return False

            self._idle_add(resume)

    def _reconnect_status(self) -> dict[str, object]:
        reconnect = self.bearers.reconnect_snapshot()
        return {
            "phone_reconnect_state": reconnect["state"],
            "phone_reconnect_paused": reconnect["paused"],
            "phone_reconnect_next_in_sec": reconnect["next_in_sec"],
        }

    def _bearer_status_changed(self) -> None:
        self.audio_preference.connection_changed()
        if getattr(self.bearers, "bredr_state", None) is False:
            self.profile_reset.peer_lost()
        self.proximity.bearer_changed()
        self.calls.poke()
        le_connected = bool(getattr(self.bearers, "le_connected", False))
        if le_connected and not self._battery_link_seen:
            # GATT notification sessions do not survive a dropped LE link.
            self.phone_battery.link_up()
        elif self._battery_link_seen and not le_connected:
            self.phone_battery.link_down()
        self._battery_link_seen = le_connected
        # Presence decides whether the LE battery value is shown at all.
        fields = self._phone_status()
        self._observe_low_battery(fields)
        self._published_phone = fields
        self._emit_status()

    def _configure_phone_audio_policy(
        self, enabled: bool, done: Callable[[str | Exception], None],
    ) -> None:
        def apply() -> None:
            result: str | Exception
            try:
                with audio_activity(blocking=False):
                    result = self.audio_autoconnect.configure(
                        config.IPHONE_MAC if enabled else None,
                    )
            except Exception as error:
                result = error

            def finished() -> bool:
                done(result)
                return False

            self._idle_add(finished)

        _in_background(apply, "blueferry-phone-audio-policy")

    def _proximity_presence(self) -> bool | None:
        return presence_from_bearers(self.bearers.bredr_state, self.bearers.le_state)

    def _set_proximity_lock(self, enabled: bool, grace_sec: int) -> dict:
        selected, grace = self.proximity_settings.set(enabled, grace_sec)
        self.proximity.configure(selected, grace)
        log.info(
            "proximity lock %s (grace %ds)",
            "enabled" if selected else "disabled",
            grace,
        )
        return self.proximity.snapshot()

    def _set_calls_enabled(self, enabled: bool) -> dict:
        selected = self.calls_settings.set(enabled)
        if not selected:
            # Queue the release before the hands-free link goes: the call
            # streams (and their remembered target) still exist now.
            self.call_audio.release()
        self.calls.set_enabled(selected)
        log.info("phone calls %s", "enabled" if selected else "disabled")
        self._emit_status()
        return self.calls.snapshot()

    def _set_otp_autocopy(self, enabled: bool) -> dict:
        """Save the one-time code opt-in and add or remove the sink now."""
        selected = self.otp_settings.set(enabled)
        self.events.apply_otp_autocopy()
        log.info("one-time code auto-copy %s", "enabled" if selected else "disabled")
        self._emit_status()
        return {"otp_autocopy": selected}

    def _emit_status_soon(self) -> None:
        """Emit one StatusChanged for everything changed in this iteration."""
        if self._status_emit_pending:
            return
        self._status_emit_pending = True

        def flush() -> bool:
            self._status_emit_pending = False
            try:
                self._emit_status()
            except Exception:
                # An idle callback must not raise into the GLib loop; the
                # next change schedules a fresh emission.
                log.exception("StatusChanged emission failed")
            return False

        try:
            # GLib.idle_add defaults to PRIORITY_DEFAULT_IDLE, which busy
            # D-Bus traffic can starve; status is as urgent as other events.
            self._idle_add(flush, priority=GLib.PRIORITY_DEFAULT)
        except Exception:
            log.debug("could not defer StatusChanged; emitting now", exc_info=True)
            flush()

    def _bluez_hfp_conflict(self) -> bool:
        """Whether bluetoothd's own HFP plugin can be what blocks oFono.

        Asked by the call controller only after repeated power-up failures.
        The version lookup runs a command, so it happens off the main loop
        and the first answer is "no"; the controller asks again after its
        next failed attempt.
        """
        if not bluez_hfp_plugin_active(bluetoothd_argv()):
            return False
        if self._bluez_version is None:
            if not self._bluez_version_requested:
                self._bluez_version_requested = True
                _in_background(self._read_bluez_version, "blueferry-bluez-version")
            return False
        return bluez_hfp_plugin_possible(self._bluez_version)

    def _read_bluez_version(self) -> None:
        version = ""
        try:
            stack = bluez_stack(run_command=run_command, experimental=False)
            version = str(stack.get("bluez_version") or "")
        finally:
            self._bluez_version = version

    def _calls_changed(self) -> None:
        self.call_audio.calls_changed(
            self.calls.in_call,
            active=self.calls.has_active_call,
            answered_here=self.calls.answered_here,
            call_id=self.calls.active_call_id,
        )
        self._emit_calls_changed()

    def _emit_calls_changed(self) -> None:
        emit = getattr(self._dbus_service, "emit_calls_changed", None)
        if emit is not None:
            emit()

    def _notification_quick_replies(self) -> list[str]:
        """Texts a ringing-call popup may offer; none while calls are off."""
        return self.quick_replies.get() if self.calls.enabled else []

    def _notification_call_action(self, call_id: str, action: str, text: str = "") -> None:
        """Answer, decline or hang up from a call's desktop notification.

        ``decline-message`` declines and texts ``text`` to the caller.
        """
        if action == "decline-message":
            self._notification_decline_with_message(call_id, text)
            return
        operation = {
            "answer": self.calls.answer,
            "decline": self.calls.hangup,
            "hangup": self.calls.hangup,
        }.get(action)
        if operation is None:
            log.debug("ignoring unknown call notification action")
            return

        def failed(error: Exception) -> None:
            # The controller already logged oFono's error name; never log the
            # raw oFono text here, it can contain the caller's number.
            log.debug(
                "notification %s failed: %s", action,
                getattr(error, "dbus_suffix", type(error).__name__),
            )

        try:
            operation(call_id, lambda _result: None, failed)
        except BlueFerryError as error:
            log.info("could not %s the call from its notification (%s)", action, error.dbus_suffix)

    def _notification_decline_with_message(self, call_id: str, text: str) -> None:
        operations = getattr(self._dbus_service, "operations", None)
        if operations is None:
            log.info("cannot decline with a message before the D-Bus service is up")
            return

        def failed(error: Exception) -> None:
            # Never log the text or the number; the type says enough.
            suffix = getattr(error, "dbus_suffix", type(error).__name__)
            log.info("declining with a message from a notification failed (%s)", suffix)
            # Either way the user pressed a button and expects an answer.
            self.events.call_reply_failed(declined=isinstance(error, DeclinedNotSentError))

        try:
            operations.decline_with_message(call_id, text, lambda _result: None, failed)
        except BlueFerryError as error:
            log.info("could not decline with a message (%s)", error.dbus_suffix)
            self.events.call_reply_failed(declined=False)

    def _notification_message_reply(
        self, recipient: str, text: str, message_path: str | None = None,
    ) -> None:
        """Send an inline reply typed directly in a desktop message popup."""
        operations = getattr(self._dbus_service, "operations", None)
        if operations is None:
            log.info("cannot send a notification reply before the D-Bus service is up")
            self.events.message_reply_failed()
            return

        def succeeded(_transfer: object) -> None:
            if message_path:
                self._defer_message_read_path(message_path)

        def failed(error: Exception) -> None:
            suffix = getattr(error, "dbus_suffix", type(error).__name__)
            log.info("message reply from a notification failed (%s)", suffix)
            self.events.message_reply_failed(
                unknown_outcome=isinstance(error, SendOutcomeUnknownError),
            )

        try:
            operations.send(recipient, text, succeeded, failed)
        except BlueFerryError as error:
            log.info("could not queue message reply from notification (%s)", error.dbus_suffix)
            self.events.message_reply_failed(
                unknown_outcome=isinstance(error, SendOutcomeUnknownError),
            )

    def _phone_status(self) -> dict[str, object]:
        """GetStatus keys for the phone's battery, signal and network.

        The battery comes from LE (exact percent) whenever the phone is
        connected and offers it. Without it, the opt-in USB monitor's exact
        level fills in while the phone is matched on the cable (source
        ``usb``, even without a Bluetooth link), then a plugin's level
        (source ``plugin``, capability ``battery``, counted as exact; the
        plugin's name is ``phone_battery_plugin``), and only then oFono's
        HFP indicator (20 % steps) while calls are on. A plugin's
        "charging" or "fully charged" fills in only what USB does not
        report. Signal and network exist only through HFP, so only while
        calls are on.
        """
        bearers = self.bearers
        present = bool(
            getattr(bearers, "bredr_connected", False) or getattr(bearers, "le_connected", False)
        )
        le_level = self.phone_battery.percent if present else None
        if not present:
            self._exact_battery_seen = False
        elif le_level is not None:
            self._exact_battery_seen = True
        hfp = self.calls.phone_status if self.calls.enabled else PhoneStatus()
        fields = hfp.to_status()
        usb_level = self.usb_charging.battery_percent if le_level is None else None
        plugin = self.plugin_battery.reading if self.plugin_battery is not None else None
        used_plugin = False
        if le_level is not None:
            fields["phone_battery_level"] = le_level
            fields["phone_battery_source"] = self.phone_battery.source
        elif usb_level is not None:
            fields["phone_battery_level"] = usb_level
            fields["phone_battery_source"] = SOURCE_USB
        elif plugin is not None and plugin.percent is not None:
            fields["phone_battery_level"] = plugin.percent
            fields["phone_battery_source"] = SOURCE_PLUGIN
            used_plugin = True
        else:
            fields["phone_battery_source"] = (
                SOURCE_HFP if fields["phone_battery_level"] is not None else None
            )
        fields["phone_battery_warning"] = self.battery_warning.enabled
        fields["phone_battery_warning_percent"] = self.low_battery.threshold
        # Over USB, independent of the Bluetooth link.
        fields.update(self.usb_charging.snapshot())
        if plugin is not None:
            # Only True or None from a plugin (see PluginBatteryReading).
            for key, value in (
                ("phone_battery_charging", plugin.charging),
                ("phone_battery_full", plugin.full),
            ):
                if fields.get(key) is None and value is not None:
                    fields[key] = value
                    used_plugin = True
        fields["phone_battery_plugin"] = plugin.plugin_name if used_plugin and plugin else None
        return fields

    def _missing_feature_tools(self) -> frozenset[str]:
        """Feature switches that run without the programs they need."""
        if self.usb_charging.state == STATE_UNAVAILABLE:
            return frozenset({"usb_charging_state"})
        return frozenset()

    def _phone_status_changed(self) -> None:
        """Battery, signal or network may have changed: warn, then publish."""
        fields = self._phone_status()
        self._observe_low_battery(fields)
        if fields == self._published_phone or self._phone_emit_id is not None:
            return
        wait = self._phone_emitted_at + PHONE_STATUS_MIN_INTERVAL_SEC - self._clock()
        if wait <= 0:
            self._publish_phone_status()
            return
        self._phone_emit_id = self._schedule_seconds(
            max(1, math.ceil(wait)), self._phone_status_timer,
        )

    def _observe_low_battery(self, fields: dict[str, object]) -> None:
        level = fields.get("phone_battery_level")
        percent = level if isinstance(level, int) else None
        stepped = fields.get("phone_battery_source") == SOURCE_HFP
        if stepped and self._exact_battery_seen:
            # The LE level dropped out while HFP remains: an exact 23 % must
            # not read as the 20 % step and warn. Treat it as unknown, which
            # neither fires nor re-arms, until the exact level returns.
            # The USB level does not count as "seen": an unplugged cable
            # does not come back by itself, and muting the steps would
            # silence the warning for the rest of the connection. A
            # plugin's level does not count either, for the same reason.
            percent = None
        # On this computer's cable and charging (or full), or charging (or
        # full) by a plugin's word: no warning, but a level above the re-arm
        # mark still re-arms.
        charging = (
            fields.get("phone_battery_charging") is True
            or fields.get("phone_battery_full") is True
        )
        due = self.low_battery.observe(
            percent, enabled=self.battery_warning.enabled and not charging,
        )
        if due and percent is not None and self.battery_warning.enabled:
            log.info("iPhone battery is low; showing a desktop warning")
            exact = fields.get("phone_battery_source") != SOURCE_HFP
            self.events.phone_battery_low(percent, exact=exact)

    def _phone_status_timer(self) -> bool:
        self._phone_emit_id = None
        if self._phone_status() != self._published_phone:
            self._publish_phone_status()
        return False

    def _publish_phone_status(self) -> None:
        self._published_phone = self._phone_status()
        self._phone_emitted_at = self._clock()
        self._emit_status()

    def _set_auto_profile_reset(self, enabled: bool) -> dict:
        selected = save_auto_reset(enabled)
        self.profile_reset.set_enabled(selected)
        log.info("automatic profile reset %s", "enabled" if selected else "disabled")
        self._emit_status()
        return {"profile_reset_auto": self.profile_reset.enabled}

    def _set_battery_warning(self, enabled: bool) -> dict:
        selected = self.battery_warning.set(enabled)
        log.info("low-battery warning %s", "enabled" if selected else "disabled")
        self._observe_low_battery(self._phone_status())
        self._emit_status()
        return self._phone_status()

    def _set_tethering(self, enabled: bool, autoconnect: bool) -> dict:
        selected, automatic = self.tether_settings.set(enabled, autoconnect)
        log.info(
            "Bluetooth tethering %s (automatic %s)",
            "enabled" if selected else "disabled",
            "on" if automatic else "off",
        )
        return self.tether.configure(selected, automatic)

    def _emit_tether_changed(self) -> None:
        emit = getattr(self._dbus_service, "emit_tether_changed", None)
        if emit is not None:
            emit()

    def _observe_le_state(self, connected: bool | None) -> None:
        legacy_connected = self.bearers.legacy_connected
        if connected is not True and not legacy_connected:
            self.solicitation.set_needed(True)
        if self.ancs is not None:
            self.ancs.observe_bearer_state(
                connected, legacy_connected=legacy_connected,
            )
        try:
            # An owed release follows the link without a client, too.
            self.media_sessions.observe_bearer_state(connected)
            if self.ams is not None:
                self.ams.observe_bearer_state(connected)
        except Exception:
            log.warning("iPhone media control could not follow the LE link",
                        exc_info=True)
        if legacy_connected:
            # BlueZ cannot report LE here, so the bearer never reads as
            # connected. Only ANCS's own proof may withdraw the solicitation.
            self._sync_solicitation()

    def _on_ancs_status(self) -> None:
        # StartNotify is not the success boundary.  Keep solicitation on air
        # until a Control Point/Data Source round trip proves ANCS usable.
        if self.ancs is not None and self.ancs.connected:
            # An authorized Control Point round trip needs an encrypted LE
            # link, so it disproves a stale LE bond.
            self.bearers.note_le_usable("ANCS authorized")
        self._sync_solicitation()
        self._emit_status()

    def _sync_solicitation(self) -> None:
        end_to_end_ready = bool(
            config.ANCS_ENABLED
            and self.ancs is not None
            and self.ancs.connected
            and self.profiles.ready
        )
        self.solicitation.set_needed(not end_to_end_ready)

    def _mark_setup_task(self, task: str) -> bool:
        try:
            return self.setup_verification.mark(task)
        except (OSError, ValueError):
            log.warning("could not persist iPhone setup verification", exc_info=True)
            return False

    def _verify_setup_task(self, task: str) -> None:
        if self._mark_setup_task(task):
            self._emit_status()

    # ---- lifecycle -------------------------------------------------------

    def start(self) -> None:
        log.info("=== BlueFerry starting ===")
        config.ensure_dirs()

        # Type=dbus means owning the name is our readiness boundary. Publish
        # the control surface before any Bluetooth operation that can wait on
        # hardware or the phone.
        self._bus_name = claim_bus_name()
        self._avatar_files.sweep_orphans()
        # Construction may overlap the previous daemon finishing recovery.
        # Only its successor may refresh or act on the persisted obligation.
        self.recovery.adapter.reload_journal()
        self._dbus_service = MessagesService(
            self._bus_name,
            self.sessions,
            BackendDependencies(
                on_sent=self.events.sent,
                quick_replies=self.quick_replies,
                on_group_sent=self.events.group_sent,
                submit_obex=self.obex_worker.submit,
                defer_mark_read=self._defer_message_reads,
                sync_contacts=self.contact_sync.sync,
                contacts=self.contacts,
                status_provider=self._status,
                notification_policy=self.notification_policy,
                on_notification_policy_changed=self._notification_policy_changed,
                starred_threads=self.starred_threads,
                notification_apps=self.notification_apps,
                confirmed_groups=self.confirmed_groups,
                group_routes=self.group_routes,
                storage=self.storage,
                prepare_storage=lambda storage: prepare_storage(
                    storage, photos=self._contact_photos_enabled,
                ),
                on_storage_prepared=self._apply_storage_preparation,
                on_storage_changed=self._on_storage_changed,
                set_proximity_lock=self._set_proximity_lock,
                reconnect_phone=self._reconnect_phone,
                call_history=lambda: self.call_history,
                set_call_history=self._set_call_history,
                open_notification_click=self.events.open_notification_click,
                media=lambda: self.media,
                set_media_control=self._set_media_control,
                calls=self.calls,
                set_calls_enabled=self._set_calls_enabled,
                call_audio=self.call_audio,
                set_phone_battery_warning=self._set_battery_warning,
                set_auto_profile_reset=self._set_auto_profile_reset,
                set_media_mpris=self._set_media_mpris,
                tether=self.tether,
                set_tethering=self._set_tethering,
                phone_audio=self.audio_preference,
                notification_log=self.notification_log,
                notification_content=config.SHOW_NOTIFICATION_CONTENT,
                features=FeatureSettings(missing=self._missing_feature_tools),
                contact_photos=self._contact_photos_enabled,
                set_contact_photos=self._set_contact_photos,
                set_otp_autocopy=self._set_otp_autocopy,
            ),
        )
        if self.notification_log is not None:
            self.notification_log.set_listener(
                self._dbus_service.emit_notifications_changed
            )
        self.events.set_dbus_service(self._dbus_service)
        self.audio_preference.start()
        self._publish_media()
        self._initialize_storage()
        log.info("DBus service ready: %s", BUS_NAME)
        self._emit_status()

        if self._packaged:
            self._schedule_periodic(
                "_release_check_id", PACKAGE_RELEASE_CHECK_SEC, self._check_package_release
            )
        self._schedule_periodic(
            "_target_config_check_id", TARGET_CONFIG_CHECK_SEC, self._check_target_config
        )
        self._schedule_periodic("_storage_retry_id", STORAGE_RETRY_SEC, self._retry_storage)

        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, self._signal)

        # Let the GLib loop begin dispatching D-Bus before potentially slow
        # profile setup. This makes activation and GetStatus deterministic.
        self._startup_id = GLib.timeout_add(250, self._initialize)

    def _schedule_periodic(
        self, attr: str, seconds: int, callback: Callable[[], bool]
    ) -> None:
        """Run ``callback`` every ``seconds`` and keep its source id in ``attr``.

        The id is forgotten as soon as GLib destroys the source, so ``stop()``
        only removes timers that are still live.
        """
        setattr(self, attr, schedule_periodic(
            GLib.timeout_add_seconds, seconds, callback, lambda: setattr(self, attr, None),
        ))

    def _publish_media(self) -> None:
        """Connect the opt-in media controller to its D-Bus surfaces."""
        if self.media is None or self._dbus_service is None:
            return
        self.media.add_listener(self._dbus_service.emit_now_playing_changed)
        # Where the sound plays also depends on the AMS playback state.
        self.media.add_listener(self.phone_audio_route.media_changed)
        if self.media_settings.mpris:
            self._start_mpris()

    def _start_mpris(self, *, retrying: bool = False) -> None:
        if self.media is None or self._dbus_service is None or self.mpris is not None:
            return
        from blueferry.mpris import MPRIS_BUS_NAME, MprisPlayer, NameClaim, private_session_bus

        try:
            if self._mpris_connection is None or self._mpris_claim is None:
                # Own connection: the MPRIS name must not address the
                # BlueFerry object (sandbox proxies filter by name).
                self._mpris_connection = private_session_bus()
                self._mpris_claim = NameClaim(self._mpris_connection, MPRIS_BUS_NAME)
            self.mpris = MprisPlayer(
                self._mpris_connection, self.media, self._dbus_service.caller_guard,
                claim=self._mpris_claim,
            )
        except Exception:
            # Say it once, then keep trying for as long as it is wanted.
            if not retrying:
                log.warning("could not export the MPRIS player", exc_info=True)
            if self._mpris_retry_id is None:
                self._mpris_retry_id = self._schedule_seconds(
                    MPRIS_RETRY_SEC, self._retry_mpris,
                )
            return
        self._cancel_mpris_retry()

    def _retry_mpris(self) -> bool:
        self._mpris_retry_id = None
        if self.media_settings.mpris:
            self._start_mpris(retrying=True)
        return False

    def _cancel_mpris_retry(self) -> None:
        retry, self._mpris_retry_id = self._mpris_retry_id, None
        if retry is not None:
            GLib.source_remove(retry)

    def _stop_mpris(self) -> None:
        self._cancel_mpris_retry()
        mpris, self.mpris = self.mpris, None
        if mpris is not None:
            mpris.close()

    def _set_media_mpris(self, enabled: bool) -> dict:
        selected = self.media_settings.set_mpris(enabled)
        if selected:
            self._start_mpris()
        else:
            self._stop_mpris()
        log.info("iPhone MPRIS player %s", "enabled" if selected else "disabled")
        self._emit_status()
        return self._media_status()

    def _new_media(self) -> MediaController:
        return MediaController(
            le_enabled=config.ANCS_ENABLED,
            le_state=lambda: self.bearers.le_state,
        )

    def _media_status(self) -> dict[str, bool]:
        return {
            "media_control_enabled": self.media is not None,
            "media_control_available": bool(self.media and self.media.available),
            # The saved preference, and whether the player object exists.
            "media_mpris_enabled": self.media_settings.mpris,
            "media_mpris_active": self.mpris is not None,
        }

    def _set_media_control(self, enabled: bool) -> dict:
        selected = self.media_settings.set(enabled)
        if selected and self.media is None:
            self.media = self._new_media()
            self._publish_media()
            if self._media_device_path is not None:
                self._start_media(self._media_device_path)
        elif not selected and self.media is not None:
            # The MPRIS player and the GATT client go first: both still use
            # the controller while they shut down.
            self._stop_mpris()
            ams, self.ams = self.ams, None
            # Disable the phone's CCCs so a later opt-in gets the command
            # list again; a new client waits until that is done.
            if ams is not None:
                ams.stop(release=True)
            else:
                self.media_sessions.release()
            media, self.media = self.media, None
            media.close()
            self.phone_audio_route.media_changed()
        self.cover_art.set_enabled(selected)
        log.info("iPhone media control %s", "enabled" if selected else "disabled")
        self._emit_status()
        if self._dbus_service is not None:
            self._dbus_service.emit_now_playing_changed()
        return self._media_status()

    def _cover_changed(self, path: str | None) -> None:
        if self.media is not None:
            self.media.set_cover(path)
        self._emit_status_soon()

    def _on_media_availability(self, available: bool) -> None:
        if not available:
            self.phone_audio_route.media_unavailable()
        if self.media is not None:
            self.media.handle_availability(available)
        self._emit_status()

    def _media_released(self) -> None:
        # Only a renewed opt-in that is still wanted starts again.
        if (
            self.media_settings.enabled
            and self.media is not None
            and self._media_device_path is not None
        ):
            self._start_media(self._media_device_path)

    def _start_media(self, device_path: str) -> None:
        # Remembered so a later runtime opt-in can start on the same device.
        self._media_device_path = device_path
        if self.media is None or self.ams is not None:
            return
        if not config.ANCS_ENABLED:
            log.info("iPhone media control needs the LE link; compatibility mode disables it")
            return
        if self.media_sessions.release_owed:
            # Reusing the old notify session would write no CCC, and iOS
            # would not send its command list: finish the opt-out first.
            self.media_sessions.when_released(self._media_released)
            return
        media = self.media
        candidate = AmsClient(
            device_path,
            on_update=media.handle_update,
            on_supported_commands=media.handle_supported_commands,
            on_availability=self._on_media_availability,
            sessions=self.media_sessions,
        )
        self.ams = candidate
        media.attach(candidate)
        try:
            candidate.observe_bearer_state(self.bearers.le_state)
            candidate.start()
        except Exception:
            # Media control is optional: never let it block messaging.
            log.warning("iPhone media control could not start", exc_info=True)
            media.attach(None)
            self.ams = None
            candidate.stop()

    def _retry_storage(self) -> bool:
        # A daemon activated before the desktop keyring opens must recover
        # without requiring a client launch. Wallet I/O stays off the GLib loop.
        self._settle_contact_photos()
        self._delete_stale_pins()
        try:
            if self._dbus_service is not None:
                self._dbus_service.retry_storage_unlock()
        except Exception:
            log.warning("could not schedule background storage retry", exc_info=True)
        cleanup_pending = self._avatar_files.cleanup_pending
        self._avatar_files.retry_cleanup()
        if cleanup_pending != self._avatar_files.cleanup_pending:
            self._emit_status()
        self._queue_photo_erase()
        if (
            self.photo_settings.enabled
            and not self._photo_erase_pending
            and self.contact_sync.photo_refresh_pending
        ):
            self.contact_sync.refresh()
        return True

    def _initialize_storage(self) -> None:
        if self._dbus_service is not None:
            self._dbus_service.retry_storage_unlock(initialize=True)

    def _contact_photos_enabled(self) -> bool:
        return self.photo_settings.enabled

    def _delete_stale_pins(self) -> None:
        """With the notification list off, delete the saved pins once readable."""
        if self._stale_pins is None:
            return
        try:
            self._stale_pins.clear(strict=True)
        except (OSError, ValueError) as error:
            if not self._stale_pins_failed:
                log.warning("could not delete pinned notifications: %s", type(error).__name__)
            self._stale_pins_failed = True
            return
        self._stale_pins = None

    def _settle_contact_photos(self) -> None:
        """Apply the saved contact-photo choice once settings.json reads again.

        Until then photos are neither erased, fetched nor shown.
        """
        if not self.photo_settings.known and self.photo_settings.reload():
            if self.photo_settings.enabled:
                self.photo_files = self._avatar_files
                # A cache prepared while the choice was unknown has no photos,
                # including one a preparation still running will install.
                self._photo_cache_owed = True
            else:
                self._photo_erase_pending = True
                self._queue_photo_erase()
            # Pulls skipped while the choice was unknown are owed now.
            if self.contact_sync.needed():
                self.contact_sync.refresh()
            self._emit_status()
        if self._photo_cache_owed and self.storage.status.can_read:
            self._photo_cache_owed = False
            self._reload_contact_photos()

    def _contact_photo_path(self, address: str | None) -> str | None:
        photo_files = self.photo_files
        return photo_files.path_for(address) if photo_files is not None else None

    def _set_contact_photos(self, enabled: bool) -> dict:
        """Save the contact-photo opt-in and apply it without a restart.

        On: photos arrive with the next phonebook pull, which starts now.
        Off: avatar files are deleted at once and stored photos are erased
        on the OBEX worker, after any pull that is already running, so a
        pull that started with photos on cannot leave them behind.
        """
        was_enabled = self.photo_settings.enabled
        selected = self.photo_settings.set(enabled)
        if selected and not was_enabled:
            self.photo_files = self._avatar_files
            log.info("contact photos enabled; they arrive with the next contact sync")
            if not self._photo_erase_pending:
                self.contact_sync.photos_changed()
        elif not selected:
            photo_files, self.photo_files = self.photo_files, None
            if photo_files is not None:
                photo_files.clear()
            self._photo_erase_generation += 1
            self._photo_erase_pending = True
            self._queue_photo_erase()
            log.info("contact photos disabled")
        self._emit_status()
        return self._contact_photo_status()

    def _queue_photo_erase(self) -> None:
        """Keep erasure owed across queue rejection, storage errors and toggles.

        The existing storage retry tick retries failures. A newer opt-out
        needs its own erasure after any intervening photo-enabled pull.
        """
        if not self._photo_erase_pending or self._photo_erase_running:
            return
        generation = self._photo_erase_generation
        self._photo_erase_running = True

        def completed(erased: bool) -> None:
            self._photo_erase_running = False
            if not erased:
                return  # _erase_contact_photos logged the failure; retry later
            if generation == self._photo_erase_generation:
                self._photo_erase_pending = False
            self._reload_contact_photos()
            if self._photo_erase_pending:
                self._queue_photo_erase()
            elif self.photo_settings.enabled:
                # Opted back in while deletion was queued: fetch only after
                # the old deletion can no longer erase newly downloaded data.
                self.contact_sync.photos_changed()

        def failed(error: Exception) -> None:
            self._photo_erase_running = False
            log.warning("contact photo erasure deferred: %s", type(error).__name__)

        try:
            self.obex_worker.submit(
                self._erase_contact_photos, on_success=completed, on_error=failed,
            )
        except Exception as error:
            failed(error)

    def _reload_contact_photos(self) -> None:
        # Reload the cache with or without photo references and tell clients.
        try:
            self.contacts.refresh()
        except Exception as error:
            log.warning("could not reload contacts after a photo change: %s",
                        type(error).__name__)
        self._emit_status()

    def _erase_contact_photos(self) -> bool:
        try:
            if ContactRepository(self.storage).clear_photos():
                log.info("erased contact photos retained while the option was enabled")
        except Exception as error:
            log.warning("could not erase retained contact photos: %s", type(error).__name__)
            return False
        return True

    def _clear_photo_files(self) -> None:
        if self.photo_files is not None:
            self.photo_files.clear()
        self._avatar_files.retry_cleanup()

    def _retire_photo_files(self) -> None:
        # A refreshed cache must not reuse old files, but popups already
        # shown may still read theirs; see PhotoFiles.retire().
        if self.photo_files is not None:
            self.photo_files.retire()

    def _apply_storage_preparation(self, prepared: PreparedStorage) -> None:
        self._clear_photo_files()
        self.contacts.adopt_cache(prepared.contacts)
        self.contact_sync.storage_prepared()
        if self.call_history is not None:
            self.call_history.adopt(prepared.call_history)
        if prepared.has_messages:
            self._mark_setup_task(MESSAGE_NOTIFICATIONS)
        self._settle_contact_photos()

    def _on_storage_changed(self) -> None:
        self._clear_photo_files()
        if self.storage.status.can_write and self.contacts.count() > 0:
            self._mark_setup_task(CONTACTS)
        self.contact_sync.storage_changed()
        if self.call_history is not None:
            self.call_history.storage_changed()
        if self.notification_log is not None:
            self.notification_log.storage_changed()
        # Saved mutes become readable (or unreadable) with the storage.
        self.notification_apps.storage_changed()
        # Unlocking (or enabling) history catches up on what MAP missed.
        self.backfill.request("storage changed")
        self._emit_status()

    def _initialize(self) -> bool:
        self._startup_id = None
        self._initialization_retry_id = None
        try:
            self._initialize_bluetooth()
        except PairingRequiredError as error:
            log.warning("Bluetooth setup is incomplete: %s", error)
            delay = self.connectivity.failed(error)
            self._initialization_retry_id = GLib.timeout_add_seconds(delay, self._initialize)
            log.info("waiting %ds for pairing before checking again", delay)
        except Exception as error:
            log.exception("Bluetooth initialization failed; running degraded")
            delay = self.connectivity.failed(error)
            self._initialization_retry_id = GLib.timeout_add_seconds(delay, self._initialize)
            log.warning("retrying Bluetooth initialization in %ds", delay)
        finally:
            self._initializing = False
            self._emit_status()
        return False

    def _initialize_bluetooth(self) -> None:
        if (config.ANCS_ENABLED or self.recovery.adapter.restore_pending
                or self.recovery.adapter.cleanup_pending):
            self.recovery.start()
        if self.recovery.active or self.recovery.adapter.restore_pending:
            return
        # Upgrade cleanup must also run without a bond: the old policy
        # prevents that user from pairing in the first place.
        self.phone_audio.remove()
        if bond_status(
            config.IPHONE_MAC, config.ADAPTER, timeout=BOND_CHECK_TIMEOUT_SEC,
        ) is not True:
            raise PairingRequiredError(
                "the saved iPhone is not currently paired; open a client to pair it"
            )
        # Remember the bond before starting supervisors: even a partially
        # initialized daemon must stop if the phone is subsequently forgotten.
        self._target_bond_status = True

        # Class-of-Device is controller state, not durable configuration.
        # Repair it before opening either bearer and continue supervising it
        # for bluetoothd/controller resets during this daemon generation.
        self.adapter_class.start()
        try:
            prepared = bluez_setup.prepare_classic()
        except bluez_setup.CodAdapterBusy:
            # Typical right after a bluetoothd restart. The adapter-class
            # supervisor started above repairs the class within seconds, so
            # the bearers and ANCS must still start.
            log.info(
                "adapter busy while setting the device class; the "
                "adapter-class supervisor retries"
            )
            prepared = True
        if not prepared:
            log.warning(
                "adapter preparation reported issues — continuing anyway, "
                "but MAP/PBAP may be refused. Re-pair on iPhone after the "
                "adapter is in A/V Hands-Free CoD if the toggles aren't there."
            )
        self._watch_bluez_owner()
        _throttle_introspect_errors()
        self.bluez_health.start()
        self.solicitation.start()

        # A bond records trust but does not guarantee a live connection. The
        # bearer supervisor establishes BR/EDR but deliberately holds its own
        # outbound LE bootstrap until ProfileSupervisor completes its first
        # MAP/PBAP attempt. Phone-initiated LE remains usable for ANCS.
        self.bearers.start()
        self.tether.start()

        # ANCS — per-app notifications via BLE GATT. Independent of MAP/PBAP.
        # The bearer supervisor connects LE alongside BR/EDR; the client waits
        # for the three ANCS characteristics and subscribes when they appear.
        device_path = f"/org/bluez/{config.ADAPTER}/dev_{config.IPHONE_MAC.replace(':', '_')}"
        if config.ANCS_ENABLED and self.ancs is None:
            candidate = AncsClient(
                device_path,
                trace=self.pairing_trace.mark,
                on_event=self.events.ancs,
                on_status=self._on_ancs_status,
                on_transport_failure=self.bearers.recover_le_transport,
                on_call_activity=self._ancs_call_activity,
                include_non_message_notifications=lambda: (
                    self.notification_policy.value == ALL_NOTIFICATIONS
                ),
                include_app_notification=config.include_ancs_app,
                previously_authorized=(
                    NOTIFICATION_ACCESS in self.setup_verification.verified
                ),
                # Labels are app-defined content: never request them while
                # notification content is hidden.
                notification_actions=self._ancs_actions_active,
                on_notification_removed=self._ancs_notification_removed,
                on_actions_reset=self._ancs_actions_reset,
                on_removed=self._ancs_removed_on_iphone,
                on_session_reset=self._ancs_session_reset,
                on_missed_message=self.backfill.recover,
                recover_missed_messages=lambda: history_enabled(self.storage),
            )
            # Publish before start(): its initial D-Bus sweep can dispatch
            # an owner change that must invalidate the in-progress scan.
            self.ancs = candidate
            try:
                candidate.observe_bearer_state(
                    self.bearers.le_state,
                    legacy_connected=self.bearers.legacy_connected,
                )
                candidate.start()
            except Exception:
                self.ancs = None
                candidate.stop()
                raise
        elif not config.ANCS_ENABLED:
            log.info("ANCS connection disabled by pairing compatibility policy")
        self._start_media(device_path)
        self._watch_sleep_resume()

        # Sinks don't need the OBEX sessions — set them up now so ANCS events
        # still reach the desktop while MAP/PBAP are degraded.
        self.events.setup()
        if self.notification_log is not None and self.notification_log not in self.events.sinks:
            self.events.sinks.append(self.notification_log)
        self._start_plugin_popups()
        self._start_plugin_battery()
        # Optional calls only observe oFono; failures there never degrade
        # messaging, and a missing oFono is retried in the background.
        self.calls.start()
        self.phone_battery.start()
        self.usb_charging.start()
        self.phone_audio_route.start()
        self.cover_art.start()

        # Signal subscriptions belong to the GLib thread; the blocking session
        # creation itself belongs to the serialized OBEX worker.
        self.profiles.start()
        self._bluetooth_initialized = True
        if not config.ANCS_ENABLED and not self.recovery.adapter.cleanup_pending:
            self.recovery.stop()

        if not self.profiles.ready:
            log.warning("=== BlueFerry running in DEGRADED mode ===")
            log.warning("    No MAP/PBAP session yet; retry is automatic.")
        # The "ready" line in the happy path is emitted by
        # _post_sessions_setup, so we don't duplicate it here.

    def _start_plugin_popups(self) -> None:
        """Watch for content-free plugin popups (PLUGINS.md, capability notify)."""
        if self.plugin_popups is not None:
            return
        if self._bus_name is None:
            log.warning("plugin popups need the daemon's bus name; they stay off")
            return
        try:
            # Plugins hand popups only to the owner of io.weirdware.BlueFerry,
            # so fetch on exactly the connection that holds that name.
            self.plugin_popups = PluginPopups(
                self._bus_name.get_bus(), show=self.events.plugin_notification,
            )
        except Exception:
            log.warning("plugin popups are unavailable without a session bus")
            return
        self.plugin_popups.start()

    def _start_plugin_battery(self) -> None:
        """Follow a plugin that reports the iPhone's battery (capability
        ``battery``); inert without one."""
        if self.plugin_battery is not None:
            return
        if self._bus_name is None:
            log.warning("plugin battery needs the daemon's bus name; it stays off")
            return
        try:
            self.plugin_battery = PluginPhoneBattery(
                self._bus_name.get_bus(), on_change=self._phone_status_changed,
                schedule=GLib.timeout_add_seconds, cancel=GLib.source_remove,
            )
        except Exception:
            log.warning("plugin battery is unavailable without a session bus")
            return
        self.plugin_battery.start()

    def _plugin_popup_action(self, popup: PluginPopup) -> None:
        if self.plugin_popups is not None:
            self.plugin_popups.invoke(popup)

    def _watch_bluez_owner(self) -> None:
        """Supervise bluetoothd even when compatibility mode disables ANCS."""
        if self._bluez_owner_match is None:
            self._bluez_owner_match = get_system_bus().add_signal_receiver(
                self._on_bluez_owner_changed,
                dbus_interface="org.freedesktop.DBus",
                signal_name="NameOwnerChanged",
                bus_name="org.freedesktop.DBus",
                arg0="org.bluez",
            )

    def _on_bluez_owner_changed(self, _name, old_owner, new_owner) -> None:
        if self._bluez_owner_match is None:
            return
        self._bluez_owner_generation += 1
        generation = self._bluez_owner_generation
        self.phone_audio_route.bluez_owner_changed(bool(new_owner))
        self.cover_art.bluez_owner_changed(bool(new_owner))
        self.audio_preference.bluez_restarted()
        # Invalidate before discovery or advertising can dispatch more D-Bus
        # work. An interrupted power restoration keeps ordinary reconnects
        # paused until the recovery controller explicitly resumes them.
        self.recovery.invalidate()
        if old_owner:
            # Adapter power and discovery state belonged to the old
            # bluetoothd; the replacement is read again in _on_bluez_restart.
            self.proximity.inhibit(INHIBIT_ADAPTER_OFF, False)
            self.proximity.inhibit(INHIBIT_DISCOVERING, False)
        # Bearer observations from the old bluetoothd no longer prove presence.
        self.proximity.reset()
        observations.invalidate()
        if old_owner:
            bluez_setup.forget_advert_registration()
            # bluetoothd took every BNEP link and pending reply with it.
            self.tether.reset_after_bluez_restart()
        if new_owner and not self.recovery.active:
            # Reset before ANCS publishes status: that callback can already
            # register an advert with the replacement owner. Forgetting it
            # afterwards would discard a new registration as if it were old.
            self.solicitation.reset_after_bluez_restart()
        # Clear ANCS's old bearer observation before resetting the supervisor
        # that publishes its replacement. Otherwise the ANCS reset can erase
        # the new observation until the next physical link transition.
        if self.ancs is not None:
            self.ancs.observe_bluez_owner(old_owner, new_owner)
        # Optional media control must never cost messaging its
        # bluetoothd-restart recovery below.
        try:
            self.media_sessions.observe_bluez_owner(old_owner, new_owner)
            if self.ams is not None:
                self.ams.observe_bluez_owner(old_owner, new_owner)
        except Exception:
            log.warning("iPhone media control could not follow the BlueZ restart",
                        exc_info=True)
        # Battery objects and notification sessions belonged to the old owner.
        self._battery_link_seen = False
        self.phone_battery.bluez_owner_changed(bool(new_owner))
        if (
            new_owner
            and not self.recovery.active
            and self._bluez_owner_match is not None
            and generation == self._bluez_owner_generation
        ):
            self._on_bluez_restart()
        # Last: its change callback may poke the bearers, which must already
        # have been reset for the new bluetoothd above.
        self.bluez_health.owner_changed(str(new_owner or ""))

    def _on_bluez_restart(self) -> None:
        """Reapply MAP-first ordering before accepting the new BlueZ owner."""
        self.adapter_class.poke()
        # Hold first because resetting bearer observations immediately probes
        # the replacement daemon. The old OBEX transport is already gone, so
        # discard its local sessions without asking obexd to remove them.
        self.tether.reset_after_bluez_restart()
        self.bearers.hold_le()
        self.profiles.reconnect(
            "bluetoothd restarted",
            remove_remote_sessions=False,
        )
        self.bearers.reset_after_bluez_restart()
        self._read_adapter_inhibitors()

    def _read_adapter_inhibitors(self) -> None:
        """Seed the adapter-derived proximity inhibitors from bluetoothd.

        PropertiesChanged only reports changes, so after startup or a
        bluetoothd restart the current Powered/Discovering values are read
        once, asynchronously. A reply from a superseded owner is ignored.
        """
        generation = self._bluez_owner_generation

        def reply(properties) -> None:
            if generation == self._bluez_owner_generation:
                self._apply_adapter_inhibitors(properties)

        def failed(error) -> None:
            log.debug("could not read adapter state for proximity lock: %s", error)

        try:
            get_system_bus().call_async(
                "org.bluez",
                f"/org/bluez/{config.ADAPTER}",
                "org.freedesktop.DBus.Properties",
                "GetAll",
                "s",
                ("org.bluez.Adapter1",),
                reply,
                failed,
                timeout=5.0,
            )
        except dbus.exceptions.DBusException as error:
            failed(error)

    def _apply_adapter_inhibitors(self, properties) -> None:
        # Turning Bluetooth off on the desktop, or discovery for pairing, is a
        # deliberate local action, not the phone walking away.
        if "Powered" in properties:
            self.proximity.inhibit(INHIBIT_ADAPTER_OFF, not bool(properties["Powered"]))
        if "Discovering" in properties:
            self._adapter_discovering = bool(properties["Discovering"])
            self.proximity.inhibit(INHIBIT_DISCOVERING, self._adapter_discovering)

    def _resolve_otp_metadata(
        self, event: SmsEvent, done: Callable[[OtpMetadata | None], None],
    ) -> None:
        """Resolve a pushed code's phone metadata without blocking message dispatch."""
        session = self.sessions.map
        listener = self.listener
        path = event.message_path
        if session is None or listener is None or not path:
            done(None)
            return

        def operation() -> OtpMetadata | None:
            if self.sessions.map is not session or self.listener is not listener:
                return None
            return lookup_otp_metadata(session.path, path)

        def completed(metadata: OtpMetadata | None) -> None:
            if self.sessions.map is not session or self.listener is not listener:
                done(None)
                return
            done(metadata)

        def failed(error: Exception) -> None:
            log.debug("one-time code timestamp lookup failed: %s", type(error).__name__)
            done(None)

        try:
            self.obex_worker.submit(operation, on_success=completed, on_error=failed)
        except Exception as error:
            failed(error)

    def _profiles_lost(self, _reason: str) -> None:
        """Stop consumers that hold objects belonging to old sessions."""
        self.solicitation.set_needed(True)
        self.backfill.stop()
        if self.mns_watch is not None:
            self.mns_watch.stop()
            self.mns_watch = None
        if self.listener is not None:
            self.listener.stop()
            self.listener = None

    def _watch_sleep_resume(self) -> None:
        """Refresh profile sessions after suspend without waiting for a send."""
        if self._power_match is None:
            self._power_match = get_system_bus().add_signal_receiver(
                self._on_adapter_power_changed,
                dbus_interface="org.freedesktop.DBus.Properties",
                signal_name="PropertiesChanged",
                bus_name="org.bluez",
                path=f"/org/bluez/{config.ADAPTER}",
                arg0="org.bluez.Adapter1",
            )
            self._read_adapter_inhibitors()
        if self._disconnect_match is None:
            # Device1.Disconnected(reason, message) is documented in BlueZ
            # 5.87; on builds without it the match simply never fires.
            try:
                self._disconnect_match = get_system_bus().add_signal_receiver(
                    self._on_device_disconnected,
                    dbus_interface="org.bluez.Device1",
                    signal_name="Disconnected",
                    bus_name="org.bluez",
                    path=(
                        f"/org/bluez/{config.ADAPTER}/"
                        f"dev_{config.IPHONE_MAC.replace(':', '_')}"
                    ),
                )
            except dbus.exceptions.DBusException:
                log.debug("BlueZ disconnect reasons unavailable", exc_info=True)
        if self._sleep_match is not None:
            return
        try:
            manager = dbus.Interface(
                get_system_bus().get_object("org.freedesktop.login1", "/org/freedesktop/login1"),
                "org.freedesktop.login1.Manager",
            )
            self._sleep_match = manager.connect_to_signal(
                "PrepareForSleep", self._on_prepare_for_sleep
            )
        except dbus.exceptions.DBusException:
            log.debug("logind sleep monitoring unavailable", exc_info=True)

    def _on_device_disconnected(self, reason="", _message="") -> None:
        # Only the reason code is inspected or logged, never the message.
        code = str(reason)[:128]
        log.debug("iPhone disconnected (%s)", code)
        if code.rsplit(".", 1)[-1].casefold() == "local":
            self.proximity.local_disconnect()

    def _on_adapter_power_changed(self, _interface, changed, invalidated) -> None:
        if not self.recovery.active and ("Powered" in changed or "Powered" in invalidated):
            self.recovery.invalidate()
        self._apply_adapter_inhibitors(changed)

    def _on_prepare_for_sleep(self, sleeping) -> None:
        self.recovery.invalidate(suspended=bool(sleeping))
        if bool(sleeping):
            self.proximity.suspending()
            return
        if self.recovery.active:
            self.proximity.resumed()
            return
        log.info("system resumed — refreshing Bluetooth profile sessions")
        self.bearers.poke()
        # Ending the sleep inhibitor never arms on the pre-suspend cache; the
        # lock waits for a bearer transition or a post-resume poll.
        self.proximity.resumed()
        self.profiles.reconnect("system resumed")

    def _post_available_sessions_setup(self) -> None:
        """Start consumers for whichever OBEX profiles are currently live."""
        self.contact_sync.profiles_available()
        if self.call_history is not None:
            self.call_history.profiles_available()

        # Wire up MAP MNS listener.
        # Resolve through the current cache; contacts refreshes in place.
        if self.sessions.map is not None and self.listener is None:
            self.listener = MapEventListener(
                sessions=self.sessions,
                on_sms=self._map_message,
                on_read=self._message_read,
                resolve_contact=lambda raw: self.contacts.resolve(raw),
                submit_obex=self.obex_worker.submit,
            )
            self.listener.start()
            self.mns_watch = MnsWatch(
                config.IPHONE_MAC,
                on_missing=self._mns_missing,
                on_present=self._mns_present,
                on_lost=self._mns_disconnected,
            )
            self.mns_watch.start()
            self.backfill.request("MAP connected")

    def _map_message(self, event) -> None:
        """A live MNS message; a copy the backfill already stored only notifies."""
        self.events.message(event, persist=self.backfill.live_message(event))

    def _contact_addresses(self, name: str) -> list[str]:
        """Numbers and mail addresses of the contacts with exactly this name."""
        wanted = name.casefold()
        return [
            address for found, address in self.contacts.find_by_name(name)
            if found.casefold() == wanted
        ]

    def _backfill_changed(self) -> None:
        if self._dbus_service is not None:
            self._dbus_service.emit_history_changed()

    def _mns_disconnected(self) -> None:
        self.pairing_trace.mark("mns_disconnected")
        self._emit_status_soon()

    def _mns_present(self) -> None:
        self.pairing_trace.mark("mns_connected")
        self._mns_reconnect_spent = False
        self.backfill.request("MAP notifications connected")
        self._emit_status()

    def _mns_missing(self, reason: str) -> None:
        """Recreate MAP, whose registration is what makes the iPhone open MNS."""
        if self._mns_reconnect_spent:
            # A replacement session that never opened has no loss signal.
            self._emit_status()
            log.warning(
                "%s again after reconnecting MAP; new messages will not arrive "
                "until the iPhone reconnects",
                reason,
            )
            return
        self._mns_reconnect_spent = True
        log.warning("%s; reconnecting MAP", reason)
        self.profiles.reconnect(reason)

    def _message_read(self, handle: str) -> None:
        self.events.message_read(handle)
        if mark_event_handles_read([handle], storage=self.storage):
            if self._dbus_service is not None:
                self._dbus_service.emit_history_changed()

    def _defer_message_reads(self, session_path: str, handles: Sequence[str]) -> None:
        session = self.sessions.map
        if session is None or session_path != session.path:
            return
        for handle in handles:
            self.events.message_read(handle)
        self.read_receipts.defer(session_path, handles)

    def _defer_message_read_path(self, path: str) -> None:
        session_path, _, handle = path.rpartition("/")
        self._defer_message_reads(session_path, [handle])

    def _post_sessions_setup(self) -> None:
        """Finish setup once both MAP and PBAP are live."""
        self._post_available_sessions_setup()

        self._sync_solicitation()
        # Only when tethering and automatic tethering are both enabled, and
        # never ahead of MAP/PBAP: the phone's first host-initiated transactions stay theirs.
        self.tether.maybe_autoconnect()

        log.info(
            "=== BlueFerry ready (contacts=%d, sinks=%s) ===",
            self.contacts.count(),
            self.events.names,
        )

    def _ancs_actions_active(self) -> bool:
        """Whether ANCS action labels may be requested and shown at all."""
        # Labels are app-defined content: never request them while
        # notification content is hidden.
        return bool(
            self.notification_policy.ancs_actions and config.SHOW_NOTIFICATION_CONTENT
        )

    def _notification_policy_changed(self) -> None:
        ancs = self.ancs
        if ancs is not None:
            ancs.notification_actions_changed()
        # "No notifications" also retires open call popups right away.
        self.events.notification_policy_changed()
        # The app list reports the policy ("all_notifications").
        self._notification_apps_changed()
        self._emit_status()

    def _notification_apps_changed(self) -> None:
        emit = getattr(getattr(self, "_dbus_service", None), "emit_notification_apps_changed", None)
        if emit is not None:
            emit()

    def _perform_ancs_action(
        self, notification_id, positive, token, on_result=None
    ) -> bool:
        """Forward one clicked desktop action to the current ANCS session."""
        ancs = self.ancs
        if ancs is None:
            if on_result is not None:
                on_result(ACTION_DISCONNECTED)
            return False
        return ancs.perform_notification_action(
            notification_id, bool(positive), token, on_result
        )

    def _ancs_notification_removed(self, notification_id: int) -> None:
        """Close a desktop popup whose actionable iPhone notification is gone."""
        removed = getattr(self.events, "ancs_removed", None)
        if removed is not None:
            removed(notification_id)

    def _ancs_removed_on_iphone(self, notification_id: int) -> None:
        """Mark the listed record removed; opt-in: close its popup too."""
        if self.notification_log is not None:
            self.notification_log.mark_removed(notification_id)
        if not self.notification_policy.mirror_removals:
            return
        removed = getattr(self.events, "ancs_mirror_removed", None)
        if removed is not None:
            removed(notification_id)

    def _ancs_session_reset(self) -> None:
        # Always, even with the setting off: switching it on later must never
        # match a UID of an ended session. The notification list detaches
        # its records of the ended session for the same reason.
        if self.notification_log is not None:
            self.notification_log.session_reset()
        reset = getattr(self.events, "ancs_session_reset", None)
        if reset is not None:
            reset()

    def _ancs_actions_reset(self) -> None:
        """Close action popups whose UIDs died with the ANCS session."""
        reset = getattr(self.events, "ancs_actions_reset", None)
        if reset is not None:
            reset()

    def _contacts_refreshed(self) -> None:
        """GLib-side follow-up after a pull replaced the contact cache."""
        # Completing PullAll proves that the iPhone granted Sync Contacts,
        # even when its phonebook is empty.
        self._mark_setup_task(CONTACTS)
        self._retire_photo_files()
        if self._dbus_service is not None:
            self._dbus_service.operations.invalidate_conversations()
            self._dbus_service.emit_history_changed()
        self._emit_status()

    def request_call_history_sync(self, reason: str, *, full: bool = True) -> None:
        """Integration hook, e.g. for an HFP "call ended" event.

        A no-op unless call history is enabled. Requests coalesce and respect
        the MAP gating of automatic pulls; ``reason`` must not contain
        personal data because it is logged.
        """
        if self.call_history is not None:
            self.call_history.request_sync(reason, full=full)

    def _ancs_call_activity(self, activity: str) -> None:
        """ANCS saw a missed call or the end of an incoming call.

        Only the category is known here, never the caller. A missed call
        needs only the missed-calls list; an ended call may also have
        changed the received list.
        """
        self.request_call_history_sync(
            f"ancs {activity}", full=activity != "missed",
        )

    def _new_call_history(self) -> CallHistorySync:
        return CallHistorySync(
            sessions=self.sessions,
            storage=self.storage,
            submit=lambda *args, **kwargs: self.obex_worker.submit(*args, **kwargs),
            on_changed=self._call_history_changed,
            on_missed=self._missed_calls,
        )

    def _set_call_history(self, enabled: bool, missed_call_notifications: bool) -> dict:
        """Apply the user's opt-in at once; opting out erases retained calls."""
        self.call_history_settings.set(enabled, missed_call_notifications)
        if enabled and self.call_history is None:
            self.call_history = self._new_call_history()
            log.info("call history enabled")
            # Starts the poll and a prompt first (silent, seeding) sync when
            # PBAP is already connected; otherwise PBAP's arrival does.
            self.call_history.profiles_available()
        elif not enabled and self.call_history is not None:
            history, self.call_history = self.call_history, None
            history.disable()
            clear_call_history()
            log.info("call history disabled; retained calls erased")
            self._call_history_changed()
        self._emit_status()
        return self._call_history_status()

    def _call_history_status(self) -> dict:
        return {
            "call_history_enabled": self.call_history is not None,
            "missed_call_notifications": (
                self.call_history_settings.missed_call_notifications
            ),
        }

    def _call_history_changed(self) -> None:
        if self._dbus_service is not None:
            self._dbus_service.emit_call_history_changed()

    def _missed_calls(self, records: list[CallRecord]) -> None:
        """GLib-side: resolve callers against the contact cache and notify."""
        if not self.call_history_settings.missed_call_notifications:
            return
        notices = []
        for record in records:
            resolved = resolve_contact_name(record, self.contacts.resolve)
            notices.append(MissedCallNotice(
                caller=display_caller(record, resolved),
                known_contact=resolved is not None,
                occurred_at=record.occurred_at,
                match_keys=caller_match_keys(resolved, record.name, record.address),
                floating_time=is_floating_timestamp(record.raw_time),
            ))
        self.events.missed_calls(notices)

    def _status(self) -> dict:
        if self.contacts.count() > 0:
            self._mark_setup_task(CONTACTS)
        if self.ancs and self.ancs.connected:
            self._mark_setup_task(NOTIFICATION_ACCESS)
        ancs = self.ancs
        bearers = self.bearers.snapshot()
        return {
            "backend_release": self._running_release,
            "_build_id": self._running_build_id,
            "phone_profile_id": config.current_profile_id(config.IPHONE_MAC),
            "initializing": self._initializing,
            "ancs": bool(ancs and ancs.connected),
            "obex_open_failures": self.sessions.open_failures(),
            "pairing_trace": self.pairing_trace.snapshot(),
            "mns_connected": bool(self.mns_watch and self.mns_watch.connected),
            "ancs_subscribed": bool(ancs and ancs.subscribed),
            "ancs_authorized": bool(ancs and ancs.authorized),
            "ancs_actions": self._ancs_actions_active(),
            "ancs_actions_preference": self.notification_policy.ancs_actions,
            "notification_content_shown": config.SHOW_NOTIFICATION_CONTENT,
            **bearers,
            **self._reconnect_status(),
            **self.profile_reset.snapshot(),
            **self.bluez_health.snapshot(),
            # Without an LE bearer state, an ANCS round trip is the only
            # proof that LE is up.
            "le": bool(bearers.get("le")) or bool(
                self.bearers.legacy_connected and ancs and ancs.connected
            ),
            **self.proximity.snapshot(),
            **self._phone_status(),
            "contacts": self.contacts.count(),
            **self._contact_photo_status(),
            "events": history_count(storage=self.storage),
            "verified_iphone_setup": list(self.setup_verification.verified),
            "history_retention_days": config.HISTORY_RETENTION_DAYS,
            # Always present: clients show the opt-in checkbox from these.
            **self._call_history_status(),
            "notification_timeout_ms": config.NOTIFICATION_TIMEOUT_MS,
            "notification_policy": self.notification_policy.value,
            "contacts_only_notifications": (
                self.notification_policy.contacts_only
            ),
            # Configuration only; codes themselves never cross the bus.
            "otp_autocopy": self.otp_settings.enabled,
            # Older daemons report the values but have no runtime setters.
            "saved_opt_ins": True,
            "storage_policy": self.storage.status.policy,
            "storage_state": self.storage.status.state,
            "storage_detail": self.storage.status.detail,
            # Clients offer ResetStorage only while saved data is unreadable.
            "storage_reset": self.storage.reset_offered,
            **self._media_status(),
            **self.phone_audio_route.snapshot(),
            "notification_history_enabled": self.notification_log is not None,
            **self.cover_art.snapshot(),
            "notification_pins_max": MAX_PINNED_NOTIFICATIONS,
            **self.audio_preference.snapshot(),
            **self._controller_identity(),
            **self.connectivity.snapshot(),
        }

    def _contact_photo_status(self) -> dict[str, object]:
        settings = self.photo_settings
        status: dict[str, object] = {
            # False while the choice is unknown, as for older clients.
            "contact_photos": settings.enabled,
            "contact_photos_state": (
                "unknown" if not settings.known else "on" if settings.enabled else "off"
            ),
            "contact_photo_cleanup_pending": (
                self._photo_erase_pending or self._avatar_files.cleanup_pending
            ),
        }
        if not self.photo_settings.enabled:
            return status
        # Content-free counters: clients drop cached avatars on change.
        return {
            **status,
            "contact_photo_revision": self.contacts.photo_revision,
            "contact_photo_count": self.contacts.photo_count(),
        }
    def _le_bond_detection_applies(self) -> bool:
        """Report stale LE bonds only where ANCS is expected to work."""
        return bool(
            config.ANCS_ENABLED
            and not self._controller_identity()["ancs_limited_controller"]
        )

    def _controller_identity(self) -> dict[str, object]:
        cached = getattr(self, "_controller_identity_cache", None)
        if cached is None:
            vendor = str(
                controller_hardware(config.ADAPTER).get("vendor") or ""
            )
            cached = {
                "controller_vendor": vendor,
                "ancs_limited_controller": ancs_limited_vendor(vendor),
            }
            self._controller_identity_cache = cached
        return cached

    def _check_package_release(self) -> bool:
        current = installed_release()
        current_sha = installed_build_sha()
        current_build = build_id(current, current_sha) if current is not None else None
        if current_build == self._running_build_id:
            self._release_missing_checks = 0
            return True
        if current is None or (
            self._running_build_sha is not None and current_sha is None
        ):
            # Pacman may briefly replace the marker during an upgrade. Three
            # consecutive misses distinguish removal from that transient.
            self._release_missing_checks += 1
            if self._release_missing_checks < 3:
                return True
            log.info("package release marker remains absent; stopping daemon")
            main_loop.quit()
            return False
        self._release_missing_checks = 0
        log.info(
            "installed backend changed from %s to %s; restarting",
            self._running_build_id,
            current_build,
        )
        self._restart_after_upgrade = True
        main_loop.quit()
        return False

    def _check_target_config(self) -> bool:
        mac, adapter = config.current_target()
        if mac == config.IPHONE_MAC and adapter == config.ADAPTER:
            bonded = bond_status(mac, adapter, cached=True)
            # Unavailable adapters and transient inspection failures say
            # nothing about whether a bond was removed.
            if bonded is None:
                return True
            previous_bond = self._target_bond_status
            self._target_bond_status = bonded
            if bonded or previous_bond is False:
                return True
            self.recovery.forget_phone()
            if self.call_history is not None:
                # A re-paired (possibly reset) phone's first sync is silent.
                self.call_history.forget_phone()
            if previous_bond is None:
                # A missing bond at startup is a pairing prerequisite, not a
                # removal event. Clear stale state once, but keep the control
                # service and startup retries available for pairing.
                return True
            # The daemon may already have initialized its supervisors when a
            # user removes the bond through a desktop Bluetooth client. Stop
            # the current process so those supervisors cannot keep issuing
            # Connect/CreateSession calls for an explicitly forgotten phone.
            log.info("saved iPhone bond was removed; stopping daemon")
            self.proximity.inhibit(INHIBIT_FORGOTTEN)
            main_loop.quit()
            return False
        self.proximity.inhibit(INHIBIT_FORGOTTEN)
        if not mac:
            log.info("saved iPhone target was cleared; stopping daemon")
        else:
            log.info(
                "saved iPhone target changed; restarting daemon for %s on %s",
                mac,
                adapter,
            )
            self._restart_after_upgrade = True
        main_loop.quit()
        return False

    def _prepare_iphone_resume(self) -> ResumePlayback | None:
        """Bind handback to the media controller that was playing at request time."""
        media = self.media
        if media is None or not media.available or not media.state.playing:
            return None

        def resume(still_current: Callable[[], bool]) -> None:
            self._resume_iphone_playback(
                lambda: self.media is media and still_current(),
            )

        return resume

    def _iphone_playback_state(self) -> str:
        """``playing``, ``paused`` or ``unknown`` as reported over AMS."""
        media = self.media
        if media is None or not media.available or media.state.playback_state is None:
            return "unknown"
        return "playing" if media.state.playing else "paused"

    def _resume_iphone_playback(
        self, still_current: Callable[[], bool], attempt: int = 0,
    ) -> None:
        """Resume after iOS paused on losing its A2DP output.

        iOS reports the pause over AMS with a delay, so the cached state may
        still say "playing" when this runs. An explicit Play is safe at any
        time; only a toggle has to wait until the pause has been observed.
        """
        media = self.media
        if not still_current() or media is None or not media.available:
            return
        supported = media.state.supported_commands
        if RemoteCommandID.Play not in supported and media.state.playing:
            if attempt < _RESUME_RETRIES:
                def retry() -> bool:
                    if self.media is media:
                        self._resume_iphone_playback(still_current, attempt + 1)
                    return False

                GLib.timeout_add(_RESUME_RETRY_MS, retry)
            return
        try:
            media.send_command(
                "play",
                lambda *_: log.info("resumed iPhone playback after audio handback"),
                lambda error: log.info(
                    "iPhone playback resume failed: %s", type(error).__name__),
                still_current=still_current,
            )
        except Exception as error:  # media control may have gone away
            log.info("iPhone playback resume failed: %s", type(error).__name__)

    def stop(self) -> None:
        log.info("=== BlueFerry stopping ===")
        owner_match, self._bluez_owner_match = self._bluez_owner_match, None
        if owner_match is not None:
            try:
                owner_match.remove()
            except Exception:
                log.debug("could not remove BlueZ owner watch", exc_info=True)
        self.proximity.stop()
        self.recovery.stop()
        self.calls.stop()
        self.call_audio.stop()
        self._call_audio_worker.close()
        self.phone_battery.stop()
        self.usb_charging.stop()
        self._usb_charging_worker.close()
        self.audio_preference.stop()
        self.phone_audio_route.stop()
        self.cover_art.stop()
        if self._phone_emit_id is not None:
            try:
                GLib.source_remove(self._phone_emit_id)
            except Exception:
                log.debug("could not remove phone status timer", exc_info=True)
            self._phone_emit_id = None
        self.tether.stop()
        self.read_receipts.close()
        self.adapter_class.stop()
        self.bearers.stop()
        self.bluez_health.stop()
        self.profiles.stop()
        self.contact_sync.stop()
        self.backfill.stop()
        if self.call_history is not None:
            self.call_history.stop()
        for tid_attr in (
            "_release_check_id",
            "_target_config_check_id",
            "_storage_retry_id",
            "_startup_id",
            "_initialization_retry_id",
        ):
            tid = getattr(self, tid_attr, None)
            if tid is not None:
                try:
                    GLib.source_remove(tid)
                except Exception:
                    log.debug("could not remove daemon timer", exc_info=True)
                setattr(self, tid_attr, None)
        if self.mns_watch is not None:
            self.mns_watch.stop()
        if self.listener is not None:
            self.listener.stop()
        if self.ancs is not None:
            self.ancs.stop()
        if self.ams is not None:
            self.ams.stop()
        # No StopNotify on shutdown: the closing bus connection ends them.
        self.media_sessions.close()
        self._stop_mpris()
        if self.media is not None:
            self.media.close()
        self.solicitation.stop()
        if self.plugin_popups is not None:
            self.plugin_popups.stop()
        if self.plugin_battery is not None:
            self.plugin_battery.stop()
        self.events.stop()
        self._clear_photo_files()
        if self._sleep_match is not None:
            try:
                self._sleep_match.remove()
            except Exception:
                log.debug("could not remove sleep monitor", exc_info=True)
            self._sleep_match = None
        if self._power_match is not None:
            try:
                self._power_match.remove()
            except Exception:
                log.debug("could not remove power monitor", exc_info=True)
            self._power_match = None
        if self._disconnect_match is not None:
            try:
                self._disconnect_match.remove()
            except Exception:
                log.debug("could not remove disconnect monitor", exc_info=True)
            self._disconnect_match = None
        if self._dbus_service is not None:
            self._dbus_service.close()
        # BlueZ 5.87 SIGSEGVs in gobex when RemoveSession runs on shutdown,
        # including after a healthy MAP/PBAP lifetime. Drop local session
        # state only; the D-Bus disconnect and the next open's stale cleanup
        # release whatever obexd still holds.
        self.obex_worker.shutdown(
            cleanup=self._cleanup_bluetooth_worker,
        )
        self.storage.close()
        self.sessions.stop_monitoring()
        main_loop.quit()

    def _cleanup_bluetooth_worker(self) -> None:
        # Queued erasures may have been cancelled by shutdown. The worker is
        # now past every in-flight pull, so the last cleanup cannot be undone.
        if self._photo_erase_pending or (
            self.photo_settings.known and not self.photo_settings.enabled
        ):
            self._erase_contact_photos()
        # A second daemon still runs stop() when claiming the name fails. It
        # must not replay or clear recovery state belonging to the live owner.
        if self._bus_name is not None:
            self.recovery.adapter.finish_shutdown()
        self.sessions.close_all(remove_remote=False)

    def run(self) -> int:
        # `start()` must be inside the try.  A partially-completed startup can
        # already own a hardware-offloaded BLE advertisement; previously an
        # exception later in startup skipped stop()/UnregisterAdvertisement
        # and repeated systemd restarts exhausted all 20 controller slots.
        try:
            self.start()
            main_loop.run()
        finally:
            self.stop()
        return RESTART_AFTER_UPGRADE_EXIT if self._restart_after_upgrade else 0

    # ---- internals -------------------------------------------------------

    def _signal(self, signum, _frame):
        log.info("received signal %d, stopping", signum)
        main_loop.quit()


def _ping_bluez(on_reply: Callable[[], None], on_error: Callable[[Exception], None]) -> None:
    """Asynchronous org.freedesktop.DBus.Peer.Ping to bluetoothd."""
    get_system_bus().call_async(
        "org.bluez", "/", "org.freedesktop.DBus.Peer", "Ping", "", (),
        lambda *_args: on_reply(), on_error, timeout=PING_TIMEOUT_SEC,
    )


def _bluez_pid(on_pid: Callable[[int | None], None]) -> None:
    """Asynchronously ask the bus daemon for bluetoothd's process id."""
    get_system_bus().call_async(
        "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
        "GetConnectionUnixProcessID", "s", ("org.bluez",),
        lambda pid: on_pid(int(pid)), lambda _error: on_pid(None),
        timeout=PING_TIMEOUT_SEC,
    )


_introspect_filter: IntrospectNoReplyFilter | None = None


def _throttle_introspect_errors() -> None:
    """dbus-python logs each failed introspection; keep one per window."""
    global _introspect_filter
    if _introspect_filter is None:
        _introspect_filter = IntrospectNoReplyFilter()
        logging.getLogger("dbus.proxies").addFilter(_introspect_filter)
