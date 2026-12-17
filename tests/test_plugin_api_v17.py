"""Plugin API 1.7: the optional ``glance`` of a card item."""
from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from blueferry.plugin_api import API_MINOR
from blueferry.plugin_api import surfaces as sf
from blueferry.plugin_api.manifest import ManifestError
from blueferry.plugin_api.service import CardService
from blueferry.plugin_api.testing import FakeHost, inline_service, manifest


def _manifest(version: str = "1.7"):
    return manifest("io.example.buds", capabilities="card;", api_version=version)


class _Buds(CardService):
    def card_items(self):
        return [
            sf.CardItem("buds", "Buds Pro", icon="audio-headphones", glance="L 90 % · R 80 %"),
            sf.CardItem("case", "Case", icon="battery", glance="  55 %\n"),
            sf.CardItem("note", "Firmware 1.2 available"),
            sf.CardItem("third", "Third", glance="12 %"),
        ]


def test_the_minor_is_seven_and_a_newer_manifest_is_ignored() -> None:
    assert API_MINOR == 7
    assert _manifest().api_minor == 7
    with pytest.raises(ManifestError, match=r"needs plugin API 1\.8; this BlueFerry supports 1\.7"):
        _manifest("1.8")


def test_glance_is_serialised_only_when_set() -> None:
    assert "glance" not in sf.CardItem("a", "A").to_dict()
    assert "glance" not in sf.CardItem("a", "A", glance=" \n").to_dict()
    assert sf.CardItem("a", "A", glance="100 %").to_dict()["glance"] == "100 %"
    # Cut to the limit, one line, before it leaves the plugin.
    long = sf.CardItem("a", "A", glance="x" * 50 + "\x1b[31m").to_dict()["glance"]
    assert long == "x" * sf.MAX_GLANCE


def test_glance_is_parsed_as_short_plain_text() -> None:
    items = sf.parse_card_items(json.dumps({"items": [
        {"id": "a", "title": "A", "glance": "<b>100 %</b>‮" + "9" * 30},
        {"id": "b", "title": "B", "glance": 100},
        {"id": "c", "title": "C", "glance": ["1"]},
        {"id": "d", "title": "D", "glance": "\n\t"},
        {"id": "e", "title": "E"},
    ]}))
    # Markup stays literal text for the clients' plain-text labels; the
    # direction override is no printable character.
    assert items[0].glance == ("<b>100 %</b> " + "9" * 30)[:sf.MAX_GLANCE]
    assert [item.glance for item in items[1:]] == [None, None, None, None]


@given(st.text(max_size=200))
def test_any_glance_parses_to_at_most_one_short_line(text: str) -> None:
    item = sf.parse_card_items({"items": [{"id": "a", "title": "A", "glance": text}]})[0]
    assert item.glance is None or (
        0 < len(item.glance) <= sf.MAX_GLANCE and item.glance.isprintable()
        and item.glance == item.glance.strip())


def test_an_older_reply_without_glance_parses_as_before() -> None:
    reply = {"items": [{"id": "a", "title": "A", "icon": "x", "subtitle": "s", "actions": []}]}
    assert sf.parse_card_items(reply) == [sf.CardItem("a", "A", "x", "s", ())]


def test_fake_host_shows_the_first_two_glances_of_a_plugin() -> None:
    host = FakeHost(inline_service(_Buds, _manifest()))
    assert [(item.id, item.glance) for item in host.glances()] == [
        ("buds", "L 90 % · R 80 %"), ("case", "55 %")]
    assert sf.MAX_GLANCES_PER_PLUGIN == 2
    assert host.card_items()[3].glance == "12 %"  # still on the card
