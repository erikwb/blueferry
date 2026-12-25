"""Keep the iPhone's classic and LE Bluetooth bearers connected."""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from collections.abc import Callable

import dbus
import dbus.exceptions
from gi.repository import GLib

from blueferry.bluez_reads import observations
from blueferry.bus import get_system_bus
from blueferry.le_recovery_budget import LeRecoveryBudget

log = logging.getLogger(__name__)

POLL_SECONDS = 5
# Forgive backoff only after the bearer has stayed Connected=true this long,
# so a flap cannot reset the penalty. Three poll intervals.
STABLE_CONNECTION_SECONDS = POLL_SECONDS * 3
CLASSIC_SETTLE_SECONDS = 3
# org.bluez.Bearer*.Connect uses this same timeout below. An InProgress reply
# means BlueZ owns an overlapping request, so Connected=false cannot settle it
# before a full method-timeout-sized quiet window has elapsed.
CONNECT_TIMEOUT_SECONDS = 45
# A phone that rejects a connection keeps rejecting it for a while (powered
# off, out of range, or a broken bond). Repeating Connect every poll turned
# into a five-second hammer against the iPhone; back off exponentially
# instead, up to this ceiling. Forgive the penalty only after the bearer has
# stayed connected for STABLE_CONNECTION_SECONDS.
BACKOFF_CAP_SECONDS = 300
# A live LE bearer proves that the phone is in range and answering.  Classic
# may still decline a page temporarily, but it must not inherit the five-minute
# absence backoff while ANCS is demonstrably reachable.
LE_CONNECTED_CLASSIC_BACKOFF_CAP_SECONDS = 30
# Paging an absent phone over BR/EDR is not free: on 2026-10-06 a Classic
# reconnect after the iPhone had switched Bluetooth off left bluetoothd in
# uninterruptible sleep in l2cap_chan_connect (a kernel bug that coincided
# with BlueFerry's dial). Classic without any sign of the phone therefore backs
# off further than LE, up to ten minutes.
CLASSIC_BACKOFF_CAP_SECONDS = 600
# After this many consecutive Classic attempts without a connection, and with
# no evidence that the phone is nearby (no live LE link, no fresh RSSI from a
# discovery), the phone is treated as resting: BlueFerry stops paging it and
# waits for an inbound link, LE solicitation or discovery to show it again.
# One probe per CLASSIC_BACKOFF_CAP_SECONDS keeps Classic-only setups from
# being stranded.
CLASSIC_RESTING_AFTER_FAILURES = 3
# How long an RSSI sighting counts as "the phone is nearby".
PRESENCE_FRESH_SECONDS = 120
_INTERFACES = {
    "bredr": "org.bluez.Bearer.BREDR1",
    "le": "org.bluez.Bearer.LE1",
}
# Suspected stale LE bond (report only). One observed failure mode, probably
# an LTK the iPhone no longer has after the bond was removed on one side
# only, makes the kernel/bluetoothd auto-connect loop indefinitely: the link
# comes up, encryption does not complete, and the link drops about two
# seconds later. The captured trace showed Encryption Change status 0x08
# (connection timeout), not 0x06 (PIN or key missing). On that setup,
# forgetting the computer on the iPhone, removing the device in BlueZ and
# pairing again cured it, but one case does not prove every 0x08 loop is a
# stale bond; BlueFerry therefore only reports a suspicion, re-pairing may
# help, and it never changes its own connection behaviour because of it.
#
# The pattern is deliberately narrow so ordinary radio flapping does not
# match: Classic must stay connected across the whole burst (the phone is
# demonstrably nearby), only very short links count, only Timeout, Remote
# and Authentication reasons count (Local drops come from this host, e.g.
# rfkill, adapter power or BlueFerry itself), and the drop rate must persist
# for minutes rather than for one unlucky minute.
LE_FLAP_THRESHOLD = 5
LE_FLAP_WINDOW_SECONDS = 60
# A link that drops after encryption failed lives about two seconds. Links
# that lived longer than this are ordinary drops and break a burst.
LE_FLAP_MAX_LINK_SECONDS = 5
# The burst must sustain the threshold rate, without a gap longer than the
# window, for this long before the bond is reported as suspect.
LE_FLAP_PERSIST_SECONDS = 180
# If the Bearer.LE1.Disconnected watch cannot be installed, the five-second
# polling of Bearer.LE1.Connected sees the flaps instead, sampling at most one
# transition per two polls. Use wider windows so the same threshold remains
# reachable. Without bearer interfaces (BlueZ before 5.84) LE reads unknown,
# so nothing is detected.
POLLED_LE_FLAP_WINDOW_SECONDS = 180
POLLED_LE_FLAP_PERSIST_SECONDS = 540
# Reported suspicion expires once Classic has been gone this long: the phone
# is away, and the report would otherwise say "re-pair" all day.
LE_SUSPECT_ABSENT_EXPIRY_SECONDS = 120
# A stale bond keeps the LE link cycling while the phone is near. Once no
# short drop was seen for this long, the evidence is gone and the report
# expires, also when LE simply stays down while Classic is up.
LE_SUSPECT_QUIET_EXPIRY_SECONDS = 600
_COUNTED_LE_DISCONNECT_REASONS = frozenset({"timeout", "remote", "authentication"})
# Ignore BlueZ Local-reason drops this soon after BlueFerry's own Disconnect.
OWN_LE_DISCONNECT_GRACE_SECONDS = 10
# Profile reset (reset_profiles): pause between Device1.Disconnect and the
# fresh Device1.Connect. On 2026-10-06 exactly this sequence cleared an oFono
# HFP bring-up stuck on a RFCOMM channel bluetoothd had taken.
PROFILE_RESET_SETTLE_SECONDS = 3
_LE_DISCONNECT_REASONS = {
    "org.bluez.Reason.Unknown": "unknown",
    "org.bluez.Reason.Timeout": "timeout",
    "org.bluez.Reason.Local": "local",
    "org.bluez.Reason.Remote": "remote",
    "org.bluez.Reason.Authentication": "authentication",
    "org.bluez.Reason.Suspend": "suspend",
}
_PUBLIC_ERROR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,255}$")


def _public_error_token(name: str, message: str) -> str:
    detail = f"{name} {message}".casefold()
    if "forbidden" in detail or "not authorized" in detail:
        return "authorization-required"
    if "connection refused" in detail or "(111)" in detail:
        return "connection-refused"
    if "timed out" in detail or "timeout" in detail:
        return "connection-timeout"
    if "cancel" in detail or "abort" in detail:
        return "connection-aborted"
    if "not supported" in detail or "unsupported" in detail:
        return "unsupported"
    return "connection-failed"

def _connect_error_parts(error: Exception) -> tuple[str, str]:
    """Split a connect failure into D-Bus name and message."""
    if isinstance(error, dbus.exceptions.DBusException):
        name = error.get_dbus_name() or type(error).__name__
        message = error.get_dbus_message() or ""
    else:
        name = type(error).__name__
        message = str(error)
    return name[:256], message[:256]


def preferred_bearer_unavailable(error: Exception) -> bool:
    """True when this BlueZ build does not expose Device1.PreferredBearer.

    Packaged bluetoothd reports that as UnknownProperty. Some experimental
    trees raise org.bluez.Error.InvalidArguments with "No such property".
    """
    if not isinstance(error, dbus.exceptions.DBusException):
        return False
    name = error.get_dbus_name() or ""
    if name in {
        "org.freedesktop.DBus.Error.UnknownInterface",
        "org.freedesktop.DBus.Error.UnknownMethod",
        "org.freedesktop.DBus.Error.UnknownProperty",
    }:
        return True
    detail = (error.get_dbus_message() or "").casefold()
    return "no such property" in detail and "preferredbearer" in detail


def bearer_connected_unavailable(error: Exception) -> bool:
    """True when a BlueZ bearer interface has no Connected property."""
    if not isinstance(error, dbus.exceptions.DBusException):
        return False
    name = error.get_dbus_name() or ""
    if name in {
        "org.freedesktop.DBus.Error.UnknownInterface",
        "org.freedesktop.DBus.Error.UnknownMethod",
        "org.freedesktop.DBus.Error.UnknownProperty",
    }:
        return True
    detail = (error.get_dbus_message() or "").casefold()
    return "no such property" in detail and "connected" in detail


def bearer_interface_missing(error: Exception) -> bool:
    """True when this BlueZ has no bearer interfaces at all (before 5.84).

    Later builds without ``-E`` register the interface with no properties and
    answer "No such property" instead; they are not treated as legacy.
    """
    if not isinstance(error, dbus.exceptions.DBusException):
        return False
    if error.get_dbus_name() == "org.freedesktop.DBus.Error.UnknownInterface":
        return True
    return "no such interface" in (error.get_dbus_message() or "").casefold()


ReadConnected = Callable[[str], bool | None]
Connect = Callable[[str, Callable[[], None], Callable[[Exception], None]], None]
Disconnect = Callable[[str, Callable[[], None], Callable[[Exception], None]], None]
Prefer = Callable[[str], None]
ObserveLeState = Callable[[bool | None], None]
ObserveLeDial = Callable[[bool], None]
InboundLePrimed = Callable[[], bool]
OnBredrDisconnected = Callable[[str, str], None]
# Subscribe to Bearer.BREDR1.Disconnected; return a remover.
WatchBredr = Callable[[OnBredrDisconnected], Callable[[], None]]
OnLeDisconnected = Callable[[str, str], None]
OnLeProperties = Callable[[str, dict, list], None]
# Subscribe to Bearer.LE1.Disconnected and the device's PropertiesChanged;
# return a callable that removes both subscriptions.
WatchLe = Callable[[OnLeDisconnected, OnLeProperties], Callable[[], None]]
Schedule = Callable[[int, Callable[[], bool]], int]
Cancel = Callable[[int], object]
Clock = Callable[[], float]


