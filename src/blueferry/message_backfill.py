"""Fetch incoming messages that arrived while MAP was disconnected.

iOS pushes MNS events only while the phone is connected and never replays
them, so a message received while the computer was out of range or asleep
never reaches local history. After each MAP or MNS (re)connect the backend
lists the phone's inbox once and stores the messages history does not have.

Missed messages are history, not news: they are written straight to the
store, never through the event sinks, so they raise no popup, copy no code
and start no ANCS correlation. Clients learn about them from the existing
content-free ``HistoryChanged`` signal.

The listing and the history scan run on the OBEX worker. Which messages to
store is decided on the main loop, which also receives live MNS messages,
so a message that arrives both ways is stored once.
"""
from __future__ import annotations

import logging
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import blake2b
from typing import Any

from blueferry import config
from blueferry.ancs.parsers import NotificationAttributes
from blueferry.events import (
    SmsEvent,
    canonical_address,
    is_email_shaped,
    normalize_phone,
    parse_map_timestamp,
    safe_event_address,
    spelled_on_keypad,
)
from blueferry.history import (
    HistoryErasedError,
    append_events,
    backfill_floor,
    mark_event_handles_read,
    prune_events,
    read_events,
)
from blueferry.limits import MAX_RECENT_QUERY_LIMIT
from blueferry.storage_security import NO_STORAGE, StorageSecurity

log = logging.getLogger(__name__)

# Let MNS come up and a burst of reconnect triggers settle into one listing.
BACKFILL_DELAY_SECONDS = 5
# Look back this far before the newest stored message. It absorbs clock and
# time-zone differences between the phone and the computer; duplicates in
# the overlap are removed below.
SAFETY_MARGIN = timedelta(hours=2)
# Upper bound for one listing and for the messages stored from it.
MAX_BACKFILL_MESSAGES = MAX_RECENT_QUERY_LIMIT
# A stored message without a phone timestamp is placed at its arrival time.
# Matching is one-to-one, so a wide window cannot swallow a repeated text.
DEDUP_WINDOW = timedelta(hours=3)
# The listing's Subject may be a cut-down copy of the stored body.
MIN_PREFIX_CHARS = 32
# Overall wall-clock budget for downloading full bMessage bodies per backfill.
# Messages still unfetched when the budget expires keep their listing Subject.
FETCH_BUDGET_SECONDS = 45.0
# Listing Subjects at or above this UTF-8 byte length (or ending with an
# ellipsis) are fetched before shorter ones so a tight budget still rescues
# truncated messages. iOS cuts MAP listing Subjects at 127 UTF-8 bytes.
LIKELY_TRUNCATED_BYTES = 100
# Timestamps further ahead than this are not trusted as the newest message.
FUTURE_TOLERANCE = timedelta(days=1)
# Messages stored by the last backfills, for matching late live copies.
MAX_REMEMBERED = 2 * MAX_BACKFILL_MESSAGES

Submit = Callable[..., object]
FetchBody = Callable[[str, str], str | None]
Schedule = Callable[[int, Callable[[], bool]], int]
Cancel = Callable[[int], object]


@dataclass(frozen=True, slots=True)
class ListedMessage:
    """One validated inbox entry from a MAP listing."""

    handle: str
    sender_address: str
    sender_alphanumeric: str | None
    body: str
    timestamp: datetime
    read: bool


@dataclass(frozen=True, slots=True)
class BackfillPlan:
    """What the worker found: messages to store and stored ones now read."""

    missing: tuple[ListedMessage, ...]
    read_handles: tuple[str, ...]
    listed: int
    # The erase floor the plan was made under (see ``store_backfill``).
    floor: datetime | None = None
    # Entries the phone returned before validation, and how far back the
    # listing asked. Only for the log: "0 listed" alone does not say whether
    # the phone answered with nothing or every entry was unusable.
    returned: int = 0
    window_hours: float = 0.0


def _normalized_body(text: object) -> str:
    return " ".join(str(text or "").split())


def _likely_truncated(body: str) -> bool:
    return (
        len(body.encode("utf-8")) >= LIKELY_TRUNCATED_BYTES
        or body.rstrip().endswith(("…", "..."))
    )


