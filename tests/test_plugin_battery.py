"""The daemon's side of the ``battery`` capability, against a fake bus only."""
from __future__ import annotations

import json
import os

import pytest

from blueferry import plugin_battery as pb
from blueferry.plugin_api import METHOD_GET_PHONE_BATTERY, SIGNAL_PHONE_BATTERY_CHANGED
from blueferry.plugin_api.testing import manifest

FIRST = manifest("io.example.a_charging", capabilities="battery;", api_version="1.7")
SECOND = manifest("io.example.b_charging", capabilities="battery;card;", api_version="1.7")
PLUGIN_OWNER = ":1.40"


def _reply(percent=83, charging=None, full=None, age=0) -> str:
    return json.dumps(
        {"percent": percent, "charging": charging, "full": full, "age_seconds": age},
    )


class _Match:
    def __init__(self, bus) -> None:
        self.bus = bus

    def remove(self) -> None:
        self.bus.signal = None


class _Watch:
    def __init__(self, bus, name) -> None:
        self.bus, self.name = bus, name

    def cancel(self) -> None:
        self.bus.watches.pop(self.name, None)


class _Bus:
    """Records calls; replies come when a test answers them."""

    def __init__(self) -> None:
        self.signal = None
        self.signal_options: dict = {}
        self.watches: dict = {}
        self.calls: list[tuple] = []
        self.uid = os.getuid()

    def add_signal_receiver(self, handler, **options):
        self.signal, self.signal_options = handler, options
        return _Match(self)

    def watch_name_owner(self, name, callback):
        self.watches[name] = callback
        return _Watch(self, name)

    def call_async(self, destination, path, interface, method, signature, args,
                   reply, error, timeout=None):
        if method == "GetConnectionUnixUser":
            reply(self.uid)  # answered at once, like a quick bus
            return
        self.calls.append((destination, method, reply, error))

    def owner(self, name, owner) -> None:
        self.watches[name](owner)

    def answer(self, text) -> None:
        _destination, method, reply, _error = self.calls.pop(0)
        assert method == METHOD_GET_PHONE_BATTERY
        reply(text)


class _Timers:
    def __init__(self) -> None:
        self.pending: dict[int, tuple[int, object]] = {}
        self.next = 0

    def schedule(self, seconds, callback):
        self.next += 1
        self.pending[self.next] = (seconds, callback)
        return self.next

    def cancel(self, timer) -> None:
        self.pending.pop(timer, None)

    def fire(self) -> None:
        for timer in list(self.pending):
            _seconds, callback = self.pending.pop(timer)
            callback()


def _host(plugins=(FIRST,), disabled=frozenset()):
    bus, timers, now, changes = _Bus(), _Timers(), [1000.0], []
    state = {"plugins": list(plugins), "disabled": set(disabled)}
    host = pb.PluginPhoneBattery(
        bus, on_change=lambda: changes.append(1), schedule=timers.schedule,
        cancel=timers.cancel, plugins=lambda: state["plugins"],
        disabled=lambda: frozenset(state["disabled"]), clock=lambda: now[0],
    )
    host.start()
    return host, bus, timers, now, changes, state


def test_without_a_battery_plugin_nothing_is_watched_or_called() -> None:
    host, bus, timers, _now, changes, _state = _host(plugins=())
    assert bus.signal_options["signal_name"] == SIGNAL_PHONE_BATTERY_CHANGED
    assert bus.watches == {} and bus.calls == [] and timers.pending == {}
    assert host.reading is None and host.plugin_name is None and changes == []


def test_the_first_enabled_plugin_by_id_is_used() -> None:
    host, bus, *_rest = _host(plugins=(SECOND, FIRST))
    assert list(bus.watches) == [FIRST.bus_name]
    host.stop()
    host, bus, *_rest = _host(plugins=(SECOND, FIRST), disabled={FIRST.id})
    assert list(bus.watches) == [SECOND.bus_name]


def test_a_running_plugin_is_asked_on_its_own_connection_and_on_each_signal() -> None:
    host, bus, _timers, _now, changes, _state = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    assert bus.calls[0][0] == PLUGIN_OWNER  # the unique name, not the well-known one
    bus.answer(_reply(83, charging=True, full=False))
    reading = host.reading
    assert (reading.percent, reading.charging, reading.full) == (83, True, None)
    assert reading.plugin_name == "Example" and changes == [1]
    bus.signal(sender=PLUGIN_OWNER)
    bus.answer(_reply(83, charging=True))
    assert changes == [1]  # the same values: no republish
    bus.signal(sender=PLUGIN_OWNER)
    bus.answer(_reply(84, charging=True))
    assert host.reading.percent == 84 and changes == [1, 1]


def test_a_false_charging_flag_says_nothing() -> None:
    host, bus, *_rest = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(60, charging=False, full=False))
    assert (host.reading.charging, host.reading.full) == (None, None)
    bus.signal(sender=PLUGIN_OWNER)
    bus.answer(_reply(100, charging=False, full=True))
    assert host.reading.full is True


def test_a_signal_from_a_stranger_fetches_nothing() -> None:
    host, bus, *_rest = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(83))
    for _ in range(50):
        bus.signal(sender=":1.99")
    assert bus.calls == []
    assert host.reading.percent == 83


