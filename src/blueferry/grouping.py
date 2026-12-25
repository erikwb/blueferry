"""Correlate MAP iMessages with ANCS Messages notification metadata.

iOS deliberately splits group information across two transports:

* MAP carries the message body and one sender address, but no conversation ID.
* ANCS carries the same body plus a display title/subtitle.  For an unnamed
  group, iOS formats these as ``title=<sender>`` and
  ``subtitle=To you & <other participant> ...``.

This module joins those events without delaying MAP delivery.  It is pure
apart from an optional contacts resolver, so both history loading and live UI
updates can replay the same deterministic correlation.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone

from blueferry.ancs.constants import ANCS_MESSAGE_CAPS_REQUESTED, MESSAGES_APP_ID
from blueferry.events import canonical_address, safe_event_address, spelled_on_keypad
from blueferry.named_groups import NamedGroupRoutes, unnamed_group_key
from blueferry.named_groups import named_group_key as named_group_key

CORRELATION_WINDOW_SECONDS = 60

# Backend-private row markers; never persisted or exported.
HISTORY_ROW_ID_FIELD = "_blueferry_history_row_id"
CORRELATED_ANCS_ROW_IDS_FIELD = "_blueferry_correlated_ancs_row_ids"

# UTF-8 needs up to four bytes per character, so a body cut at a byte cap on a
# character boundary can end up to three bytes short of it.
_UTF8_CUT_SLACK = 3

# Unnamed-group subtitles by iPhone language: iOS writes them in the phone's
# language, so a layout it does not recognise would read as a group name.
# UserNotifications.framework builds them from COMMUNICATION_CONTEXT_CONTACT_
# SUMMARY_TO_YOU followed by up to two names, joined with TWO_NAMES_FORMAT or
# THREE_NAMES_FORMAT: ``To you & Bob``, ``To you, Bob & Carol``.  French says
# "À vous" (fr) or "Pour vous" (fr_CA) and joins with "et":
# ``Pour vous, Bob et Carol``.  The French layout must start with "vous" and
# contain "et" so named groups such as "Pour Noël et plus" or "Pour vous, la
# famille", as well as truncated subtitles, keep their name instead of acting
# as a roster.
_FRENCH_MEMBER_SEPARATOR = re.compile(r"\s*,\s*|\s+et\s+", re.IGNORECASE)

_UNNAMED_GROUP_LAYOUTS = (
    (
        re.compile(r"^To\s+(?P<members>.*&.*)$", re.IGNORECASE | re.DOTALL),
        re.compile(r"\s*(?:,|&)\s*"),
    ),
    (
        re.compile(
            r"^(?:Pour|À)\s+vous\s+et\s+(?P<members>.+)$",
            re.IGNORECASE | re.DOTALL,
        ),
        _FRENCH_MEMBER_SEPARATOR,
    ),
    (
        re.compile(
            r"^(?:Pour|À)\s+vous\s*,\s*(?P<members>\S.*\s+et\s+\S.*)$",
            re.IGNORECASE | re.DOTALL,
        ),
        _FRENCH_MEMBER_SEPARATOR,
    ),
)


class _MessageCandidates:
    """Index repeated bodies by time; ambiguity usually needs two candidates."""

    def __init__(self, events: list[dict], indexes: list[int]) -> None:
        self.exact: dict[str, list[tuple[float, int]]] = {}
        # One prefix index per requested ANCS message cap: rows stored before
        # the cap was raised still carry bodies cut at the older size.
        self.prefix: dict[int, dict[str, list[tuple[float, int]]]] = {
            cap: {} for cap in ANCS_MESSAGE_CAPS_REQUESTED
        }
        self.maximum_index = len(events)
        for index in indexes:
            event = events[index]
            when = _seen_at(event)
            if when is None:
                continue
            body = str(event.get("body") or "")
            entry = (when.timestamp(), index)
            self.exact.setdefault(body, []).append(entry)
            encoded = body.encode("utf-8")
            for cap, index_by_prefix in self.prefix.items():
                if len(encoded) > cap:
                    index_by_prefix.setdefault(
                        _cut_to_bytes(encoded, cap), [],
                    ).append(entry)
        for entries in self.exact.values():
            entries.sort()
        for index_by_prefix in self.prefix.values():
            for entries in index_by_prefix.values():
                entries.sort()

    def matching(
        self, body: str, when: datetime, excluded: set[int],
        limit: int | None = 2,
    ) -> list[int]:
        instant = when.timestamp()
        matches: list[int] = []
        buckets = [self.exact.get(body, [])]
        # iOS may also cut inside a character; the parser then decodes the
        # partial sequence as U+FFFD. Drop it so the prefix lines up.
        truncated = body.rstrip("\ufffd")
        size = len(truncated.encode("utf-8"))
        for cap, index_by_prefix in self.prefix.items():
            if cap - _UTF8_CUT_SLACK <= size <= cap:
                buckets.append(index_by_prefix.get(truncated, []))
        for entries in buckets:
            start = bisect_left(entries, (instant - CORRELATION_WINDOW_SECONDS, -1))
            stop = bisect_right(
                entries, (instant + CORRELATION_WINDOW_SECONDS, self.maximum_index),
            )
            for position in range(start, stop):
                index = entries[position][1]
                if index not in excluded:
                    matches.append(index)
                    if len(matches) == limit:
                        return matches
        return matches


def _cut_to_bytes(encoded: bytes, cap: int) -> str:
    """Return the longest whole-character prefix that fits in ``cap`` bytes."""
    return encoded[:cap].decode("utf-8", errors="ignore")


def _seen_at(event: dict) -> datetime | None:
    raw = str(event.get("seen_at") or "")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _member_names(names: list[str]) -> list[str]:
    """Keep repeated names: two members iOS shows as "Bob" are two people."""
    stripped = (raw.strip() for raw in names)
    return sorted(
        (name for name in stripped if name and name.casefold() not in {"you", "me"}),
        key=str.casefold,
    )


def group_members_from_ancs(event: dict) -> list[str] | None:
    """Extract the evidence-backed unnamed-group roster from ANCS.

    A non-empty subtitle alone is not enough to call something a group; other
    apps and future Messages versions may use subtitles for unrelated context.
    For now require the exact shapes iOS uses: ``To ... & ...`` and, on a
    French iPhone, ``Pour vous et ...``, ``À vous, ... et ...`` and so on.
    """
    if event.get("app_id") != MESSAGES_APP_ID:
        return None
    title = str(event.get("title") or "").strip()
    subtitle = unicodedata.normalize(
        "NFC", str(event.get("subtitle") or "").strip(),
    )
    if not title:
        return None
    for layout, separator in _UNNAMED_GROUP_LAYOUTS:
        if match := layout.match(subtitle):
            return _member_names([title, *separator.split(match["members"])])
    return None


def named_group_from_ancs(event: dict) -> str | None:
    """Return the group name carried by the named-group ANCS layout.

    Named Messages groups use the sender as the title and the group name as
    the subtitle. Unlike the unnamed ``To ... & ...`` layouts, this supplies a
    display name, not a unique conversation ID or a safe reply roster.
    """
    if event.get("app_id") != MESSAGES_APP_ID:
        return None
    title = str(event.get("title") or "").strip()
    subtitle = str(event.get("subtitle") or "").strip()
    if not title or not subtitle or group_members_from_ancs(event):
        return None
    return subtitle


def _group_identity(
    members: list[str], recipients: list[str], *, reply_ready: bool,
) -> tuple[str, str]:
    display = ", ".join(sorted(members, key=str.casefold))
    if not reply_ready:
        return unnamed_group_key(members), display
    canonical = sorted(
        identity for address in recipients
        if (identity := canonical_address(address)) is not None
    )
    return "group:addresses:" + "|".join(canonical), display


class _ContactNames:
    """Look each member name up in contacts once per correlation."""

    def __init__(self, resolver) -> None:
        self._resolver = resolver
        self._addresses: dict[str, list[str]] = {}

    def addresses(self, name: str) -> list[str]:
        folded = name.casefold()
        if folded not in self._addresses:
            self._addresses[folded] = [] if self._resolver is None else [
                address
                for display, address in self._resolver.find_by_name(name)
                if display.casefold() == folded
            ]
        return self._addresses[folded]


def _member_address(
    member: str,
    addresses_by_name: dict[str, set[str]],
    contacts: _ContactNames,
) -> str | None:
    """Return the one address that history and contacts give ``member``."""
    if canonical_address(member):
        return member.strip()
    by_identity: dict[str, str] = {}
    for address in [
        *sorted(addresses_by_name.get(member.casefold(), ())),
        *contacts.addresses(member),
    ]:
        if identity := canonical_address(address):
            by_identity.setdefault(identity, address)
    # Picking arbitrarily among a contact's multiple numbers, or between two
    # contacts of the same name, could add the wrong person/address to a
    # group. History proving one of them does not rule out the other.
    return next(iter(by_identity.values())) if len(by_identity) == 1 else None


def _member_roster_token(
    member: str,
    addresses_by_name: dict[str, set[str]],
    contacts: _ContactNames,
) -> str:
    """Prefer a proven address while retaining unresolved display identity."""
    address = _member_address(member, addresses_by_name, contacts)
    return canonical_address(address) or f"name:{member.casefold()}"


def _names_agree(notification: dict, sms: dict) -> bool:
    """Whether a notification title can name this MAP message's sender."""
    title = str(notification.get("title") or "").strip()
    trusted = str(sms.get("contact_name") or "").strip()
    return not (title and trusted and title.casefold() != trusted.casefold())