def watch_bluez_le(
    device_path: str,
    on_disconnected: OnLeDisconnected,
    on_properties: OnLeProperties,
) -> Callable[[], None]:
    """Subscribe to one device's LE disconnect reasons and property changes.

    ``org.bluez.Bearer.LE1.Disconnected(s name, s message)`` has existed
    since BlueZ 5.84 (experimental interface). BlueZ emits it for every LE
    link loss with an ``org.bluez.Reason.*`` name. dbus-python follows the
    ``org.bluez`` owner, so the subscription survives bluetoothd restarts.
    """
    bus = get_system_bus()
    matches = [
        bus.add_signal_receiver(
            on_disconnected,
            dbus_interface=_INTERFACES["le"],
            signal_name="Disconnected",
            bus_name="org.bluez",
            path=device_path,
        ),
        bus.add_signal_receiver(
            on_properties,
            dbus_interface="org.freedesktop.DBus.Properties",
            signal_name="PropertiesChanged",
            bus_name="org.bluez",
            path=device_path,
        ),
    ]

    def remove() -> None:
        for match in matches:
            match.remove()

    return remove


def watch_bluez_bredr(
    device_path: str,
    on_disconnected: OnBredrDisconnected,
) -> Callable[[], None]:
    """Subscribe to ``org.bluez.Bearer.BREDR1.Disconnected(s name, s message)``.

    BlueZ 5.84+ reports why a Classic link ended. ``org.bluez.Reason.Remote``
    is what an iPhone sends when its user switches Bluetooth off; older
    BlueZ never emits the signal and the failure counter alone decides.
    """
    match = get_system_bus().add_signal_receiver(
        on_disconnected,
        dbus_interface=_INTERFACES["bredr"],
        signal_name="Disconnected",
        bus_name="org.bluez",
        path=device_path,
    )
    return match.remove