def _bodies_match(listed: str, stored: str) -> bool:
    if listed == stored:
        return True
    # iOS cuts the listing's Subject around 127 UTF-8 bytes (without an
    # ellipsis) or may append one; accept a long enough prefix.
    prefix = listed.rstrip("\ufffd").rstrip("…").rstrip(".").rstrip()
    long_enough = (
        len(prefix) >= MIN_PREFIX_CHARS
        or len(prefix.encode("utf-8")) >= LIKELY_TRUNCATED_BYTES
    )
    return long_enough and stored.startswith(prefix)


def _parse_time(value: object) -> datetime | None:
    raw = str(value or "")
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc)


def _stored_time(event: dict) -> datetime | None:
    """The phone's time for a stored message, else when it arrived."""
    return _parse_time(event.get("timestamp")) or _parse_time(event.get("seen_at"))


def parse_listing(
    entries: Iterable[dict[str, Any]], *, now: datetime,
) -> list[ListedMessage]:
    """Validate raw listing fields; drop entries that cannot be placed safely.

    An entry needs a reply-safe sender identity, a body and a parseable,
    not implausibly future timestamp: without them it can neither be
    deduplicated nor shown in the right conversation.
    """
    out: list[ListedMessage] = []
    for entry in entries:
        if str(entry.get("type") or "").casefold() == "email":
            continue
        address = str(entry.get("sender_address") or "").strip()
        body = str(entry.get("body") or "")
        stamp = parse_map_timestamp(str(entry.get("timestamp") or "") or None)
        handle = str(entry.get("handle") or "")
        if (
            not handle
            or not body.strip()
            or canonical_address(address) is None
            or stamp is None
            or stamp > now + FUTURE_TOLERANCE
        ):
            continue
        name = str(entry.get("sender_name") or "")
        alphanumeric = name if name and spelled_on_keypad(name, address) else None
        out.append(ListedMessage(
            handle=handle,
            sender_address=address,
            sender_alphanumeric=alphanumeric,
            body=body,
            timestamp=stamp.astimezone(timezone.utc),
            # An unknown read flag must not hide a message as already read.
            read=entry.get("read") is True,
        ))
    return out


def backfill_since(
    history: Iterable[dict],
    *,
    now: datetime,
    retention_days: int,
    floor: datetime | None = None,
    live_after: datetime | None = None,
) -> datetime:
    """The oldest message time worth listing.

    Messages older than retention would be pruned at once, and messages
    older than the floor were erased by the user. With received messages in
    history, listing starts a safety margin before the newest one. Messages
    that arrived live at or after ``live_after`` (this connection) do not
    count: a message delivered just after a reconnect says nothing about
    the gap before it.
    """
    lower = now - timedelta(days=retention_days)
    if floor is not None:
        lower = max(lower, floor)
    newest: datetime | None = None
    for event in history:
        if event.get("kind") != "sms_received":
            continue
        arrived = _parse_time(event.get("seen_at"))
        if live_after is not None and arrived is not None and arrived >= live_after:
            continue
        when = _stored_time(event)
        if when is None or when > now + FUTURE_TOLERANCE:
            continue
        if newest is None or when > newest:
            newest = when
    if newest is None:
        return lower
    return max(lower, newest - SAFETY_MARGIN)


def _identity(address: str | None) -> str | None:
    return canonical_address(address)


