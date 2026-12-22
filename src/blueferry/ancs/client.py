"""ANCS GATT client — subscribes to the three ANCS characteristics on a
paired iPhone, decodes Notification Source events, writes
GetNotificationAttributes commands to Control Point, parses Data Source
responses, and emits AncsEvents.

Protocol behavior established by the pairing experiments:

- We don't trust Device1.ServicesResolved as a readiness signal because
  BlueZ flips it true after BR/EDR SDP, before BLE GATT enumerates. Instead,
  we listen for ObjectManager.InterfacesAdded and wait for all three ANCS
  characteristic UUIDs to show up under the target iPhone's device path.

- StartNotify is called on Notification Source and Data Source as soon as
  they're present + we're paired. Control Point is write-only.

- For each NotificationAdded/Modified event we get on NS, we first request
  only AppIdentifier. Policy and per-app configuration are evaluated before
  requesting Title+Subtitle+Message, and the response comes back on DS.

- App display names are looked up lazily via GetAppAttributes and cached.

- With the opt-in BLUEFERRY_ANCS_ACTIONS, the full request also asks for the
  action labels announced by the Notification Source flags, and a clicked
  desktop action is sent back as PerformNotificationAction. It goes through
  the same serialized Control Point queue as attribute requests (at its
  head), so it never overlaps another write; it has no Data Source response
  and completes with the write reply.
"""
from __future__ import annotations

import itertools
import logging
import re
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass

import dbus
import dbus.exceptions
from gi.repository import GLib

from blueferry.ancs.constants import (
    ANCS_CHAR_UUIDS,
    CONTROL_POINT_CHAR,
    DATA_SOURCE_CHAR,
    MESSAGES_APP_ID,
    NOTIFICATION_SOURCE_CHAR,
    ActionID,
    AncsErrorCode,
    CategoryID,
    CommandID,
    EventID,
)
from blueferry.ancs.events import AncsEvent
from blueferry.ancs.parsers import (
    AppAttributes,
    DataSourceAssembler,
    DataSourceEvent,
    Notification,
    NotificationAttributes,
    att_error_code,
    build_get_app_attributes,
    build_get_notification_app_identifier,
    build_get_notification_attributes,
    build_perform_notification_action,
    parse_notification_app_identifier,
)
from blueferry.ancs.sequencer import RequestBacklog
from blueferry.bus import get_system_bus
from blueferry.gatt import write_request_options
from blueferry.limits import (
    MAX_ANCS_ACTIONABLE,
    MAX_ANCS_ACTIONS_IN_FLIGHT,
    MAX_ANCS_APP_CACHE,
    MAX_ANCS_PENDING_PER_APP,
    MAX_ANCS_REQUESTS,
)

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 15
DBUS_CALL_TIMEOUT_SECONDS = 10
# BlueZ rejects a WriteValue with org.bluez.Error.InProgress while another
# write on the same characteristic is unacknowledged (gatt-client.c write_op),
# e.g. from another D-Bus client. Retry briefly instead of dropping the request.
CONTROL_POINT_BUSY_RETRY_SECONDS = 1
MAX_CONTROL_POINT_BUSY_RETRIES = 3
# Quiet time after the last replayed notification before asking about them.
REPLAY_QUIET_SECONDS = 3
SUBSCRIBE_RETRY_SECONDS = 2
AUTHORIZATION_RETRY_SECONDS = 5
MANAGER_RETRY_SECONDS = 2
BEARER_SETTLE_SECONDS = 2
TRANSPORT_RESET_SECONDS = 15
# Without an LE bearer state, only a Control Point round trip can tell whether
# ANCS is reachable. Failed probes back off to this ceiling, and a proven
# transport is checked again at this interval.
LEGACY_RETRY_CAP_SECONDS = 60
LEGACY_HEALTH_SECONDS = 60
# A stale LE bond cycles the link about every two seconds for as long as the
# phone is nearby. Report bearer cycles at INFO at most once per interval and
# summarize the rest; the bearer supervisor owns the actionable warning.
BEARER_CYCLE_LOG_SECONDS = 60
# A previously authorized Control Point probe that times out on a settled LE
# link first re-enables the Notification Source and Data Source CCCs
# (StopNotify, then StartNotify) and repeats the probe, at most this often per
# LE link. Only then does the transport escalate to an LE reset.
MAX_NOTIFY_REFRESHES_PER_LINK = 1

_BLUEZ_BUS_NAME = "org.bluez"

# PerformNotificationAction outcomes reported to the caller. They carry no
# notification content and are safe to log.
ACTION_SENT = "sent"
ACTION_UNAVAILABLE = "unavailable"      # not offered, consumed, or removed
ACTION_DISCONNECTED = "disconnected"
ACTION_BUSY = "busy"
ACTION_REJECTED = "rejected"            # iOS reported Action Failed
ACTION_UNSUPPORTED = "unsupported"      # iOS rejected the command itself
ACTION_FAILED = "failed"


@dataclass(slots=True)
class _ActionRequest:
    uid: int
    positive: bool
    on_result: Callable[[str], None] | None


@dataclass(slots=True)
class _Actionable:
    """Actions iOS offered for one UID, bound to the event that offered them."""
    token: int
    positive: bool
    negative: bool
    in_flight: bool = False


@dataclass(slots=True)
class _PendingRequest:
    key: str
    packet: bytes
    assembler: DataSourceAssembler | None
    notification: Notification | None = None
    app_probe: bool = False
    expected_app_id: str | None = None
    authorization_probe: bool = False
    busy_retries: int = 0
    action_label_ids: tuple[int, ...] = ()
    action: _ActionRequest | None = None
    discarded: bool = False


_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")


def _char_path_to_device_path(char_path: str) -> str:
    """Drop the last two segments: …/hciN/dev_XX/serviceYYYY/charZZZZ → …/dev_XX."""
    return "/".join(char_path.rsplit("/", 2)[:-2])


def _connection_was_lost(error: dbus.exceptions.DBusException) -> bool:
    name = (error.get_dbus_name() or "").casefold()
    detail = (error.get_dbus_message() or str(error)).casefold()
    return (
        name.endswith(".notconnected")
        or "not connected" in detail
        or "no att transport" in detail
    )


def _permission_error(error: dbus.exceptions.DBusException) -> bool:
    name = error.get_dbus_name() or ""
    detail = (error.get_dbus_message() or "").casefold()
    return name.endswith((".NotAuthorized", ".NotPermitted")) or any(
        word in detail for word in ("not authorized", "permission denied", "forbidden")
    )


def _notify_registration_pending(error: dbus.exceptions.DBusException) -> bool:
    """Return whether BlueZ already holds this sender's notify registration.

    StartNotify on a device without an ATT link succeeds and is completed by
    bluetoothd when LE connects. Until then a repeated call is InProgress.
    """
    return (error.get_dbus_name() or "").casefold().endswith(".inprogress")


def _action_error_result(error: dbus.exceptions.DBusException) -> tuple[str, int | None]:
    """Map a failed PerformNotificationAction write to a result and ATT code."""
    if _connection_was_lost(error):
        return ACTION_DISCONNECTED, None
    code = att_error_code(error.get_dbus_message() or str(error))
    if code == AncsErrorCode.InvalidParameter:
        # The UID no longer names a notification on the phone, typically
        # because it was handled or cleared there first.
        return ACTION_UNAVAILABLE, code
    if code == AncsErrorCode.ActionFailed:
        return ACTION_REJECTED, code
    if code in (AncsErrorCode.UnknownCommand, AncsErrorCode.InvalidCommand):
        return ACTION_UNSUPPORTED, code
    return ACTION_FAILED, code


def _notification_is_already_stopped(
    error: dbus.exceptions.DBusException,
) -> bool:
    """Return whether BlueZ has already discarded our notify registration."""
    name = (error.get_dbus_name() or "").casefold()
    detail = (error.get_dbus_message() or str(error)).casefold()
    if name.endswith((".unknownobject", ".unknowninterface")):
        return True
    return any(
        marker in detail
        for marker in (
            "not notifying",
            "no notify session",
            "no notification session",
            "notify session not started",
        )
    )