class BearerSupervisor:
    """Connect BR/EDR first, then keep LE connected alongside it.

    Pairing creates bonds, not a durable connection policy. Desktop Bluetooth
    applets often connect a newly paired device as a side effect; this class
    makes the backend independent of that desktop-specific behavior.
    """

    def __init__(
        self,
        device_path: str,
        *,
        le_enabled: bool = True,
        on_status: Callable[[], None] | None = None,
        on_le_state: ObserveLeState | None = None,
        on_le_dial: ObserveLeDial | None = None,
        on_reconnect_state: Callable[[], None] | None = None,
        bluez_blocked: Callable[[], bool] | None = None,
        profile_busy: Callable[[], bool] | None = None,
        on_bluez_error: Callable[[Exception], None] | None = None,
        on_bluez_ok: Callable[[], None] | None = None,
        read_connected: ReadConnected | None = None,
        connect: Connect | None = None,
        disconnect: Disconnect | None = None,
        prefer: Prefer | None = None,
        inbound_le_primed: InboundLePrimed | None = None,
        watch_le: WatchLe | None = None,
        le_bond_detection: Callable[[], bool] | None = None,
        on_le_bond_report: Callable[[], None] | None = None,
        watch_bredr: WatchBredr | None = None,
        on_le_connect_failed: Callable[[], None] | None = None,
        on_poll: Callable[[], None] | None = None,
        schedule: Schedule = GLib.timeout_add_seconds,
        cancel: Cancel = GLib.source_remove,
        clock: Clock = time.monotonic,
    ) -> None:
        self.device_path = device_path
        self._on_status = on_status
        self._on_le_state = on_le_state
        self._on_le_dial = on_le_dial
        # Content-free Classic reconnect state for GetStatus changed.
        self._on_reconnect_state = on_reconnect_state
        self._published_reconnect: tuple[object, object] | None = None
        # BlueZ health (bluez_health.BluezHealth): while bluetoothd does not
        # answer, every read waits for its timeout and every dial queues more
        # kernel work, so the supervisor stays idle.
        self._bluez_blocked = bluez_blocked or (lambda: False)
        self._profile_busy = profile_busy or (lambda: False)
        self._on_bluez_error = on_bluez_error
        self._on_bluez_ok = on_bluez_ok
        self._read_connected = read_connected or self._read_cached_connected
        self._connect = connect or self._connect_bluez
        self._disconnect = disconnect or self._disconnect_bluez
        self._prefer = prefer or (
            self._prefer_bluez if connect is None else lambda _kind: None
        )
        self._inbound_le_primed = inbound_le_primed or (lambda: True)
        # Injected fakes replace BlueZ entirely; only the production
        # supervisor subscribes to the real bearer signals.
        self._watch_le = watch_le or (
            (
                lambda on_disconnected, on_properties: watch_bluez_le(
                    device_path, on_disconnected, on_properties
                )
            )
            if read_connected is None
            else None
        )
        self._unwatch_le: Callable[[], None] | None = None
        # Whether stale-bond detection applies at all, e.g. False with ANCS
        # disabled or on controllers that are not expected to finish ANCS.
        self._le_bond_detection = le_bond_detection or (lambda: True)
        # Called when the stale-bond report flips. Deliberately not
        # on_status: no bearer changed, and its listeners act on bearers.
        self._on_le_bond_report = on_le_bond_report
        self._watch_bredr = watch_bredr or (
            (lambda on_disconnected: watch_bluez_bredr(device_path, on_disconnected))
            if read_connected is None
            else None
        )
        self._unwatch_bredr: Callable[[], None] | None = None
        # le_connect_reset: one failed outbound LE connect, and a hook at the
        # end of every regular health tick to re-evaluate the outage.
        self._on_le_connect_failed = on_le_connect_failed
        self._on_poll = on_poll
        self._schedule = schedule
        self._cancel = cancel
        self._clock = clock
        self._le_recovery_budget = LeRecoveryBudget(clock)
        self._le_enabled = le_enabled
        # A missing LE bearer API is different from a transient failed read:
        # BlueZ can then report only the aggregate Device1 state. Recheck it,
        # because a replacement bluetoothd may expose the API.
        self._le_api_available: bool | None = None
        self._legacy_observation: tuple[bool, bool] | None = None
        self._timer_id: int | None = None
        self._le_settle_id: int | None = None
        self._running = False
        self._generation = 0
        self._connecting: set[str] = set()
        self._connect_request_serial = 0
        self._connect_request_ids: dict[str, int] = {}
        self._connect_targeted: dict[str, bool] = {}
        self._connect_observation_deadlines: dict[str, float] = {}
        self._disconnecting: set[str] = set()
        # A concrete False clears this hint; a transient unavailable read does
        # not. It affects only Classic targeting/backoff, while _states["le"]
        # remains the exact value published to ANCS consumers.
        self._le_targeting_hint = False
        self._le_dial_active = False
        self._le_preference_restore_pending = False
        # Outbound Bearer.LE1.Connect is only a bootstrap hint.  Real-device
        # traces show the solicitation advertisement to be the reliable
        # reconnect path, while repeating Connect can leave BlueZ in an
        # InProgress loop.  Spend one dial, then leave the radio to solicitation
        # until BlueZ is replaced or ANCS deliberately resets the transport.
        self._le_dial_spent = False
        self._le_reset_pending = False
        # A reset the recovery budget refused for the current LE link, as its
        # allow_disconnected. ANCS asks only once, so the health poll retries.
        self._le_reset_wanted: bool | None = None
        self._le_reset_started_at: float | None = None
        self._le_reset_down_seen = False
        self._le_reset_failures = 0
        self._next_le_reset_attempt = 0.0
        self._last_errors: dict[str, tuple[str, str]] = {}
        self._states: dict[str, bool | None] = {"bredr": None, "le": None}
        self._status_dirty = False
        self._failures: dict[str, int] = {"bredr": 0, "le": 0}
        self._next_attempt: dict[str, float] = {"bredr": 0.0, "le": 0.0}
        self._connected_since: dict[str, float | None] = {"bredr": None, "le": None}
        # One-shot: a held LE link may forgive Classic backoff earned while the
        # phone was away, not failures that happened with ANCS already up.
        self._le_dwell_should_forgive_classic = False
        # Stale-bond detection (report only). Timestamps of short-lived LE
        # drops in the current burst; see LE_FLAP_THRESHOLD.
        self._le_flaps: deque[float] = deque()
        self._le_flap_count = 0
        self._le_burst_started_at: float | None = None
        self._bredr_lost_at: float | None = None
        self._le_bond_suspect = False
        self._le_disconnect_signal_seen = False
        self._le_link_up_at: float | None = None
        self._le_last_drop_at: float | None = None
        self._le_last_polled_drop_at: float | None = None
        self._last_le_disconnect_reason = ""
        self._own_le_disconnect_at: float | None = None
        # Reconnect damping: see CLASSIC_RESTING_AFTER_FAILURES.
        self._bredr_resting = False
        self._bredr_last_failed = False
        self._bredr_remote_closed = False
        # Last RSSI from a discovery: the phone advertises nearby.
        self._presence_seen_at: float | None = None
        self._manual_dial_id: int | None = None
        # Profile reset: None, "disconnecting" or "settling".
        self._profile_reset_phase: str | None = None
        self._profile_reset_id: int | None = None

    @property
    def bredr_connected(self) -> bool:
        return self._states["bredr"] is True

    @property
    def le_connected(self) -> bool:
        return self._states["le"] is True

    @property
    def bredr_state(self) -> bool | None:
        """Return the latest observed BR/EDR bearer state."""
        return self._states["bredr"]

    @property
    def le_state(self) -> bool | None:
        """Return the latest observed LE bearer state."""
        return self._states["le"]

    @property
    def legacy_connected(self) -> bool:
        """The device is connected and BlueZ cannot say over which bearer.

        This permits a GATT probe; it is not evidence of an LE connection.
        """
        return (
            self._le_api_available is False
            and self._legacy_observation is not None
            and self._legacy_observation[0]
        )

    @property
    def le_bond_suspect(self) -> bool:
        """True while LE keeps dropping in a way that suggests a stale bond.

        This is a report only. BlueFerry's connection behaviour does not
        depend on it.
        """
        return self._le_bond_suspect

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._start_le_watch()
        self._start_bredr_watch()
        self._tick()
        self._timer_id = self._schedule(POLL_SECONDS, self._tick)

    def enable_le(self) -> None:
        """Allow outbound LE bootstrap after the current Classic profile attempt.

        Callers hold outbound LE work during every whole-device reconnect so
        MAP/PBAP can get the first host-initiated transaction. Phone-initiated
        LE links remain usable throughout. Calling this more than once is
        harmless.
        """
        if self._le_enabled:
            return
        self._le_enabled = True
        log.info("MAP/PBAP attempt completed; enabling outbound iPhone LE bootstrap")
        if self._states["le"] is not True:
            # Pairing deliberately leaves the untyped Device1.Connect path on
            # BR/EDR while MAP/PBAP get their first turn. Hand inbound control
            # back once here, before either an LE dial or a solicited link is
            # in flight. Bearer.LE1.Connect already names its transport and
            # must not rewrite PreferredBearer underneath itself.
            self._le_preference_restore_pending = True
            self._restore_le_preference()
        if self._running:
            self._tick()

    def hold_le(self) -> None:
        """Prevent outbound LE dialing during a MAP/PBAP attempt.

        An LE link that is already established or arrives inbound is left alone.
        If BlueFerry already has an outbound LE request in flight, ask BlueZ to
        cancel it once. If that request wins the race and establishes a link
        anyway, keep the link rather than churning a connection iOS initiated
        or accepted.
        """
        was_enabled = self._le_enabled
        self._le_enabled = False
        self._cancel_le_settle()
        if "le" in self._connecting:
            self._request_le_disconnect(force=True)
        if was_enabled:
            log.info(
                "holding outbound iPhone LE bootstrap until the MAP/PBAP "
                "attempt completes"
            )

    def poke(self) -> None:
        """Run a health check now, for example after system resume."""
        if self._running:
            self._tick()

    def reset_after_bluez_restart(self) -> None:
        """Forget callbacks and observations owned by the previous daemon."""
        previous = dict(self._states)
        self._generation += 1
        self._le_api_available = None
        self._legacy_observation = None
        self._connecting.clear()
        self._connect_request_ids.clear()
        self._connect_targeted.clear()
        self._connect_observation_deadlines.clear()
        self._disconnecting.clear()
        self._set_le_dial_active(False)
        self._le_targeting_hint = False
        self._le_preference_restore_pending = False
        self._le_dial_spent = False
        self._le_reset_pending = False
        self._le_reset_wanted = None
        self._le_reset_failures = 0
        self._next_le_reset_attempt = 0.0
        self._cancel_le_settle()
        self._states = {"bredr": None, "le": None}
        self._failures = {"bredr": 0, "le": 0}
        self._next_attempt = {"bredr": 0.0, "le": 0.0}
        self._connected_since = {"bredr": None, "le": None}
        self._le_dwell_should_forgive_classic = False
        self._last_errors.clear()
        # A new bluetoothd generation reloads its keys; judge it afresh.
        self._clear_le_flaps("BlueZ restarted", notify=False)
        self._le_disconnect_signal_seen = False
        self._le_link_up_at = None
        self._own_le_disconnect_at = None
        self._bredr_resting = False
        self._bredr_remote_closed = False
        self._bredr_last_failed = False
        self._presence_seen_at = None
        self._abort_profile_reset()
        if self._on_le_state is not None:
            self._on_le_state(None)
        if any(value is not None for value in previous.values()) and self._on_status:
            self._on_status()
        if self._running:
            self._tick()

    @property
    def busy(self) -> bool:
        return bool(
            self._connecting or self._disconnecting or self._profile_reset_phase
            or self._profile_busy()
        )

    @property
    def can_change_profiles(self) -> bool:
        """Whether a client may start a separate Connect/DisconnectProfile."""
        return bool(
            self._running and not self._bluez_blocked() and not self.busy
            and not self._le_reset_pending and self._manual_dial_id is None
        )

    @property
    def profile_reset_active(self) -> bool:
        return self._profile_reset_phase is not None

    @property
    def le_outbound_held(self) -> bool:
        """Outbound LE is held while a MAP/PBAP attempt runs (hold_le)."""
        return not self._le_enabled

    def observe_ancs_health(self, healthy: bool, proof: float | None) -> None:
        if healthy:
            self._le_reset_wanted = None
        self._le_recovery_budget.observe_health(healthy, proof)

    def recover_le_transport(
        self, *, allow_disconnected: bool = False, since: float | None = None,
    ) -> bool:
        """Request one serialized LE reset after GATT and bearer state diverge.

        Returns whether the reset is under way. A reset that only the recovery
        budget refused is retried by the health poll once the budget allows.
        With since, a reset that started at or after it also answers.
        """
        wanted = self._le_reset_wanted
        self._le_reset_wanted = None
        if not self._running or self._le_api_available is False:
            # Without Bearer.LE1 the only disconnect drops Classic as well.
            return False
        if self._profile_reset_phase is not None:
            # The whole-device reset already replaces this GATT transport.
            # A queued ANCS callback must not also reset the replacement link.
            return False
        # A successful reset is published locally as disconnected before the
        # polling source can see a replacement inbound link. Ignore duplicate
        # failure reports during that synthetic down-state.
        if self._states["le"] is False and not allow_disconnected:
            return False
        if not self._le_reset_pending and not self._le_recovery_budget.take():
            started = self._le_reset_started_at
            if since is not None and started is not None and started >= since:
                # The poll already ran a reset for this caller's outage.
                self._le_reset_wanted = wanted
                return True
            if wanted is None:
                log.info("postponing the iPhone LE reset until the recovery budget allows it")
            self._le_reset_wanted = allow_disconnected or bool(wanted)
            return False
        if not self._le_reset_pending:
            self._le_reset_down_seen = False
            self._le_reset_started_at = self._clock()
            log.warning(
                "ANCS transport disagrees with BlueZ; resetting the LE bearer"
            )
        # The targeted disconnect creates a new transport generation, so it is
        # appropriate to give that generation one fresh outbound bootstrap.
        self._le_dial_spent = False
        self._le_reset_pending = True
        self._cancel_le_settle()
        if self._le_enabled:
            self._request_le_disconnect()
        else:
            log.debug("deferring the ANCS LE reset until the profile attempt completes")
        return True

    def stop(self) -> None:
        self._running = False
        self._legacy_observation = None
        self._generation += 1
        self._connecting.clear()
        self._connect_request_ids.clear()
        self._connect_targeted.clear()
        self._connect_observation_deadlines.clear()
        self._disconnecting.clear()
        self._set_le_dial_active(False)
        self._le_targeting_hint = False
        self._le_preference_restore_pending = False
        self._le_dial_spent = False
        self._le_reset_pending = False
        self._le_reset_wanted = None
        self._cancel_le_settle()
        self._stop_le_watch()
        self._stop_bredr_watch()
        if self._manual_dial_id is not None:
            try:
                self._cancel(self._manual_dial_id)
            except Exception:
                log.debug("could not remove the manual reconnect", exc_info=True)
            self._manual_dial_id = None
        self._abort_profile_reset()
        self._bredr_remote_closed = False
        self._bredr_resting = False
        self._bredr_last_failed = False
        self._presence_seen_at = None
        if self._timer_id is not None:
            try:
                self._cancel(self._timer_id)
            except Exception:
                log.debug("could not remove bearer health timer", exc_info=True)
            self._timer_id = None

    def snapshot(self) -> dict[str, object]:
        name, message = self._last_errors.get("le", ("", ""))
        return {
            "bredr": self.bredr_connected,
            "le": self.le_connected,
            "last_le_error": (
                name if _PUBLIC_ERROR_NAME.fullmatch(name) else "connection-failed"
            ) if name else "",
            "last_le_error_message": (
                _public_error_token(name, message) if name or message else ""
            ),
            "le_bond_suspect": self._le_bond_suspect,
            "le_flap_count": self._le_flap_count,
            "last_le_disconnect_reason": self._last_le_disconnect_reason,
        }

    def reconnect_now(self) -> str:
        """Forget the Classic backoff and page the phone once, right now.

        Returns ``connected``, ``in-progress`` (an attempt is already
        running; no second one is started), ``started``, ``unavailable``
        (nothing is supervised) or ``bluez-unresponsive``. A started attempt
        can still end unreachable; GetStatus reports that afterwards.
        """
        if not self._running:
            return "unavailable"
        if self._bluez_blocked():
            return "bluez-unresponsive"
        if self._profile_reset_phase is not None or self._profile_busy():
            return "in-progress"
        if self._states["bredr"] is True:
            return "connected"
        if self._connecting & {"bredr", "le"} or self._manual_dial_id is not None:
            return "in-progress"
        log.info("manual iPhone reconnect requested; clearing BR/EDR backoff")
        self._bredr_resting = False
        self._bredr_remote_closed = False
        self._bredr_last_failed = False
        self._failures["bredr"] = 0
        self._next_attempt["bredr"] = 0.0
        self._last_errors.pop("bredr", None)
        # Dial on the next loop iteration so the D-Bus caller gets its reply
        # first; the dial itself may still touch PreferredBearer.
        self._manual_dial_id = self._schedule(0, self._manual_dial)
        self._publish_reconnect()
        return "started"

    def _manual_dial(self) -> bool:
        self._manual_dial_id = None
        if not self._running or self._bluez_blocked() or self._states["bredr"] is True:
            return False
        self._request_connect("bredr", manual=True)
        self._publish_reconnect()
        return False

    # ---- profile reset ------------------------------------------------------

    def reset_profiles(self) -> str:
        """Disconnect the whole device, wait briefly, then connect it again.

        This is the one remedy observed to clear profile connections that
        bluetoothd keeps half-open, such as an oFono HFP bring-up that times
        out because bluetoothd holds the RFCOMM channel. Callers decide
        *when*; this only serializes the mechanics with the regular reconnect
        paths.

        Returns ``started``, ``in-progress`` (a reset, dial or disconnect is
        running), ``disconnected`` (no live BR/EDR link: paging a phone that
        may be gone is what hung the kernel on 2026-10-06), ``unavailable``
        or ``bluez-unresponsive``.
        """
        refused = self._profile_reset_refusal()
        if refused:
            return refused
        return self._start_profile_reset()

    def reconnect_device_for_le(self) -> str:
        """``reset_profiles`` for a stuck outbound LE connect.

        The same guards and mechanics, but the reset also counts against the
        rolling LE recovery budget: it drops the LE link like any other
        host-initiated LE recovery, and some controllers wedge under too many
        of those. Answers ``le-budget`` when the budget refuses.
        """
        refused = self._profile_reset_refusal()
        if refused:
            return refused
        if not self._le_recovery_budget.take():
            return "le-budget"
        return self._start_profile_reset()

    def _profile_reset_refusal(self) -> str:
        if not self._running:
            return "unavailable"
        if self._bluez_blocked():
            return "bluez-unresponsive"
        if (
            self._profile_reset_phase is not None
            or self._profile_busy()
            or self._le_reset_pending
            or self._connecting
            or self._disconnecting
            or self._manual_dial_id is not None
        ):
            return "in-progress"
        if self._states["bredr"] is not True:
            return "disconnected"
        return ""

    def _start_profile_reset(self) -> str:
        self._cancel_le_settle()
        self._profile_reset_phase = "disconnecting"
        # Device1.Disconnect also takes LE down; that drop is ours, not a flap.
        self._own_le_disconnect_at = self._clock()
        generation = self._generation
        log.info("resetting the iPhone's Bluetooth profiles: disconnecting the device")
        self._publish_reconnect()
        try:
            self._disconnect(
                "device",
                lambda: self._profile_reset_disconnected(generation),
                lambda error: self._profile_reset_disconnect_failed(error, generation),
            )
        except Exception as error:
            self._profile_reset_disconnect_failed(error, generation)
        return "started"

    def _profile_reset_disconnected(self, generation: int) -> None:
        if generation != self._generation or self._profile_reset_phase != "disconnecting":
            return
        # The device disconnect also replaced the LE link a postponed reset
        # was meant for, even if no poll saw it go down.
        self._le_reset_wanted = None
        self._profile_reset_phase = "settling"
        self._profile_reset_id = self._schedule(
            PROFILE_RESET_SETTLE_SECONDS, self._profile_reset_reconnect,
        )

    def _profile_reset_disconnect_failed(self, error: Exception, generation: int) -> None:
        if generation != self._generation or self._profile_reset_phase != "disconnecting":
            return
        name, message = _connect_error_parts(error)
        if name in {
            "org.bluez.Error.NotConnected",
            "org.bluez.Error.AlreadyDisconnected",
        } or "not connected" in message.casefold():
            self._profile_reset_disconnected(generation)
            return
        log.warning("could not reset the iPhone's Bluetooth profiles: %s", name)
        self._profile_reset_phase = None
        self._publish_reconnect()

    def _profile_reset_reconnect(self) -> bool:
        self._profile_reset_id = None
        if self._profile_reset_phase != "settling":
            return False
        self._profile_reset_phase = None
        if not self._running or self._bluez_blocked():
            self._publish_reconnect()
            return False
        bredr = self._read("bredr")
        self._update_state("bredr", bredr)
        self._update_state("le", self._read("le"))
        if bredr is True:
            # The phone came straight back by itself; its profiles were set
            # up afresh with the new link.
            log.info("iPhone reconnected by itself after the profile reset")
            self._publish_reconnect()
            return False
        # Same bookkeeping as a manual reconnect: the drop was deliberate and
        # must not leave Classic in backoff or resting. Without a live LE link
        # this is an untyped Device1.Connect, which brings every auto-connect
        # profile up again; an inbound LE link keeps the targeted Classic
        # Connect so ANCS is not disturbed a second time.
        self._bredr_resting = False
        self._bredr_remote_closed = False
        self._bredr_last_failed = False
        self._failures["bredr"] = 0
        self._next_attempt["bredr"] = 0.0
        log.info("resetting the iPhone's Bluetooth profiles: connecting the device")
        self._request_connect("bredr", manual=True)
        self._publish_reconnect()
        return False

    def _abort_profile_reset(self) -> None:
        self._profile_reset_phase = None
        if self._profile_reset_id is not None:
            try:
                self._cancel(self._profile_reset_id)
            except Exception:
                log.debug("could not remove the profile reset timer", exc_info=True)
            self._profile_reset_id = None

    def _publish_reconnect(self) -> None:
        snapshot = self.reconnect_snapshot()
        current = (snapshot["state"], snapshot["paused"])
        if current == self._published_reconnect:
            return
        self._published_reconnect = current
        if self._on_reconnect_state is not None:
            self._on_reconnect_state()

    def reconnect_snapshot(self) -> dict[str, object]:
        """Content-free Classic reconnect state for GetStatus."""
        if self._profile_reset_phase is not None:
            state = "connecting"
        elif self._states["bredr"] is True:
            state = "connected"
        elif "bredr" in self._connecting or self._manual_dial_id is not None:
            state = "connecting"
        elif self._bredr_last_failed:
            state = "unreachable"
        else:
            state = "waiting"
        wait = self._next_attempt["bredr"] - self._clock()
        return {
            "state": state,
            "paused": self._bredr_resting,
            "next_in_sec": max(0, int(wait + 0.999)) if state != "connected" else 0,
        }

    # ---- broken LE bond detection -----------------------------------------

    def note_le_usable(self, reason: str) -> None:
        """Record positive evidence that LE encrypted, e.g. ANCS authorized."""
        self._clear_le_flaps(reason)

    def _start_le_watch(self) -> None:
        if self._watch_le is None or self._unwatch_le is not None:
            return
        try:
            self._unwatch_le = self._watch_le(
                self._on_le_disconnected_signal,
                self._on_le_properties_changed,
            )
        except Exception:
            # Polling transitions remain the fallback detection source.
            log.debug("could not watch iPhone LE bearer signals", exc_info=True)

    def _stop_le_watch(self) -> None:
        unwatch, self._unwatch_le = self._unwatch_le, None
        if unwatch is None:
            return
        try:
            unwatch()
        except Exception:
            log.debug("could not remove iPhone LE bearer watch", exc_info=True)

    def _on_le_disconnected_signal(self, name: str, _message: str) -> None:
        """Handle org.bluez.Bearer.LE1.Disconnected(name, message)."""
        if not self._running:
            return
        self._count_le_disconnect(str(name))
        # Every drop is published, also a local or suspend one: the link
        # and every GATT registration on it are gone either way.
        self._observe_signalled_le(False)

    def _observe_signalled_le(self, connected: bool) -> None:
        """Publish an LE transition that BlueZ signalled, without a poll.

        A link can drop and come back between two polls (0.5 s on
        hardware). Polling alone then never reports the cycle, and ANCS
        and AMS keep registrations that iOS forgot with the link. The
        signals arrive in order, so the last one always matches the
        bearer; polling stays as the fallback.
        """
        if self._states["le"] is connected:
            return
        # The Disconnected signal counts the drop for the stale-bond report
        # with its reason; the polled fallback must not count it again.
        self._update_state("le", connected, deliberate=True, notify_status=False)

    def _count_le_disconnect(self, name: str) -> None:
        first_signal = not self._le_disconnect_signal_seen
        self._le_disconnect_signal_seen = True
        reason = _LE_DISCONNECT_REASONS.get(name, "unknown")
        now = self._clock()
        polled = self._le_last_polled_drop_at
        if (
            first_signal
            and polled is not None
            and now - polled <= POLL_SECONDS * 2
            and self._le_flaps
            and self._le_flaps[-1] == polled
            # A link that came up after the polled drop is a later one,
            # and so is the drop this signal reports.
            and (self._le_link_up_at is None or self._le_link_up_at <= polled)
        ):
            # Polling counted this very drop before the first signal arrived;
            # the signal, with its reason and link age, replaces that count.
            self._le_flaps.pop()
            self._le_flap_count = max(0, self._le_flap_count - 1)
            if not self._le_flaps:
                # No drop is left to date the burst from; a signal that is
                # not counted below must not leave a stale start behind.
                self._le_burst_started_at = None
        self._le_last_polled_drop_at = None
        up_at, self._le_link_up_at = self._le_link_up_at, None
        lifetime = None if up_at is None else now - up_at
        observations.properties_changed(
            self.device_path, _INTERFACES["le"], {"Connected": False}, [],
        )
        if reason == "suspend":
            return
        if (
            reason == "local"
            and self._own_le_disconnect_at is not None
            and now - self._own_le_disconnect_at < OWN_LE_DISCONNECT_GRACE_SECONDS
        ):
            # BlueFerry's own reset; not even worth reporting as last reason.
            return
        self._last_le_disconnect_reason = reason
        self._record_le_drop(lifetime, reason)

    def _on_le_properties_changed(
        self,
        interface: str,
        changed: dict,
        _invalidated: list,
    ) -> None:
        if not self._running:
            return
        interface = str(interface)
        observations.properties_changed(self.device_path, interface, changed, _invalidated)
        if interface == "org.bluez.Device1" and "RSSI" in changed:
            # Only discovery reports RSSI: the phone is advertising nearby.
            self._note_presence("iPhone seen by discovery", sighting=True)
        if interface == _INTERFACES["le"] and "Connected" in changed:
            self._le_api_available = True
            connected = bool(changed["Connected"])
            if connected:
                self._le_link_up_at = self._clock()
            self._observe_signalled_le(connected)
        if interface in {_INTERFACES["le"], "org.bluez.Device1"} and any(
            bool(changed.get(key)) for key in ("Paired", "Bonded")
        ):
            # Only a new bond resets the evidence. BlueZ 5.87 leaves a stored
            # LTK's Paired/Bonded untouched when encryption fails, and it
            # clears Paired on disconnect only for unbonded pairings. A removed
            # bond stops the daemon through its periodic bond check instead.
            self._clear_le_flaps("iPhone bond changed")

    def _record_le_drop(self, lifetime: float | None, reason: str | None) -> None:
        """Count one LE drop towards a stale-bond burst, or break the burst.

        ``reason`` is the normalized BlueZ reason, or None when only polling
        observed the drop.
        """
        if not self._le_bond_detection_active():
            self._reset_le_burst()
            return
        if lifetime is not None and lifetime >= STABLE_CONNECTION_SECONDS:
            # The link held long enough to be usable; this was an ordinary
            # departure, not a failed encryption.
            self._clear_le_flaps("LE link held")
            return
        if reason is not None and reason not in _COUNTED_LE_DISCONNECT_REASONS:
            # Local drops come from this host (rfkill, adapter power,
            # BlueFerry); unknown reasons are no evidence either way.
            return
        signal = reason is not None
        if signal and (lifetime is None or lifetime > LE_FLAP_MAX_LINK_SECONDS):
            # Signal mode measures each link from its Connected transition. A
            # link of unknown or moderate age is not the two-second pattern.
            self._reset_le_burst()
            return
        now = self._clock()
        bredr_since = self._connected_since["bredr"]
        if self._states["bredr"] is not True or bredr_since is None:
            # Without Classic the phone may be leaving; that is not evidence.
            self._reset_le_burst()
            return
        window = (
            LE_FLAP_WINDOW_SECONDS
            if self._le_disconnect_signal_seen
            else POLLED_LE_FLAP_WINDOW_SECONDS
        )
        persist = (
            LE_FLAP_PERSIST_SECONDS
            if self._le_disconnect_signal_seen
            else POLLED_LE_FLAP_PERSIST_SECONDS
        )
        if self._le_flaps and now - self._le_flaps[-1] > window:
            # A quiet gap longer than the window ends the burst.
            self._reset_le_burst()
        if self._le_burst_started_at is not None and bredr_since > self._le_burst_started_at:
            # Classic dropped during the burst; start over from this drop.
            self._reset_le_burst()
        if self._le_burst_started_at is None:
            self._le_burst_started_at = now
        burst_started = self._le_burst_started_at
        self._le_flaps.append(now)
        self._le_last_drop_at = now
        if not signal:
            self._le_last_polled_drop_at = now
        while self._le_flaps and now - self._le_flaps[0] > window:
            self._le_flaps.popleft()
        self._le_flap_count += 1
        if (
            self._le_bond_suspect
            or len(self._le_flaps) < LE_FLAP_THRESHOLD
            or now - burst_started < persist
        ):
            return
        self._le_bond_suspect = True
        log.warning(
            "iPhone LE link keeps dropping within seconds while Classic stays "
            "connected (%d short drops in the last %ds, pattern seen for %ds, "
            "last reason: %s). The LE pairing may be stale, for example after "
            "it was removed on only one side; re-pairing may help: on the "
            "iPhone open Settings > Bluetooth, tap (i) next to this computer "
            "and choose Forget This Device; on this computer run 'bluetoothctl "
            "remove <iPhone address>' and pair again.",
            len(self._le_flaps),
            window,
            int(now - burst_started),
            self._last_le_disconnect_reason or "not reported",
        )
        if self._on_le_bond_report is not None:
            self._on_le_bond_report()

    def _clear_le_flaps_if_held(self) -> None:
        """Forgive flaps once the current LE link has stayed up long enough.

        Five-second polling can see Connected=true on consecutive probes while
        the link actually cycles every two seconds in between. Once BlueZ's
        Disconnected signal is known to work, only a link age measured from
        its own transitions counts.
        """
        if not (self._le_flaps or self._le_bond_suspect):
            return
        since = (
            self._le_link_up_at
            if self._le_disconnect_signal_seen
            else self._connected_since["le"]
        )
        if since is not None and self._clock() - since >= STABLE_CONNECTION_SECONDS:
            self._clear_le_flaps("LE link held")

    def _le_bond_detection_active(self) -> bool:
        if not self._le_enabled:
            return False
        try:
            return bool(self._le_bond_detection())
        except Exception:
            log.debug("could not decide whether LE bond detection applies", exc_info=True)
            return False

    def _reset_le_burst(self) -> None:
        """Forget the current burst without touching a reported suspicion."""
        self._le_flaps.clear()
        self._le_burst_started_at = None
        if not self._le_bond_suspect:
            self._le_flap_count = 0

    def _age_le_evidence(self) -> None:
        """Let old drops decay and expire a suspicion once the phone left."""
        now = self._clock()
        if self._le_flaps and not self._le_bond_suspect:
            window = (
                LE_FLAP_WINDOW_SECONDS
                if self._le_disconnect_signal_seen
                else POLLED_LE_FLAP_WINDOW_SECONDS
            )
            if now - self._le_flaps[-1] > window:
                self._reset_le_burst()
        if (
            self._le_bond_suspect
            and self._bredr_lost_at is not None
            and now - self._bredr_lost_at >= LE_SUSPECT_ABSENT_EXPIRY_SECONDS
        ):
            self._clear_le_flaps("iPhone away")
        if (
            self._le_bond_suspect
            and self._le_last_drop_at is not None
            and now - self._le_last_drop_at >= LE_SUSPECT_QUIET_EXPIRY_SECONDS
        ):
            self._clear_le_flaps("no short LE drops for a while")
        if self._le_bond_suspect and not self._le_bond_detection_active():
            self._clear_le_flaps("detection no longer applies")

    def _clear_le_flaps(self, reason: str, *, notify: bool = True) -> None:
        self._le_flaps.clear()
        self._le_flap_count = 0
        self._le_burst_started_at = None
        if not self._le_bond_suspect:
            return
        self._le_bond_suspect = False
        log.info("iPhone LE bond no longer suspect: %s", reason)
        if notify and self._on_le_bond_report is not None:
            self._on_le_bond_report()

    def _tick(self) -> bool:
        if not self._running:
            return False
        if self._bluez_blocked():
            return True

        log.debug("probing iPhone BR/EDR and LE bearer state")
        # The profile gate controls BlueFerry's outbound LE requests, not links
        # initiated by the phone. Publishing an inbound link lets ANCS perform
        # its authorization handshake while Classic recovers independently.
        bredr, le = self._refresh_states()
        self._age_le_evidence()

        if self._profile_reset_phase is not None or self._profile_busy():
            # A reset or profile call owns the connection until its reply.
            return True

        # Connected=false can arrive before our Disconnect call completes.
        # Keep publishing link changes, but let the reply/error callback finish
        # the operation before completing a reset or starting either bearer.
        if self._disconnecting:
            return True

        if self._le_reset_wanted is not None:
            self.recover_le_transport(allow_disconnected=self._le_reset_wanted)
            if self._disconnecting:
                return True
        if self._le_reset_pending and self._le_enabled:
            if le is False:
                self._complete_le_reset()
            elif le is True:
                self._request_le_disconnect()
                return True
            else:
                return True

        # Establish the normal Bluetooth ACL/profile connection before LE.
        # This is the order used by the proven manual setup flow and avoids
        # racing MAP/PBAP profile discovery against GATT discovery.
        if bredr is not True:
            self._cancel_le_settle()
        if bredr is False:
            self._request_connect("bredr")
        elif bredr is True and le is False and self._le_enabled:
            self._restore_le_preference()
            if "bredr" not in self._connecting:
                self._schedule_le_connect()
        elif le is True:
            self._cancel_le_settle()
        self._notify(self._on_poll)
        return True

    def _notify(self, callback: Callable[[], None] | None) -> None:
        # Never let an observer end the GLib health tick or a D-Bus callback.
        if callback is None:
            return
        try:
            callback()
        except Exception:
            log.exception("bearer observer failed")

    def _schedule_le_connect(self) -> None:
        if (
            self._le_api_available is False
            or self._bluez_blocked()
            or self._profile_reset_phase is not None
            or self._profile_busy()
            or self._le_settle_id is not None
            or self._disconnecting
            or self._le_dial_exhausted()
            # The settle timer would only find a dial in flight, an active
            # backoff or an empty budget and do nothing; re-arming it on
            # every poll only logged the line below every five seconds.
            or self._connecting
            or self._clock() < self._next_attempt["le"]
            or not self._le_recovery_budget.available()
        ):
            return
        log.info(
            "iPhone BR/EDR connected; allowing %ds to settle before LE",
            CLASSIC_SETTLE_SECONDS,
        )
        self._le_settle_id = self._schedule(
            CLASSIC_SETTLE_SECONDS,
            self._connect_le_after_settle,
        )

    def _connect_le_after_settle(self) -> bool:
        self._le_settle_id = None
        if (
            not self._running
            or self._bluez_blocked()
            or self._profile_reset_phase is not None
            or self._profile_busy()
        ):
            return False
        bredr, le = self._refresh_states()
        if (
            bredr is True
            and le is False
            and self._le_enabled
            and self._le_api_available is not False
        ):
            # The handoff may have failed when LE was enabled or when this
            # timer was armed. Retry at the last safe point before the
            # targeted dial; a transient Set failure must not suppress the
            # one outbound bootstrap, and the pending flag remains set so a
            # later Classic-up/LE-down tick can try again.
            self._restore_le_preference()
            self._request_connect("le")
        elif bredr is False:
            self._request_connect("bredr")
        return False

    def _refresh_states(self) -> tuple[bool | None, bool | None]:
        previous = dict(self._states)
        bredr = self._read("bredr")
        self._update_state("bredr", bredr, notify_status=False)
        le = self._refresh_le_state(notify_status=False)
        # Presence consumers need one complete poll. Publishing Classic first
        # leaves the previous LE value visible and can falsely report a return
        # while both bearers are disconnecting.
        changed = previous != self._states or self._status_dirty
        self._status_dirty = False
        if changed and self._on_status is not None:
            self._on_status()
        return bredr, le

    def _refresh_le_state(self, *, notify_status: bool = True) -> bool | None:
        previous_le = self._states["le"]
        previous_observation = self._legacy_observation
        le = self._read("le")
        self._update_state("le", le, notify_status=notify_status)
        # The aggregate device state can change while LE stays unknown, for
        # example when the API is first found missing or a bearer comes or
        # goes. Consumers that probe GATT themselves need that observation.
        if (
            previous_le == le
            and previous_observation != self._legacy_observation
            and self._on_le_state is not None
        ):
            self._on_le_state(le)
        return le

    def _cancel_le_settle(self) -> None:
        if self._le_settle_id is None:
            return
        try:
            self._cancel(self._le_settle_id)
        except Exception:
            log.debug("could not remove LE settling timer", exc_info=True)
        self._le_settle_id = None

    def _read(self, kind: str) -> bool | None:
        try:
            value = self._read_connected(kind)
        except dbus.exceptions.DBusException as error:
            if self._on_bluez_error is not None:
                self._on_bluez_error(error)
            log.debug(
                "%s bearer state unavailable: %s",
                kind.upper(),
                error.get_dbus_name() or str(error),
            )
            return None
        if self._on_bluez_ok is not None:
            self._on_bluez_ok()
        return value

    def _update_state(
        self,
        kind: str,
        value: bool | None,
        *,
        deliberate: bool = False,
        notify_status: bool = True,
    ) -> None:
        self._settle_in_progress_connect(kind, value)
        previous = self._states[kind]
        self._states[kind] = value
        if kind == "le":
            if value is False and self._le_reset_pending:
                self._le_reset_down_seen = True
            if value is False and previous is True:
                # The link the refused reset was meant for is gone.
                self._le_reset_wanted = None
            if value is not True:
                self._le_recovery_budget.observe_health(False, None)
            if value is True:
                self._le_targeting_hint = True
            elif value is False:
                self._le_targeting_hint = False
        if previous != value:
            label = "unknown" if value is None else ("connected" if value else "disconnected")
            log.debug("iPhone %s bearer state: %s", kind.upper(), label)
        if (
            kind == "bredr"
            and previous is False
            and value is True
            and self._states["le"] is not True
        ):
            # A Classic return is fresh evidence that the phone is reachable.
            # The one LE dial granted by the earlier disconnect may have been
            # spent while the phone was still away, so give this presence
            # generation one new bootstrap before yielding to solicitation.
            self._rearm_le_dial("iPhone BR/EDR returned")
        if kind == "le" and previous is True and value is False:
            # A real bearer lifecycle transition invalidates the previous
            # one-shot eligibility, but never refunds the rolling recovery
            # budget. This is deliberately transition-driven: a
            # device that remains absent still receives only one attempt.
            self._rearm_le_dial("iPhone LE disconnected")
            if not deliberate and not self._le_disconnect_signal_seen:
                # Until a Bearer.LE1.Disconnected signal has arrived, the
                # poll counts the drop; it samples only some flaps, hence
                # the wider window.
                since = self._connected_since["le"]
                self._record_le_drop(
                    None if since is None else self._clock() - since,
                    None,
                )
        if kind == "bredr":
            if value is True:
                self._bredr_lost_at = None
            elif previous is True:
                self._bredr_lost_at = self._clock()
                self._reset_le_burst()
        if value is True and previous is not True:
            self._note_presence(f"iPhone {kind.upper()} connected")
            if kind == "bredr":
                self._bredr_last_failed = False
        if kind == "le" and previous is not True and value is True:
            if self._le_link_up_at is None:
                self._le_link_up_at = self._clock()
        if value is True:
            if self._connected_since[kind] is None:
                self._connected_since[kind] = self._clock()
                if kind == "le":
                    self._le_dwell_should_forgive_classic = (
                        self._failures["bredr"] > 0
                        or self._clock() < self._next_attempt["bredr"]
                    )
            self._clear_backoff_if_stable(kind)
            if kind == "le":
                self._clear_le_flaps_if_held()
        elif value is False:
            self._connected_since[kind] = None
            if kind == "le":
                self._le_dwell_should_forgive_classic = False
        # Repeating stale Connected=true after a failed GATT operation can
        # race BlueZ's pending CCC registration with ATT teardown. Consumers
        # therefore receive only genuine bearer lifecycle transitions.
        if previous != value and kind == "le" and self._on_le_state is not None:
            self._on_le_state(value)
        if previous != value:
            if notify_status:
                if self._on_status is not None:
                    self._on_status()
            else:
                # Notification clients see LE edges immediately. Presence
                # consumers need the next complete two-bearer observation,
                # rather than an LE event paired with stale Classic state.
                self._status_dirty = True
        if kind == "bredr":
            # _on_status already published bearer transitions.
            self._published_reconnect = (
                self.reconnect_snapshot()["state"], self._bredr_resting,
            )
        if kind == "le" and value is True:
            self._retarget_pending_classic_connect()

    def _classic_connect_should_be_targeted(self) -> bool:
        """Keep Classic transport-specific across transient LE read failures."""
        return self._le_targeting_hint or self._states["le"] is True

    def _retarget_pending_classic_connect(self) -> None:
        """Supersede an untyped Classic request after an inbound LE arrival."""
        if "bredr" not in self._connecting or self._connect_targeted.get("bredr"):
            return
        log.info(
            "iPhone LE connected during untyped Classic bootstrap; "
            "retargeting Classic bearer"
        )
        self._clear_connect_request("bredr")
        # The replacement request must not inherit a quiet window from the
        # obsolete untyped request.
        self._next_attempt["bredr"] = 0.0
        self._request_connect("bredr")

    def _request_connect(self, kind: str, *, manual: bool = False) -> None:
        # Also guard callbacks already queued before a disconnect began. A
        # state change or elapsed settle timer cannot release this operation.
        if (
            self._bluez_blocked()
            or self._profile_reset_phase is not None
            or self._profile_busy()
            or self._disconnecting
        ):
            return
        if kind in self._connecting:
            return
        if kind == "bredr" and "le" in self._connecting:
            return
        if kind == "le" and "bredr" in self._connecting:
            return
        if (
            kind == "bredr"
            and self._le_enabled
            and self._states["le"] is None
            and not self._classic_connect_should_be_targeted()
        ):
            # Do not guess that LE is down and rewrite PreferredBearer during
            # a transient read failure. During the initial MAP-first gate, a
            # missing LE interface must not strand Classic-only controllers.
            return
        if kind == "le" and self._le_dial_exhausted():
            return
        if self._clock() < self._next_attempt[kind]:
            return
        if kind == "le":
            if not self._le_recovery_budget.take():
                return
            self._le_dial_spent = True
        if kind == "bredr" and self._bredr_resting and not manual:
            log.info("probing resting iPhone over BR/EDR")
        targeted = kind == "bredr" and self._classic_connect_should_be_targeted()
        self._connecting.add(kind)
        self._connect_request_serial += 1
        request_id = self._connect_request_serial
        self._connect_request_ids[kind] = request_id
        self._connect_targeted[kind] = targeted
        generation = self._generation
        log.info("connecting iPhone %s bearer", kind.upper())
        try:
            if kind == "bredr":
                if not targeted:
                    # Device1.Connect is transport-agnostic, so select Classic
                    # only when no LE link is live. With live LE,
                    # _connect_bluez uses targeted Bearer.BREDR1.Connect and
                    # leaves the preference untouched.
                    self._prefer("bredr")
                    self._le_preference_restore_pending = True
            else:
                # Advertising while this asynchronous call is outstanding can
                # abort the dial locally. The daemon withdraws solicitation
                # synchronously here and restores it on reply or timeout.
                self._set_le_dial_active(True)
            self._connect(
                kind,
                lambda: self._connect_succeeded(kind, generation, request_id),
                lambda error: self._connect_failed(
                    kind,
                    error,
                    generation,
                    request_id,
                ),
            )
        except Exception as error:
            self._connect_failed(kind, error, generation, request_id)

    def _connect_succeeded(
        self,
        kind: str,
        generation: int,
        request_id: int,
    ) -> None:
        if not self._connect_request_is_current(kind, generation, request_id):
            return
        self._clear_connect_request(kind)
        if kind == "le":
            self._set_le_dial_active(False)
        self._last_errors.pop(kind, None)
        if kind == "bredr":
            self._restore_le_preference()
        # A successful method reply only means BlueZ accepted the request; it
        # does not mean the bearer connected. Keep widening the quiet window
        # until an observed Connected=true resets it.
        delay = self._record_failure(kind, failed=False)
        log.info(
            "iPhone %s bearer connection requested successfully; "
            "waiting up to %ds for state change",
            kind.upper(),
            delay,
        )

    def _connect_failed(
        self,
        kind: str,
        error: Exception,
        generation: int,
        request_id: int,
    ) -> None:
        if not self._connect_request_is_current(kind, generation, request_id):
            return
        name, message = _connect_error_parts(error)
        if (name == "org.bluez.Error.InProgress"
                or (name == "org.bluez.Error.Failed"
                    and message.strip().casefold() == "operation already in progress")):
            # BlueZ still owns a connect attempt. Keep solicitation withdrawn
            # and keep this bearer in _connecting until Connected=true or a
            # full Connect-sized timeout. Connected=false is normal while the
            # overlapping operation is still running and proves nothing.
            self._connect_observation_deadlines.setdefault(
                kind,
                self._clock() + CONNECT_TIMEOUT_SECONDS,
            )
            log.debug("%s bearer connection is still in progress", kind.upper())
            return
        if name == "org.bluez.Error.AlreadyConnected":
            if kind == "bredr" and not self._connect_targeted.get(kind, False):
                bredr = self._read("bredr")
                self._update_state("bredr", bredr)
                if bredr is not True:
                    # Device1.Connected can mean only LE is up. Refresh that
                    # state so an inbound link supersedes this untyped request
                    # with Bearer.BREDR1.Connect instead of creating a false
                    # Classic success and quiet window.
                    self._refresh_le_state()
                    if not self._connect_request_is_current(
                        kind,
                        generation,
                        request_id,
                    ):
                        return
                else:
                    log.debug("%s bearer connection already active", kind.upper())
                    self._connect_succeeded(kind, generation, request_id)
                    return
            else:
                log.debug("%s bearer connection already active", kind.upper())
                self._connect_succeeded(kind, generation, request_id)
                return
        self._clear_connect_request(kind)
        if kind == "le":
            self._set_le_dial_active(False)
        if kind == "le" and not self._le_enabled:
            # Policy closed the gate while the asynchronous request was in
            # flight.  This generation never received its permitted attempt.
            self._le_dial_spent = False
            return
        delay = self._record_failure(kind)
        if kind == "le":
            self._notify(self._on_le_connect_failed)
        if self._last_errors.get(kind) != (name, message):
            detail = f"{name}: {message}" if message else name
            log.warning(
                "could not connect iPhone %s bearer: %s (next attempt in %ds)",
                kind.upper(),
                detail,
                delay,
            )
            self._last_errors[kind] = (name, message)

    def _connect_request_is_current(
        self,
        kind: str,
        generation: int,
        request_id: int,
    ) -> bool:
        return (
            generation == self._generation
            and self._connect_request_ids.get(kind) == request_id
        )

    def _clear_connect_request(self, kind: str) -> None:
        self._connecting.discard(kind)
        self._connect_request_ids.pop(kind, None)
        self._connect_targeted.pop(kind, None)
        self._connect_observation_deadlines.pop(kind, None)

    def _settle_in_progress_connect(self, kind: str, value: bool | None) -> None:
        """Resolve InProgress on connection or after a method-sized timeout."""
        deadline = self._connect_observation_deadlines.get(kind)
        if deadline is None:
            return
        connected = value is True
        if not connected and self._clock() < deadline:
            return
        self._clear_connect_request(kind)
        if kind == "le":
            self._set_le_dial_active(False)
        if connected:
            log.debug("%s bearer InProgress state connected", kind.upper())
            return

        # The operation remained down for a full BlueZ Connect timeout. Count
        # that as a failure so Classic observes normal exponential backoff.
        # LE deliberately keeps its one-shot spent and yields to solicitation.
        delay = self._record_failure(kind)
        if kind == "le":
            self._notify(self._on_le_connect_failed)
        log.debug(
            "%s bearer InProgress state timed out; next attempt in %ds",
            kind.upper(),
            delay,
        )

    def _clear_backoff_if_stable(self, kind: str) -> None:
        """Forgive backoff after the bearer has stayed Connected=true long enough."""
        since = self._connected_since[kind]
        if since is None:
            return
        if self._clock() - since < STABLE_CONNECTION_SECONDS:
            return
        self._last_errors.pop(kind, None)
        self._failures[kind] = 0
        self._next_attempt[kind] = 0.0
        if kind == "le" and self._le_dwell_should_forgive_classic:
            self._reset_classic_backoff_from_le()
            self._le_dwell_should_forgive_classic = False

    def _reset_classic_backoff_from_le(self) -> None:
        """Forgive Classic absence backoff once LE has held long enough."""
        self._last_errors.pop("bredr", None)
        self._failures["bredr"] = 0
        self._next_attempt["bredr"] = 0.0

    def _restore_le_preference(self) -> None:
        """Hand untyped connects back to inbound LE once Classic is settled."""
        if (
            not self._le_preference_restore_pending
            or not self._le_enabled
            or self._bluez_blocked()
            or self._profile_reset_phase is not None
            or self._profile_busy()
            or self._classic_connect_should_be_targeted()
            or self._connecting
            or self._disconnecting
        ):
            return
        try:
            self._prefer("le")
        except Exception as error:
            log.warning(
                "could not hand PreferredBearer to inbound LE: %s",
                error,
            )
            return
        self._le_preference_restore_pending = False

    def _le_dial_exhausted(self) -> bool:
        """Yield to inbound solicitation only when it is actually on air."""
        return self._le_dial_spent and self._inbound_le_primed()

    def _set_le_dial_active(self, active: bool) -> None:
        """Publish one LE dial's lifetime so solicitation cannot overlap it."""
        if active == self._le_dial_active:
            return
        self._le_dial_active = active
        if self._on_le_dial is not None:
            self._on_le_dial(active)

    def _rearm_le_dial(self, reason: str) -> None:
        """Grant one outbound LE bootstrap for a new presence generation."""
        was_spent = self._le_dial_spent
        self._le_dial_spent = False
        self._failures["le"] = 0
        self._next_attempt["le"] = 0.0
        if was_spent:
            log.info("re-arming outbound iPhone LE bootstrap: %s", reason)

    def _backoff_cap(self, kind: str) -> int:
        if kind == "bredr":
            if self._classic_connect_should_be_targeted():
                return LE_CONNECTED_CLASSIC_BACKOFF_CAP_SECONDS
            return CLASSIC_BACKOFF_CAP_SECONDS
        return BACKOFF_CAP_SECONDS

    def _record_failure(self, kind: str, *, failed: bool = True) -> int:
        """Count one unsuccessful attempt and return the next quiet window.

        ``failed`` is False when BlueZ accepted the request but the bearer has
        not been observed connected yet; that still widens the window but is
        not reported as "unreachable".
        """
        self._failures[kind] += 1
        if kind == "bredr":
            self._bredr_last_failed = failed
        delay = min(
            POLL_SECONDS * (2 ** self._failures[kind]),
            self._backoff_cap(kind),
        )
        threshold = 1 if self._bredr_remote_closed else CLASSIC_RESTING_AFTER_FAILURES
        if (
            kind == "bredr"
            and self._failures[kind] >= threshold
            and not self._peer_present()
        ):
            self._enter_bredr_resting("repeated BR/EDR attempts failed")
        if kind == "bredr" and self._bredr_resting:
            delay = CLASSIC_BACKOFF_CAP_SECONDS
        self._next_attempt[kind] = self._clock() + delay
        if kind == "bredr":
            self._publish_reconnect()
        return delay

    # ---- reconnect damping ---------------------------------------------------

    def _peer_present(self) -> bool:
        """True with a live link or a recent discovery sighting of the phone."""
        if self._states["bredr"] is True or self._classic_connect_should_be_targeted():
            # A live (or only transiently unreadable) LE link proves presence.
            return True
        seen = self._presence_seen_at
        return seen is not None and self._clock() - seen < PRESENCE_FRESH_SECONDS

    def _enter_bredr_resting(self, reason: str) -> None:
        if not self._bredr_resting:
            log.info(
                "iPhone looks out of reach (%s); waiting for it instead of "
                "paging BR/EDR, probing every %ds",
                reason,
                CLASSIC_BACKOFF_CAP_SECONDS,
            )
        self._bredr_resting = True
        self._next_attempt["bredr"] = max(
            self._next_attempt["bredr"],
            self._clock() + CLASSIC_BACKOFF_CAP_SECONDS,
        )
        self._publish_reconnect()

    def _note_presence(self, reason: str, *, sighting: bool = False) -> None:
        """Fresh evidence that the phone is nearby ends the resting state."""
        if sighting:
            self._presence_seen_at = self._clock()
        self._bredr_remote_closed = False
        if not self._bredr_resting:
            return
        self._bredr_resting = False
        # Keep the failure count: a phone that is nearby but still refuses
        # Classic continues its exponential backoff from where it was.
        self._next_attempt["bredr"] = 0.0
        # The next health check pages the phone; no re-entrant dial from here.
        log.info("%s; resuming BR/EDR reconnects", reason)
        self._publish_reconnect()

    def _start_bredr_watch(self) -> None:
        if self._watch_bredr is None or self._unwatch_bredr is not None:
            return
        try:
            self._unwatch_bredr = self._watch_bredr(self._on_bredr_disconnected_signal)
        except Exception:
            log.debug("could not watch iPhone BR/EDR disconnect reasons", exc_info=True)

    def _stop_bredr_watch(self) -> None:
        unwatch, self._unwatch_bredr = self._unwatch_bredr, None
        if unwatch is None:
            return
        try:
            unwatch()
        except Exception:
            log.debug("could not remove iPhone BR/EDR watch", exc_info=True)

    def _on_bredr_disconnected_signal(self, name: str, _message: str) -> None:
        """Handle org.bluez.Bearer.BREDR1.Disconnected(name, message)."""
        if not self._running:
            return
        reason = _LE_DISCONNECT_REASONS.get(str(name), "unknown")
        log.debug("iPhone BR/EDR disconnected: %s", reason)
        if reason != "remote" or self._states["le"] is True:
            return
        # The phone closed the link itself, typically because its user
        # switched Bluetooth off. With LE known to be down and solicitation
        # able to bring the phone back, do not page it right back. Otherwise
        # (Classic-only, LE state unknown, or a recent discovery sighting)
        # allow one attempt: its failure alone parks Classic.
        # The Classic state is stale here: this signal is its end.
        seen = self._presence_seen_at
        sighted = seen is not None and self._clock() - seen < PRESENCE_FRESH_SECONDS
        if (
            self._le_enabled
            and self._states["le"] is False
            and not self._classic_connect_should_be_targeted()
            and not sighted
        ):
            self._enter_bredr_resting("the iPhone closed the BR/EDR link")
        else:
            self._bredr_remote_closed = True

    def _request_le_disconnect(self, *, force: bool = False) -> None:
        if (
            self._le_api_available is False
            or self._bluez_blocked()
            or self._profile_reset_phase is not None
            or self._profile_busy()
        ):
            # Keep a pending ANCS recovery for the next healthy poll. This
            # guard also covers hold_le's cancellation of an in-flight dial.
            return
        if "le" in self._disconnecting or ("le" in self._connecting and not force):
            return
        if not force and self._clock() < self._next_le_reset_attempt:
            return
        if not force and self._le_reset_failures and not self._le_recovery_budget.take():
            return
        self._disconnecting.add("le")
        self._own_le_disconnect_at = self._clock()
        generation = self._generation
        try:
            self._disconnect(
                "le",
                lambda: self._disconnect_succeeded(generation),
                lambda error: self._disconnect_failed(error, generation),
            )
        except Exception as error:
            self._disconnect_failed(error, generation)

    def _disconnect_succeeded(self, generation: int) -> None:
        if generation != self._generation:
            return
        self._disconnecting.discard("le")
        if not self._le_reset_pending:
            return
        # Disconnect success is the generation boundary because iOS may
        # already be back before the next poll.
        log.info("iPhone LE bearer reset completed")
        self._complete_le_reset()

    def _complete_le_reset(self) -> None:
        """Publish a completed LE reset even if its down-state was transient."""
        down_seen = self._le_reset_pending and self._le_reset_down_seen
        self._le_reset_pending = False
        self._le_reset_down_seen = False
        self._le_reset_failures = 0
        self._next_le_reset_attempt = 0.0
        if not down_seen:
            # Without a down observation, the reply supplies the session
            # boundary. If signals already delivered down/up, a late reply
            # must not retire the replacement connection a second time.
            observations.properties_changed(
                self.device_path, _INTERFACES["le"], {}, ["Connected"],
            )
            self._update_state("le", False, deliberate=True)
        if self.bredr_connected and self._le_enabled and not self.le_connected:
            self._schedule_le_connect()

    def _disconnect_failed(self, error: Exception, generation: int) -> None:
        if generation != self._generation:
            return
        self._disconnecting.discard("le")
        if not self._le_reset_pending:
            return
        name, message = _connect_error_parts(error)
        if name in {
            "org.bluez.Error.NotConnected",
            "org.bluez.Error.AlreadyDisconnected",
        } or "not connected" in message.casefold():
            self._complete_le_reset()
            return
        self._le_reset_failures += 1
        delay = min(
            POLL_SECONDS * (2 ** self._le_reset_failures),
            BACKOFF_CAP_SECONDS,
        )
        self._next_le_reset_attempt = self._clock() + delay
        detail = f"{name}: {message}" if message else name
        log.warning(
            "could not reset iPhone LE bearer: %s (next attempt in %ds)",
            detail,
            delay,
        )

    def _read_cached_connected(self, kind: str) -> bool | None:
        class Properties:
            def Get(_self, interface, name, **_kwargs):
                return observations.property(self.device_path, interface, name)
        return self._connected_property(kind, Properties())

    def _read_bluez_connected(self, kind: str) -> bool | None:
        obj = get_system_bus().get_object("org.bluez", self.device_path, introspect=False)
        properties = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        return self._connected_property(kind, properties)

    def _connected_property(self, kind: str, properties) -> bool | None:
        if kind == "bredr":
            # Device1.Connected is true when *either* bearer is up. Prefer the
            # bearer-specific property so an LE-only link is not mistaken for
            # the Classic connection required by MAP/PBAP. Bearer.BREDR1 is
            # marker-only on some older packaged BlueZ builds, where the
            # aggregate property remains the only available fallback.
            try:
                return bool(
                    properties.Get(
                        _INTERFACES["bredr"],
                        "Connected",
                        timeout=5.0,
                    )
                )
            except dbus.exceptions.DBusException as error:
                if not bearer_connected_unavailable(error):
                    raise
                return bool(
                    properties.Get(
                        "org.bluez.Device1",
                        "Connected",
                        timeout=5.0,
                    )
                )
        try:
            connected = bool(
                properties.Get(_INTERFACES[kind], "Connected", timeout=5.0)
            )
        except dbus.exceptions.DBusException as error:
            if not bearer_interface_missing(error):
                raise
        else:
            self._le_api_available = True
            return connected
        if self._le_api_available is not False:
            log.info(
                "BlueZ exposes no LE bearer state; using the aggregate "
                "device connection"
            )
        self._le_api_available = False
        device_connected = bool(
            properties.Get("org.bluez.Device1", "Connected", timeout=5.0)
        )
        # BlueZ clears ServicesResolved when either bearer disconnects and
        # sets it again once one resolves, so a change in it marks a bearer
        # coming or going while the aggregate Connected stays true.
        try:
            resolved = bool(
                properties.Get("org.bluez.Device1", "ServicesResolved", timeout=5.0)
            )
        except dbus.exceptions.DBusException:
            resolved = False
        self._legacy_observation = (device_connected, resolved)
        # Aggregate false rules LE out; aggregate true may be Classic alone.
        return None if device_connected else False

    def _connect_bluez(
        self,
        kind: str,
        on_success: Callable[[], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        # With no live link, Device1.Connect is the broadly compatible Classic
        # bootstrap (Bearer.BREDR1 can be marker-only). Under live LE, using
        # the targeted Classic method avoids rewriting PreferredBearer and
        # disturbing ANCS. If that method is marker-only, profile reconnects
        # still establish their own OBEX transports.
        if kind == "bredr":
            interface = (
                _INTERFACES["bredr"]
                if self._connect_targeted.get(
                    "bredr",
                    self._classic_connect_should_be_targeted(),
                )
                else "org.bluez.Device1"
            )
        else:
            interface = _INTERFACES[kind]
        bearer = dbus.Interface(
            get_system_bus().get_object("org.bluez", self.device_path, introspect=False),
            interface,
        )
        bearer.Connect(
            signature="",
            reply_handler=on_success,
            error_handler=on_error,
            timeout=float(CONNECT_TIMEOUT_SECONDS),
        )

    def _disconnect_bluez(
        self,
        kind: str,
        on_success: Callable[[], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        # "device" is reset_profiles' whole-device Device1.Disconnect.
        bearer = dbus.Interface(
            get_system_bus().get_object("org.bluez", self.device_path, introspect=False),
            "org.bluez.Device1" if kind == "device" else _INTERFACES[kind],
        )
        bearer.Disconnect(
            signature="",
            reply_handler=on_success,
            error_handler=on_error,
            timeout=45.0,
        )

    def _prefer_bluez(self, kind: str) -> None:
        properties = dbus.Interface(
            get_system_bus().get_object("org.bluez", self.device_path, introspect=False),
            "org.freedesktop.DBus.Properties",
        )
        try:
            current = str(
                properties.Get(
                    "org.bluez.Device1",
                    "PreferredBearer",
                    signature="ss",
                    timeout=5.0,
                )
            )
        except dbus.exceptions.DBusException as error:
            if preferred_bearer_unavailable(error):
                # Older or partial experimental BlueZ builds can still accept
                # inbound ANCS without exposing PreferredBearer.
                log.debug("PreferredBearer is unavailable on this BlueZ build")
                return
            current = ""
        else:
            if current == kind:
                return
        try:
            properties.Set(
                "org.bluez.Device1",
                "PreferredBearer",
                dbus.String(kind),
                signature="ssv",
                timeout=5.0,
            )
            log.debug("set iPhone PreferredBearer=%s", kind)
        except dbus.exceptions.DBusException as error:
            # Get succeeded (or failed transiently), so an UnknownMethod
            # from Set may be a malformed request, not a missing property.
            if (preferred_bearer_unavailable(error)
                    and error.get_dbus_name() != "org.freedesktop.DBus.Error.UnknownMethod"):
                log.debug("PreferredBearer is unavailable on this BlueZ build")
                return
            raise