def match_listing(
    listed: Sequence[ListedMessage], stored: Sequence[dict],
) -> tuple[list[ListedMessage], list[tuple[ListedMessage, dict]]]:
    """Pair listed messages with stored ones; return (unmatched, pairs).

    A pair needs the same sender identity and matching text. The same MAP
    handle pairs first; otherwise the closest time within ``DEDUP_WINDOW``
    does. Each stored message pairs at most once, so two identical texts
    with only one of them stored leave the other unmatched.
    """
    candidates: list[tuple[float, int, int]] = []
    stored_keys: list[tuple[str | None, str, str, datetime | None]] = []
    for event in stored:
        stored_keys.append((
            _identity(safe_event_address(event)),
            _normalized_body(event.get("body")),
            str(event.get("handle") or ""),
            _stored_time(event),
        ))
    for listed_index, message in enumerate(listed):
        identity = _identity(message.sender_address)
        body = _normalized_body(message.body)
        for stored_index, (other, text, handle, when) in enumerate(stored_keys):
            if identity is None or identity != other or not _bodies_match(body, text):
                continue
            if handle and handle == message.handle:
                distance = -1.0
            elif when is None:
                continue
            else:
                distance = abs((when - message.timestamp).total_seconds())
                if distance > DEDUP_WINDOW.total_seconds():
                    continue
            candidates.append((distance, listed_index, stored_index))
    candidates.sort()
    paired_listed: set[int] = set()
    paired_stored: set[int] = set()
    pairs: list[tuple[ListedMessage, dict]] = []
    for _distance, listed_index, stored_index in candidates:
        if listed_index in paired_listed or stored_index in paired_stored:
            continue
        paired_listed.add(listed_index)
        paired_stored.add(stored_index)
        pairs.append((listed[listed_index], stored[stored_index]))
    unmatched = [
        message for index, message in enumerate(listed)
        if index not in paired_listed
    ]
    return unmatched, pairs


def plan_backfill(
    listed: Sequence[ListedMessage],
    history: Sequence[dict],
    *,
    since: datetime,
    limit: int = MAX_BACKFILL_MESSAGES,
    floor: datetime | None = None,
) -> BackfillPlan:
    """Choose the newest missing messages and stored messages read on the phone."""
    window_start = since - DEDUP_WINDOW
    stored = [
        event for event in history
        if event.get("kind") == "sms_received"
        and ((when := _stored_time(event)) is None or when >= window_start)
    ]
    recent = [message for message in listed if message.timestamp >= since]
    unmatched, pairs = match_listing(recent, stored)
    unmatched.sort(key=lambda message: message.timestamp)
    read_handles = sorted({
        str(event.get("handle") or "")
        for message, event in pairs
        if message.read and event.get("is_read") is not True and event.get("handle")
    })
    kept = unmatched[-limit:] if limit > 0 else []
    return BackfillPlan(
        missing=tuple(kept),
        read_handles=tuple(read_handles),
        listed=len(listed),
        floor=floor,
    )


# An iPhone notification and the MAP copy of one message carry the same time.
SAME_MESSAGE_WINDOW = timedelta(seconds=5)


@dataclass(frozen=True, slots=True)
class MissedNotification:
    """A replayed Messages notification, before its sender is resolved."""

    title: str
    body: str
    timestamp: datetime
    # Addresses the title may stand for: itself, or a contact of that name.
    addresses: tuple[str, ...]


def listed_from_notifications(
    notices: Iterable[MissedNotification], history: Sequence[dict],
    *, since: datetime,
) -> list[ListedMessage]:
    """Turn replayed notifications into listing entries for ``plan_backfill``.

    A notification names its sender only by title. When a contact has several
    addresses, the one history already uses decides; otherwise the message is
    dropped, not guessed into the wrong conversation.
    """
    received = [e for e in history if e.get("kind") == "sms_received"]
    used = [
        (_identity(safe_event_address(e)), _stored_time(e)) for e in received
    ]
    known = {identity for identity, _when in used}
    out: list[ListedMessage] = []
    for notice in notices:
        if notice.timestamp < since:
            continue
        by_identity = {
            identity: address for address in notice.addresses
            if (identity := _identity(address)) is not None
        }
        if len(by_identity) > 1:
            by_identity = {k: v for k, v in by_identity.items() if k in known}
        if len(by_identity) != 1:
            continue
        ((identity, address),) = by_identity.items()
        # Attachments read differently over MAP, so the time also identifies.
        if any(
            other == identity and when is not None
            and abs(when - notice.timestamp) <= SAME_MESSAGE_WINDOW
            for other, when in used
        ):
            continue
        digest = blake2b(
            f"{identity}\0{notice.timestamp.isoformat()}\0{notice.body}".encode(),
            digest_size=12,
        ).hexdigest()
        out.append(ListedMessage(
            handle=f"ancs-{digest}",
            sender_address=address,
            sender_alphanumeric=None,
            body=notice.body,
            timestamp=notice.timestamp,
            read=False,
        ))
    return out


