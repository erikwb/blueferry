"""Private stdin bridge from Quickshell to the session D-Bus service.

Quickshell does not provide a generic D-Bus QML type.  Keeping one helper
alive lets the shell use BlueFerry's authenticated D-Bus API without placing
message content, destinations, or contact queries in child-process argv.
"""
from __future__ import annotations

import base64
import json
import queue
import re
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any, TextIO

from blueferry import (
    call_audio_view,
    contacts_view,
    doctor_report,
    features_view,
    media_volume_view,
    notification_apps_view,
    notification_pin_view,
    phone_link_view,
    phone_overview,
    quick_reply_view,
    search_view,
    usb_charging_view,
)
from blueferry.backend_lifecycle import restart_backend
from blueferry.bus import get_session_bus
from blueferry.client import (
    BackendClient,
    BackendError,
    ContactNotFoundError,
    TetherUnsupportedError,
)
from blueferry.client_activation import record_client_use
from blueferry.config import FEATURE_SWITCHES
from blueferry.contact_photos import image_type, valid_photo
from blueferry.i18n import _
from blueferry.models import CallsSnapshot
from blueferry.phone_audio_view import phone_audio
from blueferry.plugin_card_watch import CardChangeWatcher
from blueferry.plugin_surfaces import glance_summary
from blueferry.plugin_surfaces_model import PluginSurfacesModel
from blueferry.protocol import BUS_NAME, EVENTS_IFACE, OBJECT_PATH, TETHER_IFACE
from blueferry.reconnect_view import ManualReconnect, reconnect_view
from blueferry.service_manager import bluetooth_restart_command
from blueferry.tether_status import TetherStatus

MAX_REQUEST_CHARS = 1_048_576
MAX_PENDING_REQUESTS = 32
REQUEST_WORKERS = 4
# The panel's notification list is compact; the other clients keep 100.
NOTIFICATION_LIMIT = 30
# Contact cards per page and search hits per group in the compact panel.
CONTACT_PAGE = 50
SEARCH_LIMIT = 10
_FEATURE_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_FEATURE_VARIABLES = {name: variable for name, variable, _default in FEATURE_SWITCHES}


# Transport buttons plus one AMS volume step each way (media_volume_view).
_MEDIA_COMMANDS = frozenset((
    *phone_overview.MEDIA_BUTTONS,
    media_volume_view.VOLUME_UP,
    media_volume_view.VOLUME_DOWN,
))
_ROW_KEYS = ("app", "time", "summary", "body")


_TETHER_METHODS = frozenset({
    "tether_state", "tether_connect", "tether_disconnect", "tether_configure",
})


class RequestError(ValueError):
    """The local QML client sent a malformed bridge request."""


