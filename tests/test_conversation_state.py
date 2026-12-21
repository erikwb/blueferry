"""Toolkit-neutral conversation transitions stay deterministic."""
from __future__ import annotations

from dataclasses import replace

import pytest

from blueferry.conversation_state import (
    ConversationSnapshot,
    ConversationState,
    ParticipantDraft,
    ReplyDisposition,
    ReplyDrafts,
    read_status_updates,
    thread_preview,
)
from blueferry.models import BackendStatus, Thread, ThreadMessage


def _thread(
    key: str,
    *,
    handle: str = "",
    group: bool = False,
    named: bool = False,
    reply_ready: bool = True,
    roster_changed: bool = False,
) -> Thread:
    messages = (
        ThreadMessage(
            handle=handle,
            body="hello",
            timestamp="2026-08-15T12:00:00-04:00",
            outgoing=False,
            read=True,
        ),
    ) if handle else ()
    return Thread(
        key=key,
        name=key,
        is_group=group,
        recipients=("+15551111111", "+15552222222") if group else (),
        reply_ready=reply_ready,
        messages=messages,
        last_ts="2026-08-15T12:00:00-04:00",
        group_origin="named" if named else "",
        roster_changed=roster_changed,
        unexpected_sender="Casey" if roster_changed else "",
        roster_warning_id="route:casey" if roster_changed else "",
    )


def test_drafts_stay_with_the_exact_conversation_until_sent_or_removed() -> None:
    drafts = ReplyDrafts()
    assert drafts.switch("a", "") == ""
    assert drafts.switch("b", "  hi\nthere ") == ""
    assert drafts.has("a")
    assert not drafts.sent("a", "an earlier version", "new")
    assert drafts.switch("a", "new") == "  hi\nthere "
    assert not drafts.sent("b", "new", "new")
    assert not drafts.has("b")
    assert drafts.switch("b", "another reply") == ""
    drafts.retain([_thread("b")])
    assert drafts.switch("a", "") == ""


def test_inbox_preview_identifies_the_speaker_and_collapses_whitespace() -> None:
    thread = _thread("a", handle="1", group=True)
    last = replace(thread.messages[0], sender="Sam", body="yes\n  please")
    assert thread_preview(replace(thread, messages=(last,))) == "Sam: yes please"
    outgoing = replace(last, outgoing=True)
    assert thread_preview(replace(thread, messages=(outgoing,))) == "You: yes please"
    assert thread_preview(replace(thread, messages=(last,), is_group=False)) == "yes please"


def test_partial_snapshot_preserves_successful_state_and_selection() -> None:
    state = ConversationState()
    original_status = BackendStatus(daemon=True, map=True)
    threads = (_thread("one"), _thread("two"))
    state.apply_snapshot(ConversationSnapshot(original_status, threads))
    state.selected_key = "two"

    state.apply_snapshot(
        ConversationSnapshot(thread_error="temporary failure")
    )

    assert state.status is original_status
    assert state.threads == list(threads)
    assert state.selected_key == "two"
    assert state.error == "temporary failure"


def test_selection_follows_the_same_message_when_thread_key_changes() -> None:
    state = ConversationState()
    state.apply_snapshot(
        ConversationSnapshot(None, (_thread("old", handle="message-1"),))
    )

    state.apply_snapshot(
        ConversationSnapshot(None, (_thread("new", handle="message-1"),))
    )

    assert state.selected_key == "new"


@pytest.mark.parametrize("recover_status_first", [False, True])
def test_refresh_errors_clear_only_when_their_own_source_recovers(recover_status_first):
    state = ConversationState()
    thread = _thread("kept")
    state.apply_snapshot(ConversationSnapshot(BackendStatus(daemon=True), (thread,)))
    state.apply_snapshot(ConversationSnapshot(status_error="status failed"))
    state.apply_snapshot(ConversationSnapshot(thread_error="history failed"))
    assert state.error == "status failed; history failed"
    assert state.status.daemon is False
    assert state.status.extra["error"] == "status failed"
    assert state.selected is thread

    status = ConversationSnapshot(status=BackendStatus(daemon=True))
    threads = ConversationSnapshot(threads=())
    state.apply_snapshot(status if recover_status_first else threads)
    assert state.error == ("history failed" if recover_status_first else "status failed")
    state.apply_snapshot(threads if recover_status_first else status)
    assert state.error == ""
    assert state.status.daemon is True
    assert state.threads == []
    assert state.selected is None


