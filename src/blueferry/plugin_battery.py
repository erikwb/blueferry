"""The iPhone's battery reported by a plugin (capability ``battery``, PLUGINS.md).

A plugin that knows the paired iPhone's battery (for example over lockdown
via Wi-Fi, while BlueFerry's Bluetooth LE link fails) answers
``Plugin1.GetPhoneBattery()`` (plugin API 1.7) with ``percent``,
``charging``, ``full`` and ``age_seconds`` and emits the content-free
``PhoneBatteryChanged()`` whenever it has read the phone again. The daemon
uses the value in ``Daemon._phone_status`` behind an exact LE level and the
USB level, ahead of the hands-free 20 % steps (source ``plugin``).

At most one plugin is used: the enabled one with the capability whose
``Id`` sorts first. The daemon follows the owner of that plugin's bus name
(``watch_name_owner``), checks that the owner runs as the same user, and
calls ``GetPhoneBattery`` on that unique connection when the owner appears
and on each ``PhoneBatteryChanged`` from it. It never starts the plugin
(no D-Bus activation) and polls nothing: a plugin that is not running
contributes nothing. A signal from any other sender only lets the daemon
re-read the manifests (cached for :data:`MANIFEST_TTL_SEC`), so a plugin
installed while the daemon runs is picked up, and is rate limited.

A value counts for :data:`MAX_AGE_SEC` after the plugin read it (its
``age_seconds`` plus the time since the reply arrived), the same bound the
USB level has. It goes at once when the plugin's connection leaves the bus
(it exits, or ``blueferry plugins disable`` stops it), when a reply says
nothing is known, and within :data:`RECHECK_SEC` when the plugin is
disabled or uninstalled without stopping. Malformed replies are ignored
(the previous value keeps its own expiry).

BlueFerry cannot verify that the value belongs to the paired iPhone; the
plugin is responsible for that. The plugin API does not expose the phone's
address. Every bus call here is asynchronous and runs on the GLib loop.
"""
from __future__ import annotations

import logging
import math
import os
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from blueferry import __version__
from blueferry.plugin_api import (
    CAPABILITY_PHONE_BATTERY,
    MAX_REPLY_BYTES,
    METHOD_GET_PHONE_BATTERY,
    OBJECT_PATH,
    PLUGIN_INTERFACE,
    SIGNAL_PHONE_BATTERY_CHANGED,
)
from blueferry.plugin_api.manifest import PluginManifest, discover
from blueferry.plugin_api.surfaces import SurfaceError, parse_phone_battery
from blueferry.plugin_prefs import disabled_plugins
from blueferry.usb_charging import MAX_LEVEL_AGE_SEC

log = logging.getLogger(__name__)

_DBUS = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
# GetStatus ``phone_battery_source`` when the level comes from a plugin.
SOURCE_PLUGIN = "plugin"
# A plugin's value counts this long after the plugin read it; the same bound
# as the USB level (three of its one-minute refreshes), so a plugin that
# reads every minute or two never flickers and a stale value goes soon.
MAX_AGE_SEC = MAX_LEVEL_AGE_SEC
# While a value is held: how often the manifests and the disabled list are
# checked again (files only), so disabling or uninstalling takes effect.
RECHECK_SEC = 30
MANIFEST_TTL_SEC = 30.0
FETCHES_PER_MINUTE = 12
# Signals from senders that are not the chosen plugin's owner, per sender.
LOOKUPS_PER_MINUTE = 12
LOOKUP_TIMEOUT_SEC = 2.0
FETCH_TIMEOUT_SEC = 5.0
MAX_SENDERS = 256


@dataclass(frozen=True, slots=True)
class PluginBatteryReading:
    """A validated plugin value. ``charging`` and ``full`` are True or None:
    ``phone_battery_charging`` false means "on this computer's cable, not
    charging" (USB), which a plugin's false does not say."""

    plugin_id: str
    plugin_name: str
    percent: int | None
    charging: bool | None
    full: bool | None
    # On the reader's clock.
    expires_at: float


def _same(first: PluginManifest | None, second: PluginManifest | None) -> bool:
    """The same plugin, also after its manifest was read again."""
    return first is not None and second is not None and (
        first.id, first.bus_name) == (second.id, second.bus_name)


def battery_plugins() -> list[PluginManifest]:
    """Manifests with ``battery``, by Id; files only, nothing is started."""
    found = discover(blueferry_version=__version__)
    return sorted(found.with_capability(CAPABILITY_PHONE_BATTERY), key=lambda plugin: plugin.id)