def _mapping(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise RequestError("args must be an object")
    return value


def _text(args: Mapping[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str):
        raise RequestError(f"{name} must be a string")
    return value


def _texts(args: Mapping[str, Any], name: str) -> list[str]:
    value = args.get(name)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RequestError(f"{name} must be a string array")
    return value


def _tether_payload(status: TetherStatus) -> dict[str, object]:
    """The decoded tether state plus the shared wording, for the QML side."""
    return {
        **asdict(status),
        "available": True,
        "active": status.active,
        "summary": status.summary(),
    }


def _index(args: Mapping[str, Any], name: str) -> int:
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise RequestError(f"{name} must be an integer")
    return value


def _dbus_error(error: BackendError) -> tuple[str, str]:
    """The D-Bus error name and message behind a ``BackendError``.

    ``BackendClient`` raises it ``from`` the ``DBusException``; the shared
    pin wording tells the daemon's cases apart by name and message.
    """
    cause = error.__cause__
    get_name = getattr(cause, "get_dbus_name", None)
    get_message = getattr(cause, "get_dbus_message", None)
    name = str(get_name() or "") if callable(get_name) else ""
    message = str(get_message() or "") if callable(get_message) else ""
    return name, message or str(error)


def _boolean(args: Mapping[str, Any], name: str) -> bool:
    value = args.get(name)
    if not isinstance(value, bool):
        raise RequestError(f"{name} must be a boolean")
    return value


def features_reply(state: dict[str, Any]) -> dict[str, Any]:
    """``features_view.view`` with the switches as a list of rows.

    Like the thread list, the rows are a plain array; shell.qml's
    ``plainValue`` turns it back into a JavaScript array under Qt 6.12
    (#213). Each row carries the switch ``name`` and ``variable``; the shell words
    the label itself (it loads no translation catalog) and shows the shared
    ``note``, e.g. the ``local.env`` variable an older daemon needs.
    """
    view = features_view.view(state)
    switches = view["switches"]
    items = state.get("items") or {}
    rows = []
    for name, row in switches.items():
        info = items.get(name)
        variable = info.get("variable") if isinstance(info, dict) else None
        rows.append({
            "name": name,
            "variable": str(variable or _FEATURE_VARIABLES.get(name, "")),
            **row,
        })
    return {
        "loaded": view["loaded"] is True,
        "available": view["available"] is True,
        "error": str(view["error"] or ""),
        "notice": str(view["notice"] or ""),
        "restart_pending": view["restart_pending"] is True,
        "restart_notice": str(view["restart_notice"]),
        "switches": rows,
    }


def notifications_reply(
    snapshot: object,
    opt_in_hint: str,
    error: str = "",
    muted: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The Notifications list as the panel shows it.

    ``snapshot`` is ``ListNotifications``; the placeholder and the content
    notice come from ``phone_link_view.notifications_view`` like in the
    other clients. Rows are plain text taken verbatim from the iPhone plus
    the shared pin fields (``notification_pin_view.pin_row_extras``) and
    ``muted`` for apps in ``muted`` (``notification_apps_view.muted_ids``);
    ``dimmed`` greys removed and muted rows. ``pin_limit_text`` is set while
    no further row can be pinned.
    """
    value = snapshot if isinstance(snapshot, Mapping) else {}
    info = {
        "enabled": value.get("enabled") is True,
        "content": value.get("content") is True,
        "error": error,
    }
    raw = value.get("notifications")
    records = [
        record for record in (raw if isinstance(raw, list) else [])
        if isinstance(record, Mapping)
    ][:NOTIFICATION_LIMIT]
    if error or opt_in_hint:
        records = []
    rows = []
    for record in records:
        # One record at a time: the pin fields always belong to the row built
        # from the same record, even when the shared presenter skips one.
        shown = phone_link_view.notification_rows([record], content=info["content"] is True)
        if not shown:
            continue
        row = shown[0]
        extras = notification_pin_view.pin_row_extras(record)
        is_muted = record.get("app_id") in muted
        rows.append({
            **{key: row[key] for key in _ROW_KEYS},
            **extras,
            "muted": is_muted,
            "dimmed": extras["removed"] is True or is_muted,
        })
    view = phone_link_view.notifications_view(info, opt_in_hint)
    limit_reached = bool(records) and notification_pin_view.pin_limit_reached(value)
    return {
        "off": bool(opt_in_hint),
        "failed": bool(error) and not opt_in_hint,
        "title": view["title"],
        "explanation": view["explanation"],
        "content_hint": view["contentHint"],
        "pin_limit_reached": limit_reached,
        "pin_limit_text": (
            notification_pin_view.pin_limit_text(value.get("pins_max")) if limit_reached else ""
        ),
        "rows": rows,
    }


def notification_apps_reply(
    payload: object, *, supported: bool = True, saved: bool = False, error: str = "",
) -> dict[str, Any]:
    """``notification_apps_view.list_view`` for the Settings page.

    ``supported`` is False for a daemon without muting (the page hides the
    section); ``saved`` and ``error`` answer ``toggle_notification_app``.
    """
    return {
        **notification_apps_view.list_view(payload if supported else {}),
        "supported": supported,
        "saved": saved,
        "error": error,
    }


def contact_cards_reply(payload: object) -> dict[str, Any]:
    """``contacts_view.list_view`` for the panel's contact search.

    Rows carry ``id``, ``title``, ``subtitle`` and ``initials``;
    ``offset`` is the page's start (0 replaces the list, more appends) and
    ``next_offset`` asks for the following page. The panel shows no card
    photos, so ``has_photo`` is always False: no photo hint reaches it,
    whatever the contact-photo option.
    """
    view = contacts_view.list_view(payload)
    return {
        **view,
        "rows": [{**row, "has_photo": False} for row in view["rows"]],
        "offset": contacts_view.normalize_page(payload)["offset"],
    }


def contact_card_reply(document: object) -> dict[str, Any]:
    """One card for the panel: header plus a flat list of detail rows.

    Each row is a ``contacts_view.detail_sections`` row with its section
    (``section``, ``section_title``) and the two actions the panel offers:
    ``can_call`` (a dialable number) and ``can_message``. ``found`` is
    False and ``message`` the shared stale text when the id no longer
    resolves.
    """
    view = contacts_view.card_view(document)
    rows = []
    for section in view["sections"]:
        for row in section["rows"]:
            target = str(row["target"])
            actions = row["actions"]
            rows.append({
                "section": section["id"],
                "section_title": section["title"],
                "label": row["label"],
                "value": row["value"],
                "target": target,
                "can_call": contacts_view.ACTION_DIAL in actions
                and bool(phone_link_view.dialable(target)),
                "can_message": contacts_view.ACTION_MESSAGE in actions,
            })
    return {
        "found": True,
        "message": "",
        "title": view["title"],
        "subtitle": view["subtitle"],
        "initials": view["initials"],
        "rows": rows,
    }


def stale_card_reply() -> dict[str, Any]:
    return {
        "found": False, "message": contacts_view.stale_text(),
        "title": "", "subtitle": "", "initials": "", "rows": [],
    }


def search_reply(payload: object) -> dict[str, Any]:
    """``search_view`` for the panel as one flat list without nested arrays.

    Each row has its section (``section``, ``section_title`` and
    ``section_more``, the shared "N more matches" text), the shared
    ``title``, ``subtitle``, ``time``, the message snippet split around the
    match (``snippet_before``, ``snippet_match``, ``snippet_after``) and
    the target flattened to ``kind``, ``thread_key``, ``handle``,
    ``contact_id`` and, for calls, the caller's ``number`` so the panel can
    call back or write without a recent-calls list.
    """
    normalized = search_view.normalize(payload)
    numbers = {
        str(item.get("id")): str(item.get("address") or "")
        for item in normalized["calls"]["results"]
        if isinstance(item.get("id"), str)
    }
    more = {section["id"]: section["more"] for section in search_view.sections(payload)}
    rows = []
    for row in search_view.flat_rows(payload):
        target = row["target"]
        snippet = str(row["snippet"])
        highlight = row["highlight"]
        start, length = highlight if highlight else (len(snippet), 0)
        rows.append({
            "section": row["section"],
            "section_title": row["section_title"],
            "section_more": more.get(row["section"], ""),
            "title": row["title"],
            "subtitle": row["subtitle"],
            "time": row["time"],
            "snippet_before": snippet[:start],
            "snippet_match": snippet[start:start + length],
            "snippet_after": snippet[start + length:],
            "kind": str(target.get("kind") or ""),
            "thread_key": str(target.get("thread_key") or ""),
            "handle": str(target.get("handle") or ""),
            "contact_id": str(target.get("contact_id") or ""),
            "number": numbers.get(str(target.get("call_id") or ""), ""),
        })
    return {
        "query": normalized["query"],
        "count": len(rows),
        "hint": search_view.hint(payload),
        "limit_text": search_view.limit_text(payload, SEARCH_LIMIT),
        "rows": rows,
    }


def search_busy_reply(query: str) -> dict[str, Any]:
    """The daemon's search queue is full (``NotReady``): the panel tries the
    same query again after the typing delay and shows ``error`` once it
    gives up."""
    return {
        "query": query, "busy": True, "error": search_view.search_busy_text(),
        "count": 0, "hint": "", "limit_text": "", "rows": [],
    }


def now_playing_view(snapshot: object) -> dict[str, Any]:
    """Reduce GetNowPlaying for the shell without arrays or translated text.

    The buttons are separate booleans, so nothing depends on how a Qt version
    hands arrays to QML, and the shell, which loads no translation catalog,
    words the placeholders itself. Track text stays verbatim.
    """
    view = phone_overview.now_playing(snapshot)

    def part(key: str) -> Mapping[str, Any]:
        value = snapshot.get(key) if view.visible and isinstance(snapshot, Mapping) else None
        return value if isinstance(value, Mapping) else {}

    track, player = part("track"), part("player")
    title = str(track.get("title") or "")
    artist = str(track.get("artist") or "")
    # AMS availability means the service is connected, not that a player has
    # a track. Reconnects can report an empty, paused Music player with only
    # volume controls. Keep the compact strip hidden until there is content
    # to identify or active playback to control; named paused tracks stay.
    visible = view.visible and bool(view.playing or title.strip() or artist.strip())
    return {
        "visible": visible,
        "playing": visible and view.playing,
        "title": title if visible else "",
        "artist": artist if visible else "",
        "idle": visible and not title and not artist and not player.get("state"),
        **{name: visible and name in view.commands for name in phone_overview.MEDIA_BUTTONS},
        # The shared volume buttons, shown inside the strip only.
        "volume": _volume_controls(snapshot, visible),
        "cover": _cover_url(snapshot, visible),
    }


def _cover_url(snapshot: object, visible: bool) -> str:
    """The track's cover (AVRCP cover art) as a ``file://`` URL, or "".

    The daemon names an owner-only JPEG below its cache directory; a new
    image always gets a new path, so the shell's ``Image`` never shows a
    stale file. Only an absolute path is passed on, encoded as a URL so
    spaces or ``#`` in the cache path cannot change what QML loads.
    """
    cover = snapshot.get("cover") if visible and isinstance(snapshot, Mapping) else None
    if isinstance(cover, str) and cover.startswith("/") and "\0" not in cover:
        return Path(cover).as_uri()
    return ""


def _volume_controls(snapshot: object, visible: bool) -> dict[str, Any]:
    controls = media_volume_view.volume_controls(snapshot)
    if visible and controls["visible"] is True:
        return controls
    return {
        **controls, "visible": False, "up_enabled": False, "down_enabled": False,
        "level": None, "level_text": "", "up_tooltip": "", "down_tooltip": "",
    }


def calls_reply(
    snapshot: CallsSnapshot | None, now: float, devices: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The running calls as the panel's call card shows them.

    The wording comes from ``phone_link_view.call_card`` like in the other
    clients, so the duration (``subtitle``) is formatted here and the shell
    only asks again once a second while ``ticking``. Rows are a plain array
    (see ``features_reply``). ``audio_hint`` is the shared call audio line,
    empty without one. ``audio`` is ``call_audio_view.call_view`` for the
    running call (speaker and microphone in use, the per-call choices from
    ``devices`` and the mute button); ``supported`` is False without a call
    or on daemons without the ListCalls ``audio`` part. Caller names,
    numbers and device names stay in this local reply.
    """
    rows: list[dict[str, Any]] = []
    for call in snapshot.calls if snapshot is not None else ():
        card = phone_link_view.call_card(call.to_dict(), now)
        rows.append({
            "call_id": call.call_id,
            "title": str(card["title"]),
            "subtitle": str(card["subtitle"]),
            "ringing": card["ringing"] is True,
            "active": card["active"] is True,
            "answer": str(card["answer"]),
            "hangup": str(card["hangup"]),
        })
    audio = snapshot.audio if snapshot is not None and rows else None
    view = call_audio_view.call_view(audio, devices if audio is not None else None)
    return {
        "visible": bool(rows),
        "ticking": any(row["active"] for row in rows),
        "calls": rows,
        "audio_hint": str(view["hint"]),
        "audio": view,
    }


class _InlineRunner:
    """The shared client models' ``TaskRunner`` inside a request worker.

    Bridge requests already run on worker threads, off the shell, so a
    model's step runs right away on the worker that asked for it.
    """

    def submit(
        self,
        operation: Callable[[], Any],
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_finished: Callable[[], None] | None = None,
    ) -> None:
        try:
            value = operation()
        except Exception as error:  # every failure goes to on_error
            if on_error is not None:
                on_error(str(error))
        else:
            if on_done is not None:
                on_done(value)
        if on_finished is not None:
            on_finished()


class _NoTimer:
    """The shell asks again itself (after an action, on plugin-cards-changed)."""

    active = False

    def __init__(self, _callback: Callable[[], None]) -> None:
        pass

    def start(self, _delay_ms: int) -> None:
        pass

    def stop(self) -> None:
        pass


def plugin_cards_reply(state: Mapping[str, Any]) -> dict[str, Any]:
    """The panel's plugin cards from the shared model's state.

    Only the panel's simple buttons: an action that sends files
    (``sendTo``) needs a file picker the panel does not have, so it is left
    out and ``sendHidden`` says so. Labels are the raw plugin text for the
    panel's plain-text buttons; nothing else of a card is passed.
    ``glanceSummary`` is the plugins' glances (ApiVersion 1.7) as one plain
    line for the header, which shows no icons.
    """
    cards = []
    hidden = False
    for card in state.get("cards") or []:
        items = []
        for item in card.get("items") or []:
            actions = []
            for action in item.get("actions") or []:
                if action.get("sendTo"):
                    hidden = True
                    continue
                actions.append({"id": action["id"], "label": action.get("labelPlain") or "",
                                "primary": action.get("primary") is True})
            items.append({"id": item["id"], "title": item.get("title") or "",
                          "subtitle": item.get("subtitle") or "", "actions": actions})
        cards.append({"pluginId": card.get("pluginId") or "", "name": card.get("name") or "",
                      "ok": card.get("ok") is True, "hint": card.get("hint") or "",
                      "items": items})
    return {
        "loaded": state.get("loaded") is True,
        "cards": cards,
        "message": str(state.get("message") or ""),
        "messageOk": state.get("messageOk") is not False,
        "sendHidden": hidden,
        "glanceSummary": glance_summary(state.get("glances") or []),
        "sendHint": _("Buttons that send files are in the other BlueFerry clients and "
                      "blueferry send.") if hidden else "",
    }


class QuickshellBridge:
    """Decode local requests and dispatch them through ``BackendClient``."""

    def __init__(
        self,
        client: BackendClient,
        output: TextIO = sys.stdout,
        *,
        desktop_client: bool = False,
        surfaces: Callable[..., PluginSurfacesModel] = PluginSurfacesModel,
        open_uri: Callable[[str], None] | None = None,
    ) -> None:
        self.client = client
        self.output = output
        self._output_lock = threading.Lock()
        self.desktop_client = desktop_client
        # Host fact, not daemon state: the command that restarts BlueZ on this
        # init system, or "" when unknown. It cannot change while running.
        self.bluetooth_restart_command = bluetooth_restart_command() or ""
        # The notice after "Reconnect", shared with Qt and GTK; it lasts
        # until a status shows the outcome. Workers run in parallel.
        self._manual_reconnect = ManualReconnect()
        # This bridge's diagnostics children, stopped when the shell exits.
        self.doctor = doctor_report.DoctorRunner()
        self._reconnect_lock = threading.Lock()
        # SetCallQuickReplies replaces the whole list and has no version,
        # so the workers edit it one at a time: each read-modify-write
        # reads GetStatus right before it writes.
        self._quick_replies_lock = threading.Lock()
        # The last ListCalls, so the once-a-second duration needs no D-Bus
        # call; read again on CallsChanged and after each call action.
        self._calls_lock = threading.Lock()
        self._calls_generation = 0
        self._calls_revision = 0
        self._calls_snapshot: CallsSnapshot | None = None
        self._call_audio_devices: dict[str, Any] | None = None
        self._clock: Callable[[], float] = time.time
        # SetNotificationAppMuted takes an app ID, the panel sends a row
        # index: each toggle rereads the list right before it writes, one
        # worker at a time, so a reordered list cannot hit the wrong app.
        self._notification_apps_lock = threading.Lock()
        # Muted bundle IDs that dim list rows: read once, then reused for
        # every list refresh until NotificationAppsChanged drops them. The
        # generation keeps a read that raced a change from being cached.
        self._muted_lock = threading.Lock()
        self._muted_cache: frozenset[str] | None = None
        self._muted_generation = 0
        # Plugin cards: the shared model, one request at a time. It names
        # the card plugins to watch for CardChanged after each load;
        # ``watch_cards`` (set by main) subscribes on the GLib thread.
        self._surfaces_lock = threading.Lock()
        self._surfaces_factory = surfaces
        self._surfaces: PluginSurfacesModel | None = None
        self._open_uri = open_uri
        self.watch_cards: Callable[[list[str]], None] = lambda _names: None

    def host_info(self) -> dict[str, str]:
        """Return daemon-independent facts sent to the shell at startup."""
        return {"bluetooth_restart_command": self.bluetooth_restart_command}

    def _reconnect_view(self, status: Mapping[str, Any]) -> dict[str, Any]:
        """Manual reconnect row: shared texts, the outcome of a pressed button."""
        view = reconnect_view(status)
        with self._reconnect_lock:
            error = self._manual_reconnect.follow(status)
            hint = self._manual_reconnect.hint(view)
        return {
            "available": view.available,
            # Qt and GTK hide the button while bluetoothd does not answer.
            "offered": view.offered and status.get("bluez_unresponsive") is not True,
            "attention": view.attention,
            "hint": hint,
            "error": error,
        }

    def _features(self) -> dict[str, Any]:
        try:
            value = self.client.features()
        except BackendError as error:
            # Older daemons: every switch names its local.env variable.
            return features_view.unavailable(features_view.initial(), str(error))
        return features_view.loaded(features_view.initial(), value)

    def _notifications(self) -> dict[str, Any]:
        # Every daemon failure comes back as the list's translated
        # placeholder; the shell words none of it itself.
        try:
            status = self.client.status().to_dict()
        except BackendError as error:
            return notifications_reply({}, "", str(error) or _("Notifications are unavailable"))
        hint = phone_link_view.feature_hints(status).get("notifications", "")
        if hint:
            # Switched off: nothing private to read.
            return notifications_reply({}, hint)
        try:
            snapshot = self.client.notifications(NOTIFICATION_LIMIT)
        except BackendError as error:
            return notifications_reply({}, "", str(error) or _("Notifications are unavailable"))
        return notifications_reply(snapshot, "", muted=self._muted_apps(status))

    def _muted_apps(self, status: Mapping[str, Any]) -> frozenset[str]:
        """Muted bundle IDs to dim list rows; none when they cannot be read.

        The cached set is reused until :meth:`notification_apps_changed`;
        a failed read is not cached, so the next refresh tries again.
        """
        if not notification_apps_view.supported(status):
            self.notification_apps_changed()
            return frozenset()
        with self._muted_lock:
            if self._muted_cache is not None:
                return self._muted_cache
            generation = self._muted_generation
        try:
            payload = self.client.notification_apps()
        except BackendError:
            return frozenset()
        return self._remember_muted(payload, generation)

    def _remember_muted(self, payload: object, generation: int) -> frozenset[str]:
        muted = notification_apps_view.muted_ids(payload)
        with self._muted_lock:
            if generation == self._muted_generation:
                self._muted_cache = muted
        return muted

    def notification_apps_changed(self) -> None:
        """Forget the cached muted apps; the next list refresh rereads them."""
        with self._muted_lock:
            self._muted_generation += 1
            self._muted_cache = None

    def _set_notification_pinned(self, key: str, pinned: bool) -> dict[str, Any]:
        """Pin or unpin one list row; a refusal comes back in shared wording."""
        try:
            state = self.client.set_notification_pinned(key, pinned)
        except BackendError as error:
            name, message = _dbus_error(error)
            text = notification_pin_view.pin_error_text(name, message)
            return {"saved": False, "pinned": not pinned, "error": text}
        return {"saved": True, "pinned": state is True, "error": ""}

    def _notification_apps(self) -> dict[str, Any]:
        try:
            status = self.client.status().to_dict()
        except BackendError as error:
            return notification_apps_reply(
                {}, error=str(error) or _("Could not read the muted apps.")
            )
        if not notification_apps_view.supported(status):
            # An older daemon without muting: the page hides the section.
            return notification_apps_reply({}, supported=False)
        with self._muted_lock:
            generation = self._muted_generation
        try:
            payload = self.client.notification_apps()
        except BackendError as error:
            return notification_apps_reply(
                {}, error=str(error) or _("Could not read the muted apps.")
            )
        self._remember_muted(payload, generation)
        return notification_apps_reply(payload)

    def _toggle_notification_app(self, index: int, app_id: str) -> dict[str, Any]:
        """Mute or unmute row ``index`` of the list the page shows.

        ``app_id`` is that row's ID: when the reread list has another app at
        ``index`` (one appeared or was forgotten meanwhile), nothing is
        written and the page gets the current list to try again.
        """
        with self._notification_apps_lock:
            try:
                payload = notification_apps_view.normalize(self.client.notification_apps())
            except BackendError as error:
                return notification_apps_reply(
                    {}, error=notification_apps_view.change_failed_text(error)
                )
            rows = notification_apps_view.app_rows(payload)
            if not 0 <= index < len(rows) or rows[index]["app_id"] != app_id:
                return notification_apps_reply(payload, error=_(
                    "The app list changed meanwhile; check it and try again."
                ))
            target = notification_apps_view.toggle_at(payload, index)
            if target is None:
                return notification_apps_reply(
                    payload, error=notification_apps_view.change_failed_text("")
                )
            try:
                muted = self.client.set_notification_app_muted(*target)
            except BackendError as error:
                # Refused, e.g. with Configuration while settings.json can't
                # be read: reread so the rows show whether muting is still
                # available, and keep the list read before the write if not.
                try:
                    payload = notification_apps_view.normalize(self.client.notification_apps())
                except BackendError:
                    pass
                return notification_apps_reply(
                    payload, error=notification_apps_view.change_failed_text(error)
                )
            # The list rows dim from a fresh read, not from this guess.
            self.notification_apps_changed()
            for app in payload["apps"]:
                if app["app_id"] == target[0]:
                    app["muted"] = muted is True
            return notification_apps_reply(payload, saved=True)

    def _current_quick_replies(self) -> list[str]:
        status = self.client.status().to_dict()
        if not quick_reply_view.supported(status):
            raise RequestError("saved replies are not available")
        return quick_reply_view.replies(status)

    def _saved_quick_replies(self, replies: list[str]) -> dict[str, Any]:
        saved = self.client.set_call_quick_replies(replies).get(quick_reply_view.STATUS_KEY)
        view = quick_reply_view.settings_view(
            {quick_reply_view.STATUS_KEY: saved if isinstance(saved, list) else replies}
        )
        return {"saved": True, "error": "", **view}

    def _save_quick_reply(self, text: str, index: int) -> dict[str, Any]:
        """Add (``index`` -1) or replace a reply after the shared checks.

        A text the presenter rejects is not sent; the reply carries the
        reason in the user's language next to the unchanged list, and
        ``saved`` tells the page whether to close its editor.
        """
        with self._quick_replies_lock:
            return self._save_quick_reply_locked(text, index)

    def _save_quick_reply_locked(self, text: str, index: int) -> dict[str, Any]:
        current = self._current_quick_replies()
        if index < -1 or index >= len(current):
            raise RequestError("index is out of range")
        editing = None if index == -1 else index
        error = quick_reply_view.reply_error(text, current, editing=editing)
        if error:
            view = quick_reply_view.settings_view({quick_reply_view.STATUS_KEY: current})
            return {"saved": False, "error": error, **view}
        if editing is None:
            return self._saved_quick_replies(quick_reply_view.with_added(current, text))
        return self._saved_quick_replies(quick_reply_view.with_replaced(current, editing, text))

    def _remove_quick_reply(self, index: int) -> dict[str, Any]:
        with self._quick_replies_lock:
            current = self._current_quick_replies()
            if not 0 <= index < len(current):
                raise RequestError("index is out of range")
            return self._saved_quick_replies(quick_reply_view.with_removed(current, index))

    def _refresh_calls(self) -> dict[str, Any]:
        # Actions and CallsChanged can read on different workers. Only the
        # newest read may publish, without holding the lock across D-Bus.
        with self._calls_lock:
            self._calls_generation += 1
            generation = self._calls_generation
        try:
            snapshot: CallsSnapshot | None = self.client.calls()
        except BackendError:
            # Calls off, oFono missing or an older daemon: no card. The
            # settings page explains why calls are unavailable.
            snapshot = None
        # The per-call speaker and microphone choices: read with each
        # ListCalls while a call has its audio part, never without a call.
        devices = (
            self._read_call_audio_devices()
            if snapshot is not None and snapshot.calls and snapshot.audio is not None
            else None
        )
        with self._calls_lock:
            if generation == self._calls_generation:
                self._calls_snapshot = snapshot
                self._call_audio_devices = devices
        return self._call_cards()

    def _read_call_audio_devices(self) -> dict[str, Any] | None:
        try:
            return self.client.call_audio_devices()
        except BackendError:
            # PipeWire unreadable: "Same as system" is always offered.
            return None

    def _call_cards(self) -> dict[str, Any]:
        with self._calls_lock:
            snapshot = self._calls_snapshot
            devices = self._call_audio_devices
            # A tick can also finish formatting after a newer reply was sent.
            self._calls_revision += 1
            revision = self._calls_revision
        return {"revision": revision, **calls_reply(snapshot, self._clock(), devices)}

    def _reload_call_audio_devices(self) -> dict[str, Any]:
        """The picker opened: reread the devices (hot-plug), not the calls."""
        with self._calls_lock:
            snapshot = self._calls_snapshot
        if snapshot is not None and snapshot.calls and snapshot.audio is not None:
            devices = self._read_call_audio_devices()
            with self._calls_lock:
                if self._calls_snapshot is snapshot:
                    self._call_audio_devices = devices
        return self._call_cards()

    def _call_action(self, action: Callable[[], object]) -> dict[str, Any]:
        """Run a call action, then reread the calls for the daemon's state."""
        try:
            action()
        finally:
            # Also after a failure: the call may already be gone.
            reply = self._refresh_calls()
        return reply

    def _plugin_surfaces(self) -> PluginSurfacesModel:
        if self._surfaces is None:
            self._surfaces = self._surfaces_factory(
                runner=_InlineRunner(), timer=_NoTimer, opener=self._open_plugin_uri,
                watch=lambda names: self.watch_cards(list(names)),
            )
        return self._surfaces

    def _open_plugin_uri(self, uri: str) -> None:
        """Only what the model hands over after its plugin re-check."""
        if self._open_uri is not None:
            self._open_uri(uri)
            return
        from blueferry import desktop_open

        desktop_open.open_uri(uri)

    def _plugin_cards(self) -> dict[str, Any]:
        with self._surfaces_lock:
            model = self._plugin_surfaces()
            # An action's answer belongs to the action reply; an ordinary
            # read must not resurface one the panel has since forgotten.
            model.clear_message()
            model.reload()
            return plugin_cards_reply(model.state())

    def _plugin_action(self, plugin_id: str, item_id: str, action_id: str) -> dict[str, Any]:
        with self._surfaces_lock:
            model = self._plugin_surfaces()
            model.clear_message()
            model.invoke(plugin_id, item_id, action_id)
            model.reload()  # an action usually changes the card
            return plugin_cards_reply(model.state())

    def emit(self, payload: Mapping[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._output_lock:
            self.output.write(line)
            self.output.write("\n")
            self.output.flush()

    def emit_event(self, name: str, data: object = None) -> None:
        self.emit({"event": name, "data": data})

    def activation_requested(self, handle: str, _token: str) -> None:
        """Show the shell, opening ``handle`` unless it is empty.

        The activation token stays unused: the window lives in the qs
        process, and QML cannot hand Qt Wayland a token (it only reads
        XDG_ACTIVATION_TOKEN from its own environment).
        """
        self.emit_event("open-message", handle)

    def dispatch(self, method: str, args: Mapping[str, Any]) -> object:
        if method == "client_active" and self.desktop_client:
            record_client_use("quickshell")
            return None
        if method == "status":
            status = self.client.status().to_dict()
            if "phone_audio_route" in status:
                # Quickshell has no gettext; it shows the shared wording.
                status["phone_audio_view"] = phone_audio(status)
            if contacts_view.supported(status) or search_view.supported(status):
                # Why Call is greyed out in the contact search; "" when ready.
                status["dial_hint"] = phone_link_view.calls_hint(
                    status, str(status.get("calls_state") or "disabled"),
                )
            if "phone_reconnect_state" in status:
                # Older daemons cannot reconnect on request: no row.
                status["reconnect_view"] = self._reconnect_view(status)
            if "phone_usb_charging" in status:
                # The charging word and the switch wording, shared.
                status["usb_charging_view"] = usb_charging_view.view(status)
            return status | self.host_info()
        if method == "threads":
            limit = args.get("limit", 200)
            if isinstance(limit, bool) or not isinstance(limit, int):
                raise RequestError("limit must be an integer")
            return [thread.to_dict() for thread in self.client.threads(limit)]
        if method == "contacts":
            return [
                {"name": name, "address": address}
                for name, address in self.client.find_contacts(_text(args, "query"))
            ]
        if method == "contact_photo":
            address = _text(args, "address")
            data = valid_photo(self.client.contact_photo(address))
            source = (
                f"data:{image_type(data)};base64,{base64.b64encode(data).decode('ascii')}"
                if data else ""
            )
            return {"address": address, "source": source}
        if method == "send":
            return self.client.send(_text(args, "recipient"), _text(args, "body"))
        if method == "send_to_thread":
            confirm = args.get("confirm_group", False)
            if not isinstance(confirm, bool):
                raise RequestError("confirm_group must be a boolean")
            return self.client.send_to_thread(
                _text(args, "thread_key"),
                _text(args, "body"),
                confirm_group=confirm,
                expected_group_token=_text(args, "expected_group_token"),
            )
        if method == "set_group_participants":
            return self.client.set_group_participants(
                _text(args, "thread_key"), _texts(args, "recipients")
            ).to_dict()
        if method == "delete_threads":
            return self.client.delete_threads(_texts(args, "thread_keys"))
        if method == "mark_thread_read":
            return self.client.mark_thread_read(_text(args, "thread_key"))
        if method == "set_thread_starred":
            return self.client.set_thread_starred(
                _text(args, "thread_key"), _boolean(args, "starred")
            )
        if method == "set_notification_policy":
            return self.client.set_notification_policy(_text(args, "policy"))
        if method == "set_contacts_only_notifications":
            return self.client.set_contacts_only_notifications(
                _boolean(args, "enabled")
            )
        if method == "set_ancs_notification_actions":
            return self.client.set_ancs_notification_actions(
                _boolean(args, "enabled")
            )
        if method == "now_playing":
            return now_playing_view(self.client.now_playing())
        if method == "media_command":
            command = _text(args, "command")
            if command not in _MEDIA_COMMANDS:
                raise RequestError("unsupported media command")
            self.client.send_media_command(command)
            return None
        if method == "set_media_control":
            return self.client.set_media_control(_boolean(args, "enabled"))
        if method == "set_mpris_player":
            return self.client.set_mpris_player(_boolean(args, "enabled"))
        if method == "set_phone_audio_route":
            route = _text(args, "route")
            if route not in ("pc", "phone"):
                raise RequestError("route must be pc or phone")
            return self.client.set_phone_audio_route(route)
        if method == "set_auto_profile_reset":
            return {
                "profile_reset_auto": self.client.set_auto_profile_reset(
                    _boolean(args, "enabled")
                )
            }
        if method == "set_proximity_lock":
            grace = args.get("grace_seconds")
            if isinstance(grace, bool) or not isinstance(grace, int):
                raise RequestError("grace_seconds must be an integer")
            return self.client.set_proximity_lock(_boolean(args, "enabled"), grace)
        if method == "set_call_history":
            return self.client.set_call_history(
                _boolean(args, "enabled"),
                _boolean(args, "missed_call_notifications"),
            )
        if method == "set_calls_enabled":
            return self.client.set_calls_enabled(_boolean(args, "enabled"))
        if method == "call_audio_settings":
            # The saved speaker/microphone rows with their wording (the
            # panel has no gettext); the running call's switch is in "calls".
            status = self.client.status().to_dict()
            if not call_audio_view.supported(status):
                return call_audio_view.settings_view(status, None)
            return call_audio_view.settings_view(status, self.client.call_audio_devices())
        if method == "set_call_audio_device":
            direction = _text(args, "direction")
            if direction not in call_audio_view.DIRECTIONS:
                raise RequestError("direction must be output or input")
            return self.client.set_call_audio_device(direction, _text(args, "name"))
        if method == "calls":
            return self._refresh_calls()
        if method == "call_cards":
            return self._call_cards()
        if method == "answer_call":
            call_id = _text(args, "call_id")
            return self._call_action(lambda: self.client.answer_call(call_id))
        if method == "hangup_call":
            call_id = _text(args, "call_id")
            return self._call_action(lambda: self.client.hangup_call(call_id))
        if method == "call_audio_devices":
            return self._reload_call_audio_devices()
        if method == "set_call_audio_device_for_call":
            direction, name = _text(args, "direction"), _text(args, "name")
            if direction not in call_audio_view.DIRECTIONS:
                raise RequestError("direction must be output or input")
            return self._call_action(
                lambda: self.client.set_call_audio_device_for_call(direction, name)
            )
        if method == "set_call_muted":
            muted = _boolean(args, "muted")
            return self._call_action(lambda: self.client.set_call_muted(muted))
        if method == "quick_replies":
            # The saved decline replies with their wording; the panel has no
            # gettext and no call view, so it only edits the list.
            return quick_reply_view.settings_view(self.client.status().to_dict())
        if method == "save_quick_reply":
            return self._save_quick_reply(_text(args, "text"), _index(args, "index"))
        if method == "remove_quick_reply":
            return self._remove_quick_reply(_index(args, "index"))
        if method == "set_contact_photos":
            return self.client.set_contact_photos(_boolean(args, "enabled"))
        if method == "set_otp_autocopy":
            return self.client.set_otp_autocopy(_boolean(args, "enabled"))
        if method == "set_storage_policy":
            return self.client.set_storage_policy(_text(args, "policy"))
        if method == "unlock_storage":
            return self.client.unlock_storage()
        if method == "reset_storage":
            # Like ResetStorage itself: only the shell's confirmation sends it.
            if not _boolean(args, "confirmed"):
                raise RequestError("reset_storage requires confirmation")
            return self.client.reset_storage()
        if method == "set_phone_battery_warning":
            return self.client.set_phone_battery_warning(_boolean(args, "enabled"))
        if method == "set_mirror_notification_removals":
            return self.client.set_mirror_notification_removals(_boolean(args, "enabled"))
        if method == "reconnect_phone":
            result = str(self.client.reconnect_phone())
            with self._reconnect_lock:
                error = self._manual_reconnect.answered(result)
                notice = self._manual_reconnect.notice
            return {"result": result, "error": error, "notice": notice}
        if method == "sync_contacts":
            count = int(self.client.sync_contacts())
            return {
                "count": count,
                "text": _("Synced {count} contact destinations").format(count=count),
            }
        if method == "features":
            return features_reply(self._features())
        if method == "set_feature":
            name = _text(args, "name")
            if not _FEATURE_NAME.fullmatch(name):
                raise RequestError("name must be a feature name")
            result = self.client.set_feature(name, _boolean(args, "enabled"))
            state = features_view.with_notice(
                self._features(), features_view.set_notice(result)
            )
            return {"result": str(result), **features_reply(state)}
        if method == "restart_backend":
            restart_backend()
            return None
        if method == "doctor":
            report = self.doctor.run()
            return doctor_report.view(
                doctor_report.finished_state(doctor_report.idle_state(), report)
            )
        if method == "contact_cards":
            offset = _index(args, "offset")
            if offset < 0:
                raise RequestError("offset must not be negative")
            return contact_cards_reply(
                self.client.contact_cards(offset, CONTACT_PAGE, _text(args, "query")),
            )
        if method == "contact_card":
            try:
                # The panel shows no photo; the bytes are dropped here.
                document, _photo = self.client.contact(_text(args, "id"))
            except ContactNotFoundError:
                return stale_card_reply()
            return contact_card_reply(document)
        if method == "search":
            query = _text(args, "query")
            if not search_view.should_search(query):
                return search_reply({"query": query})
            try:
                payload = self.client.search(query, SEARCH_LIMIT)
            except BackendError as error:
                name, _message = _dbus_error(error)
                if name.endswith(".NotReady"):
                    return search_busy_reply(query)
                raise
            return search_reply(payload)
        if method == "dial":
            number = phone_link_view.dialable(_text(args, "number"))
            if not number:
                raise RequestError("number must contain digits")
            return {"call": str(self.client.dial(number))}
        if method == "notifications":
            return self._notifications()
        if method == "set_notification_pinned":
            return self._set_notification_pinned(_text(args, "key"), _boolean(args, "pinned"))
        if method == "notification_apps":
            return self._notification_apps()
        if method == "toggle_notification_app":
            return self._toggle_notification_app(_index(args, "index"), _text(args, "app_id"))
        if method == "plugin_cards":
            return self._plugin_cards()
        if method == "plugin_action":
            return self._plugin_action(
                _text(args, "plugin_id"), _text(args, "item_id"), _text(args, "action_id"),
            )
        if method in _TETHER_METHODS:
            return self._tether(method, args)
        raise RequestError(f"unsupported method: {method}")

    def _tether(self, method: str, args: Mapping[str, Any]) -> dict[str, object]:
        if method == "tether_configure":
            enabled = _boolean(args, "enabled")
            autoconnect = _boolean(args, "autoconnect")
        try:
            if method == "tether_connect":
                status = self.client.tether_connect()
            elif method == "tether_disconnect":
                status = self.client.tether_disconnect()
            elif method == "tether_configure":
                status = self.client.tether_configure(enabled, autoconnect)
            else:
                status = self.client.tether_state()
        except TetherUnsupportedError:
            # An older daemon without Tether1: the shell hides the section.
            return {"available": False}
        return _tether_payload(status)

    def handle_line(self, line: str) -> None:
        request_id: object = None
        method: object = ""
        try:
            if len(line) > MAX_REQUEST_CHARS:
                raise RequestError("request is too large")
            request = json.loads(line)
            if not isinstance(request, Mapping):
                raise RequestError("request must be an object")
            request_id = request.get("id")
            method = request.get("method")
            if isinstance(request_id, bool) or not isinstance(request_id, int):
                raise RequestError("id must be an integer")
            if not isinstance(method, str) or not method:
                raise RequestError("method must be a non-empty string")
            result = self.dispatch(method, _mapping(request.get("args", {})))
            self.emit({"id": request_id, "method": method, "ok": True, "result": result})
        except Exception as error:
            self.emit({
                "id": request_id,
                "method": method if isinstance(method, str) else "",
                "ok": False,
                "error": str(error),
            })


class _RequestWorkers:
    """Bounded daemon workers keep slow D-Bus sends from freezing the shell."""

    def __init__(self, bridge: QuickshellBridge) -> None:
        self.bridge = bridge
        self.pending: queue.Queue[str] = queue.Queue(maxsize=MAX_PENDING_REQUESTS)
        for index in range(REQUEST_WORKERS):
            threading.Thread(
                target=self._work,
                name=f"blueferry-quickshell-{index}",
                daemon=True,
            ).start()

    def _work(self) -> None:
        while True:
            self.bridge.handle_line(self.pending.get())

    def submit(self, line: str) -> None:
        # Focus describes the client at receipt time. It must not wait behind
        # slow backend I/O and then overwrite a newer client's preference.
        if len(line) <= MAX_REQUEST_CHARS:
            try:
                request = json.loads(line)
            except (ValueError, RecursionError):
                request = None
            if isinstance(request, dict) and request.get("method") == "client_active":
                self.bridge.handle_line(line)  # retain normal validation and widget opt-out
                return
        try:
            self.pending.put_nowait(line)
        except queue.Full:
            self.bridge.emit({
                "id": None,
                "method": "",
                "ok": False,
                "error": "too many pending BlueFerry requests",
            })


def _notification_apps_changed(bridge: QuickshellBridge) -> None:
    bridge.notification_apps_changed()
    bridge.emit_event("notification-apps-changed")


def _install_signal_receivers(bridge: QuickshellBridge) -> list[object]:
    bus = get_session_bus()
    common = {
        "dbus_interface": EVENTS_IFACE,
        "bus_name": BUS_NAME,
        "path": OBJECT_PATH,
    }
    return [
        bus.add_signal_receiver(
            lambda _props: bridge.emit_event("history-changed"),
            signal_name="HistoryChanged",
            **common,
        ),
        bus.add_signal_receiver(
            lambda: bridge.emit_event("status-changed"),
            signal_name="StatusChanged",
            **common,
        ),
        bus.add_signal_receiver(
            lambda handle: bridge.emit_event("open-message", str(handle)),
            signal_name="OpenMessageRequested",
            **common,
        ),
        # Content-free: the shell refetches the state with tether_state.
        bus.add_signal_receiver(
            lambda: bridge.emit_event("tether-changed"),
            signal_name="TetherChanged",
            dbus_interface=TETHER_IFACE,
            bus_name=BUS_NAME,
            path=OBJECT_PATH,
        ),
        # Content-free; the shell refetches through now_playing.
        bus.add_signal_receiver(
            lambda: bridge.emit_event("now-playing-changed"),
            signal_name="NowPlayingChanged",
            **common,
        ),
        # Content-free; the shell rereads only while its list is shown.
        bus.add_signal_receiver(
            lambda: bridge.emit_event("notifications-changed"),
            signal_name="NotificationsChanged",
            **common,
        ),
        # Content-free; the shell rereads the calls with "calls".
        bus.add_signal_receiver(
            lambda: bridge.emit_event("calls-changed"),
            signal_name="CallsChanged",
            **common,
        ),
        # Content-free; the shell searches again while its search is shown.
        bus.add_signal_receiver(
            lambda: bridge.emit_event("call-history-changed"),
            signal_name="CallHistoryChanged",
            **common,
        ),
        # Content-free; the shell rereads the muted apps while Settings shows.
        bus.add_signal_receiver(
            lambda: _notification_apps_changed(bridge),
            signal_name="NotificationAppsChanged",
            **common,
        ),
    ]


def _read_requests(stream: TextIO, submit: Callable[[str], None]) -> None:
    while True:
        line = stream.readline(MAX_REQUEST_CHARS + 2)
        if not line:
            return
        if len(line) > MAX_REQUEST_CHARS:
            # Report one oversized request, then discard its remaining chunks.
            submit(line)
            while line and not line.endswith("\n"):
                line = stream.readline(MAX_REQUEST_CHARS + 2)
            continue
        submit(line)


def _quit_on_signals(loop: Any) -> list[int]:
    """End ``loop`` on SIGTERM and SIGHUP, as when Quickshell stops the bridge.

    Without this the default action kills the process before ``main``'s
    cleanup, and a running diagnostics child would outlive the bridge.
    """
    from gi.repository import GLib

    def quit_loop() -> bool:
        loop.quit()
        return GLib.SOURCE_CONTINUE  # main removes the sources

    try:  # PyGObject 3.52+ moved it and deprecated the old name.
        import gi

        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix

        signal_add: Callable[..., int] = GLibUnix.signal_add
    except (ImportError, ValueError, AttributeError):
        # Older GLib lacks GLibUnix or, as on Ubuntu 24.04, its signal_add.
        signal_add = GLib.unix_signal_add
    return [
        signal_add(GLib.PRIORITY_HIGH, number, quit_loop)
        for number in (signal.SIGTERM, signal.SIGHUP)
    ]


def main() -> int:
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    DBusGMainLoop(set_as_default=True)
    desktop_client = "--desktop-client" in sys.argv[1:]
    bridge = QuickshellBridge(BackendClient(), desktop_client=desktop_client)
    # Delivered before any request, so it survives an unavailable daemon.
    bridge.emit_event("host", bridge.host_info())
    activation = None
    if desktop_client:
        from blueferry.glib_client_activation import ClientActivation

        activation = ClientActivation("quickshell", bridge.activation_requested)
        record_client_use("quickshell")
    workers = _RequestWorkers(bridge)
    signal_matches = _install_signal_receivers(bridge)
    # CardChanged only from the enabled card plugins the last load named;
    # the matches live on this (the GLib) thread, the loads on workers.
    card_watcher = CardChangeWatcher(lambda: bridge.emit_event("plugin-cards-changed"))

    def watch_cards(names: list[str]) -> None:
        def on_glib_thread() -> bool:
            card_watcher.watch(names)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(on_glib_thread)

    bridge.watch_cards = watch_cards
    loop = GLib.MainLoop()

    # A dedicated reader drains TextIO's prefetched lines and keeps a partial
    # request from blocking GLib's D-Bus signal dispatch.
    def read_requests() -> None:
        _read_requests(sys.stdin, workers.submit)
        GLib.idle_add(loop.quit)

    threading.Thread(target=read_requests, name="blueferry-stdin", daemon=True).start()
    signal_sources = _quit_on_signals(loop)
    try:
        loop.run()
    finally:
        context = GLib.MainContext.default()
        for source_id in signal_sources:
            source = context.find_source_by_id(source_id)
            if source is not None:
                source.destroy()
        # A running diagnostics child would otherwise outlive the shell.
        bridge.doctor.stop()
        card_watcher.stop()
        if activation is not None:
            activation.close()
        for match in signal_matches:
            remove: Callable[[], object] | None = getattr(match, "remove", None)
            if remove is not None:
                remove()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