class AncsClient:
    """Tracks ANCS characteristics under one target device and subscribes
    when all three are present.

    Idempotent: calling start() multiple times is harmless; if chars are
    already present at start time, we hook them immediately.
    The daemon forwards bluetoothd owner changes through observe_bluez_owner().
    """

    def __init__(
        self,
        device_path: str,
        on_event: Callable[[AncsEvent], None],
        on_status: Callable[[], None] | None = None,
        include_non_message_notifications: Callable[[], bool] | None = None,
        include_app_notification: Callable[[str], bool] | None = None,
        on_transport_failure: Callable[[], object] | None = None,
        *,
        trace: Callable[[str], None] = lambda _event: None,
        on_call_activity: Callable[[str], None] | None = None,
        previously_authorized: bool = False,
        notification_actions: bool | Callable[[], bool] = False,
        on_notification_removed: Callable[[int], None] | None = None,
        on_missed_message: Callable[[NotificationAttributes], None] | None = None,
        recover_missed_messages: Callable[[], bool] | None = None,
        on_actions_reset: Callable[[], None] | None = None,
        on_removed: Callable[[int], None] | None = None,
        on_session_reset: Callable[[], None] | None = None,
        schedule: Callable[[int, Callable[[], bool]], int] = GLib.timeout_add_seconds,
        cancel: Callable[[int], object] = GLib.source_remove,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._trace = trace
        self.device_path = device_path
        self.on_event = on_event
        self.on_status = on_status
        self._on_transport_failure = on_transport_failure
        # Content-free call signals derived from the notification category
        # only ("missed" / "ended"); see _report_call_activity().
        self._on_call_activity = on_call_activity
        self._include_non_message_notifications = (
            include_non_message_notifications or (lambda: False)
        )
        self._include_app_notification = (
            include_app_notification or (lambda _app_id: True)
        )
        self._schedule = schedule
        self._cancel = cancel
        self._clock = clock
        # kind -> (last INFO time, cycles demoted to DEBUG since then)
        self._bearer_cycle_logs: dict[str, tuple[float, int]] = {}
        self._notification_actions_setting = notification_actions
        self._on_notification_removed = on_notification_removed
        self._on_missed_message = on_missed_message
        self._recover_missed_messages = recover_missed_messages
        # Replayed notifications to check once the replay has gone quiet.
        self._replayed: OrderedDict[int, Notification] = OrderedDict()
        self._replayed_timer: int | None = None
        self._on_actions_reset = on_actions_reset
        # For clients that follow the iPhone's list: every removal (not only
        # actionable ones) and the end of a UID session, after which the old
        # UIDs may name other notifications.
        self._on_removed = on_removed
        self._on_session_reset = on_session_reset
        # Set once the current session delivered a live (not PreExisting)
        # event; a later PreExisting replay then means a new session.
        self._live_events_seen = False

        # Char path slots — set as InterfacesAdded fires
        self._ns_path: str | None = None
        self._ds_path: str | None = None
        self._cp_path: str | None = None
        self._notify_started = False
        self._authorized = False
        self.health_proof: float | None = None
        self.permission_denied = False
        # Keep this across bearer/subscription resets. A silent Control Point
        # probe can mean "permission not granted yet" during onboarding, but
        # after this client has already received an authorized response it is
        # evidence that the rebuilt GATT transport is stale.
        self._was_authorized = previously_authorized
        self._bearer_connected: bool | None = None
        self._subscription_generation = 0
        # The device is connected and BlueZ cannot report its LE bearer.
        self._legacy_connected = False
        self._legacy_retry_delay = SUBSCRIBE_RETRY_SECONDS
        self._bearer_ready = False
        self._transport_blocked = False
        self._owned_notify_paths: set[str] = set()
        # CCC re-enable before an LE reset: the toggle in progress (None when
        # idle) and how many this LE link has used.
        self._notify_refresh: object | None = None
        self._notify_refreshes = 0

        # In-flight per-notification attribute requests + app-name cache
        self._app_name_cache: OrderedDict[str, str] = OrderedDict()
        self._observed_app_ids: OrderedDict[str, None] = OrderedDict()
        self._pending_app_lookups: dict[str, list[NotificationAttributes]] = {}
        self._app_lookup_requested: set[str] = set()
        # Category of recently announced notifications, so a sink can tell
        # the phone's own missed-call popup apart without reading content.
        self._categories: OrderedDict[int, int] = OrderedDict()
        self._request_queue: RequestBacklog[_PendingRequest] = RequestBacklog(
            MAX_ANCS_REQUESTS
        )
        self._active_request: _PendingRequest | None = None
        self._request_timeout_id: int | None = None
        # Identity of the WriteValue call BlueZ has not answered yet. It is
        # tracked separately from _active_request: a request can finish
        # (response, timeout, reassembly failure) while its write is still
        # unacknowledged, and BlueZ rejects an overlapping write with
        # InProgress. Only the matching reply/error callback clears it.
        self._cp_write_token: object | None = None
        self._cp_busy_retry_id: int | None = None

        # UID -> offered actions for notifications whose labels were
        # delivered in the current ANCS session. Each entry carries the token
        # of the event that offered it; a desktop click must present the same
        # token. UIDs are only meaningful within one session and iOS reuses
        # them, so a subscription reset, a PreExisting replay, or any new
        # Added/Modified/Removed event for the UID invalidates the entry.
        self._actionable: OrderedDict[int, _Actionable] = OrderedDict()
        self._action_tokens = itertools.count(1)

        # ObjectManager watches live for the client lifetime. Characteristic
        # subscriptions are shorter-lived and are rebuilt as one unit whenever
        # BlueZ removes any part of the ANCS service.
        self._manager_signal_matches: list = []
        self._characteristic_signal_matches: list = []
        # Notification Source watch between an LE drop and the subscription
        # rebuilt after it, and the values it held; see _watch_early_events().
        self._early_match = None
        self._early_events: deque[bytes] = deque(maxlen=MAX_ANCS_REQUESTS)
        self._bluez_owner_generation = 0
        self._bluez_owner_available = True
        self._manager_bind_in_progress = False
        self._manager_rebind_pending = False
        self._manager_retry_id: int | None = None
        self._subscribe_retry_id: int | None = None
        self._authorization_retry_id: int | None = None
        self._bearer_settle_id: int | None = None
        self._transport_reset_id: int | None = None
        self._legacy_health_id: int | None = None
        self._started = False

    # ---- lifecycle ------------------------------------------------------

    def start(self) -> None:
        if self._started:
            return
        log.info("ANCS client starting; watching %s", self.device_path)
        self._bluez_owner_available = True
        self._started = True
        try:
            self._bind_manager_and_rescan()
        except Exception:
            self._started = False
            raise
        if self._transport_available:
            self._schedule_bearer_settle()

    def _bind_manager_and_rescan(self) -> None:
        """Reconnect ObjectManager signals and sweep the current object tree."""
        if self._manager_bind_in_progress:
            self._manager_rebind_pending = True
            return
        self._manager_bind_in_progress = True
        try:
            while self._started and self._bluez_owner_available:
                self._manager_rebind_pending = False
                generation = self._bluez_owner_generation
                try:
                    self._bind_manager_once(generation)
                except Exception:
                    if generation == self._bluez_owner_generation:
                        raise
                if (
                    not self._manager_rebind_pending
                    and generation == self._bluez_owner_generation
                ):
                    return
        finally:
            self._manager_bind_in_progress = False

    def _bind_manager_once(self, generation: int) -> None:
        self._remove_manager_watches()
        om = dbus.Interface(
            get_system_bus().get_object(_BLUEZ_BUS_NAME, "/"),
            "org.freedesktop.DBus.ObjectManager",
        )
        matches = []
        try:
            matches.append(
                om.connect_to_signal("InterfacesAdded", self._on_iface_added)
            )
            matches.append(
                om.connect_to_signal("InterfacesRemoved", self._on_iface_removed)
            )
            # Sweep current state — ANCS chars may already exist if we're
            # restarting against a live pair.
            managed = om.GetManagedObjects(timeout=DBUS_CALL_TIMEOUT_SECONDS)
        except Exception:
            for match in matches:
                try:
                    match.remove()
                except Exception:
                    log.debug("could not remove partial ANCS manager watch", exc_info=True)
            raise
        if (
            generation != self._bluez_owner_generation
            or not self._bluez_owner_available
        ):
            for match in matches:
                try:
                    match.remove()
                except Exception:
                    log.debug("could not remove stale ANCS manager watch", exc_info=True)
            return
        self._manager_signal_matches = matches
        for path, ifaces in managed.items():
            self._on_iface_added(path, ifaces)
        if (
            generation != self._bluez_owner_generation
            or not self._bluez_owner_available
        ):
            self._remove_manager_watches()
            self._cancel_subscribe_retry()
            self._stop_early_events()
            self._clear_characteristic_subscription(stop_notify=False)
            self._ns_path = self._ds_path = self._cp_path = None

    def _remove_manager_watches(self) -> None:
        for match in self._manager_signal_matches:
            try:
                match.remove()
            except Exception:
                log.debug("could not remove ANCS manager watch", exc_info=True)
        self._manager_signal_matches = []

    def observe_bluez_owner(self, old_owner, new_owner) -> None:
        """Rebuild discovery on an owner change forwarded by the daemon.

        BlueZ can recreate cached GATT objects before dbus-python retargets an
        existing well-known-name signal match.  Connecting fresh manager
        watches and then sweeping GetManagedObjects closes both sides of that
        race.
        """
        if not self._started:
            return
        self._bluez_owner_generation += 1
        self._bluez_owner_available = bool(new_owner)
        self._notify_refreshes = 0
        # The old bluetoothd took its pending write_op with it; its late
        # callback (if any) no longer gates the new owner's Control Point.
        self._cp_write_token = None
        if self._manager_bind_in_progress:
            self._manager_rebind_pending = True
        if old_owner:
            was_connected = self.connected
            log.info("BlueZ owner disappeared; resetting ANCS discovery")
            self._cancel_manager_retry()
            self._cancel_bearer_settle()
            self._cancel_transport_reset()
            self._remove_manager_watches()
            self._cancel_subscribe_retry()
            self._stop_early_events()
            self._clear_characteristic_subscription(stop_notify=False)
            self._bearer_connected = None
            self._legacy_connected = False
            self._legacy_retry_delay = SUBSCRIBE_RETRY_SECONDS
            self._bearer_ready = False
            self._transport_blocked = False
            self._owned_notify_paths.clear()
            self._ns_path = self._ds_path = self._cp_path = None
            if was_connected and self.on_status is not None:
                self.on_status()
        if not new_owner:
            return
        log.info("BlueZ owner available; rebuilding ANCS discovery")
        if self._manager_bind_in_progress:
            log.debug("deferring ANCS discovery rebuild until the current sweep finishes")
            return
        try:
            self._bind_manager_and_rescan()
        except Exception as error:
            log.warning(
                "could not rebuild ANCS discovery after BlueZ restart: %s; "
                "retrying in %ds",
                error,
                MANAGER_RETRY_SECONDS,
            )
            self._schedule_manager_retry()

    def _schedule_manager_retry(self) -> None:
        if not self._started or self._manager_retry_id is not None:
            return
        self._manager_retry_id = self._schedule(
            MANAGER_RETRY_SECONDS,
            self._retry_manager_bind,
        )

    def _retry_manager_bind(self) -> bool:
        self._manager_retry_id = None
        if not self._started:
            return False
        try:
            self._bind_manager_and_rescan()
        except Exception as error:
            log.warning("ANCS discovery rebuild still unavailable: %s", error)
            self._schedule_manager_retry()
        return False

    def _cancel_manager_retry(self) -> None:
        if self._manager_retry_id is None:
            return
        try:
            self._cancel(self._manager_retry_id)
        except Exception:
            log.debug("could not remove ANCS manager retry", exc_info=True)
        self._manager_retry_id = None

    @property
    def subscribed(self) -> bool:
        """GATT Notification Source/Data Source subscriptions are active."""
        return self._notify_started

    @property
    def authorized(self) -> bool:
        """iOS accepted a content-free Control Point probe."""
        return self._authorized

    @property
    def _transport_available(self) -> bool:
        """LE is known to be up, or it is unknown and GATT may be probed."""
        return self._bearer_connected is True or self._legacy_connected

    @property
    def connected(self) -> bool:
        # StartNotify only proves that BlueZ subscribed to the GATT
        # characteristics. iOS notification access is usable only after an
        # authorized Control Point round trip succeeds.
        return (
            self._transport_available
            and self._bearer_ready
            and not self._transport_blocked
            and self.subscribed
            and self.authorized
        )

    def observe_bearer_state(
        self, connected: bool | None, *, legacy_connected: bool = False,
    ) -> None:
        """Invalidate stale GATT state and rebuild it after an LE reconnect.

        BlueZ retains ANCS characteristic objects, and sometimes their
        ``Notifying`` property, across a physical LE disconnect. ObjectManager
        removal alone therefore cannot define the subscription lifecycle.

        ``legacy_connected`` means the device is connected and BlueZ has no
        LE bearer state to report. It permits GATT probes; only an ANCS
        response proves LE is up. A repeated legacy observation means the
        aggregate device state changed, so the transport is probed again.
        """
        if legacy_connected != self._legacy_connected:
            was_connected = self.connected
            self._legacy_connected = legacy_connected
            self._legacy_retry_delay = SUBSCRIBE_RETRY_SECONDS
            self._cancel_subscribe_retry()
            self._cancel_bearer_settle()
            self._cancel_transport_reset()
            self._stop_early_events()
            self._clear_characteristic_subscription(stop_notify=False)
            self._bearer_ready = False
            self._transport_blocked = False
            if was_connected and self.on_status is not None:
                self.on_status()
            if legacy_connected:
                log.info(
                    "iPhone connected without LE bearer state; "
                    "probing ANCS over GATT"
                )
                self._bearer_connected = None
                if self._started:
                    self._schedule_bearer_settle()
                return
            if connected is not True:
                # The reset above already retired everything a disconnect
                # would; do not report the same loss twice.
                self._bearer_connected = connected
                return
        elif legacy_connected:
            self._bearer_connected = None
            self._legacy_transport_hint()
            return
        if connected is None:
            self._bearer_connected = None
            self._early_events.clear()
            self._bearer_ready = False
            self._cancel_bearer_settle()
            return
        previous = self._bearer_connected
        self._bearer_connected = connected
        if not connected:
            # Only a confirmed link boundary renews the CCC refresh budget.
            self._notify_refreshes = 0
            # A confirmed disconnect retires the failed transport. An
            # intervening unknown cache read must not erase that boundary;
            # unknown alone must never unblock a failed live transport.
            self._transport_blocked = False
            self._bearer_ready = False
            self._cancel_bearer_settle()
            self._cancel_transport_reset()
            self._early_events.clear()
            self._watch_early_events()
            had_state = bool(
                self._notify_started
                or self._authorized
                or self._characteristic_signal_matches
                or self._owned_notify_paths
                or self._active_request is not None
                or self._request_queue
            )
            if not had_state:
                # A StartNotify call may still be awaiting its reply before
                # any ownership or signal matches have been committed.
                self._subscription_generation += 1
                return
            self._log_bearer_cycle(
                "disconnected",
                "iPhone LE bearer disconnected; resetting ANCS subscription",
            )
            self._cancel_subscribe_retry()
            # Do not StopNotify: bluetoothd 5.87 SIGSEGVs in register_notify_cb
            # when a CCC enable completes after that registration was freed or
            # the ATT link dropped. Drop local receivers and keep ownership so
            # reconnect can rebind signals without touching the handle.
            self._clear_characteristic_subscription(stop_notify=False)
            if self.on_status is not None:
                self.on_status()
            return

        if previous is True:
            return
        if self._transport_blocked:
            # The reset timer may have elapsed while the bearer was unknown.
            # Wait for a real reset, but do not lose the recovery request.
            self._schedule_transport_reset()
            return
        if previous is False:
            self._log_bearer_cycle(
                "reconnected",
                "iPhone LE bearer reconnected; rebuilding ANCS subscription",
            )
        if self._started:
            self._schedule_bearer_settle()

    def _log_bearer_cycle(self, kind: str, message: str) -> None:
        """Log a bearer cycle at INFO, demoting rapid repeats to DEBUG."""
        now = self._clock()
        last = self._bearer_cycle_logs.get(kind)
        if last is not None and now - last[0] < BEARER_CYCLE_LOG_SECONDS:
            self._bearer_cycle_logs[kind] = (last[0], last[1] + 1)
            log.debug("%s", message)
            return
        suppressed = last[1] if last is not None else 0
        self._bearer_cycle_logs[kind] = (now, 0)
        if suppressed:
            log.info("%s (%d more since the last report)", message, suppressed)
        else:
            log.info("%s", message)

    def _schedule_bearer_settle(self) -> None:
        if self._bearer_settle_id is not None or not self._transport_available:
            return
        self._bearer_settle_id = self._schedule(
            BEARER_SETTLE_SECONDS,
            self._finish_bearer_settle,
        )

    def _finish_bearer_settle(self) -> bool:
        self._bearer_settle_id = None
        if not self._started or not self._transport_available:
            return False
        self._bearer_ready = True
        self._try_subscribe()
        return False

    def _cancel_bearer_settle(self) -> None:
        if self._bearer_settle_id is None:
            return
        try:
            self._cancel(self._bearer_settle_id)
        except Exception:
            log.debug("could not remove ANCS bearer settle timer", exc_info=True)
        self._bearer_settle_id = None

    def _mark_transport_failed(self) -> None:
        """Latch a stale GATT transport until LE cycles or a probe succeeds."""
        was_connected = self.connected
        self._trace("ancs_transport_failed")
        self._transport_blocked = True
        self._early_events.clear()
        self._bearer_ready = False
        self._cancel_bearer_settle()
        self._cancel_subscribe_retry()
        self._clear_characteristic_subscription(stop_notify=False)
        if self._legacy_connected:
            # There is no LE-only reset and no bearer transition to wait for.
            # Keep the notify registrations, which bluetoothd completes when
            # the phone's LE link arrives, and probe again with backoff.
            self._schedule_subscribe_retry()
        else:
            self._schedule_transport_reset()
        if was_connected and self.on_status is not None:
            self.on_status()

    def _schedule_transport_reset(self) -> None:
        if (
            self._started
            and self._bearer_connected is True
            and self._on_transport_failure is not None
            and self._transport_reset_id is None
        ):
            self._transport_reset_id = self._schedule(
                TRANSPORT_RESET_SECONDS,
                self._request_transport_reset,
            )

    def _request_transport_reset(self) -> bool:
        self._transport_reset_id = None
        if (
            self._started
            and self._transport_blocked
            and self._bearer_connected is True
            and self._on_transport_failure is not None
        ):
            self._on_transport_failure()
        return False

    def _cancel_transport_reset(self) -> None:
        if self._transport_reset_id is None:
            return
        try:
            self._cancel(self._transport_reset_id)
        except Exception:
            log.debug("could not remove ANCS transport reset timer", exc_info=True)
        self._transport_reset_id = None

    def stop(self) -> None:
        log.info("ANCS client stopping")
        was_connected = self.connected
        self._started = False
        self._bluez_owner_available = False
        self._manager_rebind_pending = False
        self._cancel_manager_retry()
        self._cancel_subscribe_retry()
        self._cancel_authorization_retry()
        self._cancel_bearer_settle()
        self._cancel_transport_reset()
        self._stop_early_events()
        self._clear_characteristic_subscription(
            stop_notify=self._bearer_connected is True and self._bearer_ready,
        )
        self._owned_notify_paths.clear()
        self._remove_manager_watches()
        self._ns_path = self._ds_path = self._cp_path = None
        if was_connected and self.on_status is not None:
            self.on_status()

    # ---- ObjectManager event handlers -----------------------------------

    def _on_iface_added(self, path, ifaces):
        path_s = str(path)
        char = ifaces.get("org.bluez.GattCharacteristic1")
        if char is None:
            return
        uuid = str(char.get("UUID", "")).lower()
        if uuid not in ANCS_CHAR_UUIDS:
            return
        if _char_path_to_device_path(path_s) != self.device_path:
            return
        if uuid == NOTIFICATION_SOURCE_CHAR:
            if self._ns_path != path_s:
                self._trace("ancs_notification_source")
            self._ns_path = path_s
            log.info("ANCS Notification Source found: %s", path_s)
        elif uuid == DATA_SOURCE_CHAR:
            if self._ds_path != path_s:
                self._trace("ancs_data_source")
            self._ds_path = path_s
            log.info("ANCS Data Source found:         %s", path_s)
        elif uuid == CONTROL_POINT_CHAR:
            if self._cp_path != path_s:
                self._trace("ancs_control_point")
            self._cp_path = path_s
            log.info("ANCS Control Point found:       %s", path_s)
        if self._legacy_connected and self._transport_blocked:
            # Removal cancelled the pending probe. Resume once all three
            # characteristics are back; no bearer transition will do it.
            # BlueZ exports them again when LE resolves, so probe promptly.
            self._legacy_retry_delay = SUBSCRIBE_RETRY_SECONDS
            self._schedule_subscribe_retry()
            return
        self._try_subscribe()

    def _on_iface_removed(self, path, ifaces):
        path_s = str(path)
        for attr in ("_ns_path", "_ds_path", "_cp_path"):
            if getattr(self, attr) == path_s:
                was_connected = self.connected
                self._trace("ancs_characteristic_removed")
                setattr(self, attr, None)
                self._cancel_subscribe_retry()
                self._cancel_authorization_retry()
                self._stop_early_events()
                self._clear_characteristic_subscription(stop_notify=False)
                self._owned_notify_paths.discard(path_s)
                log.warning("ANCS char gone: %s", path_s)
                if was_connected and self.on_status is not None:
                    self.on_status()
                break

    def _clear_characteristic_subscription(self, *, stop_notify: bool = True) -> None:
        """Remove receivers and notification ownership before rediscovery."""
        self._subscription_generation += 1
        self._cancel_authorization_retry()
        self._cancel_legacy_health()
        for match in self._characteristic_signal_matches:
            try:
                match.remove()
            except Exception:
                log.debug("could not remove ANCS characteristic watch", exc_info=True)
        self._characteristic_signal_matches = []
        # A CCC re-enable in progress belongs to this subscription; its late
        # replies only update notify ownership.
        self._notify_refresh = None
        if self._notify_started and stop_notify:
            self._stop_bluez_notifications()
        self._notify_started = False
        self._authorized = False
        self._reset_requests()
        self._reset_actions()
        self._end_session()

    def _watch_early_events(self) -> None:
        """Hold Notification Source values until the next subscription.

        BlueZ keeps our notify registration across an LE drop and rewrites the
        CCC as soon as LE returns. iOS may then replay its notifications at
        once, before BEARER_SETTLE_SECONDS allows a new subscription.
        """
        path = self._ns_path
        if (
            not self._started or self._early_match is not None
            or path is None or path not in self._owned_notify_paths
        ):
            return

        def on_changed(iface, changed, _invalidated) -> None:
            value = changed.get("Value")
            # Without LE the value came over a short-lived BR/EDR channel,
            # whose UIDs mean nothing on the next link.
            if (
                iface == "org.bluez.GattCharacteristic1" and value is not None
                and self._early_match is not None
                and self._bearer_connected is True and not self._transport_blocked
            ):
                self._early_events.append(bytes(value))

        try:
            self._early_match = get_system_bus().add_signal_receiver(
                on_changed,
                dbus_interface="org.freedesktop.DBus.Properties",
                signal_name="PropertiesChanged",
                bus_name=_BLUEZ_BUS_NAME,
                path=path,
            )
        except dbus.exceptions.DBusException:
            log.debug("could not watch for early ANCS events", exc_info=True)

    def _stop_early_events(self) -> None:
        self._early_events.clear()
        match, self._early_match = self._early_match, None
        if match is None:
            return
        try:
            match.remove()
        except Exception:
            log.debug("could not remove early ANCS watch", exc_info=True)

    def _stop_bluez_notifications(self) -> None:
        """Remove notification ownership created by us while ATT is up."""
        current_paths = tuple(
            path
            for path in (self._ns_path, self._ds_path)
            if path is not None and path in self._owned_notify_paths
        )
        remaining_paths = tuple(sorted(
            self._owned_notify_paths.difference(current_paths)
        ))
        for path in current_paths + remaining_paths:
            try:
                dbus.Interface(
                    get_system_bus().get_object("org.bluez", path),
                    "org.bluez.GattCharacteristic1",
                ).StopNotify(timeout=DBUS_CALL_TIMEOUT_SECONDS)
            except dbus.exceptions.DBusException as error:
                if _notification_is_already_stopped(error):
                    # BlueZ already dropped this registration; forget it so a
                    # later StartNotify is allowed.
                    self._owned_notify_paths.discard(path)
                    log.debug("ANCS notification was already stopped: %s", path)
                else:
                    log.debug("could not stop ANCS notification", exc_info=True)
            else:
                self._owned_notify_paths.discard(path)

    def _try_subscribe(self) -> None:
        if self._notify_started:
            return
        if self._transport_blocked:
            return
        # BlueZ keeps bonded ANCS objects after ATT drops. StartNotify/CP on
        # those objects returns Not connected / No ATT transport and never
        # reaches iOS, so the notification-access prompt does not appear.
        if not self._transport_available or not self._bearer_ready:
            return
        if not (self._ns_path and self._ds_path and self._cp_path):
            return
        generation = self._bluez_owner_generation
        subscription_generation = self._subscription_generation
        self._trace("ancs_subscribe_start")
        ns_path = self._ns_path
        ds_path = self._ds_path

        def current_attempt() -> bool:
            return (
                self._started
                and generation == self._bluez_owner_generation
                and subscription_generation == self._subscription_generation
            )

        def on_ns_changed(*args) -> None:
            if current_attempt():
                self._on_ns_changed(*args)

        def on_ds_changed(*args) -> None:
            if current_attempt():
                self._on_ds_changed(*args)

        def remove_attempt_matches(matches) -> None:
            for match in matches:
                try:
                    match.remove()
                except Exception:
                    log.debug("could not remove stale ANCS signal watch", exc_info=True)

        # Install receivers before StartNotify so the first value cannot arrive
        # in the gap between notification activation and signal registration.
        matches = []
        try:
            bus = get_system_bus()
            matches.append(bus.add_signal_receiver(
                on_ns_changed,
                dbus_interface="org.freedesktop.DBus.Properties",
                signal_name="PropertiesChanged",
                bus_name="org.bluez",
                path=ns_path,
            ))
            matches.append(bus.add_signal_receiver(
                on_ds_changed,
                dbus_interface="org.freedesktop.DBus.Properties",
                signal_name="PropertiesChanged",
                bus_name="org.bluez",
                path=ds_path,
            ))
            if not current_attempt():
                remove_attempt_matches(matches)
                return
            ns = dbus.Interface(
                bus.get_object("org.bluez", ns_path),
                "org.bluez.GattCharacteristic1",
            )
            ds = dbus.Interface(
                bus.get_object("org.bluez", ds_path),
                "org.bluez.GattCharacteristic1",
            )
            start_ns = self._should_start_notify(ns_path)
            if not current_attempt():
                remove_attempt_matches(matches)
                return
            if start_ns:
                self._start_notify(ns)
                if current_attempt():
                    self._owned_notify_paths.add(ns_path)
            if not current_attempt():
                remove_attempt_matches(matches)
                return
            start_ds = self._should_start_notify(ds_path)
            if not current_attempt():
                remove_attempt_matches(matches)
                return
            if start_ds:
                self._start_notify(ds)
                if current_attempt():
                    self._owned_notify_paths.add(ds_path)
        except dbus.exceptions.DBusException as e:
            if not current_attempt():
                remove_attempt_matches(matches)
                log.debug("discarded stale ANCS subscribe attempt after the session changed")
                return
            self._trace("ancs_subscribe_failed")
            log.warning("ANCS StartNotify failed: %s", e.get_dbus_name())
            self._observe_permission_error(e)
            for match in matches:
                try:
                    match.remove()
                except Exception:
                    log.debug("could not roll back ANCS signal watch", exc_info=True)
            if _connection_was_lost(e):
                self._mark_transport_failed()
            else:
                # Do not StopNotify a characteristic that succeeded before a
                # later CCC write failed. Our ownership set lets the retry
                # resume without racing ATT teardown in bluetoothd. Before
                # first authorization, a disconnected error is also retried:
                # the pending subscription is part of the LE bootstrap.
                self._schedule_subscribe_retry()
            return
        if not current_attempt():
            remove_attempt_matches(matches)
            return
        self._cancel_subscribe_retry()
        self._characteristic_signal_matches = matches
        self._trace("ancs_subscribed")
        self._notify_started = True
        # A fresh Notification Source subscription starts a new UID session.
        self._reset_actions()
        self._end_session()
        log.info(
            "ANCS characteristic subscriptions active; requesting notification access"
        )
        self._queue_authorization_probe()
        # A CCC written just now starts its own replay, under its own UIDs.
        early = [] if start_ns else list(self._early_events)
        self._stop_early_events()
        if early:
            log.debug("ANCS events held since the reconnect: %d", len(early))
        for value in early:
            if current_attempt():  # the probe can already have failed
                self._on_notification(value)

    def _start_notify(self, characteristic) -> None:
        try:
            characteristic.StartNotify(timeout=DBUS_CALL_TIMEOUT_SECONDS)
        except dbus.exceptions.DBusException as error:
            # Probing without a known LE link repeats StartNotify while the
            # earlier registration is still waiting for ATT. That is the
            # state being asked for, not a failure.
            if not (self._legacy_connected and _notify_registration_pending(error)):
                raise

    def _should_start_notify(self, path: str) -> bool:
        """Skip StartNotify only when BlueZ still reports Notifying=true."""
        if path not in self._owned_notify_paths:
            return True
        return self._cached_notifying(path) is not True

    def _cached_notifying(self, path: str) -> bool | None:
        """Read BlueZ's local Notifying flag. This is not an ATT handle read."""
        try:
            props = dbus.Interface(
                get_system_bus().get_object("org.bluez", path),
                "org.freedesktop.DBus.Properties",
            )
            getter = getattr(props, "Get", None)
            if getter is None:
                return None
            return bool(
                getter(
                    "org.bluez.GattCharacteristic1",
                    "Notifying",
                    timeout=DBUS_CALL_TIMEOUT_SECONDS,
                )
            )
        except Exception:
            log.debug("ANCS Notifying property unavailable for %s", path, exc_info=True)
            return None

    def _schedule_subscribe_retry(self) -> None:
        if (
            not self._started
            or self._subscribe_retry_id is not None
            or not (self._ns_path and self._ds_path and self._cp_path)
        ):
            return
        delay = SUBSCRIBE_RETRY_SECONDS
        if self._legacy_connected:
            delay = self._legacy_retry_delay
            self._legacy_retry_delay = min(delay * 2, LEGACY_RETRY_CAP_SECONDS)
        self._trace("ancs_subscribe_retry_scheduled")
        self._subscribe_retry_id = self._schedule(delay, self._retry_subscribe)

    def _retry_subscribe(self) -> bool:
        self._trace("ancs_subscribe_retry")
        self._subscribe_retry_id = None
        if self._started:
            if self._legacy_connected:
                # The retry is itself the probe that replaces a bearer cycle.
                self._transport_blocked = False
                self._bearer_ready = True
            self._try_subscribe()
        return False

    def _legacy_transport_hint(self) -> None:
        """Probe now: the aggregate device state changed under unknown LE."""
        if not self._started:
            return
        if self.connected:
            self.probe_health()
        elif self._subscribe_retry_id is not None:
            self._cancel_subscribe_retry()
            self._legacy_retry_delay = SUBSCRIBE_RETRY_SECONDS
            self._schedule_subscribe_retry()

    def _cancel_subscribe_retry(self) -> None:
        if self._subscribe_retry_id is None:
            return
        try:
            self._cancel(self._subscribe_retry_id)
        except Exception:
            log.debug("could not remove ANCS subscription retry", exc_info=True)
        self._subscribe_retry_id = None

    def probe_health(self) -> None:
        """Verify a quiet, healthy transport without requesting message content."""
        if self.connected and self._active_request is None and not self._request_queue:
            self._queue_authorization_probe(force=True)

    def _queue_authorization_probe(self, *, force: bool = False) -> None:
        if not self._notify_started or (self._authorized and not force):
            return
        request = _PendingRequest(
            key="authorization",
            packet=build_get_app_attributes(MESSAGES_APP_ID),
            assembler=DataSourceAssembler(
                CommandID.GetAppAttributes,
                [0],
                app_id=MESSAGES_APP_ID,
            ),
            authorization_probe=True,
        )
        if self._request_queue.enqueue(request.key, request):
            self._pump_requests()

    def _schedule_authorization_retry(self) -> None:
        if (
            not self._started
            or not self._notify_started
            or self._authorized
            or self._authorization_retry_id is not None
        ):
            return
        self._trace("ancs_probe_retry_scheduled")
        self._authorization_retry_id = self._schedule(
            AUTHORIZATION_RETRY_SECONDS,
            self._retry_authorization,
        )
        log.info(
            "ANCS notification access is not authorized yet; retrying in %ds",
            AUTHORIZATION_RETRY_SECONDS,
        )

    def _retry_authorization(self) -> bool:
        self._trace("ancs_probe_retry")
        self._authorization_retry_id = None
        self._queue_authorization_probe()
        return False

    def _cancel_authorization_retry(self) -> None:
        if self._authorization_retry_id is None:
            return
        try:
            self._cancel(self._authorization_retry_id)
        except Exception:
            log.debug("could not remove ANCS authorization retry", exc_info=True)
        self._authorization_retry_id = None

    def _mark_authorized(self) -> None:
        self.health_proof = time.monotonic()
        self.permission_denied = False
        self._legacy_retry_delay = SUBSCRIBE_RETRY_SECONDS
        self._schedule_legacy_health()
        if self._authorized:
            return
        self._trace("ancs_authorized")
        self._authorized = True
        self._was_authorized = True
        self._cancel_authorization_retry()
        log.info("ANCS notification access authorized for %s", self.device_path)
        if self.on_status is not None:
            self.on_status()

    def _schedule_legacy_health(self) -> None:
        # Device1 stays connected through Classic after LE disappears, so a
        # proven transport is rechecked with a content-free round trip.
        if (
            self._started
            and self._legacy_connected
            and self._legacy_health_id is None
        ):
            self._legacy_health_id = self._schedule(
                LEGACY_HEALTH_SECONDS, self._check_legacy_health,
            )

    def _check_legacy_health(self) -> bool:
        self._legacy_health_id = None
        if self._started and self._legacy_connected and self._authorized:
            self.probe_health()
            # A probe that fails at once has already retired the transport.
            if self._authorized:
                self._schedule_legacy_health()
        return False

    def _cancel_legacy_health(self) -> None:
        if self._legacy_health_id is None:
            return
        try:
            self._cancel(self._legacy_health_id)
        except Exception:
            log.debug("could not remove ANCS legacy health timer", exc_info=True)
        self._legacy_health_id = None

    # ---- Notification Source: new/modified/removed events --------------

    def _on_ns_changed(self, iface, changed, _invalidated):
        if iface != "org.bluez.GattCharacteristic1":
            return
        value = changed.get("Value")
        if value is not None:
            self._on_notification(bytes(value))

    def _on_notification(self, value: bytes) -> None:
        try:
            n = Notification.parse(value)
        except ValueError as e:
            log.error("NS parse failed: %s", e)
            return
        self._report_call_activity(n)
        # Any event for a UID retires the actions offered under it before
        # anything is filtered: iOS reuses UIDs, so a button for an old
        # notification must never act on a new one (e.g. an incoming call).
        self._forget_actionable(n.id)
        if n.type == EventID.NotificationRemoved:
            log.debug("ANCS removed uid=%d", n.id)
            self._discard_notification_requests(n.id)
            self._replayed.pop(n.id, None)
            self._session_callback(self._on_removed, n.id)
            return
        # Skip pre-existing (notifications that already existed on the
        # iPhone at our connect time — too noisy on initial subscribe).
        if n.is_preexisting:
            log.debug("ANCS preexisting event uid=%d cat=%d — skipping",
                      n.id, n.category)
            # A PreExisting replay means iOS started a new notification
            # session, possibly without an LE transition we observed.
            if self._actionable:
                log.info("ANCS session replay seen; retiring notification actions")
                self._reset_actions()
            if self._live_events_seen:
                self._end_session()
            # The replay is the only trace of a text that arrived while we
            # were away: the iPhone's MAP listing does not repeat it. Only
            # Social notifications are probed, and only Messages content read.
            if (n.category == CategoryID.Social
                    and n.type == EventID.NotificationAdded
                    and self._wants_missed_messages()):
                self._hold_replayed(n)
            return
        self._live_events_seen = True
        # Added or Modified → identify the source app without content first.
        self._categories[n.id] = n.category
        self._categories.move_to_end(n.id)
        while len(self._categories) > MAX_ANCS_REQUESTS:
            self._categories.popitem(last=False)
        self._request_attrs(n)

    def _hold_replayed(self, n: Notification) -> None:
        """Ask about a replayed notification after the replay ends.

        iOS mixes events that look live into a replay, and each following
        PreExisting one then ends the session and drops queued requests.
        """
        self._replayed[n.id] = n
        while len(self._replayed) > MAX_ANCS_REQUESTS:
            self._replayed.popitem(last=False)
        self._cancel_replayed_timer()
        self._replayed_timer = self._schedule(
            REPLAY_QUIET_SECONDS, self._request_replayed,
        )

    def _request_replayed(self) -> bool:
        self._replayed_timer = None
        held, self._replayed = self._replayed, OrderedDict()
        for notification in held.values():
            log.debug("checking replayed ANCS notification uid=%d", notification.id)
            self._request_attrs(notification)
        return False

    def _cancel_replayed_timer(self) -> None:
        if self._replayed_timer is None:
            return
        try:
            self._cancel(self._replayed_timer)
        except Exception:
            log.debug("could not remove ANCS replay timer", exc_info=True)
        self._replayed_timer = None

    def _wants_missed_messages(self) -> bool:
        if self._on_missed_message is None or self._recover_missed_messages is None:
            return False
        try:
            return bool(self._recover_missed_messages())
        except Exception:
            log.exception("missed-message setting raised")
            return False

    def _report_call_activity(self, n: Notification) -> None:
        """Tell the daemon that the phone's call log probably changed.

        Uses only the Notification Source header (event and category), which
        the iPhone sends for every notification without any content request,
        and independently of the desktop notification policy. A new missed
        call and the end of an incoming call (answered, declined or missed)
        are reported; nothing about the caller is.
        """
        if self._on_call_activity is None:
            return
        if n.type == EventID.NotificationAdded and n.category == CategoryID.MissedCall:
            if n.is_preexisting:
                return
            activity = "missed"
        elif n.type == EventID.NotificationRemoved and n.category == CategoryID.IncomingCall:
            activity = "ended"
        else:
            return
        try:
            self._on_call_activity(activity)
        except Exception:
            log.exception("call activity callback raised")

    def _request_attrs(self, n: Notification) -> None:
        """Probe the source app without reading notification content."""
        pkt = build_get_notification_app_identifier(n.id)
        self._enqueue(_PendingRequest(
            key=f"notification:{n.id}",
            packet=pkt,
            assembler=DataSourceAssembler(
                CommandID.GetNotificationAttributes,
                [0],
                notification_id=n.id,
            ),
            notification=n,
            app_probe=True,
        ))

    def _request_full_attrs(self, n: Notification, app_id: str) -> None:
        # Action labels are requested only when the opt-in is enabled and the
        # Notification Source flags announced an action. Messages popups come
        # from MAP, so its ANCS copy never offers actions.
        label_ids: tuple[int, ...] = ()
        if self._notification_actions() and app_id != MESSAGES_APP_ID:
            label_ids = n.action_label_ids()
        # A replayed message needs the iPhone's time to be placed in history.
        date = n.is_preexisting
        pkt = build_get_notification_attributes(
            n.id, action_label_ids=label_ids, date=date,
        )
        expected = [0, 1, 2, 3, *([5] if date else []), *label_ids]
        self._enqueue(_PendingRequest(
            key=f"notification:{n.id}",
            packet=pkt,
            assembler=DataSourceAssembler(
                CommandID.GetNotificationAttributes,
                expected,
                notification_id=n.id,
            ),
            notification=n,
            expected_app_id=app_id,
            action_label_ids=label_ids,
        ))

    def _enqueue(self, request: _PendingRequest) -> None:
        if not self._request_queue.enqueue(request.key, request):
            log.warning("dropping duplicate/full ANCS request: %s", request.key)
            return
        self._pump_requests()

    def _pump_requests(self) -> None:
        """Write exactly one CP command; ANCS responses are strictly ordered."""
        if (
            self._active_request is not None
            or self._cp_write_token is not None
            or self._cp_busy_retry_id is not None
            or self._notify_refresh is not None
            or not self._request_queue
        ):
            return
        if not self._cp_path:
            return
        generation = self._bluez_owner_generation
        cp_path = self._cp_path
        request = self._request_queue.popleft()
        self._active_request = request
        if request.authorization_probe:
            self._trace("ancs_probe_start")
        token = object()
        self._cp_write_token = token

        def current_attempt() -> bool:
            return (
                self._started
                and generation == self._bluez_owner_generation
                and self._active_request is request
            )

        def release_write() -> bool:
            """Clear the in-flight marker if it still belongs to this call."""
            if self._cp_write_token is token:
                self._cp_write_token = None
                return True
            return False

        def written(*_args) -> None:
            released = release_write()
            if request.action is not None:
                if current_attempt():
                    # PerformNotificationAction has no Data Source response:
                    # the write reply completes it.
                    self._finish_active_request()
                    self._action_written(request.action)
                    self._pump_requests()
                    return
                # The session was reset meanwhile, but the phone accepted the
                # command; say so truthfully without touching new state.
                self._report_action(request.action, ACTION_SENT)
                if released:
                    self._pump_requests()
                return
            if not current_attempt():
                # Also reached when the complete Data Source response arrived
                # before BlueZ delivered the write reply, or the request timed
                # out or failed reassembly meanwhile. The next request was
                # held back until now so the writes never overlap.
                log.debug(
                    "discarded ANCS write completion after the request "
                    "already completed or the owner changed"
                )
                if released:
                    self._pump_requests()
                return
            if request.authorization_probe:
                self._trace("ancs_probe_written")
            self._request_timeout_id = self._schedule(
                REQUEST_TIMEOUT_SECONDS, self._request_timed_out
            )

        def failed(error: dbus.exceptions.DBusException) -> None:
            released = release_write()
            if not current_attempt():
                log.debug("discarded stale ANCS write failure")
                if request.action is not None:
                    self._report_action(
                        request.action, _action_error_result(error)[0]
                    )
                if released:
                    self._pump_requests()
                return
            name = error.get_dbus_name() or type(error).__name__
            detail = error.get_dbus_message() or str(error)
            if request.discarded:
                self._finish_active_request()
                if _connection_was_lost(error):
                    self._mark_transport_failed()
                    return
                self._pump_requests()
                return
            if (
                name.endswith(".InProgress")
                and request.busy_retries < MAX_CONTROL_POINT_BUSY_RETRIES
            ):
                log.info("ANCS Control Point busy; retrying the request")
                if request.authorization_probe:
                    self._trace("ancs_probe_busy_retry")
                request.busy_retries += 1
                self._active_request = None
                self._request_queue.push_front(request.key, request)
                self._cp_busy_retry_id = self._schedule(
                    CONTROL_POINT_BUSY_RETRY_SECONDS, self._retry_busy_control_point
                )
                return
            if request.action is not None:
                self._finish_active_request()
                self._action_failed(request.action, error)
                self._observe_permission_error(error)
                if _connection_was_lost(error):
                    self._mark_transport_failed()
                    return
                self._pump_requests()
                return
            if request.authorization_probe:
                self._trace(
                    "ancs_probe_not_permitted" if _permission_error(error) else "ancs_probe_failed"
                )
            log.warning("ANCS CP WriteValue failed: %s: %s", name, detail)
            self._observe_permission_error(error)
            if _connection_was_lost(error):
                self._mark_transport_failed()
                return
            self._abandon_request(request)
            self._active_request = None
            self._pump_requests()

        # Asynchronous so a slow or wedged ATT write can never stall the GLib
        # main loop for DBUS_CALL_TIMEOUT_SECONDS. The next request is written
        # only after this call's reply or error, so the Control Point remains
        # strictly serialized even when the request itself finishes earlier.
        try:
            dbus.Interface(
                get_system_bus().get_object("org.bluez", cp_path, introspect=False),
                "org.bluez.GattCharacteristic1",
            ).WriteValue(
                [dbus.Byte(value) for value in request.packet],
                # A plain Write Request: the Control Point has the
                # reliable-write extended property, and a reliable write's
                # Execute is rejected by iOS (see blueferry.gatt).
                write_request_options(),
                reply_handler=written,
                error_handler=failed,
                timeout=DBUS_CALL_TIMEOUT_SECONDS,
            )
        except dbus.exceptions.DBusException as error:
            # dbus-python can fail before dispatch, e.g. on a closed bus.
            failed(error)
        except Exception:
            # Anything else is a programming error (marshalling, a broken
            # fake). Release the request so the queue cannot stall, then let
            # the error surface with its traceback instead of disguising it
            # as a BlueZ failure.
            release_write()
            if self._active_request is request:
                if request.action is not None:
                    self._finish_active_request()
                    self._action_failed(
                        request.action,
                        dbus.exceptions.DBusException(
                            "dispatch failed", name="org.bluez.Error.Failed"
                        ),
                    )
                else:
                    self._active_request = None
                    self._abandon_request(request)
            raise

    def _retry_busy_control_point(self) -> bool:
        self._cp_busy_retry_id = None
        self._pump_requests()
        return False

    def _cancel_busy_retry(self) -> None:
        if self._cp_busy_retry_id is None:
            return
        try:
            self._cancel(self._cp_busy_retry_id)
        except Exception:
            log.debug("could not remove ANCS Control Point retry", exc_info=True)
        self._cp_busy_retry_id = None

    def _observe_permission_error(self, error: dbus.exceptions.DBusException) -> None:
        if _permission_error(error):
            self.permission_denied = True
            # iOS answers this way once the user turns off notification
            # sharing for this computer, without dropping the link. Stop
            # reporting ANCS as working and probe until access returns.
            if self._authorized:
                self._authorized = False
                log.info("ANCS notification access revoked for %s", self.device_path)
                if self.on_status is not None:
                    self.on_status()
            self._schedule_authorization_retry()

    def _request_timed_out(self) -> bool:
        request = self._active_request
        log.warning(
            "ANCS request timed out (command=%s)",
            request.assembler.command if request and request.assembler else "none",
        )
        self._request_timeout_id = None
        if request is not None and request.authorization_probe:
            self._trace("ancs_probe_timeout")
        if request is not None and request.authorization_probe and self._was_authorized:
            if self._refresh_notifications(request):
                return False
            self._escalate_unresponsive_transport()
            return False
        self._abandon_request(request)
        self._active_request = None
        self._pump_requests()
        return False

    def _escalate_unresponsive_transport(self) -> None:
        """Retire the registrations and reset LE: the transport stays silent."""
        log.warning(
            "previously authorized ANCS transport stopped responding; "
            "resetting the LE bearer"
        )
        # A completed Control Point write followed by silence can mean
        # BlueZ retained dead CCC registrations despite Notifying=true.
        # Retire them while ATT is settled and no StartNotify is pending;
        # doing this from disconnect/partial-subscribe paths is unsafe on
        # BlueZ 5.87. The next connection must create fresh registrations.
        # With LE unobservable, ATT cannot be known to be settled, so the
        # registrations are left for bluetoothd to renew on reconnect.
        if self._notify_started and self._bearer_connected is True and self._bearer_ready:
            self._stop_bluez_notifications()
        self._mark_transport_failed()

    def _refresh_notifications(self, request: _PendingRequest) -> bool:
        """Re-enable the NS and DS CCCs, then repeat the timed-out probe.

        Hardware 2026-10-15 (iOS 27, BlueZ 5.87): after an LE drop forced
        with ``Bearer.LE1.Disconnect``, bluetoothd restored the Notification
        Source CCC over a short-lived BR/EDR ATT channel that iOS closed right
        after, never wrote the Data Source CCC on the new LE link, and kept
        ``Notifying=true`` for both. iOS acknowledged the Control Point write,
        but its response had no subscription to come back on. StopNotify,
        then StartNotify, makes BlueZ write each CCC on the current link.

        Runs only on a settled LE link with a subscription, at most
        MAX_NOTIFY_REFRESHES_PER_LINK times per link, never after a reset.
        Returns False when it may not run; the caller then escalates.
        """
        ns_path, ds_path = self._ns_path, self._ds_path
        if (
            not self._started
            or not self._notify_started
            or self._legacy_connected
            or self._bearer_connected is not True
            or not self._bearer_ready
            or self._notify_refresh is not None
            or self._notify_refreshes >= MAX_NOTIFY_REFRESHES_PER_LINK
            or ns_path is None
            or ds_path is None
        ):
            return False
        self._notify_refreshes += 1
        # The probe is written again once both CCCs are re-enabled.
        self._finish_active_request()
        # The old UID session ends here, before events of the new
        # subscription can arrive: a reused UID is a new notification.
        self._end_session()
        token = object()
        self._notify_refresh = token
        generation = self._bluez_owner_generation
        remaining = deque((ns_path, ds_path))
        log.info(
            "ANCS transport is silent; re-enabling its notifications before "
            "resetting the LE bearer"
        )

        def current() -> bool:
            return (
                self._started
                and self._notify_refresh is token
                and generation == self._bluez_owner_generation
            )

        def next_path() -> None:
            if not current():
                return
            if remaining:
                self._toggle_notify(remaining.popleft(), current, next_path, failed)
                return
            self._notify_refresh = None
            # A fresh Notification Source subscription starts a new UID
            # session, as in _try_subscribe().
            self._reset_actions()
            log.info("ANCS notifications re-enabled; repeating the access probe")
            probe = _PendingRequest(
                key=request.key,
                packet=request.packet,
                assembler=DataSourceAssembler(
                    CommandID.GetAppAttributes, [0], app_id=MESSAGES_APP_ID,
                ),
                authorization_probe=True,
            )
            # Ahead of anything queued meanwhile: only this probe decides
            # whether the LE reset is still needed.
            if not self._request_queue.enqueue(
                probe.key, probe, front=True,
            ) and not self._request_queue.count_if(
                lambda queued: queued.authorization_probe
            ):
                # A full backlog would leave the transport unproven.
                self._escalate_unresponsive_transport()
                return
            self._pump_requests()

        def failed(error: Exception) -> None:
            if not current():
                return
            self._notify_refresh = None
            name = (
                error.get_dbus_name()
                if isinstance(error, dbus.exceptions.DBusException)
                else None
            ) or type(error).__name__
            log.warning("could not re-enable ANCS notifications: %s", name)
            if (
                isinstance(error, dbus.exceptions.DBusException)
                and _connection_was_lost(error)
            ):
                # No StopNotify on a dropped link (BlueZ 5.87, see above).
                self._mark_transport_failed()
                return
            self._escalate_unresponsive_transport()

        next_path()
        return True

    def _toggle_notify(
        self,
        path: str,
        current: Callable[[], bool],
        done: Callable[[], None],
        failed: Callable[[Exception], None],
    ) -> None:
        """StopNotify, then StartNotify, asynchronously: BlueZ rewrites the CCC.

        Notify ownership follows every reply from the same bluetoothd, also
        a late one. StartNotify is
        never sent once the attempt is no longer current, so a reset cannot
        be followed by a late CCC enable. A StopNotify refused because no
        session exists goes on to StartNotify.
        """
        owner_generation = self._bluez_owner_generation

        def characteristic():
            return dbus.Interface(
                get_system_bus().get_object(_BLUEZ_BUS_NAME, path, introspect=False),
                "org.bluez.GattCharacteristic1",
            )

        def stopped(*_args) -> None:
            if owner_generation == self._bluez_owner_generation:
                self._owned_notify_paths.discard(path)
            if not current():
                return

            def started(*_args) -> None:
                # A replaced bluetoothd cannot own the new owner's session.
                if owner_generation == self._bluez_owner_generation:
                    self._owned_notify_paths.add(path)
                if current():
                    done()

            def start_failed(error: Exception) -> None:
                if current():
                    failed(error)

            try:
                characteristic().StartNotify(
                    reply_handler=started,
                    error_handler=start_failed,
                    timeout=DBUS_CALL_TIMEOUT_SECONDS,
                )
            except dbus.exceptions.DBusException as error:
                start_failed(error)

        def stop_failed(error: Exception) -> None:
            if (
                isinstance(error, dbus.exceptions.DBusException)
                and _notification_is_already_stopped(error)
            ):
                stopped()
            elif current():
                failed(error)

        try:
            characteristic().StopNotify(
                reply_handler=stopped,
                error_handler=stop_failed,
                timeout=DBUS_CALL_TIMEOUT_SECONDS,
            )
        except dbus.exceptions.DBusException as error:
            stop_failed(error)

    def _finish_active_request(self) -> _PendingRequest | None:
        request = self._active_request
        self._active_request = None
        if request is not None:
            self._request_queue.finish(request.key)
        if self._request_timeout_id is not None:
            try:
                self._cancel(self._request_timeout_id)
            except Exception:
                log.debug("could not remove ANCS request timer", exc_info=True)
            self._request_timeout_id = None
        return request

    def _abandon_request(self, request: _PendingRequest | None) -> None:
        """Release a failed request and flush app-name waiters with a fallback."""
        if request is None:
            return
        self._request_queue.finish(request.key)
        if request.authorization_probe:
            self._schedule_authorization_retry()
            return
        if request.assembler is None:
            return
        app_id = request.assembler.app_id
        if request.notification is not None or not app_id:
            return
        self._app_lookup_requested.discard(app_id)
        pending = self._pending_app_lookups.pop(app_id, [])
        for attrs in pending:
            self._emit(attrs, app_id)

    def _reset_requests(self) -> None:
        # A new subscription replays again, under new UIDs.
        self._cancel_replayed_timer()
        self._replayed.clear()
        self._cancel_busy_retry()
        # Actions that were never written did not reach the phone.
        self._drop_queued_actions(lambda _action: True, ACTION_DISCONNECTED)
        self._request_queue.clear()
        if self._active_request is not None and self._active_request.authorization_probe:
            self._trace("ancs_probe_interrupted")
        self._finish_active_request()
        self._pending_app_lookups.clear()
        self._app_lookup_requested.clear()

    # ---- Data Source: responses to our CP writes ------------------------

    def _on_ds_changed(self, iface, changed, _invalidated):
        if iface != "org.bluez.GattCharacteristic1":
            return
        value = changed.get("Value")
        if value is None:
            return
        request = self._active_request
        if request is None or request.assembler is None:
            log.warning("ignoring unsolicited ANCS Data Source fragment")
            return
        try:
            complete = request.assembler.feed(bytes(value))
        except ValueError as error:
            if request.authorization_probe:
                self._trace("ancs_probe_invalid_response")
            log.error("DS reassembly failed: %s", error)
            failed = self._finish_active_request()
            self._abandon_request(failed)
            self._pump_requests()
            return
        if complete is None:
            return
        self._finish_active_request()
        if request.discarded:
            self._pump_requests()
            return
        try:
            ev = DataSourceEvent.parse(complete)
        except ValueError as error:
            if request.authorization_probe:
                self._trace("ancs_probe_invalid_response")
            log.error("DS parse failed: %s", error)
            self._abandon_request(request)
            self._pump_requests()
            return
        if ev.type == CommandID.GetNotificationAttributes:
            if request.notification is None:
                log.error("notification response had no request metadata")
            elif request.app_probe:
                try:
                    notification_id, app_id = parse_notification_app_identifier(
                        ev.body
                    )
                except ValueError as error:
                    log.error("ANCS app identifier parse failed: %s", error)
                    self._abandon_request(request)
                    self._pump_requests()
                    return
                if notification_id != request.notification.id:
                    log.error("ANCS app identifier response id mismatch")
                elif app_id == MESSAGES_APP_ID:
                    self._request_full_attrs(request.notification, app_id)
                elif request.notification.is_preexisting:
                    log.debug("discarding replayed ANCS notification after app probe")
                elif (
                    _APP_ID_RE.fullmatch(app_id)
                    and self._include_non_message_notifications()
                ):
                    included = self._include_app_notification(app_id)
                    if app_id not in self._observed_app_ids:
                        log.info(
                            "ANCS app observed: %s (%s)",
                            app_id,
                            "included" if included else "blocked",
                        )
                    self._observed_app_ids[app_id] = None
                    self._observed_app_ids.move_to_end(app_id)
                    while len(self._observed_app_ids) > MAX_ANCS_APP_CACHE:
                        self._observed_app_ids.popitem(last=False)
                    if included:
                        self._request_full_attrs(request.notification, app_id)
                    else:
                        log.debug(
                            "discarding ANCS notification blocked by app filter"
                        )
                else:
                    # The default policy never asks the iPhone for unrelated
                    # notification title, subtitle, message, or action text.
                    log.debug("discarding ANCS notification after app probe")
            else:
                try:
                    attrs = NotificationAttributes.parse(
                        ev.body, request.action_label_ids,
                        date=request.notification.is_preexisting,
                    )
                except ValueError as error:
                    log.error("NotificationAttributes parse failed: %s", error)
                    self._abandon_request(request)
                    self._pump_requests()
                    return
                if attrs.app_id != request.expected_app_id:
                    log.error("ANCS notification app changed between requests")
                elif request.notification.is_preexisting:
                    self._session_callback(self._on_missed_message, attrs)
                else:
                    self._handle_notification_attrs(attrs)
        elif ev.type == CommandID.GetAppAttributes:
            try:
                app_attrs = AppAttributes.parse(ev.body)
            except ValueError as error:
                if request.authorization_probe:
                    self._trace("ancs_probe_invalid_response")
                log.error("AppAttributes parse failed: %s", error)
                self._abandon_request(request)
                self._pump_requests()
                return
            if request.authorization_probe:
                self._trace("ancs_probe_response")
                self._mark_authorized()
            self._handle_app_attrs(app_attrs)
        self._pump_requests()

    def _handle_notification_attrs(self, attrs: NotificationAttributes) -> None:
        if attrs.app_id == MESSAGES_APP_ID:
            # Messages popups are suppressed in favor of MAP, and correlation
            # does not need a human-readable app name.
            self._emit(attrs, attrs.app_id)
            return
        # If we don't have the app's display name yet, queue and ask the
        # iPhone for it. Otherwise emit immediately.
        if attrs.app_id in self._app_name_cache:
            app_name = self._app_name_cache[attrs.app_id]
            self._app_name_cache.move_to_end(attrs.app_id)
            self._emit(attrs, app_name)
        else:
            pending = self._pending_app_lookups.setdefault(attrs.app_id, [])
            if len(pending) >= MAX_ANCS_PENDING_PER_APP:
                log.warning("ANCS app lookup backlog full for %s", attrs.app_id)
                self._emit(attrs, attrs.app_id)
                return
            pending.append(attrs)
            if not self._request_app_name(attrs.app_id):
                pending.remove(attrs)
                if not pending:
                    self._pending_app_lookups.pop(attrs.app_id, None)
                self._emit(attrs, attrs.app_id)

    def _request_app_name(self, app_id: str) -> bool:
        if app_id in self._app_name_cache or app_id in self._app_lookup_requested:
            return True
        self._app_lookup_requested.add(app_id)
        request = _PendingRequest(
            key=f"app:{app_id}",
            packet=build_get_app_attributes(app_id),
            assembler=DataSourceAssembler(
                CommandID.GetAppAttributes,
                [0],
                app_id=app_id,
            ),
        )
        if not self._request_queue.enqueue(request.key, request):
            self._app_lookup_requested.discard(app_id)
            log.warning("dropping full ANCS app-name request: %s", app_id)
            return False
        self._pump_requests()
        return True

    def _handle_app_attrs(self, app_attrs: AppAttributes) -> None:
        # Display names are remote presentation data. Keep the cache bounded
        # both by entries and by each entry's size.
        app_name = app_attrs.app_name[:256]
        self._app_name_cache[app_attrs.app_id] = app_name
        self._app_name_cache.move_to_end(app_attrs.app_id)
        while len(self._app_name_cache) > MAX_ANCS_APP_CACHE:
            self._app_name_cache.popitem(last=False)
        self._app_lookup_requested.discard(app_attrs.app_id)
        pending = self._pending_app_lookups.pop(app_attrs.app_id, [])
        for attrs in pending:
            self._emit(attrs, app_name)

    def _emit(
        self,
        attrs: NotificationAttributes,
        app_name: str,
    ) -> None:
        event = AncsEvent(
            notification_id=attrs.id,
            app_id=attrs.app_id,
            app_name=app_name,
            title=attrs.title,
            subtitle=attrs.subtitle,
            body=attrs.message,
            category=self._categories.get(attrs.id, CategoryID.Other),
            positive_action_label=attrs.positive_action_label,
            negative_action_label=attrs.negative_action_label,
        )
        if self._notification_actions():
            self._remember_actionable(event)
        else:
            event.positive_action_label = event.negative_action_label = ""

        log.info("ANCS event (%d-char body)", len(event.body or ""))
        log.debug(
            "ANCS event metadata: title-chars=%d body-chars=%d",
            len(event.title or ""),
            len(event.body or ""),
        )
        try:
            self.on_event(event)
        except Exception:
            log.exception("on_event callback raised")

    # ---- PerformNotificationAction (opt-in) -----------------------------

    def _notification_actions(self) -> bool:
        setting = self._notification_actions_setting
        try:
            return bool(setting() if callable(setting) else setting)
        except Exception:
            log.exception("ANCS notification-actions setting raised")
            return False

    def notification_actions_changed(self) -> None:
        """Retire live action buttons when the opt-in was switched off."""
        if not self._notification_actions():
            self._reset_actions()

    def _remember_actionable(self, event: AncsEvent) -> None:
        positive = bool(event.positive_action_label)
        negative = bool(event.negative_action_label)
        if not (positive or negative):
            return
        token = next(self._action_tokens)
        event.action_token = token
        self._actionable[event.notification_id] = _Actionable(
            token, positive, negative
        )
        self._actionable.move_to_end(event.notification_id)
        while len(self._actionable) > MAX_ANCS_ACTIONABLE:
            self._actionable.popitem(last=False)

    def _forget_actionable(self, notification_id: int) -> None:
        dropped = self._drop_queued_actions(
            lambda action: action.uid == notification_id
        )
        if self._actionable.pop(notification_id, None) is None and not dropped:
            return
        callback = self._on_notification_removed
        if callback is None:
            return
        try:
            callback(notification_id)
        except Exception:
            log.exception("ANCS notification-removed callback raised")

    def _end_session(self) -> None:
        """The UID session ended: its UIDs may name other notifications next."""
        self._live_events_seen = False
        self._discard_notification_requests()
        self._session_callback(self._on_session_reset)

    def _discard_notification_requests(self, uid: int | None = None) -> None:
        """Retire pending content without interrupting a Control Point write.

        Drain an active response before sending the next request, but never
        turn its attributes into a popup after removal or a session replay.
        """
        def matches(request: _PendingRequest) -> bool:
            return request.notification is not None and (
                uid is None or request.notification.id == uid
            )

        self._request_queue.remove_if(matches)
        request = self._active_request
        if request is not None and matches(request) and not request.discarded:
            request.discarded = True
            # A reused UID may queue behind the draining response. Releasing
            # this key must not let the old completion release the new one.
            self._request_queue.finish(request.key)
            request.key = f"retired:{request.key}"
        for app_id, pending in list(self._pending_app_lookups.items()):
            pending[:] = [attrs for attrs in pending if uid is not None and attrs.id != uid]
            if not pending:
                self._pending_app_lookups.pop(app_id, None)

    @staticmethod
    def _session_callback(callback: Callable[..., None] | None, *args: object) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            log.exception("ANCS session callback raised")

    def _drop_queued_actions(
        self,
        predicate: Callable[[_ActionRequest], bool],
        result: str = ACTION_UNAVAILABLE,
    ) -> int:
        """Remove not yet written actions and tell their callers."""
        removed = self._request_queue.remove_if(
            lambda request: request.action is not None and predicate(request.action)
        )
        for request in removed:
            if request.action is not None:
                self._report_action(request.action, result)
        return len(removed)

    def _reset_actions(self) -> None:
        had_actions = bool(self._actionable)
        self._actionable.clear()
        dropped = self._drop_queued_actions(lambda _action: True)
        if not (had_actions or dropped) or self._on_actions_reset is None:
            return
        # UIDs are session-scoped and may be reused by the next session, so
        # desktop buttons wired to the old ones must go away.
        try:
            self._on_actions_reset()
        except Exception:
            log.exception("ANCS actions-reset callback raised")

    @staticmethod
    def _report_action(action: _ActionRequest, result: str) -> None:
        if action.on_result is None:
            return
        try:
            action.on_result(result)
        except Exception:
            log.exception("ANCS action result callback raised")

    def _queued_actions(self) -> int:
        active = self._active_request
        return self._request_queue.count_if(
            lambda request: request.action is not None
        ) + (1 if active is not None and active.action is not None else 0)

    def perform_notification_action(
        self,
        notification_id: int,
        positive: bool,
        token: int,
        on_result: Callable[[str], None] | None = None,
    ) -> bool:
        """Ask the iPhone to run one notification's positive/negative action.

        Only an action offered by the event identified by ``token`` in the
        current ANCS session can be sent, and each notification accepts one
        successful action. The command goes to the head of the serialized
        Control Point queue; the outcome (one of the ``ACTION_*`` strings) is
        passed to ``on_result``. Returns whether the action was queued.
        """
        kind = "positive" if positive else "negative"
        try:
            uid = int(notification_id)
            token = int(token)
        except (TypeError, ValueError):
            uid = -1
        action = _ActionRequest(uid, bool(positive), on_result)
        entry = self._actionable.get(uid) if self._notification_actions() else None
        if (
            entry is None
            or entry.token != token
            or not (entry.positive if positive else entry.negative)
        ):
            log.info("ANCS %s action for uid=%d is not available", kind, uid)
            self._report_action(action, ACTION_UNAVAILABLE)
            return False
        if not self.connected or self._cp_path is None:
            log.info("ANCS %s action for uid=%d skipped: not connected", kind, uid)
            self._report_action(action, ACTION_DISCONNECTED)
            return False
        if entry.in_flight or self._queued_actions() >= MAX_ANCS_ACTIONS_IN_FLIGHT:
            log.info("ANCS %s action for uid=%d skipped: busy", kind, uid)
            self._report_action(action, ACTION_BUSY)
            return False
        request = _PendingRequest(
            key=f"action:{uid}",
            packet=build_perform_notification_action(
                uid, ActionID.Positive if positive else ActionID.Negative
            ),
            assembler=None,
            action=action,
        )
        if not self._request_queue.enqueue(request.key, request, front=True):
            log.info("ANCS %s action for uid=%d skipped: queue full", kind, uid)
            self._report_action(action, ACTION_BUSY)
            return False
        entry.in_flight = True
        self._pump_requests()
        return True

    def _action_written(self, action: _ActionRequest) -> None:
        # One action per notification: a second click must never repeat a
        # destructive action such as Decline or Delete.
        self._actionable.pop(action.uid, None)
        log.info(
            "ANCS %s action for uid=%d sent",
            "positive" if action.positive else "negative",
            action.uid,
        )
        self._report_action(action, ACTION_SENT)

    def _action_failed(
        self, action: _ActionRequest, error: dbus.exceptions.DBusException
    ) -> None:
        result, code = _action_error_result(error)
        log.warning(
            "ANCS %s action for uid=%d failed: %s (%s, ATT %s)",
            "positive" if action.positive else "negative",
            action.uid,
            result,
            error.get_dbus_name() or type(error).__name__,
            f"0x{code:02x}" if code is not None else "n/a",
        )
        entry = self._actionable.get(action.uid)
        if result == ACTION_UNAVAILABLE:
            self._actionable.pop(action.uid, None)
        elif entry is not None:
            # Not consumed: the user can retry while the UID is still valid.
            entry.in_flight = False
        self._report_action(action, result)
