"""One rolling budget for all host-initiated LE recovery operations."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable

WINDOW_SECONDS = 600
MAX_ATTEMPTS = 4
HEALTHY_SECONDS = 180
# A phone that fills the window again and again never recovers by being reset
# more often, and some controllers (Intel btintel_pcie) wedge under a steady
# stream of LE disconnects, taking every other Bluetooth device down with
# them. From the second filled window on, rest the budget for a long time,
# doubling up to a ceiling, until the link has stayed healthy for a while.
ESCALATED_REST_SECONDS = 1800
MAX_ESCALATED_REST_SECONDS = 7200
ESCALATION_FORGIVE_SECONDS = 900


class LeRecoveryBudget:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._attempts: deque[float] = deque()
        self._next = 0.0
        self._healthy_since: float | None = None
        self._last_health_check: float | None = None
        self._last_fill: float | None = None
        self._rest_seconds = 0

    def take(self) -> bool:
        now = self._clock()
        while self._attempts and now - self._attempts[0] >= WINDOW_SECONDS:
            self._attempts.popleft()
        if now < self._next or len(self._attempts) >= MAX_ATTEMPTS:
            return False
        self._attempts.append(now)
        self._next = now + min(30 * 2 ** (len(self._attempts) - 1), 300)
        # Keep the rolling limit, but count each attempt toward escalation
        # only once. Replacing one expired entry is not a second full batch.
        if len(self._attempts) == MAX_ATTEMPTS and (
            self._last_fill is None or self._attempts[0] > self._last_fill
        ):
            if self._last_fill is not None:
                self._rest_seconds = min(
                    max(ESCALATED_REST_SECONDS, 2 * self._rest_seconds),
                    MAX_ESCALATED_REST_SECONDS,
                )
                self._next = now + self._rest_seconds
            self._last_fill = now
        self._healthy_since = None
        return True

    def available(self) -> bool:
        """Whether take() would succeed now; changes nothing."""
        now = self._clock()
        recent = sum(1 for at in self._attempts if now - at < WINDOW_SECONDS)
        return now >= self._next and recent < MAX_ATTEMPTS

    def observe_health(self, healthy: bool, proof: float | None) -> None:
        now = self._clock()
        if self._last_health_check is None or now - self._last_health_check > 90:
            self._healthy_since = None
        self._last_health_check = now
        if not healthy or proof is None or not 0 <= now - proof <= 90:
            self._healthy_since = None
            return
        if self._healthy_since is None:
            self._healthy_since = now
        if now - self._healthy_since >= HEALTHY_SECONDS:
            self._attempts.clear()
            self._next = 0.0
        if now - self._healthy_since >= ESCALATION_FORGIVE_SECONDS:
            self._last_fill = None
            self._rest_seconds = 0
