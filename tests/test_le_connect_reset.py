"""Stuck outbound LE connect: detection, guards, rate limit and the reset.

Everything runs against fakes: a manual clock and timer queue, an injected
connect/disconnect pair for the bearer supervisor and no bus at all.
"""
from __future__ import annotations

import logging
import re
from types import SimpleNamespace

import dbus
import pytest

from blueferry.bearer_supervisor import PROFILE_RESET_SETTLE_SECONDS, BearerSupervisor
from blueferry.daemon import Daemon
from blueferry.le_connect_reset import (
    HEALTHY_SECONDS,
    OUTCOME_SECONDS,
    RETRY_CAP_SECONDS,
    RETRY_SECONDS,
    STUCK_SECONDS,
    LeConnectResetController,
)
from blueferry.tether import CONNECTED, OFF, TetherController

ABORT = "org.bluez.Error.Failed"
MAC = "78:A7:C7:00:11:22"
PATH = "/org/bluez/hci0/dev_78_A7_C7_00_11_22"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Harness:
    def __init__(self, *, enabled=True, result="started", busy=None) -> None:
        self.clock = Clock()
        self.resets = 0
        self.reset_times: list[float] = []
        self.result = result
        self.enabled = enabled
        self.bredr = True
        self.le = False
        self.healthy = False
        self.busy = ""
        self.subject = LeConnectResetController(
            enabled=lambda: self.enabled,
            reset=self._reset,
            bredr_connected=lambda: self.bredr,
            le_connected=lambda: self.le,
            le_healthy=lambda: self.healthy,
            busy=busy or (lambda: self.busy),
            clock=self.clock,
        )

    def _reset(self) -> str:
        if self.result == "started":
            self.resets += 1
            self.reset_times.append(self.clock.now)
        return self.result

    def advance(self, seconds: float, *, step: float = 5) -> None:
        """Let time pass with the supervisor's five-second poll."""
        end = self.clock.now + seconds
        while self.clock.now < end:
            self.clock.now = min(end, self.clock.now + step)
            self.subject.poll()

    def fail(self) -> None:
        self.subject.le_connect_failed()
        self.subject.poll()

    def stick(self) -> None:
        """Two failures, the first STUCK_SECONDS ago: the observed pattern."""
        self.fail()
        self.advance(60)
        self.fail()
        self.advance(STUCK_SECONDS - 60)

    def reconnect_without_le(self) -> None:
        """The device reset drops and restores Classic; LE stays down."""
        self.bredr = False
        self.advance(10)
        self.bredr = True
        self.advance(OUTCOME_SECONDS)


def _info(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records
        if r.name == "blueferry.le_connect_reset" and r.levelno >= logging.INFO
    ]


# ---- detection ------------------------------------------------------------------

def test_two_failures_over_ten_minutes_trigger_one_reconnect(caplog) -> None:
    caplog.set_level(logging.INFO, logger="blueferry.le_connect_reset")
    h = Harness()
    h.fail()
    h.advance(60)
    h.fail()
    h.advance(STUCK_SECONDS - 70)
    assert h.resets == 0  # not before the first failure is ten minutes old
    h.advance(10)
    assert h.resets == 1
    assert _info(caplog) == [
        "iPhone LE connect failed 2 times in 10 min while BR/EDR is connected; "
        "reconnecting the device once"
    ]
    h.advance(600)
    assert h.resets == 1


def test_one_failure_alone_is_not_enough() -> None:
    h = Harness()
    h.fail()
    h.advance(3 * 3600)
    assert h.resets == 0


def test_not_while_bredr_is_down() -> None:
    h = Harness()
    h.bredr = False
    h.fail()
    h.advance(60)
    h.fail()
    h.advance(STUCK_SECONDS)
    assert h.resets == 0

    # A Classic drop in between ends the streak, too.
    h.bredr = True
    h.fail()
    h.advance(60)
    h.bredr = False
    h.advance(5)
    h.bredr = True
    h.fail()
    h.advance(STUCK_SECONDS - 60)
    assert h.resets == 0
    h.advance(60)
    assert h.resets == 0
    h.fail()  # the second failure of a new streak
    h.advance(STUCK_SECONDS)
    assert h.resets == 1


def test_not_when_le_connected_in_between() -> None:
    h = Harness()
    h.fail()
    h.advance(60)
    h.le = True
    h.advance(5)
    h.le = False
    h.fail()
    h.advance(STUCK_SECONDS)
    assert h.resets == 0


