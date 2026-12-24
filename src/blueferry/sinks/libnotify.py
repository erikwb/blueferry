"""Desktop notification sink via org.freedesktop.Notifications.

Body format: title = display sender (contact name or phone number),
             body  = SMS text (truncated at ~280 chars to avoid huge popups).

Popups request a finite lifetime. If the user explicitly dismisses an SMS
popup before it expires, we defer marking that message read on the iPhone so
ANCS has time to deliver its group metadata (unless
BLUEFERRY_MARK_READ_ON_DISMISS is false). If the iPhone marks it read while
the popup is visible, we close it early.

Read-state sync:
  Linux dismiss → MAP Message1.Properties.Set(Read=true)  → iPhone marks read
  iPhone reads  → MAP PropertiesChanged(Read=true)         → we close popup

Empirical on iOS 26.5: both directions work. iPhone propagates Read=true
back over MAP within a few seconds of opening the Messages app.

ANCS notification actions (opt-in, BLUEFERRY_ANCS_ACTIONS):
  iPhone offers Accept/Decline/Clear/... → popup action buttons
  user clicks one button                 → PerformNotificationAction
Dismissing or expiring an ANCS popup never touches the iPhone, and nothing is
invoked without an explicit click on the labelled button.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from typing import NamedTuple, Protocol

import dbus
import dbus.exceptions

from blueferry import config
from blueferry.ancs.constants import (
    ANCS_MESSAGE_MAX_BYTES,
    ANCS_SUBTITLE_MAX_BYTES,
    MESSAGES_APP_ID,
    CategoryID,
)
from blueferry.ancs.events import AncsEvent
from blueferry.bus import get_session_bus
from blueferry.call_history import (
    MAX_INDIVIDUAL_MISSED_CALL_POPUPS,
    MissedCallNotice,
    caller_match_keys,
    caller_number_keys,
)
from blueferry.calls.model import (
    MAX_TRACKED_CALLS,
    RINGING_STATES,
    CallEvent,
    CallRecord,
)
from blueferry.client_activation import activation_argv, select_client
from blueferry.events import SmsEvent, is_email_shaped, is_phone_shaped
from blueferry.limits import (
    MAX_ANCS_ACTION_POPUPS,
    MAX_DESKTOP_MESSAGE_TRACKERS,
    MAX_NOTIFICATION_CLICK_TRACKERS,
)
from blueferry.notification_open import MAX_CLICK_ID_CHARS, click_argv
from blueferry.notification_policy import (
    ALL_NOTIFICATIONS,
    DEFAULT_NOTIFICATION_POLICY,
    NO_NOTIFICATIONS,
)
from blueferry.text_safety import terminal_text
from blueferry.time_display import format_message_timestamp


class _SignalMatch(Protocol):
    def remove(self) -> object: ...

log = logging.getLogger(__name__)

_APP_NAME = "BlueFerry"
# Long bodies stay readable: Plasma shows a few lines and expands on click.
# Large enough for the full subtitle and message BlueFerry requests over ANCS.
_BODY_LIMIT = ANCS_SUBTITLE_MAX_BYTES + 1 + ANCS_MESSAGE_MAX_BYTES
# The iPhone's own missed-call popup (ANCS) appears right after the call; the
# PBAP call-history pull finds the same call seconds to minutes later. A PBAP
# notice is treated as already shown when an ANCS missed-call popup was shown
# within this window around the call's time.
_ANCS_MISSED_CALL_BEFORE = timedelta(minutes=2)
_ANCS_MISSED_CALL_AFTER = timedelta(minutes=30)
# A floating PBAP time read in the wrong zone is off by up to 26 h (UTC-12
# to UTC+14); only a popup for the same caller may be matched that far away.
_ANCS_MISSED_CALL_ZONE_SLACK = timedelta(hours=26)
_MAX_ANCS_MISSED_CALL_MARKS = 32


class _MissedCallMark(NamedTuple):
    seen_at: datetime
    callers: frozenset[bytes]   # keyed digests of caller_match_keys

_MESSAGE_EXPIRE_MS = config.NOTIFICATION_TIMEOUT_MS
# ANCS mirrors ordinary iPhone app/system notifications. Unlike MAP messages,
# they have no desktop-to-phone read-state path, so keeping every popup around
# indefinitely only creates notification-center clutter.
_ANCS_EXPIRE_MS = config.NOTIFICATION_TIMEOUT_MS
# Popups with iPhone action buttons (a ringing call, an invitation) need to
# stay long enough to be answered.
_ANCS_ACTION_EXPIRE_MS = config.ANCS_ACTION_TIMEOUT_MS

# NotificationClosed reason codes (org.freedesktop.Notifications spec):
#   1 = expired (timeout)
#   2 = dismissed by user
#   3 = CloseNotification() called programmatically (e.g. by us on iPhone-read)
#   4 = undefined / reserved
#
# We mark-read only on dismissed-by-user. Reason 3 = we're already closing
# because the iPhone marked it read (so we'd be in a write-self-write loop).
# Reason 1 is the normal finite-timeout path and must not mark the phone read.
_REASON_DISMISSED = 2
# Minimum spacing between two launches of the same notification target.
_OPEN_TARGET_INTERVAL_S = 1.0
# How long a click ID stays usable after the user dismissed its popup. Omarchy
# runs the popup's argv and dismisses the popup at once, so the close arrives
# before the helper has started and called OpenNotificationClick.
_DISMISSED_CLICK_GRACE_S = 10.0

# Notification action keys for ANCS actions. They never collide with the
# message popup's "default" action, so a click on the popup body cannot run an
# iPhone action.
_ANCS_POSITIVE_ACTION = "ancs-positive"
_ANCS_NEGATIVE_ACTION = "ancs-negative"
_ANCS_RETRY_ACTION = "ancs-retry"
# The single button of a plugin popup (PLUGINS.md, capability notify).
_PLUGIN_ACTION = "plugin-action"
_PLUGIN_ICON = "preferences-plugin"
_MAX_PLUGIN_POPUPS = 32
# Action labels are plain strings, but some notification servers interpret
# markup in them. Remove only things shaped like real tags (``<b>``,
# ``</i>``, ``<a href=...>``), then drop the remaining markup-significant
# characters instead of escaping, so a server that does not parse markup shows
# no literal entities and "Reply <3 > now" keeps its words.
_LABEL_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>")
_LABEL_MARKUP_RE = re.compile(r"[<>&]")
# Results worth a "Retry" button: the UID is still valid on the phone.
_ANCS_RETRYABLE = frozenset({"busy", "failed"})
_ANCS_ACTION_FEEDBACK = {
    "unavailable": "The notification is no longer available on the iPhone.",
    "disconnected": "The iPhone is not connected.",
    "busy": "Another iPhone action is still in progress.",
    "rejected": "The iPhone could not complete the action.",
    "unsupported": "The iPhone does not support this action.",
    "failed": "The action could not be sent to the iPhone.",
}

# Call popups never expire: a ringing popup stays until the call stops
# ringing, an ongoing one until the call ends; the sink closes them itself.
_CALL_EXPIRE_MS = 0
_PHASE_RINGING = "ringing"
_PHASE_ACTIVE = "active"
_PHASE_HELD = "held"
# Declining a ringing call with a text: the first saved reply as a button, or
# a typed reply on servers with the "inline-reply" capability (KDE Plasma).
_DECLINE_MESSAGE_ACTION = "decline-message"
_INLINE_REPLY_ACTION = "inline-reply"
_REPLY_LABEL_CHARS = 32
# A typed reply larger than this is refused with a notice
# (quick_reply_view.MAX_CUSTOM_CHARS, the limit of every client).
_MAX_INLINE_REPLY_CHARS = 1000
# Buttons a popup offers in each phase. A click is honored only while the
# popup still shows that phase, so a late "decline" on a replaced ringing
# popup cannot end the now-active call.
_CALL_ACTIONS = {
    _PHASE_RINGING: frozenset({"answer", "decline", "decline-message"}),
    _PHASE_ACTIVE: frozenset({"hangup"}),
    _PHASE_HELD: frozenset({"hangup"}),
}


class _ShownCall(NamedTuple):
    phase: str
    title: str
    body: str


def _call_phase(state: str) -> str | None:
    if state in RINGING_STATES:
        return _PHASE_RINGING
    if state == "active":
        return _PHASE_ACTIVE
    if state == "held":
        return _PHASE_HELD
    return None


def _call_text(record: CallRecord, phase: str, start: float | None) -> tuple[str, str]:
    """Escaped title and body. Like message popups, hidden content keeps the
    caller off screen."""
    show = config.SHOW_NOTIFICATION_CONTENT
    peer = record.display_peer
    if phase == _PHASE_RINGING:
        heading = "Call waiting" if record.state == "waiting" else "Incoming call"
        if show:
            if record.number and peer != record.number:
                peer = f"{peer}\n{record.number}"
            body = peer
        else:
            body = heading
    else:
        heading = f"Call with {peer}" if show else "Call in progress"
        since = f"since {time.strftime('%H:%M', time.localtime(start or 0))}"
        body = f"On hold · {since}" if phase == _PHASE_HELD else since
    title = escape(terminal_text(f"\U0001f4de {heading}").replace("\n", " "))
    return title, escape(terminal_text(body))


def _trim_oldest(table: dict, limit: int) -> None:
    while len(table) > limit:
        del table[next(iter(table))]


def _notification_hints(handle: str) -> dict[str, object]:
    hints: dict[str, object] = {"urgency": dbus.Byte(1)}
    if not handle:
        return hints
    client = select_client(get_session_bus().list_names())
    if client is not None:
        hints["desktop-entry"] = client.desktop_id
    # Omarchy's notification shell prefers this JSON argv over a live
    # libnotify action, and it survives a shell restart.
    hints["omarchy-exec-argv"] = json.dumps(activation_argv(handle))
    return hints


class LibnotifySink:
    name = "libnotify"
    # New sinks fail closed in EventDispatcher. This one accepts system ANCS
    # only to create an immediate transient popup; it retains no event data.
    accepts_system_ancs = True

    def __init__(
        self,
        *,
        defer_mark_read: Callable[[str], None],
        notification_policy=None,
        contacts_only_notifications=None,
        on_open_message=None,
        on_message_reply: Callable[[str, str, str | None], None] | None = None,
        contact_photo: Callable[[str | None], str | None] | None = None,
        open_target=None,
        on_open_target=None,
        on_ancs_action=None,
        ancs_actions_enabled=None,
        on_call_action=None,
        on_plugin_action=None,
        quick_replies: Callable[[], list[str]] | None = None,
        app_muted: Callable[[str], bool] | None = None,
    ) -> None:
        self._defer_mark_read = defer_mark_read
        # bundle ID -> whether the user muted that app's popups (checked live).
        self._app_muted = app_muted
        self._contact_photo = contact_photo
        # (call_id, "answer" | "decline" | "hangup") from a call popup button,
        # or (call_id, "decline-message", text) to decline with a text.
        self._on_call_action = on_call_action
        # () -> saved replies a ringing popup may offer (none while calls are off).
        self._quick_replies = quick_replies
        # call_id -> the reply a ringing popup offers as its button.
        self._call_reply_texts: dict[str, str] = {}
        # PluginPopup -> None: a click on a plugin popup's button.
        self._on_plugin_action = on_plugin_action
        # desktop notification id -> PluginPopup with an action button.
        self._plugin_popups: dict[int, object] = {}
        # notification_id <-> call_id for call popups (ringing or ongoing).
        self._call_notifications: dict[int, str] = {}
        self._call_popups: dict[str, int] = {}
        # call_id -> what its popup last showed, kept after the user closes
        # it; call_id -> start (epoch) of an active call. Both end with the
        # call and are bounded like the controller's call table.
        self._call_shown: dict[str, _ShownCall] = {}
        self._call_starts: dict[str, float] = {}
        self._notification_policy = notification_policy
        self._contacts_only_notifications = contacts_only_notifications
        self._on_open_message = on_open_message
        # (recipient, reply_text, message_path) from a 1:1 message inline reply.
        self._on_message_reply = on_message_reply
        self._message_reply_targets: dict[int, tuple[str, str | None]] = {}
        # Resolves an ANCS bundle ID to the user's click rule (or None).
        self._open_target = open_target
        self._on_open_target = on_open_target
        # (uid, positive, token, on_result) -> queued; None disables actions.
        self._on_ancs_action = on_ancs_action
        self._ancs_actions_provider = ancs_actions_enabled
        # desktop notification id -> (ANCS uid, offer token) for popups with
        # iPhone actions, and for "not completed" popups with a Retry button
        # -> (uid, positive, token).
        self._ancs_actions: dict[int, tuple[int, int]] = {}
        self._ancs_retries: dict[int, tuple[int, bool, int]] = {}
        # desktop notification id -> ANCS uid for every ANCS popup of the
        # current UID session, so a removal on the iPhone can close it.
        self._ancs_popups: dict[int, int] = {}
        # Buttons are offered only once the server confirmed the "actions"
        # capability; a server that draws no buttons gets the plain popup.
        self._server_actions = False
        self._server_inline_reply = False
        self._notif = dbus.Interface(
            get_session_bus().get_object(
                "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
            ),
            "org.freedesktop.Notifications",
        )
        # notification_id (uint32 from Notify) -> Message1 DBus path
        self._pending: dict[int, str] = {}
        # notification_id -> opaque MAP handle.  Handles let clients locate
        # the message in their private thread snapshot without broadcasting a
        # phone number or message body on the session bus.
        self._open_messages: dict[int, str] = {}
        self._activation_tokens: dict[int, str] = {}
        # notification_id -> what was shown, so another sink can append a
        # line to a message popup (replaces_id) instead of opening a second
        # popup for the same message.
        self._message_popups: dict[int, tuple[str, str, list[str], dict[str, object]]] = {}
        # notification_id -> ANCS bundle ID with a configured click rule. The
        # rule itself is looked up again on click so a removed rule is final.
        self._open_apps: dict[int, str] = {}
        # Random per-popup click ID -> notification_id. Shells that run an
        # argv instead of invoking the action (Omarchy) hand this opaque ID
        # back through the daemon, so the same click path applies.
        self._click_ids: dict[str, int] = {}
        # Click ID -> (bundle ID, monotonic deadline) for popups the user
        # just dismissed; see _DISMISSED_CLICK_GRACE_S.
        self._dismissed_clicks: dict[str, tuple[str, float]] = {}
        # target -> monotonic time of its last launch (per-target throttle)
        self._recent_open_targets: dict[object, float] = {}
        # notification_id -> SignalMatch for the per-Message1 PropertiesChanged sub
        self._msg_subs: dict[int, _SignalMatch] = {}

        # Listen for any of our notifications closing (dismissed, expired,
        # or programmatically closed).
        self._match = self._notif.connect_to_signal(
            "NotificationClosed", self._on_closed,
        )
        self._action_match = self._notif.connect_to_signal(
            "ActionInvoked", self._on_action,
        )
        self._token_match = self._notif.connect_to_signal(
            "ActivationToken", self._on_activation_token,
        )
        self._reply_match = self._notif.connect_to_signal(
            "NotificationReplied", self._on_replied,
        )
        self._query_capabilities()
        log.info("libnotify sink ready (expiring + bidirectional read-sync)")

    def _query_capabilities(self) -> None:
        def received(capabilities) -> None:
            names = {str(item) for item in capabilities}
            self._server_actions = "actions" in names
            self._server_inline_reply = _INLINE_REPLY_ACTION in names
            log.debug(
                "notification server %s action buttons",
                "supports" if self._server_actions else "does not support",
            )

        def failed(error) -> None:
            name = getattr(error, "get_dbus_name", lambda: None)()
            log.debug("GetCapabilities failed: %s", name or type(error).__name__)

        try:
            self._notif.GetCapabilities(reply_handler=received, error_handler=failed)
        except dbus.exceptions.DBusException as error:
            failed(error)

    def close(self) -> None:
        """Release signal watches before a notification-daemon replacement."""
        for attribute in ("_match", "_action_match", "_token_match", "_reply_match"):
            match = getattr(self, attribute, None)
            if match is not None:
                try:
                    match.remove()
                except Exception:
                    log.debug("could not remove libnotify signal watch", exc_info=True)
                setattr(self, attribute, None)
        for subscription in self._msg_subs.values():
            try:
                subscription.remove()
            except Exception:
                log.debug("could not remove message read-state watch", exc_info=True)
        self._msg_subs.clear()
        self._pending.clear()
        self._open_messages.clear()
        getattr(self, "_message_popups", {}).clear()
        getattr(self, "_message_reply_targets", {}).clear()
        getattr(self, "_open_apps", {}).clear()
        getattr(self, "_click_ids", {}).clear()
        getattr(self, "_dismissed_clicks", {}).clear()
        getattr(self, "_activation_tokens", {}).clear()
        # The popups themselves are retired by close_all_ancs_notifications()
        # while the server is still ours; after an owner change the old
        # server's popups are gone, and their ids may name someone else's.
        getattr(self, "_ancs_actions", {}).clear()
        getattr(self, "_ancs_retries", {}).clear()
        getattr(self, "_ancs_popups", {}).clear()
        getattr(self, "_call_notifications", {}).clear()
        getattr(self, "_call_popups", {}).clear()
        getattr(self, "_call_shown", {}).clear()
        getattr(self, "_call_starts", {}).clear()
        getattr(self, "_call_reply_texts", {}).clear()
        getattr(self, "_plugin_popups", {}).clear()

    def _policy(self) -> str:
        provider = getattr(self, "_notification_policy", None)
        return (
            str(provider())
            if provider is not None
            else DEFAULT_NOTIFICATION_POLICY
        )

    def _contacts_only(self) -> bool:
        provider = getattr(self, "_contacts_only_notifications", None)
        return bool(provider()) if provider is not None else False

    def handle(self, event: SmsEvent) -> None:
        # Don't pop a desktop notification for a message we ourselves sent.
        if event.kind == "sms_sent":
            return
        if self._policy() == NO_NOTIFICATIONS:
            return
        if self._contacts_only() and not getattr(event, "contact_name", None):
            return
        title = f"\U0001f4ac {event.display_sender}"
        body = (event.body or "").strip()
        if not config.SHOW_NOTIFICATION_CONTENT:
            body = "New message"
        if len(body) > _BODY_LIMIT:
            body = body[:_BODY_LIMIT - 1] + "…"
        # The freedesktop body field accepts markup. Message text is remote,
        # untrusted input, so escape it before handing it to the shell.
        title = escape(terminal_text(title).replace("\n", " "))
        body = escape(terminal_text(body))
        try:
            # A deliberate dismissal is propagated as mark-read. Expiration
            # is reason=1 and therefore leaves the iPhone's read state alone.
            handle = str(getattr(event, "handle", "") or "")
            actions = ["default", "Open conversation"] if handle else []
            hints = _notification_hints(handle)
            reply_recipient = self._message_reply_recipient(event)
            if reply_recipient is not None:
                actions += [_INLINE_REPLY_ACTION, "Reply…"]
                placeholder_sender = terminal_text(event.display_sender).replace("\n", " ")
                hints["x-kde-reply-placeholder-text"] = f"Reply to {placeholder_sender}"
            photo = self._photo_uri(event)
            if photo:
                # The notification server decodes the image, not the daemon.
                hints["image-path"] = photo
            nid = int(self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(0),
                "phone-symbolic",
                title,
                body,
                dbus.Array(actions, signature="s"),
                dbus.Dictionary(hints, signature="sv"),
                dbus.Int32(_MESSAGE_EXPIRE_MS),
            ))
        except dbus.exceptions.DBusException as e:
            log.error("libnotify Notify failed: %s", e.get_dbus_name())
            return

        if handle:
            if not hasattr(self, "_open_messages"):
                self._open_messages = {}
            self._open_messages[nid] = handle
            if not hasattr(self, "_message_popups"):
                self._message_popups = {}
            self._message_popups[nid] = (title, body, actions, hints)

        if reply_recipient is not None:
            if not hasattr(self, "_message_reply_targets"):
                self._message_reply_targets = {}
            self._message_reply_targets[nid] = (reply_recipient, event.message_path)

        if event.message_path:
            self._pending[nid] = event.message_path
            # Subscribe to PropertiesChanged on this specific Message1 path
            # so we get notified if iOS marks it read.
            try:
                self._msg_subs[nid] = get_session_bus().add_signal_receiver(
                    lambda iface, changed, _inv, nid=nid:
                        self._on_msg_props(nid, iface, changed),
                    dbus_interface="org.freedesktop.DBus.Properties",
                    signal_name="PropertiesChanged",
                    bus_name="org.bluez.obex",
                    path=event.message_path,
                )
            except dbus.exceptions.DBusException as error:
                self._pending.pop(nid, None)
                log.warning(
                    "could not watch message read state: %s",
                    error.get_dbus_name(),
                )
        self._prune_trackers()

    def _message_reply_recipient(self, event: SmsEvent) -> str | None:
        """Return a safe 1:1 reply destination for inline-reply popups, or None.

        Only offered on notification servers advertising ``inline-reply`` (such
        as KDE Plasma), while notification content is shown, and strictly for
        direct phone/email messages — never for group chats or alphanumeric
        shortcodes.
        """
        if not getattr(self, "_server_inline_reply", False):
            return None
        if getattr(self, "_on_message_reply", None) is None:
            return None
        if not config.SHOW_NOTIFICATION_CONTENT:
            return None
        if (
            getattr(event, "group_key", None)
            or getattr(event, "group_name", None)
            or getattr(event, "group_members", None)
            or getattr(event, "sender_alphanumeric", None)
        ):
            return None
        raw = (getattr(event, "sender_address", None) or "").strip()
        if is_phone_shaped(raw) or is_email_shaped(raw):
            return raw
        return None

    def _photo_uri(self, event: SmsEvent) -> str:
        """``file://`` URI of the sender's volatile avatar copy, or ``""``."""
        provider = getattr(self, "_contact_photo", None)
        if provider is None or getattr(event, "sender_alphanumeric", None):
            return ""
        try:
            path = provider(event.sender_address)
        except Exception:
            log.debug("contact photo lookup failed", exc_info=True)
            return ""
        return Path(path).as_uri() if path else ""

    def _prune_trackers(self) -> None:
        """Bound read-state and click trackers if close signals never arrive.

        Message popups and mapped app popups have separate budgets: a burst
        of iPhone app notifications must never evict a message popup and
        with it the dismiss-to-read sync, as it could not before click rules.
        """
        open_messages = getattr(self, "_open_messages", {})
        open_apps = getattr(self, "_open_apps", {})
        while True:
            if len(set(self._pending) | set(open_messages)) > MAX_DESKTOP_MESSAGE_TRACKERS:
                oldest = next(iter(open_messages or self._pending))
            elif len(open_apps) > MAX_NOTIFICATION_CLICK_TRACKERS:
                oldest = next(iter(open_apps))
            else:
                return
            self._pending.pop(oldest, None)
            open_messages.pop(oldest, None)
            getattr(self, "_message_popups", {}).pop(oldest, None)
            getattr(self, "_message_reply_targets", {}).pop(oldest, None)
            open_apps.pop(oldest, None)
            self._forget_click_id(oldest)
            getattr(self, "_activation_tokens", {}).pop(oldest, None)
            subscription = self._msg_subs.pop(oldest, None)
            if subscription is not None:
                try:
                    subscription.remove()
                except Exception:
                    log.debug("could not remove stale message watch", exc_info=True)
            self._close_async(oldest)

    def amend_message_popup(self, handle: str, line: str) -> bool:
        """Append ``line`` to the open popup for message ``handle``.

        Returns False when no popup for that message is open, so the caller
        can show its own. The popup keeps its id, actions and read-state
        tracking; the update is sent asynchronously.
        """
        if not handle:
            return False
        popups = getattr(self, "_message_popups", {})
        nid = next(
            (
                popup_id
                for popup_id, popup_handle in getattr(self, "_open_messages", {}).items()
                if popup_handle == handle and popup_id in popups
            ),
            None,
        )
        if nid is None:
            return False
        title, body, actions, hints = popups[nid]
        body = f"{body}\n{escape(terminal_text(line))}"
        popups[nid] = (title, body, actions, hints)
        self._notif.Notify(
            _APP_NAME,
            dbus.UInt32(nid),
            "phone-symbolic",
            title,
            body,
            dbus.Array(actions, signature="s"),
            dbus.Dictionary(hints, signature="sv"),
            dbus.Int32(_MESSAGE_EXPIRE_MS),
            reply_handler=lambda _nid: None,
            error_handler=lambda error: log.debug(
                "could not update a message popup: %s", type(error).__name__
            ),
        )
        return True

    # ---- ANCS events (per-app notifications) ----------------------------

    def handle_ancs(self, event: AncsEvent) -> None:
        if self._policy() != ALL_NOTIFICATIONS:
            return
        # Messages already arrive through MAP. The ANCS copy is retained for
        # group metadata but never creates a second desktop popup.
        if event.app_id == MESSAGES_APP_ID:
            return
        if self._muted(event.app_id):
            # Muted from a client: no popup, but keep the missed-call mark so
            # the call-history path does not show this call after all.
            self._remember_missed_call(event)
            return
        # Title: "📱 AppName" or "📱 com.bundle.id" if no name yet
        app = event.app_name or event.app_id or "Notification"
        # Mirror the iPhone's layout: the notification's own title next to the
        # app name, then subtitle and message on separate lines.
        title = f"\U0001f4f1 {app}"
        if config.SHOW_NOTIFICATION_CONTENT:
            # Skip a title that only repeats the app name ("github" under
            # "GitHub") or is blank, so no dangling separator is left.
            headline = event.title.strip()
            if headline and headline.casefold() != app.strip().casefold():
                title = f"{title} \u00b7 {headline}"
            body_parts = [p.strip() for p in (event.subtitle, event.body) if p.strip()]
            body = "\n".join(body_parts)
        else:
            body = "New iPhone notification"
        if len(body) > _BODY_LIMIT:
            body = body[:_BODY_LIMIT - 1] + "…"
        title = escape(terminal_text(title).replace("\n", " "))
        body = escape(terminal_text(body))
        buttons = (
            self._ancs_action_buttons(event)
            if getattr(event, "has_actions", False)
            else []
        )
        app_id = event.app_id if isinstance(event.app_id, str) else ""
        # Only a user-configured rule adds a click action; without one the
        # popup stays exactly as before. The action label is fixed text.
        open_target = self._resolve_open_target(app_id)
        clickable = open_target is not None
        # With iPhone action buttons, "Open" takes the place of their no-op
        # default action; the buttons themselves stay.
        actions = ["default", "Open", *buttons[2:]] if clickable else buttons
        hints: dict[str, object] = {
            "urgency": dbus.Byte(1),
            # Plasma can retain an expired notification in history.
            # ANCS events already live in BlueFerry's own feed, so
            # explicitly bypass desktop notification persistence.
            "transient": dbus.Boolean(True),
        }
        click_id = ""
        if clickable:
            # Omarchy's shell runs this argv instead of invoking the action.
            # It carries only a random per-popup ID, never the target or the
            # bundle ID; the helper hands it back to the daemon, which applies
            # the current rule, the throttle and the one-shot tracker exactly
            # as for a live click. A restored toast's ID is unknown once the
            # popup has been closed for a few seconds or the daemon restarted,
            # so it opens nothing.
            click_id = secrets.token_urlsafe(18)
            hints["omarchy-exec-argv"] = json.dumps(click_argv(click_id))
        try:
            # No mark-read sync exists for ANCS, so use a normal finite popup
            # lifetime. The event remains available in private SQLite history.
            nid = self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(0),
                "phone-symbolic",
                title,
                body,
                dbus.Array(actions, signature="s"),
                dbus.Dictionary(hints, signature="sv"),
                dbus.Int32(_ANCS_ACTION_EXPIRE_MS if buttons else _ANCS_EXPIRE_MS),
            )
        except dbus.exceptions.DBusException as e:
            log.error("libnotify Notify (ANCS) failed: %s", e.get_dbus_name())
            return
        self._remember_missed_call(event)
        if buttons:
            self._track_ancs_actions(
                int(nid),
                int(event.notification_id),
                int(getattr(event, "action_token", 0)),
            )
        uid = getattr(event, "notification_id", None)
        if uid is not None:
            # Without its iPhone UID a popup can't be matched to a removal;
            # tracking it under a made-up 0 could close an unrelated one.
            self._track_ancs_popup(int(nid), int(uid))
        if clickable:
            if not hasattr(self, "_open_apps"):
                self._open_apps = {}
            self._open_apps[int(nid)] = app_id
            if not hasattr(self, "_click_ids"):
                self._click_ids = {}
            self._click_ids[click_id] = int(nid)
            self._prune_trackers()

    def _muted(self, app_id: object) -> bool:
        check = getattr(self, "_app_muted", None)
        if check is None or not isinstance(app_id, str) or not app_id:
            return False
        try:
            return bool(check(app_id))
        except Exception:
            log.debug("muted-app check failed; showing the popup", exc_info=True)
            return False

    def _remember_missed_call(self, event: AncsEvent) -> None:
        if getattr(event, "category", CategoryID.Other) != CategoryID.MissedCall:
            return
        # Remember when, and only keyed digests of who: lets the PBAP
        # missed-call path skip a second popup for the same call.
        self._ancs_missed_call_marks().append(_MissedCallMark(
            event.seen_at,
            # The title names the caller; the subtitle is a label such as
            # "Missed Call" or, at most, the number, so only its digits count.
            self._caller_digests(
                caller_match_keys(event.title) | caller_number_keys(event.subtitle)
            ),
        ))

    def _resolve_open_target(self, app_id: str):
        provider = getattr(self, "_open_target", None)
        if provider is None or not app_id:
            return None
        try:
            return provider(app_id)
        except Exception:
            log.debug("could not resolve a notification click rule", exc_info=True)
            return None

    def _ancs_missed_call_marks(self) -> deque[_MissedCallMark]:
        marks = getattr(self, "_ancs_missed_calls", None)
        if marks is None:
            marks = deque(maxlen=_MAX_ANCS_MISSED_CALL_MARKS)
            self._ancs_missed_calls = marks
        return marks

    def _caller_digests(self, keys: frozenset[str]) -> frozenset[bytes]:
        """Per-process keyed digests, so no caller text is kept for matching."""
        salt = getattr(self, "_caller_digest_salt", None)
        if salt is None:
            salt = secrets.token_bytes(32)
            self._caller_digest_salt = salt
        return frozenset(
            hmac.new(salt, key.encode("utf-8"), hashlib.sha256).digest()
            for key in keys
        )

    def _drop_ancs_popups_already_shown(
        self, notices: list[MissedCallNotice],
    ) -> list[MissedCallNotice]:
        """Pair PBAP notices with ANCS missed-call popups, one to one.

        First a popup for the same caller (by name or number) within the
        window, or, for a floating PBAP time, within the zone slack. Then,
        for notices still unpaired, any popup within the window, as before:
        how iOS titles a missed-call popup is not verified on hardware, and a
        popup whose title names nobody must still cover one call.
        """
        marks = self._ancs_missed_call_marks()
        if not marks or not notices:
            # Contacts-only can filter every notice away; leave the marks be.
            return notices
        newest = max(notice.occurred_at for notice in notices)
        for mark in list(marks):
            if mark.seen_at < newest - _ANCS_MISSED_CALL_ZONE_SLACK - _ANCS_MISSED_CALL_AFTER:
                marks.remove(mark)

        def in_window(notice: MissedCallNotice, mark: _MissedCallMark, slack: bool) -> bool:
            if slack:
                return abs(mark.seen_at - notice.occurred_at) <= _ANCS_MISSED_CALL_ZONE_SLACK
            return (
                notice.occurred_at - _ANCS_MISSED_CALL_BEFORE
                <= mark.seen_at
                <= notice.occurred_at + _ANCS_MISSED_CALL_AFTER
            )

        paired: set[int] = set()
        for index, notice in enumerate(notices):
            digests = self._caller_digests(notice.match_keys)
            same_caller = [
                mark for mark in marks
                if mark.callers & digests and in_window(notice, mark, notice.floating_time)
            ]
            if same_caller:
                closest = min(
                    same_caller, key=lambda mark: abs(mark.seen_at - notice.occurred_at),
                )
                marks.remove(closest)
                paired.add(index)
        for index, notice in enumerate(notices):
            if index in paired:
                continue
            for mark in list(marks):
                if in_window(notice, mark, False):
                    marks.remove(mark)
                    paired.add(index)
                    break
        return [notice for index, notice in enumerate(notices) if index not in paired]

    # ---- missed calls (PBAP call history) --------------------------------

    def handle_missed_calls(
        self,
        notices: list[MissedCallNotice],
        *,
        individual_limit: int = MAX_INDIVIDUAL_MISSED_CALL_POPUPS,
    ) -> None:
        """Announce newly missed calls; a burst collapses into one summary.

        Deliberately shown under the default ``messages`` policy, not only
        ``all``: a missed call is person-to-person communication like a
        message, and ``BLUEFERRY_CALL_HISTORY_ENABLED`` plus
        ``BLUEFERRY_MISSED_CALL_NOTIFICATIONS`` are the user's explicit
        consent. ``none`` and contacts-only still apply.
        """
        if self._policy() == NO_NOTIFICATIONS:
            return
        if self._contacts_only():
            notices = [notice for notice in notices if notice.known_contact]
        # Under "All iPhone notifications" the phone's own missed-call popup
        # may already be on screen; do not announce the same call twice.
        notices = self._drop_ancs_popups_already_shown(notices)
        if not notices:
            return
        if len(notices) > individual_limit:
            title = f"\U0001f4de {len(notices)} missed calls"
            if config.SHOW_NOTIFICATION_CONTENT:
                callers = list(dict.fromkeys(
                    notice.caller or "Unknown caller" for notice in notices
                ))
                body = ", ".join(callers)
            else:
                body = "Missed calls on your iPhone"
            self._notify_missed_call(title, body)
            return
        for notice in notices:
            if config.SHOW_NOTIFICATION_CONTENT:
                title = f"\U0001f4de {notice.caller or 'Unknown caller'}"
                when = format_message_timestamp(notice.occurred_at.isoformat())
                body = f"Missed call · {when}" if when else "Missed call"
            else:
                title = "\U0001f4de Missed call"
                body = "Missed call on your iPhone"
            self._notify_missed_call(title, body)

    def _notify_missed_call(self, title: str, body: str) -> None:
        if len(body) > _BODY_LIMIT:
            body = body[:_BODY_LIMIT - 1] + "…"
        # Caller names and numbers come from the phone: escape like SMS text.
        title = escape(terminal_text(title).replace("\n", " "))
        body = escape(terminal_text(body))
        try:
            self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(0),
                "call-missed-symbolic",
                title,
                body,
                dbus.Array([], signature="s"),
                dbus.Dictionary({
                    "urgency": dbus.Byte(1),
                    # Callers must not persist in the desktop's notification
                    # history; BlueFerry's own call list is the record.
                    "transient": dbus.Boolean(True),
                }, signature="sv"),
                dbus.Int32(_MESSAGE_EXPIRE_MS),
            )
        except dbus.exceptions.DBusException as e:
            log.error("libnotify Notify (missed call) failed: %s", e.get_dbus_name())

    def _ancs_actions_enabled(self) -> bool:
        # Labels are app-defined ("Pay CHF 50 to Bob"), so they count as
        # notification content; the provider also checks
        # BLUEFERRY_SHOW_NOTIFICATION_CONTENT.
        provider = getattr(self, "_ancs_actions_provider", None)
        try:
            enabled = bool(provider()) if provider is not None else False
        except Exception:
            log.exception("ANCS actions setting provider raised")
            return False
        return enabled and getattr(self, "_on_ancs_action", None) is not None

    def _ancs_action_buttons(self, event: AncsEvent) -> list[str]:
        """Return freedesktop action pairs for the iPhone-offered actions."""
        if not self._ancs_actions_enabled() or not getattr(
            self, "_server_actions", False
        ):
            return []
        actions: list[str] = []
        for key, label in (
            (_ANCS_POSITIVE_ACTION, getattr(event, "positive_action_label", "")),
            (_ANCS_NEGATIVE_ACTION, getattr(event, "negative_action_label", "")),
        ):
            # Action labels are plain text in the spec, but some servers
            # render them loosely; apply the same display sanitizing.
            text = terminal_text(str(label or "")).replace("\n", " ")
            text = _LABEL_MARKUP_RE.sub("", _LABEL_TAG_RE.sub("", text))
            text = " ".join(text.split())
            if text:
                actions += [key, text]
        if actions:
            # An explicit no-op default action: servers that map a click on
            # the popup body to the only action (or the first one) would
            # otherwise run "Decline" or "Delete" on a plain body click.
            actions = ["default", "", *actions]
        return actions

    def _track_ancs_actions(self, nid: int, uid: int, token: int) -> None:
        tracked = getattr(self, "_ancs_actions", None)
        if tracked is None:
            tracked = self._ancs_actions = {}
        tracked.pop(nid, None)
        tracked[nid] = (uid, token)
        while len(tracked) > MAX_ANCS_ACTION_POPUPS:
            tracked.pop(next(iter(tracked)))

    def close_ancs_notification(self, uid: int) -> None:
        """Close a popup whose iPhone notification was removed on the phone."""
        closing: set[int] = set()
        for table in (
            getattr(self, "_ancs_actions", {}),
            getattr(self, "_ancs_retries", {}),
        ):
            for nid in [nid for nid, value in table.items() if value[0] == uid]:
                table.pop(nid, None)
                closing.add(nid)
        # The removal mirror may run right after this for the same UID: it
        # must not close these popups a second time.
        popups = getattr(self, "_ancs_popups", {})
        for nid in closing:
            popups.pop(nid, None)
        for nid in sorted(closing):
            self._close_async(nid)

    def _track_ancs_popup(self, nid: int, uid: int) -> None:
        tracked = getattr(self, "_ancs_popups", None)
        if tracked is None:
            tracked = self._ancs_popups = {}
        tracked.pop(nid, None)
        tracked[nid] = uid
        while len(tracked) > MAX_ANCS_ACTION_POPUPS:
            tracked.pop(next(iter(tracked)))

    def close_removed_ancs_popup(self, uid: int) -> None:
        """Mirror a removal on the iPhone: close every popup for this UID."""
        tracked = getattr(self, "_ancs_popups", {})
        closing = {nid for nid, value in tracked.items() if value == uid}
        for table in (
            getattr(self, "_ancs_actions", {}),
            getattr(self, "_ancs_retries", {}),
        ):
            closing.update(nid for nid, value in table.items() if value[0] == uid)
        # Each popup is closed once, even if it is an action popup tracked
        # in two tables.
        for nid in closing:
            tracked.pop(nid, None)
            getattr(self, "_ancs_actions", {}).pop(nid, None)
            getattr(self, "_ancs_retries", {}).pop(nid, None)
        for nid in sorted(closing):
            self._close_async(nid)

    def forget_ancs_popups(self) -> None:
        """The ANCS UID session ended; its UIDs may name other notifications.

        The popups themselves stay until they expire: their notifications
        may still exist on the iPhone.
        """
        getattr(self, "_ancs_popups", {}).clear()

    def close_all_ancs_notifications(self) -> None:
        """Retire every action popup when the ANCS session (and UIDs) reset.

        A new session may reuse a UID, so an old button must never stay
        wired to it.
        """
        stale: list[int] = []
        for table in (
            getattr(self, "_ancs_actions", {}),
            getattr(self, "_ancs_retries", {}),
        ):
            stale += list(table)
            table.clear()
        for nid in stale:
            self._close_async(nid)

    def _close_async(self, nid: int) -> None:
        def failed(error) -> None:
            name = getattr(error, "get_dbus_name", lambda: None)()
            log.debug("CloseNotification(%d): %s", nid, name or type(error).__name__)

        try:
            self._notif.CloseNotification(
                dbus.UInt32(nid),
                reply_handler=lambda *_args: None,
                error_handler=failed,
            )
        except dbus.exceptions.DBusException as error:
            failed(error)

    def _invoke_ancs_action(self, nid: int, action: str) -> None:
        # Pop first: a popup's buttons are single-use even if the server
        # delivers ActionInvoked twice.
        if action == _ANCS_RETRY_ACTION:
            retry = getattr(self, "_ancs_retries", {}).pop(nid, None)
            if retry is None:
                return
            uid, positive, token = retry
        else:
            offer = getattr(self, "_ancs_actions", {}).pop(nid, None)
            if offer is None:
                return
            uid, token = offer
            positive = action == _ANCS_POSITIVE_ACTION
        callback = getattr(self, "_on_ancs_action", None)
        if callback is None or not self._ancs_actions_enabled():
            return

        def result(outcome: str) -> None:
            self._ancs_action_result(outcome, uid, positive, token)

        try:
            callback(uid, positive, token, result)
        except Exception:
            log.exception("ANCS action callback raised")

    def _ancs_action_result(
        self, result: str, uid: int, positive: bool, token: int
    ) -> None:
        """Tell the user when a clicked iPhone action did not go through."""
        message = _ANCS_ACTION_FEEDBACK.get(result)
        if message is None:
            return
        retryable = result in _ANCS_RETRYABLE and getattr(
            self, "_server_actions", False
        )
        actions = ["default", "", _ANCS_RETRY_ACTION, "Retry"] if retryable else []
        try:
            nid = self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(0),
                "phone-symbolic",
                "\U0001f4f1 iPhone action not completed",
                escape(message),
                dbus.Array(actions, signature="s"),
                dbus.Dictionary({
                    "urgency": dbus.Byte(1),
                    "transient": dbus.Boolean(True),
                }, signature="sv"),
                dbus.Int32(_ANCS_EXPIRE_MS),
            )
        except dbus.exceptions.DBusException as e:
            log.debug("libnotify action feedback failed: %s", e.get_dbus_name())
            return
        if retryable:
            retries = getattr(self, "_ancs_retries", None)
            if retries is None:
                retries = self._ancs_retries = {}
            retries[int(nid)] = (uid, positive, token)
            while len(retries) > MAX_ANCS_ACTION_POPUPS:
                retries.pop(next(iter(retries)))

    # ---- optional phone calls ---------------------------------------------

    def _call_maps(self) -> tuple[dict[int, str], dict[str, int]]:
        if not hasattr(self, "_call_notifications"):
            self._call_notifications = {}
            self._call_popups = {}
        return self._call_notifications, self._call_popups

    def _call_state(self) -> tuple[dict[str, _ShownCall], dict[str, float]]:
        if not hasattr(self, "_call_shown"):
            self._call_shown = {}
            self._call_starts = {}
        return self._call_shown, self._call_starts

    def handle_call(self, event: CallEvent) -> None:
        """One popup per call: ringing (Answer/Decline), then ongoing (Hang up).

        A popup the user or the server closed stays closed until the call's
        phase changes (ringing, active, held); closing never acts on the call.
        """
        record = event.call
        call_id = record.call_id
        shown, starts = self._call_state()
        if event.kind == "call_ended":
            self._forget_call(call_id)
            return
        phase = _call_phase(record.state)
        if phase is None:
            # Dialing, alerting, disconnected: nothing to show (yet).
            self._close_call_popup(call_id)
            shown.pop(call_id, None)
            return
        start = None
        if phase != _PHASE_RINGING:
            # oFono's StartTime wins; otherwise the moment it was first seen
            # active. Fixed once known, so the text never needs a timer.
            start = record.start_time or starts.get(call_id) or time.time()
            starts[call_id] = start
            _trim_oldest(starts, MAX_TRACKED_CALLS)
        # contacts_only deliberately does not apply: a call from an unknown
        # number still needs a chance to be answered, declined or hung up.
        if self._policy() == NO_NOTIFICATIONS:
            # Switched off mid-call: no popup may keep buttons for a phase
            # the call has left.
            self._close_call_popup(call_id)
            shown.pop(call_id, None)
            return
        title, body = _call_text(record, phase, start)
        previous = shown.get(call_id)
        nid = self._call_maps()[1].get(call_id)
        if previous is not None and previous.phase == phase:
            if nid is None or (previous.title, previous.body) == (title, body):
                # Closed by the user (or the server): no reappearing without a
                # real change. Or simply nothing visible changed.
                return
            replaces = nid
        elif previous is not None and previous.phase == _PHASE_RINGING and nid is not None:
            # The ringing popup is transient and critical; the ongoing one is
            # neither, so it is closed and replaced by a fresh notification.
            self._close_call_popup(call_id)
            replaces = 0
        else:
            replaces = nid or 0
        self._show_call(record, phase, title, body, replaces)

    def _show_call(
        self, record: CallRecord, phase: str, title: str, body: str, replaces: int,
    ) -> None:
        notifications, popups = self._call_maps()
        shown, _starts = self._call_state()
        has_callback = getattr(self, "_on_call_action", None) is not None
        replies = getattr(self, "_call_reply_texts", {})
        replies.pop(record.call_id, None)
        if phase == _PHASE_RINGING:
            actions = ["answer", "Answer", "decline", "Decline"] if has_callback else []
            hints = {
                "urgency": dbus.Byte(2),
                # The call itself is the record; do not keep stale
                # "incoming call" entries in the notification history.
                "transient": dbus.Boolean(True),
            }
            if has_callback:
                actions += self._reply_action(record, hints)
        else:
            actions = ["hangup", "Hang up"] if has_callback else []
            hints = {
                # Normal urgency: critical pins the banner on screen on GNOME
                # and KDE and bypasses do-not-disturb (DMS). Persistence comes
                # from the zero timeout (DMS keeps such a popup until closed)
                # and from leaving out "transient", so GNOME, KDE and DMS keep
                # it in their notification history; "resident" keeps it there
                # after the Hang up button is used (GNOME) until the call
                # really ends and BlueFerry closes it.
                "urgency": dbus.Byte(1),
                "resident": dbus.Boolean(True),
            }
        try:
            nid = int(self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(replaces),
                "call-start",
                title,
                body,
                dbus.Array(actions, signature="s"),
                dbus.Dictionary(hints, signature="sv"),
                dbus.Int32(_CALL_EXPIRE_MS),
            ))
        except dbus.exceptions.DBusException as error:
            log.error("libnotify Notify (call) failed: %s", error.get_dbus_name())
            return
        if replaces and replaces != nid:
            notifications.pop(replaces, None)
        notifications[nid] = record.call_id
        popups[record.call_id] = nid
        shown[record.call_id] = _ShownCall(phase, title, body)
        while len(shown) > MAX_TRACKED_CALLS:
            # A dropped entry takes its popup along: no button may outlive it.
            dropped = next(iter(shown))
            del shown[dropped]
            self._close_call_popup(dropped)

    def _reply_action(self, record: CallRecord, hints: dict) -> list[str]:
        """The one extra button for declining with a text, if any.

        Only for callers with a number. A server with inline replies gets
        "Reply…" (the typed text is sent); otherwise the first saved reply
        is the button. Without saved replies and inline replies: none.
        """
        provider = getattr(self, "_quick_replies", None)
        if not record.number or provider is None:
            return []
        if getattr(self, "_server_inline_reply", False):
            hints["x-kde-reply-placeholder-text"] = "Message to the caller"
            return [_INLINE_REPLY_ACTION, "Reply…"]
        try:
            saved = [text for text in provider() if isinstance(text, str) and text.strip()]
        except Exception:
            log.exception("could not read the quick replies")
            return []
        if not saved:
            return []
        text = saved[0]
        label = terminal_text(text).replace("\n", " ")
        if len(label) > _REPLY_LABEL_CHARS:
            label = label[: _REPLY_LABEL_CHARS - 1].rstrip() + "…"
        self._call_reply_texts[record.call_id] = text
        _trim_oldest(self._call_reply_texts, MAX_TRACKED_CALLS)
        return [_DECLINE_MESSAGE_ACTION, label]

    def _decline_with_message(self, call_id: str, text: str) -> None:
        callback = getattr(self, "_on_call_action", None)
        shown = getattr(self, "_call_shown", {}).get(call_id)
        if callback is None or shown is None or shown.phase != _PHASE_RINGING:
            return
        callback(call_id, _DECLINE_MESSAGE_ACTION, text)

    def _on_replied(self, nid, text) -> None:
        """A typed reply on a ringing-call or 1:1 message popup."""
        try:
            nid_i = int(nid)
        except (TypeError, ValueError):
            return
        reply = str(text).strip() if isinstance(text, str) else ""
        if not reply:
            return
        call_id = getattr(self, "_call_notifications", {}).get(nid_i)
        if call_id is not None:
            shown = getattr(self, "_call_shown", {}).get(call_id)
            if shown is None or shown.phase != _PHASE_RINGING:
                return
            if len(reply) > _MAX_INLINE_REPLY_CHARS:
                # Never cut a message silently; the call keeps ringing.
                self.handle_call_reply_failed(declined=False, too_long=True)
                return
            self._decline_with_message(call_id, reply)
            return
        targets = getattr(self, "_message_reply_targets", {})
        target = targets.pop(nid_i, None)
        callback = getattr(self, "_on_message_reply", None)
        if target is None or callback is None:
            return
        if len(reply) > _MAX_INLINE_REPLY_CHARS:
            self.handle_message_reply_failed(too_long=True)
            return
        recipient, message_path = target
        callback(recipient, reply, message_path)

    def handle_message_reply_failed(
        self, *, too_long: bool = False, unknown_outcome: bool = False,
    ) -> None:
        """A typed reply from a message popup was not sent (content-free notice)."""
        if self._policy() == NO_NOTIFICATIONS:
            return
        if too_long:
            body = (
                f"The reply is longer than {_MAX_INLINE_REPLY_CHARS} characters "
                "and was not sent."
            )
        elif unknown_outcome:
            body = "Check Messages on your iPhone before retrying."
        else:
            body = "The reply could not be sent through your iPhone."
        try:
            self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(0),
                "dialog-warning",
                "\U0001f4ac Message not sent",
                body,
                dbus.Array([], signature="s"),
                dbus.Dictionary({"urgency": dbus.Byte(1)}, signature="sv"),
                dbus.Int32(config.NOTIFICATION_TIMEOUT_MS),
            )
        except dbus.exceptions.DBusException as error:
            log.error("libnotify Notify (message reply) failed: %s", error.get_dbus_name())

    def handle_call_reply_failed(self, declined: bool = True, too_long: bool = False) -> None:
        """A reply from a ringing popup was not sent (content-free notice).

        ``declined`` tells whether the call was declined anyway; without it
        the call keeps ringing.
        """
        if self._policy() == NO_NOTIFICATIONS:
            return
        if too_long:
            body = (f"The message is longer than {_MAX_INLINE_REPLY_CHARS} characters; "
                    "the call was not declined.")
        elif declined:
            body = "The call was declined, but the message to the caller was not sent."
        else:
            body = "The message could not be sent, so the call was not declined."
        try:
            self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(0),
                "dialog-warning",
                "\U0001f4de Message not sent",
                body,
                dbus.Array([], signature="s"),
                dbus.Dictionary({"urgency": dbus.Byte(1)}, signature="sv"),
                dbus.Int32(config.NOTIFICATION_TIMEOUT_MS),
            )
        except dbus.exceptions.DBusException as error:
            log.error("libnotify Notify (call reply) failed: %s", error.get_dbus_name())

    def _close_call_popup(self, call_id: str) -> None:
        notifications, popups = self._call_maps()
        nid = popups.pop(call_id, None)
        if nid is None:
            return
        notifications.pop(nid, None)
        self._close_async(nid)

    def _forget_call(self, call_id: str) -> None:
        self._close_call_popup(call_id)
        getattr(self, "_call_reply_texts", {}).pop(call_id, None)
        shown, starts = self._call_state()
        shown.pop(call_id, None)
        starts.pop(call_id, None)

    def call_popups_reset(self) -> None:
        """The notification policy changed: under "none", retire call popups.

        Start times stay, so a popup shown after the policy is relaxed again
        still names the right start.
        """
        if self._policy() != NO_NOTIFICATIONS:
            return
        shown, _starts = self._call_state()
        for call_id in list(self._call_maps()[1]):
            self._close_call_popup(call_id)
        shown.clear()

    def close_all_call_notifications(self) -> None:
        """Retire every call popup while the notification server is still ours.

        Used at shutdown, so no Hang up button outlives the daemon.
        """
        notifications, popups = self._call_maps()
        stale = list(notifications)
        notifications.clear()
        popups.clear()
        shown, starts = self._call_state()
        shown.clear()
        starts.clear()
        getattr(self, "_call_reply_texts", {}).clear()
        for nid in stale:
            self._close_async(nid)

    def handle_phone_battery_low(self, percent: int, *, exact: bool = False) -> None:
        """One desktop warning per discharge cycle (the daemon decides when)."""
        if self._policy() == NO_NOTIFICATIONS:
            return
        level = max(0, min(100, int(percent)))
        body = (
            f"{level} % left." if exact
            else f"About {level} % left (the phone reports 20 % steps)."
        )
        try:
            self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(0),
                "battery-caution",
                "\U0001f50b iPhone battery low",
                body,
                dbus.Array([], signature="s"),
                dbus.Dictionary({"urgency": dbus.Byte(1)}, signature="sv"),
                dbus.Int32(config.NOTIFICATION_TIMEOUT_MS),
            )
        except dbus.exceptions.DBusException as error:
            log.error("libnotify Notify (battery) failed: %s", error.get_dbus_name())

    # ---- plugin popups (capability notify) --------------------------------

    def handle_plugin_notification(self, popup) -> None:
        """A verified Plugin1.Notify popup from a plugin, under the user's policy.

        Like the battery warning it shows under ``messages`` and ``all``;
        ``none`` silences it. Without SHOW_NOTIFICATION_CONTENT only the
        plugin's name appears. Text is plain: escaped for the server.
        """
        if self._policy() == NO_NOTIFICATIONS:
            return
        note = popup.note
        if config.SHOW_NOTIFICATION_CONTENT:
            title = note.title or popup.plugin_name
            body = note.body
        else:
            title = popup.plugin_name
            body = "New notification"
        if len(body) > _BODY_LIMIT:
            body = body[:_BODY_LIMIT - 1] + "…"
        title = escape(terminal_text(title).replace("\n", " "))
        body = escape(terminal_text(body))
        actions: list[str] = []
        callback = getattr(self, "_on_plugin_action", None)
        if note.has_action and callback is not None:
            # The label is plugin text too: neutral while content is hidden.
            label = _LABEL_MARKUP_RE.sub("", _LABEL_TAG_RE.sub("", note.action_label))
            if not config.SHOW_NOTIFICATION_CONTENT:
                label = "Open"
            actions = [_PLUGIN_ACTION, label or "Open"]

        def shown(nid) -> None:
            if not actions:
                return
            popups = self._plugin_popups
            popups[int(nid)] = popup
            while len(popups) > _MAX_PLUGIN_POPUPS:
                popups.pop(next(iter(popups)))

        def failed(error) -> None:
            name = getattr(error, "get_dbus_name", lambda: None)()
            log.error("libnotify Notify (plugin) failed: %s", name or type(error).__name__)

        try:
            self._notif.Notify(
                _APP_NAME,
                dbus.UInt32(0),
                note.icon or _PLUGIN_ICON,
                title,
                body,
                dbus.Array(actions, signature="s"),
                dbus.Dictionary({"urgency": dbus.Byte(1)}, signature="sv"),
                dbus.Int32(_MESSAGE_EXPIRE_MS),
                reply_handler=shown,
                error_handler=failed,
            )
        except dbus.exceptions.DBusException as error:
            failed(error)

    def _invoke_plugin_action(self, nid: int) -> None:
        # Single-use, like ANCS actions.
        popup = getattr(self, "_plugin_popups", {}).pop(nid, None)
        callback = getattr(self, "_on_plugin_action", None)
        if popup is None or callback is None:
            return
        try:
            callback(popup)
        except Exception:
            log.exception("plugin popup action callback raised")

    # ---- iPhone marks read → close our popup ----------------------------

    def _on_msg_props(self, nid: int, iface: str, changed) -> None:
        if iface != "org.bluez.obex.Message1":
            return
        # Only Read: Status says how much of the message the phone delivered,
        # and turns "complete" whenever an inbox listing includes it.
        if not bool(changed.get("Read", False)):
            return
        if nid not in self._pending:
            return  # already closed/handled
        log.info("iPhone marked message read — closing popup %d", nid)
        self._close_async(nid)
        # _on_closed will clean up the dict + signal match (reason=3)

    # ---- Linux user dismisses → mark-read on iPhone ----------------------

    def _on_activation_token(self, nid, token) -> None:
        """The notification server supplies a single-use token before the action."""
        try:
            nid_i = int(nid)
        except (TypeError, ValueError):
            return
        tracked = nid_i in self._open_messages or nid_i in getattr(self, "_open_apps", {})
        if tracked and len(str(token)) <= 4096:
            self._activation_tokens[nid_i] = str(token)

    def _on_action(self, nid, action) -> None:
        """Route a notification click to one client, starting it if necessary."""
        try:
            nid_i = int(nid)
        except (TypeError, ValueError):
            return
        if str(action) in (
            _ANCS_POSITIVE_ACTION, _ANCS_NEGATIVE_ACTION, _ANCS_RETRY_ACTION,
        ):
            self._invoke_ancs_action(nid_i, str(action))
            return
        call_id = getattr(self, "_call_notifications", {}).get(nid_i)
        if call_id is not None:
            callback = getattr(self, "_on_call_action", None)
            shown = getattr(self, "_call_shown", {}).get(call_id)
            allowed = _CALL_ACTIONS.get(shown.phase, frozenset()) if shown else frozenset()
            if str(action) == _DECLINE_MESSAGE_ACTION:
                text = getattr(self, "_call_reply_texts", {}).get(call_id)
                if text:
                    self._decline_with_message(call_id, text)
            elif str(action) in allowed and callback is not None:
                callback(call_id, str(action))
            return
        if str(action) == _PLUGIN_ACTION:
            self._invoke_plugin_action(nid_i)
            return
        if str(action) != "default":
            return
        handle = getattr(self, "_open_messages", {}).get(nid_i)
        callback = getattr(self, "_on_open_message", None)
        token = getattr(self, "_activation_tokens", {}).pop(nid_i, "")
        if handle and callback is not None:
            callback(handle, token)
            return
        self._activate_app_popup(nid_i, token)

    def open_click(self, click_id: str, token: str) -> bool:
        """A shell ran a popup's argv; treat it exactly like a live click."""
        if not isinstance(click_id, str) or len(click_id) > MAX_CLICK_ID_CHARS:
            return False
        nid = getattr(self, "_click_ids", {}).get(click_id)
        if nid is not None:
            return self._activate_app_popup(nid, token)
        # The popup is gone. Only a dismissal within the grace period still
        # counts, and it goes through the current rule and the throttle too.
        dismissed = self._live_dismissed_clicks()
        entry = dismissed.get(click_id)
        if entry is None or not self._open_app_target(entry[0], token):
            return False
        del dismissed[click_id]
        return True

    def _live_dismissed_clicks(self) -> dict[str, tuple[str, float]]:
        dismissed = getattr(self, "_dismissed_clicks", None)
        if dismissed is None:
            dismissed = self._dismissed_clicks = {}
        now = time.monotonic()
        for stale in [
            key for key, (_app_id, deadline) in dismissed.items() if now >= deadline
        ]:
            del dismissed[stale]
        return dismissed

    def _keep_dismissed_click(self, nid: int, app_id: str) -> None:
        dismissed = self._live_dismissed_clicks()
        deadline = time.monotonic() + _DISMISSED_CLICK_GRACE_S
        for click_id, value in getattr(self, "_click_ids", {}).items():
            if value == nid:
                dismissed[click_id] = (app_id, deadline)
        while len(dismissed) > MAX_NOTIFICATION_CLICK_TRACKERS:
            del dismissed[next(iter(dismissed))]

    def _activate_app_popup(self, nid: int, token: str) -> bool:
        # A click rule fires once per popup. The tracker is consumed only
        # when a launch was requested, so a throttled click leaves the popup
        # clickable instead of dead.
        open_apps = getattr(self, "_open_apps", {})
        app_id = open_apps.get(nid)
        if not app_id or not self._open_app_target(app_id, token):
            return False
        open_apps.pop(nid, None)
        self._forget_click_id(nid)
        return True

    def _forget_click_id(self, nid: int) -> None:
        click_ids = getattr(self, "_click_ids", {})
        for click_id in [key for key, value in click_ids.items() if value == nid]:
            del click_ids[click_id]

    def _open_app_target(self, app_id: str, token: str) -> bool:
        """Open the rule configured for this app; never the notification text."""
        target = self._resolve_open_target(app_id)
        callback = getattr(self, "_on_open_target", None)
        if target is None or callback is None:
            return False
        # A misbehaving notification server must not turn repeated action
        # signals into a stream of launches of the same target. Different
        # targets are independent, so two mapped popups clicked in quick
        # succession both open.
        now = time.monotonic()
        recent = getattr(self, "_recent_open_targets", None)
        if recent is None:
            recent = self._recent_open_targets = {}
        for stale in [
            key for key, opened in recent.items()
            if now - opened >= _OPEN_TARGET_INTERVAL_S
        ]:
            del recent[stale]
        if target in recent:
            log.info("ignoring a repeated notification click")
            return False
        recent[target] = now
        callback(target, token)
        return True

    def _on_closed(self, nid, reason) -> None:
        try:
            nid_i = int(nid)
            reason_i = int(reason)
        except (TypeError, ValueError):
            return

        getattr(self, "_open_messages", {}).pop(nid_i, None)
        getattr(self, "_message_popups", {}).pop(nid_i, None)
        getattr(self, "_message_reply_targets", {}).pop(nid_i, None)
        app_id = getattr(self, "_open_apps", {}).pop(nid_i, None)
        if app_id and reason_i == _REASON_DISMISSED:
            # A shell that runs the popup's argv dismisses the popup first.
            self._keep_dismissed_click(nid_i, app_id)
        self._forget_click_id(nid_i)
        getattr(self, "_activation_tokens", {}).pop(nid_i, None)
        # Closing an ANCS popup, for any reason, never runs an iPhone action.
        getattr(self, "_ancs_actions", {}).pop(nid_i, None)
        getattr(self, "_ancs_retries", {}).pop(nid_i, None)
        getattr(self, "_ancs_popups", {}).pop(nid_i, None)
        # Closing a call popup, for any reason, never answers or hangs up the
        # call. What it showed is kept, so it does not pop up again until
        # the call's phase changes.
        call_id = getattr(self, "_call_notifications", {}).pop(nid_i, None)
        popups = getattr(self, "_call_popups", {})
        if call_id is not None and popups.get(call_id) == nid_i:
            del popups[call_id]
        # Nor does closing a plugin popup run the plugin's action.
        getattr(self, "_plugin_popups", {}).pop(nid_i, None)
        message_path = self._pending.pop(nid_i, None)

        # Always remove the per-message subscription, no matter the reason
        sub = self._msg_subs.pop(nid_i, None)
        if sub is not None:
            try:
                sub.remove()
            except Exception:
                log.debug("could not remove message read-state watch", exc_info=True)

        if message_path is None:
            return

        # Only propagate read-state to iPhone when the human actively
        # dismissed (reason=2). Don't loop on programmatic close (reason=3,
        # which is fired when we closed it ourselves because iPhone already
        # marked it read).
        if reason_i != _REASON_DISMISSED:
            return
        if not config.MARK_READ_ON_DISMISS:
            return
        try:
            self._defer_mark_read(message_path)
        except Exception as error:
            log.debug("could not defer mark-read for %s: %s", message_path, error)