def test_duplicate_backend_errors_are_displayed_once():
    state = ConversationState()
    state.apply_snapshot(ConversationSnapshot(status_error="incompatible", thread_error="incompatible"))
    assert state.error == "incompatible"
    state.apply_snapshot(ConversationSnapshot(threads=()))
    assert state.error == "incompatible"


@pytest.mark.parametrize("policy,storage_state", [
    ("encrypted", "ready"), ("encrypted", "locked"),
    ("plaintext", "ready"), ("none", "disabled"),
])
def test_failed_status_preserves_policy_without_claiming_storage_is_locked(policy, storage_state):
    state = ConversationState()
    healthy = BackendStatus(
        daemon=True, map=True, storage_policy=policy, storage_state=storage_state,
        storage_detail="previous storage detail",
    )
    state.apply_snapshot(ConversationSnapshot(status=healthy))
    for error in ("status timed out", "backend unavailable"):
        state.apply_snapshot(ConversationSnapshot(status_error=error))
        state.apply_snapshot(ConversationSnapshot(threads=()))
        assert state.status.daemon is False
        assert state.status.map is False
        assert state.status.storage_policy == policy
        assert state.status.storage_state == "unavailable"
        assert state.status.storage_detail == ""
        assert state.error == error
    state.apply_snapshot(ConversationSnapshot(status=healthy))
    assert state.status is healthy
    assert state.error == ""


def test_presentations_can_leave_the_initial_selection_empty() -> None:
    state = ConversationState(select_first=False)
    state.apply_snapshot(
        ConversationSnapshot(None, (_thread("one"), _thread("two")))
    )

    assert state.selected is None


def test_reply_plan_enforces_read_only_and_group_confirmation() -> None:
    state = ConversationState()
    direct = _thread("direct", reply_ready=False)
    group = _thread("group", group=True)
    named = _thread("named", group=True, named=True)
    state.apply_snapshot(ConversationSnapshot(None, (direct, group, named)))

    assert state.plan_reply("hello", thread_key="direct").disposition is (
        ReplyDisposition.READ_ONLY
    )
    assert state.plan_reply("hello", thread_key="group").disposition is (
        ReplyDisposition.CONFIRM_GROUP
    )

    plan = state.plan_reply(
        " hello ", thread_key="group", confirm_group=True
    )
    assert plan.ready is True
    assert plan.body == "hello"
    state.reply_sent(plan)
    assert state.confirmed_groups[group.key] == group.confirmation_token
    assert state.plan_reply("again", thread_key="group").ready is True
    assert state.plan_reply("again", thread_key="named").disposition is (
        ReplyDisposition.CONFIRM_GROUP
    )

    named_plan = state.plan_reply(
        "named hello", thread_key="named", confirm_group=True
    )
    state.reply_sent(named_plan)
    assert state.plan_reply("again", thread_key="named").ready is True

    changed = replace(named, recipients=("+15551111111", "+15553333333"))
    state.apply_snapshot(ConversationSnapshot(None, (direct, group, changed)))
    assert state.plan_reply("again", thread_key="named").disposition is (
        ReplyDisposition.CONFIRM_GROUP
    )

    warned = replace(group, roster_warning_id="route:jamie")
    state.apply_snapshot(ConversationSnapshot(None, (direct, warned, changed)))
    assert state.plan_reply("again", thread_key="group").disposition is (
        ReplyDisposition.CONFIRM_GROUP
    )


def _maybe_group(token: str = "sender:one") -> Thread:
    """Alice's conversation, whose latest message may be from a group."""
    return replace(
        _thread("alice", reply_ready=False), recipients=("+15551111111",),
        extra={"group_ambiguous": True, "sender_reply_token": token},
    )


def test_reply_to_a_maybe_group_message_asks_to_reply_to_the_sender_only() -> None:
    state = ConversationState()
    alice = _maybe_group()
    state.apply_snapshot(ConversationSnapshot(threads=(alice,)))

    assert alice.can_compose is True
    assert alice.confirmation_token == "sender:one"
    displayed = state.plan_reply(" draft ")
    assert displayed.disposition is ReplyDisposition.CONFIRM_SENDER

    plan = state.plan_reply(
        displayed.body, thread_key=alice.key, confirm_group=True,
        expected_group_token=displayed.expected_group_token,
    )
    assert plan.ready and plan.confirm_group
    assert plan.expected_group_token == "sender:one"
    state.reply_sent(plan)
    # The same messages need no second confirmation; a newer one does.
    assert state.plan_reply("again").confirm_group is True
    state.apply_snapshot(ConversationSnapshot(threads=(_maybe_group("sender:two"),)))
    assert state.plan_reply("again").disposition is ReplyDisposition.CONFIRM_SENDER

    stale = state.plan_reply(
        "again", confirm_group=True, expected_group_token="sender:one",
    )
    assert stale.disposition is ReplyDisposition.STALE_SENDER
    assert "new message" in stale.disposition.message
    # Without a confirmation token the conversation stays read-only.
    state.apply_snapshot(ConversationSnapshot(threads=(_thread("alice", reply_ready=False),)))
    assert state.plan_reply("again").disposition is ReplyDisposition.READ_ONLY