def test_switched_off_never_resets(caplog) -> None:
    caplog.set_level(logging.INFO, logger="blueferry.le_connect_reset")
    h = Harness(enabled=False)
    h.stick()
    h.advance(3600)
    assert h.resets == 0
    assert _info(caplog) == [
        "iPhone LE connect looks stuck; postponing the device reconnect "
        "(automatic reset is switched off)"
    ]


# ---- busy -----------------------------------------------------------------------

@pytest.mark.parametrize("reason", ["call-active", "obex-transfer"])
def test_busy_postpones_and_resets_afterwards(caplog, reason) -> None:
    caplog.set_level(logging.INFO, logger="blueferry.le_connect_reset")
    h = Harness()
    h.busy = reason
    h.stick()
    h.advance(1800)
    assert h.resets == 0
    h.busy = ""
    h.advance(5)
    assert h.resets == 1
    messages = _info(caplog)
    assert messages[0] == (
        f"iPhone LE connect looks stuck; postponing the device reconnect ({reason})"
    )
    assert len(messages) == 2  # postponed once, then the trigger


def test_supervisor_refusal_postpones_too() -> None:
    h = Harness(result="in-progress")
    h.stick()
    assert h.resets == 0
    h.result = "started"
    h.advance(5)
    assert h.resets == 1


# ---- rate limit -----------------------------------------------------------------

def test_failed_reconnect_does_not_loop_without_fresh_failure(caplog) -> None:
    caplog.set_level(logging.INFO, logger="blueferry.le_connect_reset")
    h = Harness()
    h.stick()
    assert h.resets == 1
    h.reconnect_without_le()
    assert _info(caplog)[-1] == (
        "the device reconnect did not bring the iPhone LE bearer back; next "
        "automatic reconnect not before 25 min"
    )
    # Long past the slot, but no new LE attempt failed: nothing happens.
    h.advance(3 * 3600)
    assert h.resets == 1
    h.fail()
    assert h.resets == 2


def test_escalates_from_thirty_minutes_to_a_two_hour_cap() -> None:
    h = Harness()
    h.stick()
    assert h.resets == 1
    started = h.clock.now
    expected = [RETRY_SECONDS, 2 * RETRY_SECONDS, RETRY_CAP_SECONDS, RETRY_CAP_SECONDS]
    for count, wait in enumerate(expected, start=2):
        h.reconnect_without_le()
        h.fail()
        h.advance(started + wait - h.clock.now - 5)
        assert h.resets == count - 1, wait
        h.advance(5)
        assert h.resets == count, wait
        started = h.clock.now
    assert RETRY_CAP_SECONDS == 7200


def test_proven_health_clears_the_escalation(caplog) -> None:
    caplog.set_level(logging.INFO, logger="blueferry.le_connect_reset")
    h = Harness()
    h.stick()
    h.reconnect_without_le()
    h.fail()
    while h.resets < 2:
        h.advance(5)
    assert h.clock.now - h.reset_times[0] <= RETRY_SECONDS + 5
    # The next slot would now be an hour away.
    # This time LE comes back with ANCS authorized and stays healthy.
    h.bredr = False
    h.advance(5)
    h.bredr = True
    h.le = True
    h.healthy = True
    h.advance(10)
    assert _info(caplog)[-1] == "iPhone LE bearer is back after the device reconnect"
    h.advance(HEALTHY_SECONDS)
    reset_at = h.reset_times[-1]
    h.le = False
    h.healthy = False
    h.fail()
    h.advance(60)
    h.fail()
    # Thirty minutes after the last reconnect again, not sixty.
    h.advance(reset_at + RETRY_SECONDS - h.clock.now - 5)
    assert h.resets == 2
    h.advance(10)
    assert h.resets == 3


def test_short_health_does_not_clear_the_escalation() -> None:
    h = Harness()
    h.stick()
    h.reconnect_without_le()
    h.fail()
    h.advance(RETRY_SECONDS)
    assert h.resets == 2
    second = h.reset_times[-1]
    h.le = True
    h.healthy = True
    h.advance(HEALTHY_SECONDS - 30)
    h.le = False
    h.healthy = False
    h.fail()
    h.advance(60)
    h.fail()
    h.advance(second + 2 * RETRY_SECONDS - h.clock.now - 5)
    assert h.resets == 2
    h.advance(10)
    assert h.resets == 3


# ---- with the real bearer supervisor -----------------------------------------------