def _notification_evidence(notification: dict) -> tuple[str, str]:
    return (
        str(notification.get("title") or "").strip(),
        str(notification.get("subtitle") or "").strip(),
    )


def _reconcile_group_identities(
    events: list[dict],
    addresses_by_name: dict[str, set[str]],
    contacts: _ContactNames,
    routes: NamedGroupRoutes,
) -> None:
    """Collapse provisional and reply-ready views of the same group.

    One roster can initially receive a name-based key and later an
    address-based key after contacts become available. A single verified
    recipient signature is safe to project backward. Conflicting verified
    signatures are deliberately left separate rather than guessing a route.
    """
    clusters: dict[tuple[str, ...], list[dict]] = {}
    for event in events:
        if not str(event.get("kind") or "").startswith("sms_"):
            continue
        # Named groups use their iOS name spelling as the persistent lookup
        # key. Rewriting it after a roster is saved would invalidate the UI
        # thread the user just configured.
        if event.get("group_origin") == "named":
            continue
        # Likewise an unnamed group with a saved roster keeps its member-name
        # key, so that later messages still find the roster.
        if routes.has_route(str(event.get("group_key") or "")):
            continue
        members = _member_names([
            str(value) for value in event.get("group_members", [])
        ])
        if len(members) < 2:
            continue
        roster = tuple(sorted(
            _member_roster_token(member, addresses_by_name, contacts)
            for member in members
        ))
        if any(token.startswith("name:") for token in roster):
            # An unresolved name may be a different person in each group.
            continue
        clusters.setdefault(roster, []).append(event)

    for grouped in clusters.values():
        ready_by_signature: dict[tuple[str, ...], tuple[dict, list[str]]] = {}
        for event in grouped:
            recipients: list[str] = []
            identities: set[str] = set()
            for value in event.get("group_recipients", []):
                raw = str(value)
                identity = canonical_address(raw)
                if identity and identity not in identities:
                    identities.add(identity)
                    recipients.append(raw)
            recipient_signature = tuple(sorted(identities))
            if event.get("group_reply_ready") and len(recipient_signature) >= 2:
                ready_by_signature.setdefault(
                    recipient_signature, (event, recipients)
                )
        if len(ready_by_signature) != 1:
            continue

        verified_signature, (source, recipients) = next(
            iter(ready_by_signature.items())
        )
        key = "group:addresses:" + "|".join(verified_signature)
        name = str(source.get("group_name") or "")
        for event in grouped:
            if event.get("group_sender_verified") is False:
                continue
            event["group_key"] = key
            event["group_name"] = name
            event["group_recipients"] = recipients
            event["group_reply_ready"] = True
            event["group_origin"] = ""
            event["group_participants_required"] = False
            event["group_missing_members"] = []