def history_payload(
    message: ListedMessage, *, contact_name: str | None,
) -> dict[str, Any]:
    """The stored form of one missed message.

    ``seen_at`` is the phone's time, not the time of the backfill: retention
    then counts from the message, and group correlation cannot pair it with
    an unrelated notification that happens to arrive during the backfill.
    MAP gives no group context and no notification exists for the offline
    period, so the message may have been sent to a group. It is marked
    ``group_ambiguous`` like other messages that may be from a group: until
    the sender writes again, a reply in the sender's 1:1 conversation needs
    the sender-only confirmation (``sender_reply_token``).
    """
    event = SmsEvent(
        kind="sms_received",
        handle=message.handle,
        sender_address=message.sender_address,
        sender_phone_norm=normalize_phone(message.sender_address),
        contact_name=None if message.sender_alphanumeric else contact_name,
        body=message.body,
        timestamp=message.timestamp,
        is_read=message.read,
        sender_alphanumeric=message.sender_alphanumeric,
        seen_at=message.timestamp,
    )
    payload = event.to_dict()
    payload["group_ambiguous"] = True
    payload["backfilled"] = True
    return payload


def history_enabled(storage: StorageSecurity) -> bool:
    """Whether message history is on and currently readable and writable."""
    status = storage.status
    return status.policy != NO_STORAGE and status.can_read and status.can_write


def collect_history(
    storage: StorageSecurity,
) -> tuple[list[dict], datetime | None]:
    """Stored received messages and the erase floor, on the OBEX worker."""
    if not history_enabled(storage):
        raise RuntimeError("message history is not available")
    return read_events(kinds={"sms_received"}, storage=storage), backfill_floor()


def store_backfill(
    storage: StorageSecurity, payloads: list[dict], read_handles: list[str],
    floor: datetime | None,
) -> bool:
    """Persist missed messages in one transaction, on the OBEX worker.

    ``floor`` is the erase floor the listing was planned under. If history
    was cleared or a conversation deleted since, nothing is added, so the
    erased messages do not come back (``HistoryErasedError``).
    """
    if not history_enabled(storage):
        raise RuntimeError("message history is not available")
    changed = False
    if payloads:
        append_events(payloads, storage=storage, floor=floor)
        changed = True
        # The count and size ceilings; every payload is inside retention.
        prune_events(storage=storage, expire_by_age=False)
    if read_handles and mark_event_handles_read(read_handles, storage=storage):
        changed = True
    return changed


def _live_key(event: SmsEvent) -> tuple[str, str | None]:
    return event.handle, _identity(event.sender_address)


def _listed_key(message: ListedMessage) -> tuple[str, str | None]:
    return message.handle, _identity(message.sender_address)