class Timers:
    def __init__(self) -> None:
        self.entries: dict[int, tuple[int, object]] = {}
        self._next = 1

    def schedule(self, delay, callback) -> int:
        source = self._next
        self._next += 1
        self.entries[source] = (delay, callback)
        return source

    def cancel(self, source) -> None:
        self.entries.pop(source, None)

    def count(self, delay) -> int:
        return sum(1 for wanted, _callback in self.entries.values() if wanted == delay)

    def fire(self, delay) -> None:
        for source, (wanted, callback) in list(self.entries.items()):
            if wanted == delay:
                self.entries.pop(source, None)
                if callback() and delay == 5:
                    self.entries[source] = (wanted, callback)


class Stack:
    """BearerSupervisor + controller wired as the daemon does."""

    def __init__(self) -> None:
        self.clock = Clock()
        self.timers = Timers()
        self.state = {"bredr": True, "le": False}
        self.calls: list[tuple[str, str]] = []
        self.pending: list[tuple] = []
        self.busy = ""
        self.supervisor = BearerSupervisor(
            PATH,
            le_enabled=True,
            read_connected=self.state.get,
            connect=self._connect,
            disconnect=self._disconnect,
            # Solicitation is not on air, so the supervisor keeps dialling LE,
            # within its backoff and recovery budget.
            inbound_le_primed=lambda: False,
            on_le_connect_failed=lambda: self.controller.le_connect_failed(),
            on_poll=lambda: self.controller.poll(),
            schedule=self.timers.schedule,
            cancel=self.timers.cancel,
            clock=self.clock,
        )
        self.controller = LeConnectResetController(
            enabled=lambda: True,
            reset=self.supervisor.reconnect_device_for_le,
            bredr_connected=lambda: self.supervisor.bredr_connected,
            le_connected=lambda: self.supervisor.le_connected,
            le_healthy=lambda: False,
            busy=lambda: self.busy,
            clock=self.clock,
        )

    def _connect(self, kind, ok, err) -> None:
        self.calls.append(("connect", kind))
        if kind == "le":
            err(dbus.exceptions.DBusException(
                f"le-connection-abort-by-local ({MAC} {PATH})", name=ABORT,
            ))
        else:
            ok()

    def _disconnect(self, kind, ok, _err) -> None:
        self.calls.append(("disconnect", kind))
        self.pending.append(ok)

    def run(self, seconds: int) -> None:
        for _ in range(seconds // 5):
            self.clock.now += 5
            self.timers.fire(3)
            self.timers.fire(5)


def test_supervisor_reports_failures_and_runs_the_device_reset(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    stack = Stack()
    stack.supervisor.start()
    stack.run(STUCK_SECONDS + 120)
    le_dials = stack.calls.count(("connect", "le"))
    assert le_dials >= 2
    assert ("disconnect", "device") in stack.calls

    # The reset runs through reset_profiles' mechanics.
    stack.state["bredr"] = False
    stack.pending.pop()()
    stack.timers.fire(PROFILE_RESET_SETTLE_SECONDS)
    assert stack.calls[-1] == ("connect", "bredr")

    for record in caplog.records:
        if record.name != "blueferry.le_connect_reset":
            continue
        text = record.getMessage()
        assert MAC not in text and "/org/bluez" not in text
        assert not re.search(r"([0-9A-F]{2}[:_]){5}", text, re.IGNORECASE)


def test_supervisor_busy_call_postpones_the_device_reset() -> None:
    stack = Stack()
    stack.busy = "call-active"
    stack.supervisor.start()
    stack.run(STUCK_SECONDS + 120)
    assert ("disconnect", "device") not in stack.calls
    stack.busy = ""
    stack.run(400)
    assert ("disconnect", "device") in stack.calls


def test_device_reset_for_le_is_charged_to_the_le_budget() -> None:
    stack = Stack()
    stack.supervisor.start()
    budget = stack.supervisor._le_recovery_budget
    while budget.take():
        pass
    assert stack.supervisor.reconnect_device_for_le() == "le-budget"
    assert ("disconnect", "device") not in stack.calls


def test_device_reset_waits_out_an_escalated_budget_rest(caplog) -> None:
    caplog.set_level(logging.INFO)
    stack = Stack()
    budget = stack.supervisor._le_recovery_budget
    # Two filled windows in a row: the budget rests for 30 min after the last.
    for start in (0, 810):
        for offset in (0, 30, 90, 210):
            stack.clock.now = 1000 + start + offset
            assert budget.take()
    rest_end = stack.clock.now + 1800
    stack.supervisor.start()
    stack.run(5)
    # The supervisor cannot dial during the rest; report the stuck symptom.
    stack.controller.le_connect_failed()
    stack.run(STUCK_SECONDS)
    stack.controller.le_connect_failed()
    stack.run(int(rest_end - stack.clock.now) - 10)
    assert stack.clock.now < rest_end
    assert ("disconnect", "device") not in stack.calls
    assert ("connect", "le") not in stack.calls
    postponed = [line for line in _info(caplog) if "postponing the device reconnect" in line]
    assert postponed == [
        "iPhone LE connect looks stuck; postponing the device reconnect (le-budget)",
    ]
    # Refusals did not start the controller's own 30 min spacing: the
    # reconnect follows within a minute of the rest ending.
    stack.run(70)
    assert ("disconnect", "device") in stack.calls


# ---- daemon busy reasons ---------------------------------------------------------

def _daemon(**overrides) -> SimpleNamespace:
    values = dict(
        _initializing=False,
        _adapter_discovering=False,
        bluez_health=SimpleNamespace(unresponsive=False),
        recovery=SimpleNamespace(active=False),
        calls=SimpleNamespace(in_call=False),
        obex_worker=SimpleNamespace(busy=False),
        bearers=SimpleNamespace(le_outbound_held=False),
        tether=SimpleNamespace(link_alive=lambda: False, probe_link=lambda: None),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"_initializing": True}, "starting-up"),
        ({"_adapter_discovering": True}, "discovering"),
        ({"bluez_health": SimpleNamespace(unresponsive=True)}, "bluez-unresponsive"),
        ({"recovery": SimpleNamespace(active=True)}, "recovery"),
        ({"calls": SimpleNamespace(in_call=True)}, "call-active"),
        ({"obex_worker": SimpleNamespace(busy=True)}, "obex-transfer"),
        ({"bearers": SimpleNamespace(le_outbound_held=True)}, "profile-attempt"),
        (
            {"tether": SimpleNamespace(link_alive=lambda: True, probe_link=lambda: None)},
            "tethering",
        ),
        ({}, ""),
    ],
)
def test_daemon_busy_reasons(override, reason) -> None:
    assert Daemon._le_connect_reset_busy(_daemon(**override)) == reason