def correlate_group_events(events: list[dict], resolver=None) -> list[dict]:
    """Return copies of events with matched MAP messages annotated.

    Added SMS keys are ``group_key``, ``group_name``, ``group_members``,
    ``group_recipients``, and ``group_reply_ready``. A group without a safe
    route also gets ``group_participants_required``; a saved roster supplies
    one. A message that may belong to a group notification, but not
    certainly, gets ``group_ambiguous`` instead. Minimal Messages ANCS records
    remain in the returned sequence as correlation evidence.
    """
    # Correlation annotates only top-level keys; copying each record avoids the
    # cost of recursively cloning every message body and nested value.
    out = [dict(event) for event in events]
    sms_indexes = [
        index for index, event in enumerate(out)
        if event.get("kind") == "sms_received"
    ]
    matched: set[int] = set()
    named_routes = NamedGroupRoutes(out, (
        name for event in out if (name := named_group_from_ancs(event))
    ))
    for stored in out:
        named_routes.annotate_stored(stored)
    addresses_by_name: dict[str, set[str]] = {}
    contacts = _ContactNames(resolver)
    message_candidates = _MessageCandidates(out, sms_indexes)

    # Learn trustworthy contact-name/address pairs from all MAP history first;
    # a group member may not have spoken in the current group yet.
    for event in out:
        if not str(event.get("kind") or "").startswith("sms_"):
            continue
        name = str(event.get("contact_name") or "").strip()
        address = safe_event_address(event)
        if name and address:
            addresses_by_name.setdefault(name.casefold(), set()).add(address)

    # Every Messages notification that could describe each MAP message, so a
    # match must be unique from both sides. Copies of one notification agree.
    evidence_by_sms: dict[int, set[tuple[str, str]]] = {}
    for event in out:
        if event.get("kind") != "ancs_notification":
            continue
        if event.get("app_id") != MESSAGES_APP_ID:
            continue
        ancs_body = str(event.get("body") or "")
        ancs_time = _seen_at(event)
        if not ancs_body or ancs_time is None:
            continue
        for index in message_candidates.matching(
            ancs_body, ancs_time, set(), limit=None,
        ):
            if _names_agree(event, out[index]):
                evidence_by_sms.setdefault(index, set()).add(
                    _notification_evidence(event)
                )
    ambiguous: set[int] = set()

    for event in out:
        kind = event.get("kind")
        if kind != "ancs_notification":
            continue

        members = group_members_from_ancs(event)
        named_group = None if members else named_group_from_ancs(event)
        if not members and not named_group:
            continue
        ancs_body = str(event.get("body") or "")
        ancs_time = _seen_at(event)
        if not ancs_body or ancs_time is None:
            continue

        candidates = message_candidates.matching(
            ancs_body, ancs_time, set(), limit=None,
        )
        if candidates and set(candidates) <= matched:
            # A copy of a notification whose message is already joined.
            continue
        # A wrong group reply is worse than a missed correlation. Repeated
        # texts such as "ok" are common, so body + a broad time window is not
        # enough evidence when more than one MAP message is eligible, or when
        # the one MAP message could also be another notification's.
        if len(candidates) != 1 or len(evidence_by_sms.get(candidates[0], ())) > 1:
            # Either way one of them may have been sent to a group, so none
            # is safe to answer as a 1:1 message.
            ambiguous.update(
                index for index in candidates if _names_agree(event, out[index])
            )
            continue

        sms_index = candidates[0]
        matched.add(sms_index)
        sms = out[sms_index]

        sender_title = str(event.get("title") or "").strip()
        trusted_sender_name = str(sms.get("contact_name") or "").strip()
        sender_name_verified = bool(
            sender_title
            and trusted_sender_name
            and sender_title.casefold() == trusted_sender_name.casefold()
        )
        if (sender_title and trusted_sender_name
                and sender_title.casefold() != trusted_sender_name.casefold()):
            # The notification title should name the MAP sender. A mismatch
            # means these two events are not safe to join.
            matched.remove(sms_index)
            continue
        source_row_id = event.get(HISTORY_ROW_ID_FIELD)
        if isinstance(source_row_id, int):
            sms.setdefault(CORRELATED_ANCS_ROW_IDS_FIELD, []).append(
                source_row_id
            )
        sender_address = safe_event_address(sms)
        if sender_name_verified and sender_address:
            addresses_by_name.setdefault(sender_title.casefold(), set()).add(
                sender_address
            )

        if named_group:
            sms.update(named_routes.received(named_group, sender_title, sender_address))
            continue

        if members is None:  # Defensive: named groups return above.
            continue
        saved_key = unnamed_group_key(members)
        if named_routes.has_route(saved_key):
            sms.update(named_routes.received_unnamed(
                saved_key, ", ".join(sorted(members, key=str.casefold)),
                sender_title, sender_address,
            ))
            continue
        recipients: list[str] = []
        # Members with no known address, for the participant editor's hint.
        missing: list[str] = []
        unresolved = False
        for member in members:
            if sender_title and member.casefold() == sender_title.casefold():
                # ANCS display names are remote, unauthenticated metadata. Do
                # not let a claimed title redirect the live MAP sender to a
                # contact with that name.
                address = sender_address if sender_name_verified else None
                if not sender_address:
                    missing.append(member)
            else:
                address = _member_address(member, addresses_by_name, contacts)
                if not address:
                    missing.append(member)
            if not address:
                unresolved = True
                continue
            if address not in recipients:
                recipients.append(address)

        sender_identity = canonical_address(sender_address)
        recipient_identities = {
            canonical_address(address) for address in recipients
        }
        reply_ready = (
            not unresolved
            and len(recipients) >= 2
            # Two members with one name must not resolve to one address.
            and len(recipients) == len(members)
            and sender_identity is not None
            and sender_identity in recipient_identities
        )
        key, name = _group_identity(
            members, recipients, reply_ready=reply_ready
        )

        sms.update({
            "group_key": key,
            "group_name": name,
            "group_members": members,
            "group_recipients": recipients,
            "group_reply_ready": reply_ready,
            "group_observed_sender": sender_title,
            "group_observed_recipient": sender_address or "",
            "group_sender_verified": sender_name_verified,
            # Without a route the backend never guesses: the user supplies one.
            "group_origin": "" if reply_ready else "unnamed",
            "group_participants_required": not reply_ready,
            "group_missing_members": [] if reply_ready else missing,
        })

    for index in ambiguous - matched:
        out[index]["group_ambiguous"] = True

    # Link direct ANCS evidence only when its body/time match is unambiguous.
    for event in out:
        if event.get("kind") != "ancs_notification":
            continue
        if event.get("app_id") != MESSAGES_APP_ID:
            continue
        if group_members_from_ancs(event) or named_group_from_ancs(event):
            continue
        ancs_body = str(event.get("body") or "")
        ancs_time = _seen_at(event)
        if not ancs_body or ancs_time is None:
            continue
        direct_candidates = message_candidates.matching(ancs_body, ancs_time, set())
        sender_title = str(event.get("title") or "").strip()
        for index in direct_candidates:
            # The keypad match is its own evidence, so a repeated body is safe.
            if spelled_on_keypad(sender_title, str(out[index].get("sender_address") or "")):
                out[index]["sender_alphanumeric"] = sender_title
        if len(direct_candidates) != 1:
            continue
        sms = out[direct_candidates[0]]
        trusted_sender_name = str(sms.get("contact_name") or "").strip()
        if (
            sender_title
            and trusted_sender_name
            and sender_title.casefold() != trusted_sender_name.casefold()
        ):
            continue
        source_row_id = event.get(HISTORY_ROW_ID_FIELD)
        if isinstance(source_row_id, int):
            sms.setdefault(CORRELATED_ANCS_ROW_IDS_FIELD, []).append(source_row_id)

    _reconcile_group_identities(out, addresses_by_name, contacts, named_routes)
    return out
