"""Heal an outbound LE connect that bluetoothd keeps aborting, with one device reset.

Seen on real hardware on 2026-12-16 (iPhone 15, iOS 27.3, BlueZ on Gentoo):
the Classic link stayed up for hours (calls, MAP and PBAP worked) while every
outbound ``Bearer.LE1.Connect`` ended after about 40 s in
``org.bluez.Error.Failed: le-connection-abort-by-local`` and the phone never
came back over the solicitation advertisement either. ANCS and the exact
battery level were gone for 3.5 hours. A single ``Device1.Disconnect`` (by
hand, ``bluetoothctl disconnect``) cleared it at once: Classic reconnected,
LE followed within seconds and ANCS was authorized again.

Between such attempts the bearer supervisor deliberately stops dialling and
leaves LE to the solicitation advertisement, so only a few failures pile up.
The symptom is therefore an LE outage with BR/EDR up throughout, LE never
connected in between, and at least ``STUCK_FAILURES`` failed outbound LE
connects, the first at least ``STUCK_SECONDS`` ago.

This module only *decides*, like ``profile_reset``: it counts the symptom,
applies the guards and the rate limit, and asks the bearer supervisor for the
same whole-device reconnect (``BearerSupervisor.reconnect_device_for_le``,
which is ``reset_profiles`` charged to the LE recovery budget). It never pages
a phone whose Classic link is down, and a busy phone (call, OBEX transfer or
message send, startup or pairing, a profile attempt, another reset or the
adapter recovery) postpones the reconnect until the next poll finds it idle.

The first automatic reconnect may happen as soon as the symptom holds; each
further one waits ``RETRY_SECONDS``, doubling up to ``RETRY_CAP_SECONDS``,
and needs a fresh failed LE connect after the previous one, so a reconnect
that did not help never loops. ``HEALTHY_SECONDS`` of a connected LE bearer
with authorized ANCS clears the escalation (the minimum spacing after the
last reconnect stays). The ``auto_profile_reset`` opt-out covers this too:
it is the same whole-device reset.

Log lines carry counts and durations only, never addresses or paths.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

# Failed outbound LE connects (BlueZ error or an InProgress timeout) with
# BR/EDR up and no LE link in between.
STUCK_FAILURES = 2
# How long ago the first of them must be.
STUCK_SECONDS = 600
# Minimum spacing between automatic reconnects; doubles while they do not
# help, up to the cap.
RETRY_SECONDS = 1800
RETRY_CAP_SECONDS = 7200
# LE connected with ANCS authorized this long proves health again.
HEALTHY_SECONDS = 300
# How long a reconnect gets to bring LE back before it counts as failed.
OUTCOME_SECONDS = 300


class LeConnectResetController:
    """Detect an outbound LE connect stuck in BlueZ and reconnect rarely."""

    def __init__(
        self,
        *,
        enabled: Callable[[], bool],
        reset: Callable[[], str],
        bredr_connected: Callable[[], bool],
        le_connected: Callable[[], bool],
        le_healthy: Callable[[], bool],
        busy: Callable[[], str],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._enabled = enabled
        self._reset = reset
        self._bredr_connected = bredr_connected
        self._le_connected = le_connected
        self._le_healthy = le_healthy
        self._busy = busy
        self._clock = clock
        self._failures = 0
        self._first_failure_at: float | None = None
        self._failures_since_reset = 0
        self._streak = 0
        self._last_reset_at: float | None = None
        self._next_reset_at = 0.0
        self._outcome_deadline: float | None = None
        self._healthy_since: float | None = None
        self._postponed_logged = False

    # ---- symptoms -----------------------------------------------------------

    def le_connect_failed(self) -> None:
        """One outbound LE connect failed or timed out."""
        if not self._bredr_connected():
            # Only failures next to a live Classic link point at BlueZ.
            self._clear_streak()
            return
        if self._first_failure_at is None:
            self._first_failure_at = self._clock()
        self._failures += 1
        self._failures_since_reset += 1
        log.debug("outbound iPhone LE connect failed (%d in a row)", self._failures)

    def poll(self) -> None:
        """Re-evaluate on the bearer supervisor's health tick."""
        now = self._clock()
        le = self._le_connected()
        self._observe_health(now, le)
        if self._outcome_deadline is not None:
            if le:
                self._outcome_deadline = None
                log.info("iPhone LE bearer is back after the device reconnect")
            elif now >= self._outcome_deadline:
                self._outcome_deadline = None
                log.info(
                    "the device reconnect did not bring the iPhone LE bearer "
                    "back; next automatic reconnect not before %d min",
                    max(0, int(self._next_reset_at - now)) // 60,
                )
            else:
                # Our own reconnect drops Classic; that must not end the streak.
                return
        if le or not self._bredr_connected():
            self._clear_streak()
            return
        if not self._stuck(now):
            return
        self._try_reset(now)

    # ---- decision -----------------------------------------------------------

    def _stuck(self, now: float) -> bool:
        return (
            self._failures >= STUCK_FAILURES
            and self._first_failure_at is not None
            and now - self._first_failure_at >= STUCK_SECONDS
            # A reconnect that did not help needs fresh evidence first.
            and (self._last_reset_at is None or self._failures_since_reset > 0)
            and now >= self._next_reset_at
        )

    def _try_reset(self, now: float) -> None:
        if not self._enabled():
            self._postpone("automatic reset is switched off")
            return
        blocked = self._busy()
        if blocked:
            self._postpone(blocked)
            return
        result = self._reset()
        if result != "started":
            self._postpone(result)
            return
        minutes = int(now - (self._first_failure_at or now)) // 60
        log.info(
            "iPhone LE connect failed %d times in %d min while BR/EDR is "
            "connected; reconnecting the device once",
            self._failures,
            minutes,
        )
        self._streak += 1
        wait = min(RETRY_SECONDS * 2 ** (self._streak - 1), RETRY_CAP_SECONDS)
        self._last_reset_at = now
        self._next_reset_at = now + wait
        self._outcome_deadline = now + OUTCOME_SECONDS
        self._failures_since_reset = 0
        self._postponed_logged = False

    def _postpone(self, why: str) -> None:
        if self._postponed_logged:
            log.debug("iPhone LE device reconnect still postponed: %s", why)
            return
        self._postponed_logged = True
        log.info(
            "iPhone LE connect looks stuck; postponing the device reconnect (%s)",
            why,
        )

    def _observe_health(self, now: float, le: bool) -> None:
        if not (le and self._le_healthy()):
            self._healthy_since = None
            return
        if self._healthy_since is None:
            self._healthy_since = now
        if self._streak and now - self._healthy_since >= HEALTHY_SECONDS:
            # Health ends the escalation; the base spacing since the last
            # automatic reconnect still applies.
            self._streak = 0
            if self._last_reset_at is not None:
                self._next_reset_at = min(
                    self._next_reset_at, self._last_reset_at + RETRY_SECONDS,
                )

    def _clear_streak(self) -> None:
        self._failures = 0
        self._first_failure_at = None
        self._failures_since_reset = 0
        self._postponed_logged = False
