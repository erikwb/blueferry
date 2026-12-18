"""Short-lived, content-free startup events shared by the daemon and pairing helper."""
from __future__ import annotations

import threading
import time

from blueferry.pairing_types import PairingAttempt

# A pairing handoff restarts the daemon, then polls for 45 seconds. Retain
# early events across the first poll, including fast worker-thread failures.
_WINDOW_NS = 120 * 10**9
_LIMIT = 128
_EVENTS = frozenset({
    "map_open_start", "map_open_ok", "map_open_forbidden", "map_open_failed",
    "map_open_refused", "pbap_open_start", "pbap_open_ok", "pbap_open_forbidden",
    "pbap_open_failed", "profiles_retry_scheduled", "profiles_retry",
    "ancs_notification_source", "ancs_data_source", "ancs_control_point",
    "ancs_characteristic_removed", "ancs_subscribe_start", "ancs_subscribe_failed",
    "ancs_subscribe_retry_scheduled", "ancs_subscribe_retry", "ancs_subscribed",
    "ancs_probe_start", "ancs_probe_written", "ancs_probe_failed",
    "ancs_probe_timeout", "ancs_probe_response", "ancs_probe_not_permitted",
    "ancs_probe_retry_scheduled", "ancs_probe_retry", "ancs_probe_busy_retry",
    "ancs_probe_invalid_response", "ancs_probe_interrupted", "ancs_authorized",
    "ancs_transport_failed", "map_lost", "pbap_lost", "obex_exited",
    "mns_connected", "mns_disconnected", "pairing_trace_truncated",
})


class PairingTrace:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._deadline = time.monotonic_ns() + _WINDOW_NS
        self._events: list[tuple[int, str]] = []

    def mark(self, event: str) -> None:
        if event not in _EVENTS:
            return
        with self._lock:
            now = time.monotonic_ns()
            if now >= self._deadline or len(self._events) >= _LIMIT:
                return
            if len(self._events) == _LIMIT - 1:
                event = "pairing_trace_truncated"
            if self._events:
                now = max(now, self._events[-1][0] + 1)
            self._events.append((now, event))

    def snapshot(self) -> list[tuple[int, str]]:
        with self._lock:
            if time.monotonic_ns() >= self._deadline:
                self._events.clear()
            return self._events.copy()


def merge_trace(attempt: PairingAttempt, rows: object) -> None:
    """Merge overlapping polls in source order using the host monotonic clock."""
    origin = attempt.get("_t0")
    if not isinstance(rows, list) or not isinstance(origin, (int, float)):
        return
    now = time.monotonic_ns()
    cursor = attempt.get("_trace_ns", int(origin * 1e9) - 1)
    timeline = attempt.setdefault("timeline", [])
    for row in rows[:_LIMIT]:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            continue
        stamp, event = row
        if type(stamp) is not int or not cursor < stamp <= now:
            continue
        if not isinstance(event, str) or event not in _EVENTS:
            continue
        timeline.append({"t": round(stamp / 1e9 - origin, 3), "event": event})
        cursor = stamp
    attempt["_trace_ns"] = cursor
    # Stable sort preserves source order for multiple events in one millisecond.
    timeline.sort(key=lambda entry: entry["t"])
