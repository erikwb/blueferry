"""Long-lived MAP + PBAP OBEX sessions.

As recorded in PROTOCOL.md, the iPhone refuses repeat OBEX connects within a
short window. The daemon keeps one MAP session and one PBAP session open
for its lifetime, reopening only on observed failure.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

import dbus
import dbus.exceptions

from blueferry import config
from blueferry.bus import (
    bind_obex_profile_session,
    close_obex_profile_bus,
    get_session_bus,
    new_obex_profile_bus,
    obex,
)
from blueferry.connectivity import is_map_connection_refused
from blueferry.errors import ObexError
from blueferry.obex.transfer import TransferFailed

log = logging.getLogger(__name__)


class SessionError(ObexError):
    pass


@dataclass(slots=True)
class ObexSession:
    """A live OBEX session against the iPhone (Target = "MAP" or "PBAP")."""

    target: str               # "MAP" or "PBAP"
    path: str                 # /org/bluez/obex/client/session{N}

    @property
    def message_access(self) -> dbus.Interface:
        return obex(self.path, "org.bluez.obex.MessageAccess1")

    @property
    def phonebook(self) -> dbus.Interface:
        return obex(self.path, "org.bluez.obex.PhonebookAccess1")

    @property
    def properties(self) -> dbus.Interface:
        return obex(self.path, "org.freedesktop.DBus.Properties")


def is_forbidden(error: Exception) -> bool:
    return isinstance(error, SessionError) and (
        "Forbidden" in str(error) or "0x43" in str(error)
    )


def _create_session(target: str) -> ObexSession:
    log.info("creating OBEX session (Target=%s)", target)
    log.debug("OBEX destination: %s", config.IPHONE_MAC)
    # A per-profile owner lets us discard stale or timed-out attempts without
    # RemoveSession (which crashes some BlueZ 5.87 paths) or dropping PBAP
    # just because MAP needs another attempt. Session1.Target is a UUID, not
    # the MAP/PBAP alias accepted by CreateSession; do not infer ownership
    # from a global ObjectManager inventory.
    bus = new_obex_profile_bus(target)
    try:
        client = dbus.Interface(
            bus.get_object("org.bluez.obex", "/org/bluez/obex"),
            "org.bluez.obex.Client1",
        )
        path = str(client.CreateSession(
            config.IPHONE_MAC, {"Target": target}, timeout=30.0
        ))
        bind_obex_profile_session(target, path)
        return ObexSession(target=target, path=path)
    except dbus.exceptions.DBusException as e:
        close_obex_profile_bus(target)
        msg = e.get_dbus_message() or ""
        # The phone can learn a capability even when access is pending.
        # Let the supervisor schedule retries after both profiles have had a turn.
        raise SessionError(f"CreateSession({target}) failed: {e.get_dbus_name()}: {msg}")
    except Exception:
        close_obex_profile_bus(target)
        raise


class SessionManager:
    """Opens and tracks one MAP and one PBAP session for the daemon lifetime."""

    def __init__(
        self, on_lost: Callable[[str], None] | None = None, *,
        trace: Callable[[str], None] = lambda _event: None,
    ) -> None:
        self._trace = trace
        self.map: ObexSession | None = None
        self.pbap: ObexSession | None = None
        self._on_lost = on_lost
        self._signal_matches: list = []
        self._closing = False
        self._monitoring = False
        # open_all() runs on the OBEX worker, but removals are dispatched on
        # the main loop and can arrive before the worker publishes the new
        # path. Remember them for the duration of the open so that a session
        # removed before publication is reported as a failed open.
        self._publish_lock = threading.Lock()
        self._open_failures: dict[str, str] = {}
        self._removed_while_opening: set[str] | None = None
        self._obexd_exited_while_opening = False

    def set_on_lost(self, callback: Callable[[str], None] | None) -> None:
        """Replace the lifecycle observer before monitoring starts."""
        self._on_lost = callback

    def start_monitoring(self) -> None:
        if self._monitoring:
            return
        bus = get_session_bus()
        self._signal_matches.append(bus.add_signal_receiver(
            self._on_interfaces_removed,
            dbus_interface="org.freedesktop.DBus.ObjectManager",
            signal_name="InterfacesRemoved",
            bus_name="org.bluez.obex",
        ))
        self._signal_matches.append(bus.add_signal_receiver(
            self._on_name_owner_changed,
            dbus_interface="org.freedesktop.DBus",
            signal_name="NameOwnerChanged",
            bus_name="org.freedesktop.DBus",
            arg0="org.bluez.obex",
        ))
        self._monitoring = True

    def stop_monitoring(self) -> None:
        for match in self._signal_matches:
            try:
                match.remove()
            except Exception:
                log.debug("could not remove OBEX lifecycle watch", exc_info=True)
        self._signal_matches.clear()
        self._monitoring = False

    def _on_interfaces_removed(self, path, _interfaces) -> None:
        lost = []
        path = str(path)
        with self._publish_lock:
            if self._removed_while_opening is not None:
                self._removed_while_opening.add(path)
            if self.map is not None and path == self.map.path:
                lost.append("MAP")
                self.map = None
            if self.pbap is not None and path == self.pbap.path:
                lost.append("PBAP")
                self.pbap = None
        if lost and not self._closing:
            for profile in lost:
                self._trace(f"{profile.lower()}_lost")
            self._notify_lost("/".join(lost) + " session disappeared")

    def _on_name_owner_changed(self, _name, old_owner, new_owner) -> None:
        if not old_owner or new_owner:
            return
        with self._publish_lock:
            if self._removed_while_opening is not None:
                self._obexd_exited_while_opening = True
            lost = self.map is not None or self.pbap is not None
            self.map = None
            self.pbap = None
        if lost and not self._closing:
            self._trace("obex_exited")
            self._notify_lost("obexd exited")

    def _publish(self, attribute: str, session: ObexSession) -> bool:
        with self._publish_lock:
            if (
                self._obexd_exited_while_opening
                or session.path in (self._removed_while_opening or ())
            ):
                self._open_failures[attribute] = "failed"
                return False
            self._open_failures.pop(attribute, None)
            setattr(self, attribute, session)
            return True

    def _notify_lost(self, reason: str) -> None:
        log.warning("OBEX connection lost: %s", reason)
        if self._on_lost is not None:
            self._on_lost(reason)

    def report_error(self, error: Exception) -> None:
        """Promote transport, disappearance, and wedged-transfer errors into reconnects."""
        text = str(error)
        if isinstance(error, (TransferFailed, TimeoutError)) or any(
            marker in text for marker in (
                "UnknownObject", "ServiceUnknown", "NameHasNoOwner", "NoReply",
            )
        ):
            with self._publish_lock:
                lost = self.map is not None or self.pbap is not None
                self.map = None
                self.pbap = None
            if lost and not self._closing:
                self._notify_lost(text[:160])

    def open_failures(self) -> dict[str, str]:
        """Only stable categories may leave the daemon, never an OBEX error string."""
        with self._publish_lock:
            return dict(self._open_failures)

    def open_all(self) -> None:
        self.start_monitoring()
        if self.map is not None and self.pbap is not None:
            return
        failures: list[Exception] = []
        with self._publish_lock:
            self._removed_while_opening = set()
            self._obexd_exited_while_opening = False
        try:
            for target, attribute in (("MAP", "map"), ("PBAP", "pbap")):
                if getattr(self, attribute) is not None:
                    continue
                self._trace(f"{attribute}_open_start")
                try:
                    session = _create_session(target)
                except Exception as error:
                    category = "forbidden" if is_forbidden(error) else "failed"
                    with self._publish_lock:
                        self._open_failures[attribute] = category
                    if is_map_connection_refused(error):
                        category = "refused"
                    self._trace(f"{attribute}_open_{category}")
                    failures.append(error)
                    continue
                if not self._publish(attribute, session):
                    self._trace(f"{attribute}_open_failed")
                    close_obex_profile_bus(target)
                    failures.append(SessionError(
                        f"{target} session disappeared while opening"
                    ))
                    continue
                self._trace(f"{attribute}_open_ok")
                log.info("%s session: %s", target, session.path)
        finally:
            with self._publish_lock:
                self._removed_while_opening = None
                self._obexd_exited_while_opening = False

        if failures:
            # Keep a successful sibling profile alive. iOS can reject its
            # single MAP connection while PBAP remains independently usable;
            # tearing PBAP down on every MAP retry hid that distinction and
            # needlessly discarded contacts access.
            raise failures[0]

    def open_pbap_only(self) -> None:
        """Open only PBAP for a standalone contacts operation.

        The long-running daemon uses open_all(). This path is for CLI fallback
        when no daemon owns the OBEX sessions, and avoids creating a needless
        MAP connection.
        """
        self.start_monitoring()
        # Standalone calls have no supervisor to retry a transient refusal.
        try:
            self.pbap = _create_session("PBAP")
        except SessionError as error:
            if not is_forbidden(error):
                raise
            self.pbap = _create_session("PBAP")
        log.info("PBAP session: %s", self.pbap.path)

    def close_all(self, *, remove_remote: bool = True) -> None:
        """Forget both sessions, optionally releasing their private owners.

        Recovery from an observed transport loss must not call RemoveSession:
        BlueZ 5.87 can crash when that request drives an already-disconnected
        GObex channel into read_packet(). Daemon shutdown must not call it
        either: the same D-Bus dispatch path SIGSEGVs even after a long-lived
        healthy session. Closing the private owners instead lets BlueZ clean
        up on owner loss. Deferred cleanup happens on the next open attempt
        or worker shutdown.
        """
        self._closing = True
        try:
            if not remove_remote:
                log.debug("discarding local OBEX session state after transport loss")
                return
            for target in ("MAP", "PBAP"):
                try:
                    close_obex_profile_bus(target)
                except dbus.exceptions.DBusException as e:
                    log.debug("closing %s owner: %s", target, e.get_dbus_name())
        finally:
            self.map = None
            self.pbap = None
            with self._publish_lock:
                self._open_failures.clear()
            self._closing = False

    # Convenience accessors
    @property
    def map_path(self) -> str:
        if self.map is None:
            raise SessionError("MAP session not open")
        return self.map.path

    @property
    def pbap_path(self) -> str:
        if self.pbap is None:
            raise SessionError("PBAP session not open")
        return self.pbap.path