def test_a_plugin_run_by_another_user_is_ignored() -> None:
    host, bus, *_rest = _host()
    bus.uid = os.getuid() + 1
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.signal(sender=PLUGIN_OWNER)
    assert bus.calls == [] and host.reading is None


@pytest.mark.parametrize("text", [
    "garbage", _reply(101), _reply(True), json.dumps({"percent": 50}), 7, "x" * (600 * 1024),
])
def test_malformed_replies_are_ignored_and_the_old_value_kept(text) -> None:
    host, bus, *_rest = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(70))
    bus.signal(sender=PLUGIN_OWNER)
    bus.answer(text)
    assert host.reading.percent == 70


def test_the_value_expires_after_three_minutes_counting_the_plugins_own_age() -> None:
    host, bus, timers, now, changes, _state = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(70, age=60))
    assert pb.MAX_AGE_SEC == 180
    now[0] += 119
    assert host.reading is not None
    now[0] += 1
    assert host.reading is None  # 60 s old at receipt + 120 s since
    timers.fire()
    assert changes == [1, 1]  # shown, then dropped and republished
    # Already too old when it arrives: not used at all.
    bus.signal(sender=PLUGIN_OWNER)
    bus.answer(_reply(70, age=180))
    assert host.reading is None


def test_nothing_known_drops_the_value() -> None:
    host, bus, _timers, _now, changes, _state = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(70))
    bus.signal(sender=PLUGIN_OWNER)
    bus.answer(_reply(None))
    assert host.reading is None and changes == [1, 1]


def test_the_value_goes_when_the_plugin_leaves_the_bus_and_a_new_process_starts_over() -> None:
    host, bus, _timers, _now, changes, _state = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(70))
    bus.owner(FIRST.bus_name, "")
    assert host.reading is None and changes == [1, 1]
    bus.signal(sender=PLUGIN_OWNER)  # the old connection is a stranger now
    assert bus.calls == []
    bus.owner(FIRST.bus_name, ":1.41")
    bus.answer(_reply(71))
    assert host.reading.percent == 71


def test_a_reply_from_before_an_owner_change_is_dropped() -> None:
    host, bus, *_rest = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    stale = bus.calls.pop(0)
    bus.owner(FIRST.bus_name, ":1.41")
    stale[2](_reply(5))
    assert host.reading is None
    bus.answer(_reply(71))
    assert host.reading.percent == 71


def test_disabling_or_uninstalling_drops_the_value_on_the_next_check() -> None:
    host, bus, timers, _now, changes, state = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(70))
    assert max(seconds for seconds, _callback in timers.pending.values()) <= pb.RECHECK_SEC
    state["disabled"].add(FIRST.id)
    timers.fire()
    assert host.reading is None and changes == [1, 1]
    assert bus.watches == {}
    # Enabled again: picked up on the next signal from anyone.
    state["disabled"].clear()
    _now[0] += pb.MANIFEST_TTL_SEC
    bus.signal(sender=":1.77")
    assert list(bus.watches) == [FIRST.bus_name]
    # Uninstalled.
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(70))
    state["plugins"] = []
    timers.fire()
    assert host.reading is None and host.plugin_name is None


def test_a_reply_arriving_after_disabling_is_not_used() -> None:
    host, bus, _timers, _now, _changes, state = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    state["disabled"].add(FIRST.id)
    bus.answer(_reply(70))
    assert host.reading is None


def test_change_during_failed_read_still_fetches_the_new_value_once() -> None:
    host, bus, *_rest = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.signal(sender=PLUGIN_OWNER)
    bus.signal(sender=PLUGIN_OWNER)
    _destination, _method, _reply_handler, failed = bus.calls.pop()
    failed(TimeoutError())
    assert len(bus.calls) == 1
    bus.answer(_reply(61))
    assert host.reading.percent == 61
    assert bus.calls == []


def test_signals_are_coalesced_and_bounded() -> None:
    host, bus, _timers, now, _changes, _state = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    for _ in range(5):
        bus.signal(sender=PLUGIN_OWNER)
    assert len(bus.calls) == 1  # one read in flight; the rest coalesce
    bus.answer(_reply(70))
    assert len(bus.calls) == 1  # one more for the signals that came meanwhile
    bus.answer(_reply(71))
    for _ in range(40):
        bus.signal(sender=PLUGIN_OWNER)
        if bus.calls:
            bus.answer(_reply(72))
    assert bus.calls == []
    assert host.reading.percent == 72
    now[0] += 61
    bus.signal(sender=PLUGIN_OWNER)
    assert len(bus.calls) == 1


def test_stop_forgets_everything() -> None:
    host, bus, timers, *_rest = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    bus.answer(_reply(70))
    host.stop()
    assert host.reading is None and bus.signal is None and bus.watches == {}
    assert timers.pending == {}


def test_rereading_the_manifests_keeps_a_reply_in_flight() -> None:
    from dataclasses import replace

    host, bus, _timers, now, _changes, state = _host()
    bus.owner(FIRST.bus_name, PLUGIN_OWNER)
    # The manifest is read again (a new object, a new name) while the
    # read is on its way: the reply still counts, under the new name.
    state["plugins"] = [replace(FIRST, name="Renamed")]
    now[0] += pb.MANIFEST_TTL_SEC
    bus.signal(sender=PLUGIN_OWNER)
    bus.answer(_reply(70))
    assert host.reading.percent == 70 and host.reading.plugin_name == "Renamed"
