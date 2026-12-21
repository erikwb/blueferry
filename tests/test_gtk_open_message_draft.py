"""GTK: opening a message with a draft puts the draft in the composer."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.gtk_broadway import run_scenario


@pytest.mark.parametrize("scenario", ["after-load", "already-loaded"])
def test_gtk_open_message_draft(tmp_path, scenario):
    run_scenario(tmp_path, str(Path(__file__).resolve()), scenario)


def test_gtk_read_refresh_keeps_scrolled_conversation(tmp_path):
    run_scenario(tmp_path, str(Path(__file__).resolve()), "scroll")


JORDAN = {
    "key": "address:phone:15551111111", "name": "Jordan", "recipients": ["+15551111111"],
    "reply_ready": True, "last_ts": "2026-11-10T18:00:00Z",
    "messages": [{
        "handle": "1", "body": "you coming?", "timestamp": "2026-11-10T18:00:00Z",
        "outgoing": False, "read": True, "address": "+15551111111",
    }],
}


def _exercise(scenario):
    from blueferry.models import Thread
    from blueferry.ui.conversations import Adw, ConversationsPage, Gtk
    from tests.test_gtk_group_members import FakeClient
    from tests.test_gtk_phone_card import _settle

    Adw.init()
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    client = FakeClient()
    page = ConversationsPage(client, lambda _message: None)
    window = Adw.Window(content=page, default_width=900, default_height=700)
    window.present()
    _settle()
    try:
        if scenario == "scroll":
            from dataclasses import replace

            threads = [Thread.from_dict({
                **JORDAN, "key": str(i), "name": f"Person {i}",
                "messages": [dict(JORDAN["messages"][0], handle=str(j), read=False)
                             for j in range(40 if i == 15 else 1)],
            }) for i in range(35)]
            client.take("threads")[1](threads)
            _settle()
            window.allocate(900, 700, -1, None)
            inbox = page._thread_list.get_parent().get_vadjustment()
            inbox.set_value(800)
            selected = page._thread_list.get_row_at_index(15)
            page._thread_list.select_row(selected)
            _settle()
            window.allocate(900, 700, -1, None)
            timeline = page._msg_scroll.get_vadjustment()
            end = timeline.get_upper() - timeline.get_page_size()
            assert end > 0 and abs(timeline.get_value() - end) < 1, (timeline.get_value(), end)
            timeline.set_value(120)
            position = inbox.get_value()
            assert position > 0
            first = page._msg_list.get_first_child()
            threads[15] = replace(threads[15], messages=tuple(
                replace(message, read=True) for message in threads[15].messages
            ))
            page._apply_threads(threads)
            _settle()
            assert page._thread_list.get_selected_row() is selected
            assert not selected.name_label.has_css_class("heading")
            assert inbox.get_value() == position
            assert timeline.get_value() == 120
            assert page._msg_list.get_first_child() is first
            return
        if scenario == "already-loaded":
            client.take("threads")[1]([Thread.from_dict(JORDAN)])
            _settle()
            page.open_message("1", "on my way")
        else:
            page.open_message("1", "on my way")
            _settle()
            while "threads" in client.names():
                client.take("threads")[1]([Thread.from_dict(JORDAN)])
                _settle()
        _settle()
        assert page._state.selected_key == JORDAN["key"]
        assert window.get_focus() is page._entry._view
        assert page._entry.get_text() == "on my way"
        assert not [name for name in client.names() if name[0] == "send"]
        other = Thread.from_dict({
            **JORDAN, "key": "other", "name": "Pat", "recipients": ["+15552222222"],
            "messages": [{**JORDAN["messages"][0], "handle": "2"}],
        })
        page._apply_threads([Thread.from_dict(JORDAN), other])
        page.open_thread("other")
        assert page._entry.get_text() == ""
        assert page._draft_labels[JORDAN["key"]].get_visible()
        page._entry.set_text("Pat only")
        page.open_thread(JORDAN["key"])
        assert page._entry.get_text() == "on my way"
        page._on_send(None)
        page.open_thread("other")
        client.take(("send", JORDAN["key"], "on my way", False))[1]("sent")
        assert page._entry.get_text() == "Pat only"
        assert not page._draft_labels[JORDAN["key"]].get_visible()
        page.open_thread(JORDAN["key"])
        assert page._entry.get_text() == ""
    finally:
        window.close()
        _settle()


if __name__ == "__main__":
    _exercise(sys.argv[1])