def test_daemon_remembered_roster_skips_client_confirmation() -> None:
    state = ConversationState()
    group = replace(_thread("group", group=True), group_confirmed=True)
    state.apply_snapshot(ConversationSnapshot(None, (group,)))

    assert state.plan_reply("hello", thread_key="group").ready is True
    assert state.confirmed_groups[group.key] == group.confirmation_token


@pytest.mark.parametrize("change", [
    {"recipients": ("alice@example.com", "carol@example.com")},
    {"roster_warning_id": "new-warning"},
    {"is_group": False},
])
def test_confirming_a_stale_roster_is_blocked_even_if_backend_approved_it(change):
    state = ConversationState()
    original = _thread("group", group=True)
    state.apply_snapshot(ConversationSnapshot(threads=(original,)))
    displayed = state.plan_reply(" draft ")
    assert displayed.disposition is ReplyDisposition.CONFIRM_GROUP
    state.apply_snapshot(ConversationSnapshot(threads=(
        replace(original, **change, group_confirmed=True),
    )))
    plan = state.plan_reply(
        displayed.body, thread_key=original.key, confirm_group=True,
        expected_group_token=displayed.expected_group_token,
    )
    assert plan.disposition is ReplyDisposition.STALE_GROUP
    assert plan.ready is False
    assert "group changed" in plan.disposition.message


def test_reordering_displayed_recipients_does_not_invalidate_approval():
    state = ConversationState()
    original = _thread("group", group=True)
    state.apply_snapshot(ConversationSnapshot(threads=(
        replace(original, recipients=tuple(reversed(original.recipients))),
    )))
    assert state.plan_reply(
        "draft", confirm_group=True, expected_group_token=original.confirmation_token,
    ).ready


def test_group_update_clears_prior_confirmation() -> None:
    state = ConversationState()
    group = _thread("group", group=True)
    state.apply_snapshot(ConversationSnapshot(None, (group,)))
    state.confirmed_groups[group.key] = group.confirmation_token

    updated = replace(group, recipients=("+15553333333", "+15554444444"))
    state.group_participants_saved(updated)

    assert state.selected is updated
    assert group.key not in state.confirmed_groups


def test_async_reply_completion_preserves_newer_selection() -> None:
    state = ConversationState()
    group = _thread("group", group=True)
    other = _thread("other")
    state.apply_snapshot(ConversationSnapshot(None, (group, other)))
    plan = state.plan_reply(
        "hello",
        thread_key=group.key,
        confirm_group=True,
    )
    state.selected_key = other.key

    state.reply_sent(plan, preserve_selection=True)

    assert state.selected_key == other.key
    assert group.key in state.confirmed_groups


def test_roster_warning_is_returned_once_per_stable_warning_id() -> None:
    state = ConversationState()
    warning = _thread("group", group=True, roster_changed=True)
    state.apply_snapshot(ConversationSnapshot(None, (warning,)))

    assert state.next_roster_warning() is warning
    assert state.next_roster_warning() is None

    replacement = replace(warning, roster_warning_id="route:jamie")
    state.apply_snapshot(ConversationSnapshot(None, (replacement,)))
    assert state.next_roster_warning() is replacement


def test_stale_contact_results_cannot_replace_current_query() -> None:
    state = ConversationState()
    old = state.begin_contact_search("Ali")
    current = state.begin_contact_search("Alice")
    assert old is not None and current is not None

    assert state.apply_contact_results(old, [("Alina", "+15551111111")]) is False
    assert state.contact_results == []
    assert state.apply_contact_results(
        current, [("Alice", "+15552222222")]
    ) is True
    assert state.contact_results == [("Alice", "+15552222222")]
    assert state.contact_result_rows() == [{"name": "Alice", "address": "+15552222222"}]

    assert state.begin_contact_search("  ") is None
    assert state.contact_results == [] and state.contact_result_rows() == []