class PluginPhoneBattery:
    """Follow the chosen battery plugin and keep its latest valid value."""

    def __init__(
        self,
        bus: Any,
        *,
        on_change: Callable[[], None],
        schedule: Callable[..., int],
        cancel: Callable[[int], object],
        plugins: Callable[[], Sequence[PluginManifest]] = battery_plugins,
        disabled: Callable[[], frozenset[str]] = disabled_plugins,
        uid: int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._bus = bus
        self._on_change = on_change
        self._schedule = schedule
        self._cancel = cancel
        self._plugins = plugins
        self._disabled = disabled
        self._uid = os.getuid() if uid is None else uid
        self._clock = clock
        self._running = False
        self._match: Any = None
        self._selected: PluginManifest | None = None
        self._watch: Any = None
        # Verified unique name of the selected plugin; None while unknown.
        self._owner: str | None = None
        # Bumped whenever the owner or the selection changes: late replies
        # from before are dropped.
        self._generation = 0
        self._fetching = False
        self._again = False
        self._fetches: deque[float] = deque()
        self._lookups: dict[str, deque[float]] = {}
        self._manifests: list[PluginManifest] = []
        self._manifests_at = float("-inf")
        self._reading: PluginBatteryReading | None = None
        self._timer: int | None = None

    # ---- what the daemon reads ------------------------------------------------

    @property
    def reading(self) -> PluginBatteryReading | None:
        """The current value, or None (nothing, or older than MAX_AGE_SEC)."""
        reading = self._reading
        if reading is not None and self._clock() >= reading.expires_at:
            return None
        return reading

    @property
    def plugin_name(self) -> str | None:
        """The chosen plugin's name, whether or not it reports anything."""
        return self._selected.name if self._selected is not None else None

    # ---- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            self._match = self._bus.add_signal_receiver(
                self._on_signal, dbus_interface=PLUGIN_INTERFACE,
                signal_name=SIGNAL_PHONE_BATTERY_CHANGED, path=OBJECT_PATH,
                sender_keyword="sender",
            )
        except Exception:
            log.warning("could not watch plugins for the iPhone battery; they stay off")
            self._running = False
            return
        self._select(force=True)

    def stop(self) -> None:
        self._running = False
        self._generation += 1
        self._fetching = self._again = False
        if self._match is not None:
            try:
                self._match.remove()
            except Exception:
                log.debug("could not remove the plugin battery watch", exc_info=True)
            self._match = None
        self._unwatch()
        self._selected = None
        self._cancel_timer()
        self._reading = None

    # ---- choosing the plugin --------------------------------------------------

    def _candidates(self, *, force: bool = False) -> list[PluginManifest]:
        now = self._clock()
        if force or now - self._manifests_at >= MANIFEST_TTL_SEC:
            try:
                self._manifests = sorted(self._plugins(), key=lambda plugin: plugin.id)
            except Exception:
                log.debug("could not read plugin manifests", exc_info=True)
                self._manifests = []
            self._manifests_at = now
        try:
            disabled = self._disabled()
        except Exception:
            log.debug("could not read the disabled plugins", exc_info=True)
            return []
        return [plugin for plugin in self._manifests if plugin.id not in disabled]

    def _select(self, *, force: bool = False) -> None:
        """Pick the first enabled battery plugin; follow its owner."""
        if not self._running:
            return
        candidates = self._candidates(force=force)
        chosen = candidates[0] if candidates else None
        current = self._selected
        if chosen is not None and current is not None and _same(chosen, current):
            self._selected = chosen  # a renamed plugin keeps its value
            return
        if chosen is None and current is None:
            return
        self._unwatch()
        self._selected = chosen
        self._drop()
        if chosen is None:
            log.info("no plugin reports the iPhone battery any more")
            return
        log.info("using a plugin for the iPhone battery when Bluetooth has none")
        try:
            self._watch = self._bus.watch_name_owner(chosen.bus_name, self._owner_changed)
        except Exception:
            log.warning("could not follow the battery plugin's bus name")
            self._watch = None

    def _unwatch(self) -> None:
        self._generation += 1
        self._owner = None
        self._fetching = self._again = False
        if self._watch is not None:
            try:
                self._watch.cancel()
            except Exception:
                log.debug("could not stop following a plugin bus name", exc_info=True)
            self._watch = None

    def _owner_changed(self, owner: object) -> None:
        if not self._running or self._selected is None:
            return
        self._generation += 1
        self._owner = None
        self._fetching = self._again = False
        name = str(owner or "")
        if not name:
            self._drop()  # the plugin left the bus
            return
        self._drop()  # a new process: nothing from the old one counts
        generation, plugin = self._generation, self._selected

        def checked(uid: Any) -> None:
            if generation != self._generation or not _same(plugin, self._selected):
                return
            if int(uid) != self._uid:
                log.warning("ignoring a battery plugin run by another user")
                return
            self._owner = name
            self._fetch()

        self._call(
            *_DBUS, "GetConnectionUnixUser", "s", (name,), checked,
            lambda _error: None, timeout=LOOKUP_TIMEOUT_SEC,
        )

    # ---- signals and fetching -------------------------------------------------

    def _on_signal(self, *_args: object, sender: object = None) -> None:
        """New values wait in a plugin; the signal itself carries nothing."""
        if not self._running or not sender:
            return
        sender = str(sender)
        if self._owner is not None and sender == self._owner:
            self._select()
            if self._owner == sender:
                self._fetch()
            return
        if not self._admit_lookup(sender):
            return
        # Maybe a plugin installed or enabled since: re-read the manifests
        # (cached briefly). Values come only through the owner watch.
        self._select()

    def _admit_lookup(self, sender: str) -> bool:
        now = self._clock()
        window = self._lookups.get(sender)
        if window is None:
            if len(self._lookups) >= MAX_SENDERS:
                for stale in [name for name, times in self._lookups.items()
                              if not times or now - times[-1] > 60]:
                    del self._lookups[stale]
                while len(self._lookups) >= MAX_SENDERS:
                    self._lookups.pop(next(iter(self._lookups)))
            window = self._lookups[sender] = deque()
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= LOOKUPS_PER_MINUTE:
            return False
        window.append(now)
        return True

    def _fetch(self) -> None:
        owner, plugin = self._owner, self._selected
        if not self._running or owner is None or plugin is None:
            return
        if self._fetching:
            self._again = True
            return
        now = self._clock()
        while self._fetches and now - self._fetches[0] > 60:
            self._fetches.popleft()
        if len(self._fetches) >= FETCHES_PER_MINUTE:
            log.info("battery plugin signals too often; skipping a read")
            return
        self._fetches.append(now)
        self._fetching, self._again = True, False
        generation = self._generation

        def done() -> bool:
            if generation != self._generation:
                return False
            self._fetching = False
            return True

        def replied(text: object) -> None:
            if not done():
                return
            self._take(plugin, text)
            if self._again:
                self._fetch()

        def failed(error: object) -> None:
            if not done():
                return
            name = getattr(error, "get_dbus_name", lambda: "")() or type(error).__name__
            log.info("could not read the battery from the plugin: %s", name)
            if self._again:
                self._fetch()

        # On the verified unique name: a name handover cannot slip in values.
        self._call(
            owner, OBJECT_PATH, PLUGIN_INTERFACE, METHOD_GET_PHONE_BATTERY, "", (),
            replied, failed, timeout=FETCH_TIMEOUT_SEC,
        )

    def _call(self, *args: Any, **kwargs: Any) -> None:
        failure = args[-1]
        try:
            self._bus.call_async(*args, **kwargs)
        except Exception as error:
            failure(error)

    def _take(self, plugin: PluginManifest, text: object) -> None:
        if not isinstance(text, str) or len(text.encode("utf-8", "surrogatepass")) > (
                MAX_REPLY_BYTES):
            log.info("a battery plugin sent an unusable reply")
            return
        try:
            battery = parse_phone_battery(text)
        except SurfaceError:
            log.info("a battery plugin sent a malformed reply; ignoring it")
            return
        current = self._selected
        if current is None or not _same(plugin, current) or current.id in self._disabled_now():
            return
        now = self._clock()
        expires_at = now + MAX_AGE_SEC - battery.age_seconds
        reading = PluginBatteryReading(
            current.id, current.name, battery.percent,
            True if battery.charging is True else None,
            True if battery.full is True else None,
            expires_at,
        )
        if expires_at <= now or (
                reading.percent is None and reading.charging is None and reading.full is None):
            self._drop()
            return
        previous = self.reading
        changed = previous is None or (
            (previous.percent, previous.charging, previous.full)
            != (reading.percent, reading.charging, reading.full)
        )
        self._reading = reading
        self._arm()
        if changed:
            self._on_change()

    def _disabled_now(self) -> frozenset[str]:
        try:
            return self._disabled()
        except Exception:
            return frozenset({self._selected.id}) if self._selected is not None else frozenset()

    def _drop(self) -> None:
        had = self.reading is not None
        self._reading = None
        self._cancel_timer()
        if had:
            self._on_change()

    # ---- expiry and re-checks -------------------------------------------------

    def _arm(self) -> None:
        self._cancel_timer()
        reading = self._reading
        if reading is None or not self._running:
            return
        left = reading.expires_at - self._clock()
        self._timer = self._schedule(max(1, min(RECHECK_SEC, math.ceil(left))), self._tick)

    def _tick(self) -> bool:
        self._timer = None
        if not self._running:
            return False
        self._select(force=True)
        reading = self._reading
        if reading is not None and self._clock() >= reading.expires_at:
            log.info("the battery plugin's value is too old; dropping it")
            self._reading = None
            self._on_change()
        else:
            self._arm()
        return False

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            timer, self._timer = self._timer, None
            try:
                self._cancel(timer)
            except Exception:
                log.debug("could not cancel the plugin battery timer", exc_info=True)
