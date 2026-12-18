"""Plugin API 1.7: a plugin reports the paired iPhone's battery (``battery``).

In-process only: the SDK service, its client and FakeHost, no bus.
"""
from __future__ import annotations

import json

import pytest

from blueferry.plugin_api import (
    API_MINOR,
    CAPABILITY_PHONE_BATTERY,
    KNOWN_CAPABILITIES,
    METHOD_GET_PHONE_BATTERY,
    PLUGIN_INTERFACE,
    SIGNAL_PHONE_BATTERY_CHANGED,
)
from blueferry.plugin_api import surfaces as sf
from blueferry.plugin_api.client import PluginClient, PluginError
from blueferry.plugin_api.manifest import ManifestError
from blueferry.plugin_api.service import CardService, PhoneBatteryService
from blueferry.plugin_api.testing import FakeHost, ScriptedTransport, inline_service, manifest

# Check the published contract even when the SDK later advances.
SINCE = 7


def _manifest(capabilities: str = "battery;card;"):
    return manifest(
        "io.example.charging", capabilities=capabilities, api_version=f"1.{SINCE}",
    )


class _Charging(PhoneBatteryService, CardService):
    def card_items(self):
        return [sf.CardItem("buds", "Earbuds", glance="60 %")]


def test_api_17_keeps_accessory_glances_separate_from_phone_battery() -> None:
    service, _now = _service()
    host = FakeHost(service)
    service.set_phone_battery(83, charging=True)
    assert host.phone_battery().percent == 83
    assert [item.glance for item in host.glances()] == ["60 %"]
    service.clear_phone_battery()
    assert [item.glance for item in host.glances()] == ["60 %"]


def _service(now: list[float] | None = None):
    clock = now if now is not None else [100.0]
    return inline_service(_Charging, _manifest(), clock=lambda: clock[0]), clock


def test_the_capability_and_its_members_are_known() -> None:
    assert CAPABILITY_PHONE_BATTERY == "battery"
    assert CAPABILITY_PHONE_BATTERY in KNOWN_CAPABILITIES
    assert _manifest().has("battery")
    assert _manifest("battery;").capabilities == ("battery",)
    method = PhoneBatteryService.GetPhoneBattery
    assert method._dbus_interface == PLUGIN_INTERFACE
    assert METHOD_GET_PHONE_BATTERY == method.__name__
    # The signal carries nothing; the value is fetched by the host.
    signal = PhoneBatteryService.PhoneBatteryChanged
    assert SIGNAL_PHONE_BATTERY_CHANGED == signal.__name__
    assert signal._dbus_signature == ""
    assert signal._dbus_interface == PLUGIN_INTERFACE


def test_a_manifest_needing_the_next_minor_is_still_ignored() -> None:
    newer = f"1.{API_MINOR + 1}"
    with pytest.raises(ManifestError, match=rf"needs plugin API {newer}; "):
        manifest("io.example.charging", capabilities="battery;", api_version=newer)


def test_nothing_known_answers_all_null() -> None:
    service, _now = _service()
    host = FakeHost(service)
    battery = host.phone_battery()
    assert battery == sf.PhoneBattery(None, None, None, 0)
    assert battery.known is False


def test_set_phone_battery_signals_and_the_host_fetches_with_the_age() -> None:
    service, now = _service()
    host = FakeHost(service)
    service.set_phone_battery(83, charging=True, full=False)
    assert host.phone_batteries == [sf.PhoneBattery(83, True, False, 0)]
    now[0] += 42.7
    assert host.phone_battery() == sf.PhoneBattery(83, True, False, 42)
    # Read again, nothing changed: still a signal, the age starts over.
    service.set_phone_battery(83, charging=True, full=False)
    assert host.phone_batteries[-1].age_seconds == 0
    service.clear_phone_battery()
    assert host.phone_batteries[-1] == sf.PhoneBattery()


def test_a_value_too_old_for_the_field_is_not_sent() -> None:
    service, now = _service()
    service.PhoneBatteryChanged = lambda: None
    service.set_phone_battery(50)
    now[0] += sf.MAX_PHONE_BATTERY_AGE_FIELD + 5
    assert service.phone_battery() is None
    assert json.loads(sf.phone_battery_json(service.phone_battery()))["percent"] is None


@pytest.mark.parametrize("values", [
    (101, None, None), (-1, None, None), (True, None, None), (50.0, None, None),
    ("50", None, None), (50, "yes", None), (50, None, 1),
])
def test_the_plugin_side_rejects_bad_values_early(values) -> None:
    service, _now = _service()
    service.PhoneBatteryChanged = lambda: None
    with pytest.raises(ValueError):
        service.set_phone_battery(*values)
    with pytest.raises(ValueError):
        sf.PhoneBattery(50, age_seconds=-1)


def test_a_dict_from_an_overridden_hook_is_checked_too() -> None:
    class Own(PhoneBatteryService):
        def phone_battery(self):
            return {"percent": 140, "charging": None, "full": None, "age_seconds": 0}

    host = FakeHost(inline_service(Own, _manifest("battery;")))
    with pytest.raises(PluginError):
        host.phone_battery()


GOOD = {"percent": 77, "charging": False, "full": None, "age_seconds": 12}


@pytest.mark.parametrize("reply", [
    "not json", "[]", "null", json.dumps({**GOOD, "percent": 101}),
    json.dumps({**GOOD, "percent": -1}), json.dumps({**GOOD, "percent": True}),
    json.dumps({**GOOD, "percent": 77.0}), json.dumps({**GOOD, "percent": "77"}),
    json.dumps({**GOOD, "charging": 1}), json.dumps({**GOOD, "full": "false"}),
    json.dumps({**GOOD, "age_seconds": -1}), json.dumps({**GOOD, "age_seconds": 1.5}),
    json.dumps({**GOOD, "age_seconds": None}), json.dumps({**GOOD, "age_seconds": False}),
    json.dumps({**GOOD, "age_seconds": sf.MAX_PHONE_BATTERY_AGE_FIELD + 1}),
    json.dumps({key: value for key, value in GOOD.items() if key != "full"}),
    json.dumps({key: value for key, value in GOOD.items() if key != "age_seconds"}),
    17,
])
def test_the_host_side_parse_is_strict(reply) -> None:
    with pytest.raises(sf.SurfaceError):
        sf.parse_phone_battery(reply)
    client = PluginClient(
        _manifest(), transport=ScriptedTransport({METHOD_GET_PHONE_BATTERY: reply}),
    )
    with pytest.raises(PluginError):
        client.phone_battery()


def test_unknown_keys_are_ignored_and_null_means_unknown() -> None:
    parsed = sf.parse_phone_battery(json.dumps({**GOOD, "source": "wifi"}))
    assert parsed == sf.PhoneBattery(77, False, None, 12)
    assert sf.parse_phone_battery(
        json.dumps({"percent": None, "charging": None, "full": None, "age_seconds": 0}),
    ).known is False