def test_reply_sent_rejects_blocked_plan() -> None:
    state = ConversationState()
    with pytest.raises(ValueError, match="blocked"):
        state.reply_sent(state.plan_reply("hello"))


@pytest.mark.parametrize("status_fails,threads_fail", [(False, False), (True, False), (False, True), (True, True)])
def test_shared_snapshot_loader_distinguishes_empty_history_from_failure(status_fails, threads_fail):
    from blueferry.client import BackendError
    from blueferry.conversation_state import fetch_conversation_snapshot

    calls = []

    class Client:
        def status(self):
            calls.append("status")
            if status_fails:
                raise BackendError("status failed")
            return BackendStatus(daemon=True)

        def threads(self, limit=1000):
            calls.append(limit)
            if threads_fail:
                raise BackendError("threads failed")
            return []

    snapshot = fetch_conversation_snapshot(Client(), limit=17)
    assert calls == ["status", 17]
    assert (snapshot.status is None) == status_fails
    assert snapshot.threads == (None if threads_fail else ())
    assert snapshot.status_error == ("status failed" if status_fails else "")
    assert snapshot.thread_error == ("threads failed" if threads_fail else "")


def _unconfirmed_group(**changes) -> Thread:
    """Issue #300: the wife wrote; the son's address is ambiguous."""
    return Thread.from_dict({
        "key": "group:participants:son|wife",
        "name": "Son, Wife",
        "is_group": True,
        "recipients": ["+15551111111"],
        "observed_recipients": ["+15551111111"],
        "missing_members": ["Son"],
        "reply_ready": False,
        "participants_required": True,
        "group_origin": "unnamed",
        "messages": [{
            "handle": "1", "body": "dinner at 7", "timestamp": "2026-10-31T18:00:00Z",
            "outgoing": False, "read": True, "sender": "Wife",
            "address": "+15551111111",
        }],
        **changes,
    })


def test_reply_to_a_group_without_confirmed_members_asks_for_them() -> None:
    state = ConversationState()
    thread = _unconfirmed_group()
    state.threads = [thread]
    state.selected_key = thread.key

    assert thread.can_compose is True
    plan = state.plan_reply("on my way", thread_key=thread.key)
    assert plan.disposition is ReplyDisposition.NEEDS_PARTICIPANTS
    assert plan.body == "on my way"
    # Every attempt asks again; nothing is remembered.
    assert state.plan_reply("on my way").disposition is ReplyDisposition.NEEDS_PARTICIPANTS

    ready = replace(
        thread, reply_ready=True, participants_required=False,
        recipients=("+15551111111", "+15552222222"),
    )
    state.group_participants_saved(ready)
    # The draft then takes the normal path, first-send confirmation included.
    assert state.plan_reply("on my way").disposition is ReplyDisposition.CONFIRM_GROUP


def test_participant_draft_starts_from_known_addresses_and_hints_the_rest() -> None:
    draft = ParticipantDraft(_unconfirmed_group())

    assert draft.entries == [("Wife", "+15551111111")]
    assert draft.hint == "Still needed: Son"
    assert not draft.can_save
    assert draft.suggestions([("Son", "+15552222222"), ("Wife", "+1 555 111 1111")]) == [
        ("Son", "+15552222222"),
    ]

    assert draft.add("+15552222222", "Son")
    assert draft.hint == ""
    assert draft.can_save
    assert draft.recipients == ["+15551111111", "+15552222222"]
    assert not draft.add("Son")
    assert draft.add("+1 (555) 222-2222")
    assert len(draft.entries) == 2, "the same number in another spelling is not added twice"

    draft.remove("+15552222222")
    assert draft.recipients == ["+15551111111"]
    assert draft.hint == "Still needed: Son"


def test_read_status_updates_require_unchanged_rows_and_message_content() -> None:
    first = _thread("a", handle="1")
    second = _thread("b", handle="2")
    before = [first, second]
    unread = replace(second.messages[0], read=False)
    changed = replace(second, messages=(unread,))
    assert read_status_updates(before, before) == {}
    assert read_status_updates(before, [first, changed]) == {1: changed}
    assert read_status_updates(before, [changed, first]) is None
    assert read_status_updates(before, [first]) is None
    assert read_status_updates(before, [first, replace(changed, starred=True)]) is None
    edited = replace(changed, messages=(replace(unread, body="edited"),))
    assert read_status_updates(before, [first, edited]) is None