class MessageBackfill:
    """Run one inbox backfill per MAP/MNS connection, on the OBEX worker.

    ``enabled`` is the message-history opt-in: with local storage off,
    locked or unavailable nothing is listed. ``collect`` runs on the worker
    and returns ``(history, floor)``; ``store`` runs there too and persists
    payloads and read flags unless history was erased below that floor,
    returning whether history changed.
    """

    def __init__(
        self,
        *,
        enabled: Callable[[], bool],
        session_path: Callable[[], str | None],
        submit: Submit,
        list_inbox: Callable[[str, datetime | None, int], list[dict[str, Any]]],
        collect: Callable[[], tuple[list[dict], datetime | None]],
        store: Callable[[list[dict], list[str], datetime | None], bool],
        resolve_contact: Callable[[str | None], str | None],
        on_changed: Callable[[], None],
        schedule: Schedule,
        cancel: Cancel,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        retention_days: Callable[[], int] = lambda: config.HISTORY_RETENTION_DAYS,
        contact_addresses: Callable[[str], list[str]] = lambda _name: [],
        fetch_body: FetchBody | None = None,
    ) -> None:
        self._enabled = enabled
        self._session_path = session_path
        self._submit = submit
        self._list_inbox = list_inbox
        self._fetch_body = fetch_body
        self._collect = collect
        self._store = store
        self._resolve_contact = resolve_contact
        self._contact_addresses = contact_addresses
        # Replayed notifications waiting for one batched store.
        self._notices: list[MissedNotification] = []
        self._notice_timer: int | None = None
        self._on_changed = on_changed
        self._schedule = schedule
        self._cancel = cancel
        self._clock = clock
        self._now = now
        self._retention_days = retention_days
        self._timer: int | None = None
        self._busy = False
        self._rerun = False
        self._generation = 0
        # When this connection's live deliveries began (see backfill_since).
        self._live_after: datetime | None = None
        # Live messages (handle, sender) seen while a listing is in flight.
        self._live: set[tuple[str, str | None]] | None = None
        # Backfilled messages, so a late live copy is not stored twice.
        self._remembered: deque[ListedMessage] = deque(maxlen=MAX_REMEMBERED)

    # -- triggers (main loop) ------------------------------------------------

    def request(self, reason: str) -> None:
        """Schedule a backfill after a MAP or MNS (re)connect."""
        if not self._enabled() or not self._session_path():
            return
        if self._live_after is None:
            self._live_after = self._now()
        if self._busy:
            self._rerun = True
            return
        if self._timer is not None:
            return
        log.debug("missed-message backfill scheduled (%s)", reason)
        self._timer = self._schedule(BACKFILL_DELAY_SECONDS, self._fire)

    def recover(self, attrs: NotificationAttributes) -> None:
        """Queue a replayed Messages notification to be added to history.

        No sink sees it: it is stored like a listed missed message.
        """
        # iOS wraps numbers in invisible direction marks.
        title = "".join(
            c for c in attrs.title if unicodedata.category(c) != "Cf"
        ).strip()
        stamp = parse_map_timestamp(attrs.date or None)
        # A subtitle marks a group, which a notification cannot address.
        unusable = (
            not self._enabled() or attrs.subtitle.strip() or not title
            or not attrs.message.strip() or stamp is None
            or stamp > self._now() + FUTURE_TOLERANCE
            or len(self._notices) >= MAX_BACKFILL_MESSAGES
        )
        written = is_email_shaped(title) or not any(c.isalpha() for c in title)
        addresses = [title] if written else self._contact_addresses(title)
        if unusable or stamp is None or not addresses:
            log.debug(
                "replayed notification skipped (group=%s dated=%s body=%s addresses=%d)",
                bool(attrs.subtitle.strip()), stamp is not None,
                bool(attrs.message.strip()), len(addresses),
            )
            return
        self._notices.append(MissedNotification(
            title, attrs.message, stamp.astimezone(timezone.utc), tuple(addresses),
        ))
        if self._notice_timer is None:
            self._notice_timer = self._schedule(
                BACKFILL_DELAY_SECONDS, self._store_notices,
            )

    def _store_notices(self) -> bool:
        if self._busy:
            return True  # A listing is running; try again after the delay.
        self._notice_timer = None
        notices, self._notices = self._notices, []
        if not notices or not self._enabled():
            return False
        generation = self._generation
        collect = self._collect
        store = self._store
        resolve = self._resolve_contact
        now = self._now()
        retention = self._retention_days()

        def operation() -> tuple[int, bool]:
            history, floor = collect()
            lower = now - timedelta(days=retention)
            if floor is not None:
                lower = max(lower, floor)
            listed = listed_from_notifications(notices, history, since=lower)
            plan = plan_backfill(listed, history, since=lower, floor=floor)
            payloads = [
                history_payload(
                    message, contact_name=resolve(message.sender_address),
                )
                for message in plan.missing
            ]
            changed = bool(payloads) and store(payloads, [], plan.floor)
            return len(payloads), changed

        def done(result: tuple[int, bool]) -> None:
            added, changed = result
            if changed:
                self._on_changed()
            log.info(
                "missed-message recovery: added %d of %d replayed notifications",
                added, len(notices),
            )
            self._finish(generation)

        self._busy = True
        try:
            self._submit(
                operation,
                on_success=done,
                on_error=lambda error: self._failed(generation, "recovery", error),
            )
        except Exception as error:
            self._failed(generation, "recovery", error)
        return False

    def stop(self) -> None:
        """Drop pending work when the MAP session ends or the daemon stops."""
        self._generation += 1
        self._rerun = False
        self._live = None
        self._live_after = None
        self._remembered.clear()
        self._busy = False
        if self._timer is not None:
            try:
                self._cancel(self._timer)
            except Exception:
                log.debug("could not remove backfill timer", exc_info=True)
            self._timer = None

    def live_message(self, event: SmsEvent) -> bool:
        """Note a live MNS message; return whether history should store it.

        ``False`` means a backfill already stored this message: it is still
        delivered to the desktop sinks, but not written again.
        """
        if event.kind != "sms_received":
            return True
        # Live and listed copies share the MAP session, so the same message
        # has the same handle. Text and time are not enough here: a new
        # "ok" minutes after a missed "ok" is a second message.
        key = _live_key(event)
        for message in self._remembered:
            if _listed_key(message) == key:
                self._remembered.remove(message)
                return False
        if self._live is not None:
            self._live.add(key)
        return True

    # -- worker round trips ---------------------------------------------------

    def _fire(self) -> bool:
        self._timer = None
        session = self._session_path()
        if not session or not self._enabled():
            return False
        generation = self._generation
        started = self._clock()
        list_inbox = self._list_inbox
        collect = self._collect
        now = self._now()
        retention = self._retention_days()
        live_after = self._live_after

        def operation() -> tuple[BackfillPlan, datetime]:
            history, floor = collect()
            since = backfill_since(
                history, now=now, retention_days=retention, floor=floor,
                live_after=live_after,
            )
            raw = list_inbox(session, since, MAX_BACKFILL_MESSAGES)
            listed = parse_listing(raw, now=now)
            plan = plan_backfill(listed, history, since=since, floor=floor)
            hours = max(0.0, (now - since).total_seconds() / 3600)
            return replace(plan, returned=len(raw), window_hours=hours), since

        self._busy = True
        self._live = set()
        try:
            self._submit(
                operation,
                on_success=lambda result: self._planned(
                    generation, session, started, result[0],
                ),
                on_error=lambda error: self._failed(generation, "listing", error),
            )
        except Exception as error:
            self._failed(generation, "listing", error)
        return False

    def _planned(
        self, generation: int, session: str, started: float, plan: BackfillPlan,
    ) -> None:
        if (
            generation != self._generation
            or self._session_path() != session
            or not self._enabled()
        ):
            self._finish(generation)
            return
        live = self._live or set()
        missing = [
            message for message in plan.missing if _listed_key(message) not in live
        ]
        if not missing or self._fetch_body is None:
            self._store_plan(generation, session, started, plan, missing)
            return
        self._fetch_missing(generation, session, started, plan, missing)

    def _fetch_missing(
        self,
        generation: int,
        session: str,
        started: float,
        plan: BackfillPlan,
        missing: list[ListedMessage],
    ) -> None:
        """Download full bMessage bodies for missing entries, one OBEX job each.

        Submitting one job per message lets live sends and incoming pushes
        interleave on the single OBEX worker. Likely-truncated entries run
        first so a budget expiry still rescues long messages; any failed or
        unfetched entry falls back to its listing Subject.
        """
        fetch_body = self._fetch_body
        if fetch_body is None:
            self._store_plan(generation, session, started, plan, missing)
            return
        resolved = list(missing)
        order = sorted(
            range(len(missing)),
            key=lambda idx: (not _likely_truncated(missing[idx].body), -idx),
        )
        pending = deque(order)
        deadline = self._clock() + FETCH_BUDGET_SECONDS
        fetched_handles: set[str] = set()

        def is_current() -> bool:
            return (
                generation == self._generation
                and self._session_path() == session
                and self._enabled()
            )

        def submit_fetch(idx: int, handle: str) -> None:
            self._submit(
                lambda: fetch_body(session, handle),
                on_success=lambda body: got(idx, body),
                on_error=failed,
            )

        def fetch_next() -> None:
            if not is_current():
                self._finish(generation)
                return
            live = self._live or set()
            while pending:
                idx = pending.popleft()
                message = resolved[idx]
                if _listed_key(message) in live:
                    continue
                if self._clock() >= deadline:
                    pending.clear()
                    break
                try:
                    submit_fetch(idx, message.handle)
                except Exception as error:
                    log.debug(
                        "missed-message backfill body fetch skipped: %s",
                        type(error).__name__,
                    )
                    pending.clear()
                    break
                return
            self._store_plan(
                generation, session, started, plan, resolved,
                fetched_handles=fetched_handles,
            )

        def got(idx: int, body: str | None) -> None:
            if not is_current():
                self._finish(generation)
                return
            if isinstance(body, str) and body.strip():
                resolved[idx] = replace(resolved[idx], body=body)
                fetched_handles.add(resolved[idx].handle)
            fetch_next()

        def failed(error: Exception) -> None:
            if not is_current():
                self._finish(generation)
                return
            # Only the error class: a D-Bus message could echo phone data.
            log.debug(
                "missed-message backfill body fetch failed: %s",
                type(error).__name__,
            )
            fetch_next()

        fetch_next()

    def _store_plan(
        self,
        generation: int,
        session: str,
        started: float,
        plan: BackfillPlan,
        candidates: Sequence[ListedMessage],
        *,
        fetched_handles: set[str] | None = None,
    ) -> None:
        if (
            generation != self._generation
            or self._session_path() != session
            or not self._enabled()
        ):
            self._finish(generation)
            return
        live = self._live or set()
        self._live = None
        missing = [
            message for message in candidates if _listed_key(message) not in live
        ]
        payloads = [
            history_payload(
                message,
                contact_name=self._resolve_contact(message.sender_address),
            )
            for message in missing
        ]
        read_handles = list(plan.read_handles)
        if not payloads and not read_handles:
            log.info(
                "missed-message backfill: nothing to add (the iPhone returned "
                "%d for the last %.0f h, %d usable, %.1f s)",
                plan.returned, plan.window_hours, plan.listed,
                self._clock() - started,
            )
            self._finish(generation)
            return
        self._remembered.extend(missing)
        store = self._store
        if fetched_handles is not None and missing:
            fetched = sum(1 for message in missing if message.handle in fetched_handles)
            fallbacks = len(missing) - fetched
            body_note = (
                f", {fetched} full, {fallbacks} listing-only"
                if fallbacks
                else f", {fetched} full"
            )
        else:
            body_note = ""

        def stored(changed: bool) -> None:
            if changed:
                self._on_changed()
            log.info(
                "missed-message backfill: added %d, marked %d read "
                "(the iPhone returned %d for the last %.0f h, %d usable%s, %.1f s)",
                len(payloads), len(read_handles), plan.returned,
                plan.window_hours, plan.listed, body_note,
                self._clock() - started,
            )
            self._finish(generation)

        def failed(error: Exception) -> None:
            for message in missing:
                try:
                    self._remembered.remove(message)
                except ValueError:
                    pass
            if isinstance(error, HistoryErasedError):
                log.info("missed-message backfill: history was erased meanwhile")
                self._finish(generation)
                return
            self._failed(generation, "store", error)

        try:
            self._submit(
                lambda: store(payloads, read_handles, plan.floor),
                on_success=stored,
                on_error=failed,
            )
        except Exception as error:
            failed(error)

    def _failed(self, generation: int, stage: str, error: Exception) -> None:
        # Only the error class: a D-Bus message could echo phone data.
        log.warning(
            "missed-message backfill %s failed: %s", stage, type(error).__name__,
        )
        self._finish(generation)

    def _finish(self, generation: int) -> None:
        if generation != self._generation:
            return
        self._busy = False
        self._live = None
        if self._rerun:
            self._rerun = False
            self.request("reconnected during backfill")