# ---- Bluetooth tether --------------------------------------------------------------

class _LinkWatch:
    """Stands in for NetworkLinkWatch: records probes, the test answers them."""

    def __init__(self) -> None:
        self.probes = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def probe(self) -> None:
        self.probes += 1


class _NoRenames:
    """No /sys/class/net: a vanished interface was not renamed either."""

    def find_bluetooth(self, _index) -> str:
        return ""

    def index(self, _name) -> int | None:
        return None


class TetherStack:
    """The real controller and tether behind the daemon's busy check."""

    def __init__(self) -> None:
        self.h = Harness(busy=lambda: Daemon._le_connect_reset_busy(self.daemon))
        self.interfaces = {"bnep7"}
        self.watch = _LinkWatch()
        self.tether = TetherController(
            lambda *_a: None,
            link_watch=self.watch,  # type: ignore[arg-type]
            enabled=True,
            schedule=lambda *_a: 0,
            cancel=lambda _source: None,
            clock=self.h.clock,
            interface_exists=lambda name: name in self.interfaces,
            net=_NoRenames(),  # type: ignore[arg-type]
        )
        self.tether.start()
        self.tether.observe_link(True, "bnep7")
        assert self.tether.state == CONNECTED
        self.daemon = _daemon(tether=self.tether)


def test_live_tether_postpones_the_device_reconnect_until_it_ends(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    s = TetherStack()
    s.h.stick()
    s.h.advance(1800)
    assert s.h.resets == 0
    # Every decision re-reads the link from BlueZ, as adapter recovery does.
    assert s.watch.probes > 0
    assert _info(caplog) == [
        "iPhone LE connect looks stuck; postponing the device reconnect (tethering)",
    ]
    # No identifiers: neither the interface name nor the phone's address.
    text = caplog.text
    assert "bnep7" not in text and MAC not in text and MAC.lower() not in text

    # BlueZ answers a probe: the PAN link is down. The next poll goes ahead.
    s.tether.observe_link(False, "")
    assert s.tether.state == OFF
    s.h.advance(5)
    assert s.h.resets == 1


def test_stale_connected_tether_does_not_postpone() -> None:
    s = TetherStack()
    # Still "connected" as far as the tether knows, but bnep7 left the kernel.
    s.interfaces.clear()
    assert s.tether.state == CONNECTED
    s.h.stick()
    s.h.advance(5)
    assert s.h.resets == 1


def test_tether_gone_from_the_kernel_releases_a_postponed_reconnect() -> None:
    s = TetherStack()
    s.h.stick()
    s.h.advance(600)
    assert s.h.resets == 0
    s.interfaces.clear()  # the link died before BlueZ said so
    s.h.advance(5)
    assert s.h.resets == 1
