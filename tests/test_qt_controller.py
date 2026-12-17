"""Kirigami presentation state is built from typed clients without live I/O."""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PySide6")

from blueferry import notification_pin_view
from blueferry.client import BackendError, TetherUnsupportedError
from blueferry.conversation_state import ConversationSnapshot, ReplyDisposition
from blueferry.models import BackendStatus, Thread
from blueferry.qt.controller import BridgeController
from blueferry.setup_client import ConfigurationState
from blueferry.tether_status import TetherStatus
from tests.client_fakes import InlineRunner
from tests.qt_settle import main_thread_gc

# Controllers own timers too: collect their Python cycles on the UI thread,
# never on a worker that happens to allocate during the following test.
pytestmark = pytest.mark.usefixtures(main_thread_gc.__name__)


def _apply_threads(controller, threads):
    controller._apply_snapshot((
        ConversationSnapshot(threads=tuple(threads)), [thread.to_dict() for thread in threads],
    ))


class _Backend:
    def __init__(self):
        self.sent = []

    def status(self):
        return BackendStatus(daemon=True, map=True, contacts=4, storage_state="ready")

    def threads(self, limit=1000):
        return [
            Thread(
                key="address:email:test@example.com",
                name="Test",
                is_group=False,
                recipients=("test@example.com",),
                reply_ready=True,
                messages=(),
                last_ts="",
            )
        ]

    def find_contacts(self, query):
        assert query == "Ali"
        return [("Alice", "15551234567"), ("Alice Work", "alice@example.com")]

    def send(self, recipient, body):
        self.sent.append((recipient, body))
        return "/transfer/1"

    def set_group_participants(self, key, recipients):
        self.group_participants = (key, recipients)
        return object()

    def delete_threads(self, keys):
        self.deleted = list(keys)
        return len(keys)

    def mark_thread_read(self, key):
        self.marked = key
        return 1

    def set_thread_starred(self, key, starred):
        self.starred = (key, starred)
        return starred


def test_mark_thread_read_is_silent_and_not_busy():
    backend = _Backend()
    controller = BridgeController(
        backend=backend,
        setup=object(),
        subscribe=False,
        autostart=False,
    )

    controller.markThreadRead("address:email:test@example.com")
    controller._pool.waitForDone(1000)

    assert backend.marked == "address:email:test@example.com"
    assert controller.busy is False


def test_snapshot_converts_typed_client_models_for_qml():
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )

    snapshot = controller._snapshot()
    controller._apply_snapshot(snapshot)

    assert controller.status["contacts"] == 4
    assert controller.threads[0]["key"] == "address:email:test@example.com"


def test_failed_thread_snapshot_preserves_last_successful_projection():
    class FailingBackend(_Backend):
        def status(self):
            return BackendStatus(
                daemon=True,
                map=True,
                contacts=4,
                storage_state="ready",
            )

        def threads(self, limit=1000):
            raise BackendError("thread snapshot unavailable")

    controller = BridgeController(
        backend=FailingBackend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    _apply_threads(controller, [Thread.from_dict({
        "key": "address:phone:15551234567", "name": "Kept",
    })])
    previous = controller.threads

    snapshot = controller._snapshot()
    controller._apply_snapshot(snapshot)

    assert controller.threads == previous
    assert controller.status["daemon"] is True
    assert controller.errorText == "thread snapshot unavailable"


def test_incompatible_initial_snapshot_displays_one_error_without_attempting_unlock(monkeypatch):
    from blueferry.protocol import backend_compatibility_error

    message = backend_compatibility_error({})

    class IncompatibleBackend(_Backend):
        def status(self):
            raise BackendError(message)

        def threads(self, limit=1000):
            raise BackendError(message)

    controller = BridgeController(
        backend=IncompatibleBackend(), setup=object(), subscribe=False, autostart=False,
    )
    unlocks = []
    monkeypatch.setattr(controller, "unlockStorage", lambda: unlocks.append(True))
    controller._apply_snapshot(controller._snapshot())
    assert controller.status["daemon"] is False
    assert controller.status["error"] == controller.errorText == message
    assert controller.status["storage_policy"] == ""
    assert controller.status["storage_state"] == "unavailable"
    assert controller.threads == []
    assert unlocks == []


def test_failed_status_preserves_the_latest_successful_storage_setting(monkeypatch):
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    controller._apply_snapshot(controller._snapshot())
    monkeypatch.setattr(controller, "refresh", lambda: None)
    controller._storage_updated({"storage_policy": "none", "storage_state": "disabled"})
    controller._apply_snapshot((ConversationSnapshot(status_error="status timed out"), None))
    assert controller.status["storage_policy"] == "none"
    assert controller.status["storage_state"] == "unavailable"
    assert controller.errorText == "status timed out"


def test_failed_first_refresh_preserves_the_policy_loaded_at_startup(monkeypatch):
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    status = BackendStatus(daemon=True, storage_policy="none", storage_state="disabled")
    monkeypatch.setattr(controller, "_run", lambda _operation, ready, _failed: ready((
        ConfigurationState(True, "02:00:00:00:00:01", "hci0", ""), status.to_dict(),
    )))
    monkeypatch.setattr(controller, "loadSetupState", lambda: None)
    monkeypatch.setattr(controller, "loadDevices", lambda _scan: None)
    monkeypatch.setattr(controller, "refresh", lambda: None)
    controller.start()
    controller._apply_snapshot((ConversationSnapshot(status_error="status timed out"), None))
    assert controller.status["storage_policy"] == "none"
    assert controller.status["storage_state"] == "unavailable"


def test_failed_capability_probe_is_loaded_and_pairable(monkeypatch):
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda _operation, _done, failed, **_kwargs: failed("probe failed"),
    )

    assert controller.compatibilityLoaded is False

    controller.loadSetupState()

    assert controller.compatibilityLoaded is True
    assert controller.compatibility["pairing_ready"] is True
    assert controller.compatibility["notifications_supported"] is False
    assert controller.compatibility["issue"] == "probe failed"


def test_onboarding_stage_signal_only_fires_when_stage_changes():
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    changes = []
    controller.onboardingStageChanged.connect(lambda: changes.append(controller.onboardingStage))

    controller._update_onboarding_stage()
    controller._status = {"daemon": False}
    controller._update_onboarding_stage()
    assert changes == []

    controller._setup_loaded = True
    controller._update_onboarding_stage()
    assert len(changes) == 1

    controller._update_onboarding_stage()
    assert len(changes) == 1


def test_configured_mac_is_exposed_for_the_paired_phone_summary():
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    controller._configuration = ConfigurationState(
        configured=True,
        mac="02:00:00:00:00:01",
        adapter="hci0",
        path="",
    )

    assert controller.configuredMac == "02:00:00:00:00:01"


def test_notification_open_request_is_relayed_to_qml():
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    opened = []
    controller.messageOpenRequested.connect(opened.append)

    controller._openMessageRequested("message-opaque-42")

    assert opened == ["message-opaque-42"]


def test_encrypted_storage_unlock_is_requested_only_once(monkeypatch):
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    controller._status = {
        "daemon": True,
        "storage_policy": "encrypted",
        "storage_state": "locked",
    }
    calls = []
    monkeypatch.setattr(controller, "unlockStorage", lambda: calls.append(True))

    controller._maybe_unlock_storage()
    controller._maybe_unlock_storage()

    assert calls == [True]


def test_non_encrypted_storage_does_not_open_keyring(monkeypatch):
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    controller._status = {
        "daemon": True,
        "storage_policy": "plaintext",
        "storage_state": "ready",
    }
    calls = []
    monkeypatch.setattr(controller, "unlockStorage", lambda: calls.append(True))

    controller._maybe_unlock_storage()

    assert calls == []


def test_new_message_searches_contacts_and_sends_directly(monkeypatch):
    backend = _Backend()
    controller = BridgeController(
        backend=backend,
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    refreshes = []
    monkeypatch.setattr(controller, "refresh", lambda: refreshes.append(True))

    controller.findContacts(" Ali ")
    controller.sendMessage(" 15551234567 ", " hello ")

    assert controller.contactResults == [
        {"name": "Alice", "address": "15551234567"},
        {"name": "Alice Work", "address": "alice@example.com"},
    ]
    assert backend.sent == [("15551234567", "hello")]
    assert refreshes == [True]


def test_named_group_participants_are_forwarded_to_backend(monkeypatch):
    backend = _Backend()
    controller = BridgeController(
        backend=backend,
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    monkeypatch.setattr(controller, "refresh", lambda: None)

    controller.setGroupParticipants(
        "group:named:test", [" +15551111111 ", "beau@example.com"], ""
    )

    assert backend.group_participants == (
        "group:named:test", ["+15551111111", "beau@example.com"]
    )


_UNCONFIRMED = {
    "key": "group:participants:son|wife", "name": "Son, Wife", "is_group": True,
    "group_origin": "unnamed", "reply_ready": False, "participants_required": True,
    "recipients": ["+15551111111"], "missing_members": ["Son"],
}


@pytest.mark.parametrize("saved_ready", [True, False])
def test_reply_to_unconfirmed_group_asks_for_members_then_sends_the_draft(
    monkeypatch, saved_ready,
):
    backend = _Backend()
    unconfirmed = Thread.from_dict(_UNCONFIRMED)
    saved = replace(
        unconfirmed, reply_ready=saved_ready, participants_required=not saved_ready,
        recipients=("+15551111111", "+15552222222"),
    )
    backend.set_group_participants = lambda key, recipients: (
        setattr(backend, "group_participants", (key, recipients)) or saved
    )
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _apply_threads(controller, [unconfirmed])
    sent = []
    backend.send_to_thread = lambda *args, **kwargs: sent.append(args) or "/transfer"
    asked = []
    confirmations = []
    monkeypatch.setattr(
        controller, "_run",
        lambda operation, on_done=None, *_args, **_kwargs: on_done(operation()),
    )
    monkeypatch.setattr(controller, "refresh", lambda: None)
    controller.groupParticipantsRequested.connect(lambda *args: asked.append(args))
    controller.groupConfirmationRequested.connect(lambda *args: confirmations.append(args))

    # Every attempt asks again, and nothing is sent until members are saved.
    controller.sendThread(unconfirmed.key, "on my way", False)
    controller.sendThread(unconfirmed.key, "on my way", False)
    assert asked == [(unconfirmed.key, "on my way")] * 2
    assert sent == [] and confirmations == []

    controller.setGroupParticipants(
        unconfirmed.key, ["+15551111111", "+15552222222"], "on my way",
    )

    assert backend.group_participants == (
        unconfirmed.key, ["+15551111111", "+15552222222"],
    )
    assert controller.threads[0]["recipients"] == ["+15551111111", "+15552222222"]
    # The held draft then takes the normal path: first-send confirmation.
    assert confirmations == ([(
        unconfirmed.key, "on my way", "+15551111111\n+15552222222",
    )] if saved_ready else [])
    # Members that still don't make the group reply-ready never loop back.
    assert len(asked) == 2
    assert sent == []


def test_selected_threads_are_forwarded_to_backend(monkeypatch):
    backend = _Backend()
    controller = BridgeController(
        backend=backend,
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    refreshes = []
    monkeypatch.setattr(controller, "refresh", lambda: refreshes.append(True))

    controller.deleteThreads(["one", "two"])

    assert backend.deleted == ["one", "two"]
    assert refreshes == [True]


def test_pairing_uses_interactive_agent_and_accepts_matching_code(monkeypatch):
    observed = []

    class Setup:
        def complete_isolated(self, mac, *, confirmation, display, adapter=None, **_kwargs):
            observed.append((mac, adapter, confirmation(12345)))
            display(12345)
            return object()

        @staticmethod
        def complete(*_args, **_kwargs):
            raise AssertionError("Qt pairing must not host the D-Bus agent on its worker")

    controller = BridgeController(
        backend=_Backend(),
        setup=Setup(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    monkeypatch.setattr(controller, "loadDevices", lambda _scan: None)
    monkeypatch.setattr(controller, "loadSetupState", lambda: None)
    monkeypatch.setattr(controller, "refresh", lambda: None)
    passkeys = []

    def confirm(passkey):
        passkeys.append(passkey)
        controller.answerPairingConfirmation(True)

    controller.pairingConfirmationRequested.connect(confirm)

    controller._compatibility = {"adapter": "hci1"}
    controller.completePairing("02:00:00:00:00:01")

    assert passkeys == ["012345"]
    assert observed == [("02:00:00:00:00:01", "hci1", True)]


def test_pairing_rejects_when_confirmation_is_declined(monkeypatch):
    observed = []

    class Setup:
        def complete_isolated(self, _mac, *, confirmation, display, **_kwargs):
            observed.append(confirmation(None))
            return object()

    controller = BridgeController(
        backend=_Backend(),
        setup=Setup(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: operation(),
    )
    controller.pairingConfirmationRequested.connect(
        lambda passkey: controller.answerPairingConfirmation(False)
    )

    controller.completePairing("02:00:00:00:00:01")

    assert observed == [False]


def test_pairing_forwards_independent_pairing_modes(monkeypatch):
    from types import SimpleNamespace

    observed = []

    class Setup:
        def complete_isolated(self, _mac, **kwargs):
            observed.append((
                kwargs.get("compatibility_mode"),
                kwargs.get("explicit_pairing"),
            ))
            return SimpleNamespace(ancs_enabled=False)

    controller = BridgeController(
        backend=_Backend(),
        setup=Setup(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    monkeypatch.setattr(controller, "loadDevices", lambda _scan: None)
    monkeypatch.setattr(controller, "loadSetupState", lambda: None)
    monkeypatch.setattr(controller, "refresh", lambda: None)

    controller._compatibility = {
        "adapter": "hci0",
        "notifications_supported": True,
    }
    controller.completePairing("02:00:00:00:00:01", True, True)

    assert observed == [(True, True)]
    assert controller.compatibility["notifications_supported"] is True


def test_saved_pairing_policy_does_not_overwrite_adapter_capability(monkeypatch):
    from types import SimpleNamespace

    class Setup:
        @staticmethod
        def compatibility(_adapter=None):
            return SimpleNamespace(
                to_dict=lambda: {
                    "adapter": "hci0",
                    "hardware_supported": True,
                    "messages_supported": True,
                    "notifications_supported": True,
                    "pairing_ready": True,
                    "bearer_api_active": True,
                },
                bearer_api_active=True,
                notifications_active=True,
            )

        @staticmethod
        def configuration():
            return SimpleNamespace(
                configured=False,
                saved=True,
                bonded=False,
                mac="02:00:00:00:00:01",
                adapter="hci0",
                pairing_issue_report="",
                ancs_enabled=False,
            )

    controller = BridgeController(
        backend=_Backend(),
        setup=Setup(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )

    controller.loadSetupState()

    assert controller.targetSaved is True
    assert controller.configured is False
    assert controller.compatibility["notifications_supported"] is True


def test_compatibility_pairing_adjusts_only_the_qt_onboarding_view():
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    controller._compatibility = {
        "hardware_supported": True,
        "messages_supported": True,
        "notifications_supported": True,
        "bearer_api_active": True,
    }
    controller._configuration = ConfigurationState(
        configured=True,
        mac="02:00:00:00:00:01",
        adapter="hci0",
        path="",
        saved=True,
        ancs_enabled=False,
    )
    controller._setup_loaded = True
    controller._status = {
        "daemon": True,
        "map": True,
        "pbap": True,
        "verified_iphone_setup": ["message-notifications", "contacts"],
    }

    controller._update_onboarding_stage()

    assert controller.compatibility["notifications_supported"] is True
    assert controller.onboardingCompatibility["notifications_supported"] is False
    assert controller.onboardingStage == "ready-without-ancs"


def test_replacing_saved_target_is_forwarded_to_pairing_helper(monkeypatch):
    observed = []

    class Setup:
        def complete_isolated(
            self,
            mac,
            *,
            confirmation,
            display,
            adapter=None,
            replace_saved_mac="",
        ):
            observed.append((replace_saved_mac, mac, adapter))
            return object()

    controller = BridgeController(
        backend=_Backend(),
        setup=Setup(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    monkeypatch.setattr(controller, "loadDevices", lambda _scan: None)
    monkeypatch.setattr(controller, "loadSetupState", lambda: None)
    monkeypatch.setattr(controller, "refresh", lambda: None)

    controller._compatibility = {"adapter": "hci1"}
    controller.replaceAndPair(
        "02:00:00:00:00:01",
        "02:00:00:00:00:02",
    )

    assert observed == [
        ("02:00:00:00:00:01", "02:00:00:00:00:02", "hci1")
    ]
    assert controller.targetSaved is True


def test_pairing_issue_offer_stays_when_ancs_connects(monkeypatch, tmp_path) -> None:
    from blueferry import config, quirks_report

    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    path = quirks_report.save_report(
        {"outcome": {"setup_complete": True, "ancs": True}},
        directory=tmp_path,
    )
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    controller._status = {"ancs": True}

    controller._refresh_pairing_issue_report()

    assert controller.pairingIssueReport == str(path)


def test_select_adapter_reloads_compatibility_for_that_radio(monkeypatch) -> None:
    from types import SimpleNamespace

    calls = []

    class Setup:
        def compatibility(self, adapter=None):
            calls.append(adapter)
            return SimpleNamespace(
                to_dict=lambda: {
                    "adapter": adapter or "hci0",
                    "bearer_api_active": True,
                    "adapters": [
                        {"name": "hci0", "label": "hci0"},
                        {"name": "hci1", "label": "hci1"},
                    ],
                },
                bearer_api_active=True,
                notifications_active=True,
            )

    controller = BridgeController(
        backend=_Backend(),
        setup=Setup(),
        subscribe=False,
        autostart=False,
    )
    controller._compatibility = {"adapter": "hci0"}
    controller._devices = [{"mac": "02:00:00:00:00:01", "display_name": "iPhone"}]
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    loaded = []
    monkeypatch.setattr(controller, "loadDevices", lambda scan: loaded.append(scan))

    controller.selectAdapter("hci1")

    assert calls == ["hci1"]
    assert controller.compatibility["adapter"] == "hci1"
    assert controller.devices == []
    assert loaded == [False]


def test_activating_bluetooth_reloads_the_selected_adapter_before_scanning(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    calls = []

    class Setup:
        def activate_bluez(self):
            calls.append("activate")
            return SimpleNamespace(active=True)

        def compatibility(self, adapter=None):
            calls.append(("compatibility", adapter))
            return SimpleNamespace(
                to_dict=lambda: {"adapter": adapter or "hci0", "bearer_api_active": True},
                bearer_api_active=True,
                notifications_active=True,
            )

        def configuration(self):
            return SimpleNamespace(
                configured=False,
                saved=False,
                mac="",
                adapter="hci0",
                pairing_issue_report="",
            )

    controller = BridgeController(
        backend=_Backend(),
        setup=Setup(),
        subscribe=False,
        autostart=False,
    )
    controller._compatibility = {"adapter": "hci1"}
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    loaded = []
    monkeypatch.setattr(controller, "loadDevices", lambda scan: loaded.append(scan))

    controller.activateBluetooth()

    assert calls == ["activate", ("compatibility", "hci1")]
    assert controller.compatibility["adapter"] == "hci1"
    assert loaded == [True]


def test_group_send_requires_explicit_approval_and_rejects_changed_roster(monkeypatch):
    controller = BridgeController(backend=_Backend(), setup=object(), subscribe=False, autostart=False)
    _apply_threads(controller, [Thread.from_dict({
        "key": "group:test", "name": "Group", "is_group": True, "reply_ready": True,
        "recipients": ["+15551111111", "+15552222222"],
    })])
    queued = []
    prompts = []
    monkeypatch.setattr(controller, "_run", lambda *args, **kwargs: queued.append(args))
    controller.groupConfirmationRequested.connect(lambda *args: prompts.append(args))
    controller.sendThread("group:test", "draft", False)
    assert not queued
    assert prompts == [("group:test", "draft", "+15551111111\n+15552222222")]
    thread = controller._state.threads[0]
    _apply_threads(controller, [
        replace(thread, recipients=(*thread.recipients, "+15553333333")),
    ])
    controller.sendThread("group:test", "draft", True)
    assert not queued
    assert "group changed" in controller.errorText
    controller.sendThread("group:test", "draft", False)
    controller.sendThread("group:test", "draft", True)
    assert len(queued) == 1


def test_reply_to_a_maybe_group_message_asks_to_reply_to_the_sender_only(monkeypatch):
    controller = BridgeController(backend=_Backend(), setup=object(), subscribe=False, autostart=False)
    alice = {
        "key": "address:phone:15551111111", "name": "Alice", "reply_ready": False,
        "recipients": ["+15551111111"], "group_ambiguous": True,
        "sender_reply_token": "sender:one",
    }
    _apply_threads(controller, [Thread.from_dict(alice)])
    assert controller.threads[0]["can_compose"] is True
    queued = []
    prompts = []
    monkeypatch.setattr(controller, "_run", lambda *args, **kwargs: queued.append(args))
    controller.senderConfirmationRequested.connect(lambda *args: prompts.append(args))
    controller.sendThread(alice["key"], "draft", False)
    assert not queued
    assert prompts == [(alice["key"], "draft", "Alice", "+15551111111")]
    # Another message that may be from a group arrives while it asks.
    _apply_threads(controller, [Thread.from_dict({**alice, "sender_reply_token": "sender:two"})])
    controller.sendThread(alice["key"], "draft", True)
    assert not queued
    assert controller.errorText == ReplyDisposition.STALE_SENDER.message
    # A second click on the same prompt sends nothing and says the same.
    controller._set_error("")
    controller.sendThread(alice["key"], "draft", True)
    assert not queued
    assert controller.errorText == ReplyDisposition.STALE_SENDER.message
    controller.sendThread(alice["key"], "draft", False)
    controller.sendThread(alice["key"], "draft", True)
    assert len(queued) == 1
    sent = []
    controller._backend.send_to_thread = lambda *args, **kwargs: sent.append((args, kwargs))
    queued[0][0]()
    assert sent == [(
        (alice["key"], "draft"),
        {"confirm_group": True, "expected_group_token": "sender:two"},
    )]


def test_draft_completion_is_emitted_only_after_success(monkeypatch):
    backend = _Backend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _apply_threads(controller, backend.threads())
    queued = []
    completed = []
    monkeypatch.setattr(controller, "_run", lambda *args, **kwargs: queued.append(args))
    monkeypatch.setattr(controller, "refresh", lambda: None)
    controller.threadSendSucceeded.connect(lambda *args: completed.append(args))
    controller.messageSendSucceeded.connect(lambda *args: completed.append(args))
    key = controller.threads[0]["key"]
    controller.sendThread(key, " draft ", False)
    controller.sendMessage(" new recipient ", " new draft ")
    assert completed == []
    queued[0][1]("sent")
    assert completed == [(key, " draft ")]
    queued[1][1]("sent")
    assert completed[-1] == (" new recipient ", " new draft ")


def test_contact_search_rejects_repeated_query_stale_results_and_errors(monkeypatch):
    controller = BridgeController(backend=_Backend(), setup=object(), subscribe=False, autostart=False)
    pending = []
    monkeypatch.setattr(controller, "_run", lambda *args, **_kw: pending.append(args))
    controller.findContacts("Ali")
    controller.findContacts("Bob")
    controller.findContacts("Ali")
    pending[0][1]([("Old Alice", "old@example.com")])
    pending[1][2]("stale failure")
    assert controller.contactResults == []
    assert controller.errorText == ""
    pending[2][1]([("Alice", "alice@example.com")])
    assert controller.contactResults == [{"name": "Alice", "address": "alice@example.com"}]
    controller.findContacts("")
    pending[2][1]([("Late Alice", "late@example.com")])
    assert controller.contactResults == []


def test_successful_group_reply_reuses_confirmation_until_roster_changes(monkeypatch):
    controller = BridgeController(backend=_Backend(), setup=object(), subscribe=False, autostart=False)
    _apply_threads(controller, [Thread.from_dict({
        "key": "group:test", "is_group": True, "reply_ready": True,
        "recipients": ["+15551111111", "+15552222222"],
    })])
    pending = []
    prompts = []
    monkeypatch.setattr(controller, "_run", lambda *args, **_kw: pending.append(args))
    monkeypatch.setattr(controller, "refresh", lambda: None)
    controller.groupConfirmationRequested.connect(lambda *args: prompts.append(args))
    controller.sendThread("group:test", "first", False)
    controller.sendThread("group:test", "first", True)
    pending.pop()[1]("sent")
    controller.sendThread("group:test", "second", False)
    assert len(prompts) == 1
    assert len(pending) == 1
    thread = controller._state.threads[0]
    _apply_threads(controller, [
        replace(thread, recipients=(*thread.recipients, "+15553333333")),
    ])
    controller.sendThread("group:test", "third", False)
    assert len(prompts) == 2
    assert len(pending) == 1


def test_proximity_lock_setting_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _Backend()
    calls = []

    def set_proximity_lock(enabled, grace):
        calls.append((enabled, grace))
        return {"proximity_lock": "idle", "proximity_lock_enabled": enabled,
                "proximity_lock_grace_sec": grace}

    backend.set_proximity_lock = set_proximity_lock
    controller = BridgeController(
        backend=backend,
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    changes = []
    controller.statusChanged.connect(lambda: changes.append(True))

    controller.setProximityLock(True, 120)

    assert calls == [(True, 120)]
    assert controller.status["proximity_lock_enabled"] is True
    assert controller.status["proximity_lock_grace_sec"] == 120
    assert changes == [True]


def _call_history_controller(backend, *, enabled=True):
    controller = BridgeController(
        backend=backend, setup=object(), subscribe=False, autostart=False,
    )
    controller._status = {"call_history_enabled": enabled}
    return controller


def test_call_history_is_inert_until_the_backend_reports_the_opt_in():
    class Backend(_Backend):
        def call_history(self, _limit):
            raise AssertionError("disabled feature must not be queried")

    controller = _call_history_controller(Backend(), enabled=False)

    controller.watchCallHistory(True)
    controller.loadCallHistory()
    controller.syncCallHistory()
    controller._callHistoryInvalidated()
    controller._pool.waitForDone(1000)

    assert controller.callHistoryEnabled is False
    assert controller.callHistory == []


def _inline_runs(controller, monkeypatch):
    """Run controller tasks inline; record that they went through _run."""
    runs = []

    def run(operation, done=None, failed=None, **kwargs):
        runs.append(kwargs.get("busy", True))
        try:
            value = operation()
        except Exception as error:
            (failed or controller._operation_failed)(str(error))
        else:
            if done is not None:
                done(value)

    monkeypatch.setattr(controller, "_run", run)
    return runs


def test_call_history_uses_worker_tasks_without_touching_conversation_errors(monkeypatch):
    from blueferry.models import CallHistoryEntry

    class Backend(_Backend):
        synced = 0

        def call_history(self, limit):
            assert limit == 200
            return [CallHistoryEntry.from_dict({
                "direction": "missed", "timestamp": "2026-09-28T09:00:00+00:00",
                "address": "+15551230002", "name": None, "contact_name": None,
            })]

        def sync_call_history(self):
            type(self).synced += 1
            return 1

    controller = _call_history_controller(Backend())
    runs = _inline_runs(controller, monkeypatch)
    changes = []
    controller.callHistoryChanged.connect(lambda: changes.append(True))

    controller.loadCallHistory()
    assert runs == [], "nothing is fetched until the page is shown"
    controller._call_history_watched = True
    controller.syncCallHistory()

    assert runs == [True, False], "sync shows busy; the list refresh does not"
    assert Backend.synced == 1
    assert controller.callHistory[0]["caller"] == "+15551230002"
    assert controller.callHistory[0]["missed"] is True
    assert controller.callHistoryError == ""
    assert controller.errorText == ""
    assert changes == [True]


def test_call_history_failure_is_reported_on_its_own_property(monkeypatch):
    class Backend(_Backend):
        def call_history(self, _limit):
            raise BackendError("storage is locked")

    controller = _call_history_controller(Backend())
    _inline_runs(controller, monkeypatch)

    controller.watchCallHistory(True)

    assert "storage is locked" in controller.callHistoryError
    assert controller.errorText == ""


def test_content_free_invalidation_reloads_only_a_shown_list(monkeypatch):
    controller = _call_history_controller(_Backend())
    started = []
    monkeypatch.setattr(controller._call_history_timer, "start", lambda: started.append(1))
    monkeypatch.setattr(controller, "loadCallHistory", lambda: None)

    controller._callHistoryInvalidated()
    controller.watchCallHistory(True)
    controller._callHistoryInvalidated()

    assert started == [1]


def test_opening_loads_and_closing_forgets_call_records(monkeypatch):
    from blueferry.models import CallHistoryEntry

    class Backend(_Backend):
        loads = 0

        def call_history(self, _limit):
            type(self).loads += 1
            return [CallHistoryEntry.from_dict({
                "direction": "incoming", "timestamp": "2026-09-28T09:00:00+00:00",
                "address": "+15551230002",
            })]

    controller = _call_history_controller(Backend())
    runs = _inline_runs(controller, monkeypatch)
    assert Backend.loads == 0

    controller.watchCallHistory(True)
    assert Backend.loads == 1 and len(controller.callHistory) == 1

    controller.watchCallHistory(False)
    assert controller.callHistory == []
    controller._callHistoryInvalidated()
    assert Backend.loads == 1 and runs == [False]


def test_late_reply_after_close_is_discarded(monkeypatch):
    controller = _call_history_controller(_Backend())
    captured = {}

    def run(operation, done=None, failed=None, **_kwargs):
        captured["done"] = done

    monkeypatch.setattr(controller, "_run", run)
    controller.watchCallHistory(True)
    controller.watchCallHistory(False)

    captured["done"]([{"caller": "late"}])

    assert controller.callHistory == []


def test_call_history_opt_in_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _Backend()
    calls = []

    def set_call_history(enabled, popups):
        calls.append((enabled, popups))
        return {"call_history_enabled": enabled, "missed_call_notifications": popups}

    backend.set_call_history = set_call_history
    controller = BridgeController(
        backend=backend, setup=object(), subscribe=False, autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    changes = []
    controller.statusChanged.connect(lambda: changes.append(True))

    controller.setCallHistory(True, False)

    assert calls == [(True, False)]
    assert controller.callHistoryEnabled is True
    assert controller.status["missed_call_notifications"] is False
    assert changes == [True]


def _synchronous(controller, monkeypatch):
    def run(operation, on_done=None, on_failed=None, **_kwargs):
        try:
            value = operation()
        except Exception as error:
            (on_failed or controller._operation_failed)(str(error))
            return
        if on_done is not None:
            on_done(value)

    monkeypatch.setattr(controller, "_run", run)


def test_notification_click_rules_are_loaded_edited_and_exposed_to_qml(monkeypatch):
    from blueferry.notification_open_map import open_map_entries

    class _RuleBackend(_Backend):
        def __init__(self):
            super().__init__()
            self.rules = {"com.slack": "slack.desktop"}
            self.calls = []

        def notification_open_map(self):
            self.calls.append(("list",))
            return open_map_entries(self.rules)

        def set_notification_open_target(self, bundle_id, target):
            self.calls.append(("set", bundle_id, target))
            self.rules[bundle_id] = target
            return open_map_entries(self.rules)

        def remove_notification_open_target(self, bundle_id):
            self.calls.append(("remove", bundle_id))
            return self.rules.pop(bundle_id, None) is not None

    backend = _RuleBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _synchronous(controller, monkeypatch)
    changes = []
    controller.notificationOpenMapChanged.connect(lambda: changes.append(True))

    controller.loadNotificationOpenMap()
    assert controller.notificationOpenMap == [
        {"bundle_id": "com.slack", "target": "slack.desktop", "kind": "desktop"},
    ]

    controller.setNotificationOpenTarget(" net.whatsapp.WhatsApp ", " https://web.whatsapp.com ")
    controller.setNotificationOpenTarget("", "https://ignored.example")
    controller.removeNotificationOpenTarget("com.slack")

    assert backend.calls == [
        ("list",),
        ("set", "net.whatsapp.WhatsApp", "https://web.whatsapp.com"),
        ("remove", "com.slack"),
        ("list",),
    ]
    assert controller.notificationOpenMap == [
        {"bundle_id": "net.whatsapp.WhatsApp", "target": "https://web.whatsapp.com", "kind": "url"},
    ]
    assert len(changes) == 3


def test_rejected_notification_click_rule_is_reported_without_changing_the_list(monkeypatch):
    class _RejectingBackend(_Backend):
        def set_notification_open_target(self, _bundle_id, _target):
            raise BackendError("target must be an http(s) URL or a desktop entry ID")

    controller = BridgeController(
        backend=_RejectingBackend(), setup=object(), subscribe=False, autostart=False,
    )
    _synchronous(controller, monkeypatch)

    controller.setNotificationOpenTarget("com.example.App", "javascript:alert(1)")

    assert controller.notificationOpenMap == []
    assert "http(s) URL" in controller.errorText


class _MediaBackend(_Backend):
    def __init__(self):
        super().__init__()
        self.media_commands = []
        self.now_playing_calls = 0

    def now_playing(self):
        self.now_playing_calls += 1
        return {"enabled": True, "available": True, "track": {"title": "Song"}}

    def send_media_command(self, command):
        self.media_commands.append(command)


def test_now_playing_is_fetched_only_when_media_is_enabled(monkeypatch):
    backend = _MediaBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)

    def run_inline(operation, on_done=None, on_failed=None, *, busy=True):
        assert busy is False
        try:
            value = operation()
        except Exception as error:
            on_failed(str(error))
        else:
            on_done(value)

    monkeypatch.setattr(controller, "_run", run_inline)
    changes = []
    controller.nowPlayingChanged.connect(lambda: changes.append(True))

    controller.refreshNowPlaying()
    assert backend.now_playing_calls == 0
    assert controller.nowPlaying == {}

    controller._status = {"media_control_enabled": True}
    controller.refreshNowPlaying()
    assert backend.now_playing_calls == 1
    assert controller.nowPlaying["track"]["title"] == "Song"
    assert changes == [True]

    # A failed read clears stale track details instead of showing them.
    backend.now_playing = lambda: (_ for _ in ()).throw(BackendError("gone"))
    controller.refreshNowPlaying()
    assert controller.nowPlaying == {}


def test_now_playing_cover_becomes_a_file_url():
    controller = BridgeController(
        backend=_MediaBackend(), setup=object(), subscribe=False, autostart=False)
    controller._set_now_playing({"available": True, "cover": "/home/a b/c/cover-x-1000001.jpg"})
    assert "cover" not in controller.nowPlaying
    assert controller.nowPlaying["cover_url"] == "file:///home/a%20b/c/cover-x-1000001.jpg"
    # Anything but an absolute path is ignored.
    for bad in ("relative.jpg", "https://example.com/x.jpg", 5, None):
        controller._set_now_playing({"available": True, "cover": bad})
        assert "cover_url" not in controller.nowPlaying


def test_media_command_runs_off_the_ui_thread_without_busy_state():
    backend = _MediaBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    controller.sendMediaCommand("next")
    controller.sendMediaCommand("  ")
    assert controller.busy is False
    controller._pool.waitForDone(1000)
    assert backend.media_commands == ["next"]


def test_media_control_setting_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _MediaBackend()
    calls = []

    def set_media_control(enabled):
        calls.append(enabled)
        return {"media_control_enabled": enabled, "media_control_available": False}

    backend.set_media_control = set_media_control
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    changes = []
    controller.statusChanged.connect(lambda: changes.append(True))

    controller.setMediaControl(True)

    assert calls == [True]
    assert controller.status["media_control_enabled"] is True
    assert changes == [True]
    # The bar follows at once instead of waiting for the next signal.
    assert backend.now_playing_calls == 1


def test_ancs_actions_setting_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _Backend()
    calls = []
    backend.set_ancs_notification_actions = lambda enabled: calls.append(enabled) or enabled
    controller = BridgeController(
        backend=backend,
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )

    controller.setAncsNotificationActions(True)

    assert calls == [True]
    assert controller.status["ancs_actions_preference"] is True
    assert controller.status["ancs_actions"] is True


def test_failed_ancs_actions_change_reports_the_saved_value_again(monkeypatch):
    controller = BridgeController(
        backend=_Backend(),
        setup=object(),
        subscribe=False,
        autostart=False,
    )
    controller._status["ancs_actions_preference"] = True
    monkeypatch.setattr(
        controller,
        "_run",
        lambda _operation, _on_done=None, on_failed=None, **_kwargs: on_failed("refused"),
    )
    changes = []
    controller.statusChanged.connect(lambda: changes.append(True))

    controller.setAncsNotificationActions(False)

    assert controller.status["ancs_actions_preference"] is True
    assert controller.errorText == "refused"
    assert changes == [True]


def test_mirror_removals_setting_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _Backend()
    calls = []
    backend.set_mirror_notification_removals = (
        lambda enabled: calls.append(enabled) or enabled
    )
    controller = BridgeController(
        backend=backend, setup=object(), subscribe=False, autostart=False,
    )
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    changes = []
    controller.statusChanged.connect(lambda: changes.append(True))

    controller.setMirrorNotificationRemovals(True)

    assert calls == [True]
    assert controller.status["mirror_iphone_removals"] is True
    assert changes == [True]


def test_failed_mirror_removals_change_reports_the_saved_value_again(monkeypatch):
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    controller._status["mirror_iphone_removals"] = False
    monkeypatch.setattr(
        controller,
        "_run",
        lambda _operation, _on_done=None, on_failed=None, **_kwargs: on_failed("refused"),
    )
    changes = []
    controller.statusChanged.connect(lambda: changes.append(True))

    controller.setMirrorNotificationRemovals(True)

    assert controller.status["mirror_iphone_removals"] is False
    assert controller.errorText == "refused"
    assert changes == [True]


def test_checking_bluetooth_le_again_reprobes_the_selected_adapter(
    monkeypatch,
) -> None:
    """The LE stage offers only a re-check: BlueFerry cannot switch LE on."""
    from types import SimpleNamespace

    calls = []

    class Setup:
        def compatibility(self, adapter=None):
            calls.append(("compatibility", adapter))
            return SimpleNamespace(
                to_dict=lambda: {"adapter": adapter, "le_disabled": False},
                bearer_api_active=True,
                notifications_active=True,
            )

        def configuration(self):
            return SimpleNamespace(
                configured=False,
                saved=False,
                mac="",
                adapter="hci0",
                pairing_issue_report="",
            )

    controller = BridgeController(
        backend=_Backend(), setup=Setup(), subscribe=False, autostart=False,
    )
    controller._compatibility = {"adapter": "hci1", "le_disabled": True}
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )

    controller.loadSetupState()

    assert calls == [("compatibility", "hci1")]
    assert controller.compatibility["le_disabled"] is False
    assert not hasattr(controller, "enableLowEnergy")


def test_optional_calls_are_exposed_without_touching_a_disabled_backend():
    from blueferry.models import CallsSnapshot

    class CallsBackend:
        def __init__(self):
            self.requests = []

        def calls(self):
            self.requests.append(("calls",))
            return CallsSnapshot.from_dict({"state": "ready", "calls": [
                {"call_id": "voicecall01", "state": "incoming", "contact_name": "Alice"},
            ]})

        def dial(self, number):
            self.requests.append(("dial", number))
            return "voicecall02"

        def answer_call(self, call_id):
            self.requests.append(("answer", call_id))

    backend = CallsBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)

    controller.refreshCalls()
    controller._pool.waitForDone(1000)
    assert backend.requests == []
    assert controller.callsState == "disabled"

    controller._status = {"calls_enabled": True, "calls_state": "ready"}
    controller._apply_calls(backend.calls())
    assert controller.phoneCalls[0]["display_peer"] == "Alice"
    assert controller.phoneCalls[0]["ringing"] is True
    assert controller.callsState == "ready"

    controller.dialCall("  0441234567 ")
    controller.answerCall("voicecall01")
    controller.dialCall("   ")
    controller._pool.waitForDone(1000)
    assert ("dial", "0441234567") in backend.requests
    assert ("answer", "voicecall01") in backend.requests
    assert ("dial", "") not in backend.requests


def test_failed_or_disabled_calls_refresh_follows_the_status_state():
    from blueferry.models import CallsSnapshot

    controller = BridgeController(backend=object(), setup=object(), subscribe=False, autostart=False)
    changes = []
    controller.phoneCallsChanged.connect(lambda: changes.append(controller.callsState))
    controller._status = {"calls_enabled": True, "calls_state": "ready"}
    controller._apply_calls(CallsSnapshot.from_dict({"state": "ready", "calls": [
        {"call_id": "voicecall01", "state": "active"},
    ]}))

    # ListCalls failed although status said ready: no stale call, no "ready".
    controller._calls_unavailable("boom")
    assert controller.phoneCalls == [] and controller.callsState == "unavailable"

    controller._status = {"calls_enabled": False, "calls_state": "disabled"}
    controller.refreshCalls()
    assert controller.callsState == "disabled"
    assert changes == ["ready", "unavailable", "disabled"]


def test_keypad_tones_are_cleaned_sent_to_the_call_and_clear_the_draft():
    from blueferry.models import CallsSnapshot

    class TonesBackend:
        def __init__(self):
            self.requests = []

        def send_call_tones(self, call_id, tones):
            self.requests.append((call_id, tones))

    backend = TonesBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    drafts, lists = [], []
    controller.callTonesDraftChanged.connect(lambda: drafts.append(controller.callTonesDraft))
    controller.phoneCallsChanged.connect(lambda: lists.append(True))
    snapshot = {"state": "ready", "calls": [{"call_id": "voicecall01", "state": "active"}]}
    controller._apply_calls(CallsSnapshot.from_dict(snapshot))
    controller._apply_calls(CallsSnapshot.from_dict(snapshot))
    assert lists == [True], "an unchanged list keeps the cards (and the tone field)"

    controller.setCallTonesDraft("1a2*#b ")
    assert controller.callTonesDraft == "12*#"
    controller.setCallTonesDraft("12*#")
    assert drafts == ["12*#"]
    controller.sendCallTones("", "1")
    controller.sendCallTones("voicecall01", "ab ")
    controller._pool.waitForDone(1000)
    assert backend.requests == [] and controller.callTonesDraft == "12*#"
    controller.sendCallTones("voicecall01", "1a2*#b " + "1" * 40)
    controller._pool.waitForDone(1000)
    assert backend.requests == [("voicecall01", "12*#" + "1" * 28)]
    assert controller.callTonesDraft == "" and drafts == ["12*#", ""]


def test_call_audio_devices_are_read_saved_and_switched_per_call(monkeypatch):
    from blueferry.models import CallsSnapshot

    class AudioBackend:
        def __init__(self):
            self.requests = []

        def call_audio_devices(self):
            self.requests.append(("devices",))
            return {"outputs": [{"name": "alsa_output.a50", "description": "A50"}],
                    "inputs": [], "output": "", "input": ""}

        def set_call_audio_device(self, direction, name):
            self.requests.append(("save", direction, name))
            return {"calls_audio_output": name, "calls_audio_input": ""}

        def set_call_audio_device_for_call(self, direction, name):
            self.requests.append(("call", direction, name))

        def calls(self):
            return CallsSnapshot()

    backend = AudioBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    devices_changed = []
    controller.callAudioDevicesChanged.connect(lambda: devices_changed.append(True))

    controller.loadCallAudioDevices()  # an older or calls-off daemon: nothing is read
    assert backend.requests == []

    controller._status = {"calls_enabled": True, "calls_audio_output": "", "calls_audio_input": ""}
    controller.loadCallAudioDevices()
    controller.loadCallAudioDevices()
    assert controller.callAudioDevices["outputs"][0]["name"] == "alsa_output.a50"
    assert devices_changed == [True]  # an unchanged list is not announced again

    controller.setCallAudioDevice("output", "alsa_output.a50")
    assert controller.status["calls_audio_output"] == "alsa_output.a50"
    settings = controller.callAudioSettingsView(controller.status, controller.callAudioDevices)
    assert settings["rows"][0]["index"] == 1

    controller.setCallAudioDeviceForCall("input", "")
    assert backend.requests[-1] == ("call", "input", "")

    # A call with audio starts: its switch gets fresh device lists.
    backend.requests.clear()
    controller._apply_calls(CallsSnapshot.from_dict({"state": "ready", "calls": [
        {"call_id": "voicecall01", "state": "active"},
    ], "audio": {"state": "ready", "output": {"stream": True, "description": "A50",
                                               "selected": "alsa_output.a50"}}}))
    assert backend.requests == [("devices",)]
    view = controller.callAudioView(controller.phoneCallAudio, controller.callAudioDevices)
    assert view["rows"][0]["using"] == "In use: A50"
    controller._calls_unavailable()
    assert controller.phoneCallAudio == {}
    assert controller.callAudioView({}, {})["supported"] is False


def test_keypad_clicks_go_to_the_active_call_in_order(monkeypatch):
    from blueferry.models import CallsSnapshot

    class TonesBackend:
        def __init__(self):
            self.requests = []

    backend = TonesBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    pending = []
    monkeypatch.setattr(
        controller, "_run",
        lambda operation, on_done=None, on_failed=None, **_kw: pending.append(
            (operation, on_done, on_failed)),
    )
    sent = []
    controller.callTonesSentChanged.connect(lambda: sent.append(controller.callTonesSent))
    assert controller.pressCallTone("1") is False  # no call: the pad dials
    controller._apply_calls(CallsSnapshot.from_dict({"state": "ready", "calls": [
        {"call_id": "voicecall02", "state": "held"},
        {"call_id": "voicecall01", "state": "active"},
    ]}))
    assert controller.activeCallId == "voicecall01"
    for key in "12#":
        assert controller.pressCallTone(key) is True
    assert len(pending) == 1  # one request at a time
    pending.pop(0)[1](None)
    assert len(pending) == 1 and controller.callTonesSent == "Sent: 1"
    pending.pop(0)[1](None)
    assert controller.callTonesSent == "Sent: 1 2 #"
    controller._calls_unavailable()
    assert controller.callTonesSent == "" and controller.activeCallId == ""


def test_contact_photo_opt_in_is_forwarded_and_drops_cached_avatars(monkeypatch):
    backend = _Backend()
    toggles = []

    def set_contact_photos(enabled):
        toggles.append(enabled)
        return {"contact_photos": enabled}

    backend.set_contact_photos = set_contact_photos
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    controller._status.update(
        {"contact_photos": True, "contact_photo_revision": 3, "contact_photo_count": 2}
    )
    synced = []
    monkeypatch.setattr(controller, "_sync_avatars", lambda: synced.append(True))

    controller.setContactPhotos(False)

    assert toggles == [False]
    assert controller.status["contact_photos"] is False
    assert "contact_photo_revision" not in controller.status
    assert synced == [True]


def test_otp_opt_in_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _Backend()
    toggles = []

    def set_otp_autocopy(enabled):
        toggles.append(enabled)
        return {"otp_autocopy": enabled}

    backend.set_otp_autocopy = set_otp_autocopy
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    changed = []
    controller.statusChanged.connect(lambda: changed.append(True))

    controller.setOtpAutocopy(True)

    assert toggles == [True]
    assert controller.status["otp_autocopy"] is True
    assert changed == [True]


def test_calls_opt_in_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _Backend()
    toggles = []

    def set_calls_enabled(enabled):
        toggles.append(enabled)
        return {"calls_enabled": enabled, "calls_state": "unavailable"}

    backend.set_calls_enabled = set_calls_enabled
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    refreshed = []
    monkeypatch.setattr(controller, "refreshCalls", lambda: refreshed.append(True))

    controller.setCallsEnabled(True)

    assert toggles == [True]
    assert controller.status["calls_enabled"] is True
    assert refreshed == [True]


def test_status_refreshes_the_call_list_only_when_the_call_state_changes(monkeypatch):
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    refreshed = []
    monkeypatch.setattr(controller, "refreshCalls", lambda: refreshed.append(True))

    def apply(**fields):
        controller._apply_snapshot((
            ConversationSnapshot(status=BackendStatus(daemon=True, storage_state="ready", **fields)),
            None,
        ))

    apply(calls_enabled=True, calls_state="connecting")
    apply(calls_enabled=True, calls_state="connecting", map=True)
    assert refreshed == [True]
    apply(calls_enabled=True, calls_state="ready")
    assert refreshed == [True, True]
    apply(calls_enabled=False)
    assert len(refreshed) == 2  # nothing listed, nothing to clear


def test_status_from_a_daemon_without_the_calls_setting_omits_it():
    # The settings page offers the checkbox only when the key is present.
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )

    def apply(reported):
        controller._apply_snapshot((
            ConversationSnapshot(status=BackendStatus.from_dict(
                {"daemon": True, "storage_state": "ready", **reported}
            )),
            None,
        ))

    apply({})
    assert "calls_enabled" not in controller.status

    apply({"calls_enabled": False})
    assert controller.status["calls_enabled"] is False


def test_battery_warning_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _Backend()
    backend.set_phone_battery_warning = lambda enabled: enabled
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    monkeypatch.setattr(
        controller, "_run",
        lambda operation, on_done=None, *_args, **_kwargs: on_done(operation()),
    )

    controller.setPhoneBatteryWarning(True)

    assert controller.status["phone_battery_warning"] is True


def test_auto_profile_reset_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _Backend()
    saved = []
    backend.set_auto_profile_reset = lambda enabled: saved.append(enabled) or enabled
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    monkeypatch.setattr(
        controller, "_run",
        lambda operation, on_done=None, *_args, **_kwargs: on_done(operation()),
    )

    controller.setAutoProfileReset(False)

    assert saved == [False]
    assert controller.status["profile_reset_auto"] is False


def test_mpris_setting_is_forwarded_and_merged_into_status(monkeypatch):
    backend = _MediaBackend()
    backend.set_mpris_player = lambda enabled: {"media_mpris_enabled": enabled}
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    monkeypatch.setattr(
        controller,
        "_run",
        lambda operation, on_done=None, *_args, **_kwargs: (
            on_done(operation()) if on_done is not None else operation()
        ),
    )
    controller.setMprisPlayer(True)
    assert controller.status["media_mpris_enabled"] is True

class _TetherBackend(_Backend):
    def __init__(self, *, fail: str | None = None, unsupported: bool = False):
        super().__init__()
        self.fail = fail
        self.unsupported = unsupported
        self.tether_calls: list[str] = []
        self.enabled = True
        self.autoconnect = False

    def _tether(self, name, state):
        self.tether_calls.append(name)
        if self.unsupported:
            raise TetherUnsupportedError("the running backend does not support tethering")
        if self.fail:
            raise BackendError(self.fail)
        return TetherStatus.from_dict(
            {"enabled": self.enabled, "autoconnect": self.autoconnect, **state}
        )

    def tether_state(self):
        return self._tether("state", {"state": "off"})

    def tether_configure(self, enabled, autoconnect):
        self.enabled, self.autoconnect = enabled, autoconnect
        return self._tether(f"configure:{enabled}:{autoconnect}", {"state": "off"})

    def tether_connect(self):
        return self._tether("connect", {"state": "connecting", "backend": "networkmanager"})

    def tether_disconnect(self):
        return self._tether("disconnect", {"state": "disconnecting"})


def _tether_controller(backend):
    return BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)


def _settle(controller) -> None:
    """Finish worker tasks and deliver their queued results to the controller."""
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QGuiApplication

    # A GUI application: later QML tests in the same process need one, and
    # Qt cannot replace a plain QCoreApplication once it exists.
    application = QCoreApplication.instance() or QGuiApplication([])
    controller._pool.waitForDone(1000)
    for _ in range(5):
        application.processEvents()


def test_tether_state_is_exposed_with_shared_guidance():
    backend = _TetherBackend()
    controller = _tether_controller(backend)
    assert controller.tether == {"available": False}

    controller.refreshTether()
    _settle(controller)

    assert controller.tether["available"] is True
    assert controller.tether["state"] == "off"
    assert "Not sharing" in controller.tether["summary"]
    assert backend.tether_calls == ["state"]
    assert controller.busy is False


def test_tether_toggle_sends_exactly_one_explicit_request():
    backend = _TetherBackend()
    controller = _tether_controller(backend)

    controller.setTetherConnected(True)
    controller.setTetherConnected(True)  # ignored while the first is pending
    _settle(controller)

    assert backend.tether_calls == ["connect"]
    assert controller.tether["state"] == "connecting"
    assert controller.tether["pending"] is False

    controller.setTetherConnected(False)
    _settle(controller)
    assert backend.tether_calls == ["connect", "disconnect"]


def test_backend_without_tether1_hides_the_control():
    controller = _tether_controller(_TetherBackend(unsupported=True))
    controller._tether = {"available": True, "state": "off"}
    controller.refreshTether()
    _settle(controller)
    assert controller.tether == {"available": False}
    assert controller.errorText == ""


def test_transient_tether_read_failure_keeps_the_last_state():
    backend = _TetherBackend()
    controller = _tether_controller(backend)
    controller.refreshTether()
    _settle(controller)
    before = dict(controller.tether)

    backend.fail = "status timed out"
    controller.refreshTether()
    _settle(controller)

    assert controller.tether == before
    assert controller.tether["available"] is True
    assert "status timed out" in controller.errorText


def test_failed_tether_request_reports_and_clears_pending():
    backend = _TetherBackend(fail="the iPhone is not connected over Bluetooth yet")
    controller = _tether_controller(backend)
    controller._tether = {"available": True, "state": "off"}

    controller.setTetherConnected(True)
    _settle(controller)

    assert controller.tether["pending"] is False
    assert "not connected over Bluetooth" in controller.errorText


def test_tethering_opt_in_is_saved_and_reflected():
    backend = _TetherBackend()
    backend.enabled = False
    controller = _tether_controller(backend)
    controller.refreshTether()
    _settle(controller)
    assert controller.tether["enabled"] is False
    assert "turned off" in controller.tether["summary"]

    controller.setTethering(True, False)
    controller.setTethering(False, False)  # ignored while the first is pending
    _settle(controller)

    assert backend.tether_calls == ["state", "configure:True:False"]
    assert controller.tether["enabled"] is True
    assert controller.tether["autoconnect"] is False
    assert controller.tether["pending"] is False

    controller.setTethering(True, True)
    _settle(controller)
    assert controller.tether["autoconnect"] is True



class _AudioBackend(_Backend):
    def __init__(self):
        super().__init__()
        self.routes = []

    def set_phone_audio_route(self, route):
        self.routes.append(route)
        return route


def test_phone_audio_switch_follows_status_and_sends_only_valid_routes():
    backend = _AudioBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    assert controller.phoneAudio["supported"] is False  # older daemon: no keys

    controller._status = {
        "phone_audio_route": "unavailable",
        "phone_audio_reason": "keep_phone_audio_on_phone",
    }
    audio = controller.phoneAudio
    assert audio["available"] is False
    assert "BLUEFERRY_KEEP_PHONE_AUDIO_ON_PHONE=false" in audio["hint"]

    controller._status = {"phone_audio_route": "pc", "phone_audio_pending": ""}
    assert controller.phoneAudio["onPc"] is True and controller.phoneAudio["available"] is True

    controller.setPhoneAudioRoute("speaker")
    controller.setPhoneAudioRoute("phone")
    assert controller.busy is False
    controller._pool.waitForDone(1000)
    assert backend.routes == ["phone"]


def test_phone_audio_hint_follows_the_typed_playing_field_from_a_refresh():
    """GetStatus → BackendStatus (typed field, not in .extra) → phoneAudio."""
    reported = {
        "daemon": True, "storage_state": "ready",
        "phone_audio_route": "pc", "phone_audio_reason": "",
        "phone_audio_pending": "", "phone_audio_playing": "pc",
    }

    class Backend(_Backend):
        def status(self):
            return BackendStatus.from_dict(reported)

    controller = BridgeController(
        backend=Backend(), setup=object(), subscribe=False, autostart=False,
    )
    changed: list[int] = []
    controller.statusChanged.connect(lambda: changed.append(1))
    controller._apply_snapshot(controller._snapshot())
    assert controller.phoneAudio["hint"] == "Playing on this computer."
    # Only where the sound plays changes, e.g. AirPlay picked on the iPhone.
    reported["phone_audio_playing"] = "phone"
    changed.clear()
    controller._apply_snapshot(controller._snapshot())
    assert changed
    audio = controller.phoneAudio
    assert audio["mismatch"] is True and audio["onPc"] is True
    assert audio["hint"] == "The iPhone is playing on its own speaker (chosen on the iPhone)."
    assert audio["sync"] == ""
    reported["phone_audio_delay_ms"] = 110
    reported["phone_audio_delay_reporting"] = True
    controller._apply_snapshot(controller._snapshot())
    assert controller.phoneAudio["sync"] == "A/V sync: this computer reports 110 ms."


def test_feature_hints_point_to_the_setting_for_each_opt_in():
    controller = BridgeController(backend=object(), setup=object(), subscribe=False, autostart=False)
    controller._status = {"proximity_lock": "idle"}
    hints = controller.featureHints
    assert "Show and control what the iPhone is playing" in hints["media"]
    assert "Settings \u203a Calls & Audio" in hints["calls"]
    assert "Keep the iPhone's recent calls" in hints["callHistory"]
    assert "Keep recent iPhone notifications" in hints["notifications"]
    assert "proximity" not in hints
    controller._status = {}
    assert "Update the BlueFerry backend" in controller.featureHints["proximity"]

    controller._status = {
        "media_control_enabled": True, "calls_enabled": True, "phone_battery_level": 50,
        "call_history_enabled": True, "notification_history_enabled": True,
        "proximity_lock": "idle",
    }
    assert controller.featureHints == {}


def test_usb_charging_view_carries_the_shared_wording():
    controller = BridgeController(backend=object(), setup=object(), subscribe=False, autostart=False)
    controller._status = {}
    view = controller.usbCharging
    assert view["supported"] is False and view["state"] == "" and view["text"] == ""
    assert view["title"] == "Show Charging over USB"
    assert "data cable" in view["description"] and view["note"] == ""

    controller._status = {
        "phone_usb_charging": "matched", "phone_battery_charging": True,
        "phone_battery_full": False,
    }
    assert (controller.usbCharging["state"], controller.usbCharging["text"]) == (
        "charging", "charging",
    )
    controller._status = {"phone_usb_charging": "matched", "phone_battery_full": True}
    assert controller.usbCharging["text"] == "fully charged"
    # A foreign device never carries values, so nothing shows.
    controller._status = {"phone_usb_charging": "unmatched"}
    assert controller.usbCharging["state"] == ""
    controller._status = {"phone_usb_charging": "unavailable"}
    assert "libimobiledevice" in controller.usbCharging["note"]


def test_usb_charging_view_carries_a_plugins_charging_word():
    controller = BridgeController(backend=object(), setup=object(), subscribe=False, autostart=False)
    controller._status = {
        "phone_usb_charging": "off", "phone_battery_level": 91,
        "phone_battery_source": "plugin", "phone_battery_charging": True,
    }
    assert (controller.usbCharging["state"], controller.usbCharging["text"]) == (
        "charging", "charging",
    )


def test_notification_failure_stays_in_the_tab(monkeypatch):
    controller = _inline_controller(monkeypatch, _PhoneLinkBackend(fail_notifications=True))
    controller._status = _notification_status()
    controller.statusChanged.emit()
    controller.watchNotifications(True)
    assert controller.notifications == []
    assert "locked" in controller.notificationsInfo["error"]
    assert controller.errorText == ""


def test_notifications_are_fetched_only_while_watched_and_forgotten_after(monkeypatch):
    backend = _PhoneLinkBackend()
    controller = _inline_controller(monkeypatch, backend)
    controller._status = _notification_status()
    controller.statusChanged.emit()
    controller.refreshNotifications()
    controller._notificationsInvalidated()
    assert backend.notification_calls == 0

    controller.watchNotifications(True)
    assert backend.notification_calls == 1
    assert controller.notifications[0]["app"] == "com.example.chat"
    assert controller.notifications[0]["body"] == ""
    assert controller.notificationsInfo == {
        "enabled": True, "content": False, "error": "",
        # An older daemon reports no pin limit.
        "pinLimitReached": False, "pinLimitText": "", "pinError": "",
    }

    controller.watchNotifications(False)
    assert controller.notifications == []


def _notification_status(**changes):
    return {
        "daemon": True, "notification_history_enabled": True,
        "notification_content_shown": True, "storage_state": "ready",
        "phone_profile_id": "11111111-1111-4111-8111-111111111111", **changes,
    }


def _notification_snapshot(body="private notification", **changes):
    return {
        "enabled": True, "content": True, "notifications": [
            {"app_id": "com.example.chat", "title": "Private title",
             "subtitle": "Private subtitle", "body": body},
        ], **changes,
    }


@pytest.fixture
def notification_controller(monkeypatch):
    controller = BridgeController(backend=object(), setup=object(), subscribe=False, autostart=False)
    controller._storage_unlock_attempted = True
    pending = []

    def run_deferred(operation, on_done=None, on_failed=None, *, busy=True):
        assert busy is False
        pending.append((on_done, on_failed))

    monkeypatch.setattr(controller, "_run", run_deferred)

    def status(**changes):
        controller._apply_snapshot((ConversationSnapshot(
            status=BackendStatus.from_dict(_notification_status(**changes)),
        ), None))
        controller._now_playing_timer.stop()

    status()
    yield controller, pending, status
    controller._notification_history._timer.stop()
    controller._now_playing_timer.stop()
    controller.deleteLater()


@pytest.mark.parametrize("change", [
    {"daemon": False}, {"notification_history_enabled": False}, {"storage_state": "locked"},
    {"notification_content_shown": False},
    {"phone_profile_id": "22222222-2222-4222-8222-222222222222"},
])
@pytest.mark.parametrize("outcome", ["success", "error"])
def test_notification_access_change_clears_rows_and_rejects_old_responses(
    notification_controller, change, outcome,
):
    controller, pending, status = notification_controller
    controller.watchNotifications(True)
    pending.pop()[0](_notification_snapshot())
    assert controller.notifications[0]["body"] == "private notification"
    controller.refreshNotifications()
    old_done, old_failed = pending.pop()

    status(**change)
    assert controller.notifications == []
    assert controller.notificationsInfo["content"] is False
    if outcome == "success":
        old_done(_notification_snapshot("stale private text"))
    else:
        old_failed("stale error")
    assert controller.notifications == []
    assert controller.notificationsInfo["error"] == ""

    if change.get("notification_content_shown") is False:
        pending.pop()[0](_notification_snapshot())
        assert controller.notifications[0]["app"] == "com.example.chat"
        assert all(controller.notifications[0][field] == "" for field in ("title", "subtitle", "body"))
    elif "phone_profile_id" in change:
        pending.pop()[0](_notification_snapshot("new phone"))
        assert controller.notifications[0]["body"] == "new phone"
    else:
        assert pending == []
        status()
        assert len(pending) == 1
        pending.pop()[0](_notification_snapshot("recovered"))
        assert controller.notifications[0]["body"] == "recovered"


@pytest.mark.parametrize("outcome", ["success", "error"])
def test_notification_response_cannot_cross_tab_visits(notification_controller, outcome):
    controller, pending, _status = notification_controller
    controller.watchNotifications(True)
    done, failed = pending.pop()
    controller.watchNotifications(False)
    controller.watchNotifications(True)
    assert pending == []  # Wait for the old operation before starting another.
    if outcome == "success":
        done(_notification_snapshot())
    else:
        failed("old visit failed")
    assert controller.notifications == []
    assert controller.notificationsInfo["error"] == ""
    assert len(pending) == 1
    pending.pop()[0](_notification_snapshot("current visit"))
    assert controller.notifications[0]["body"] == "current visit"


def test_notification_refreshes_coalesce_and_keep_recent_rows_on_bluetooth_loss(notification_controller):
    controller, pending, status = notification_controller
    controller.watchNotifications(True)
    for _ in range(10):
        controller.refreshNotifications()
    assert len(pending) == 1
    pending.pop()[0](_notification_snapshot())
    assert len(pending) == 1
    pending.pop()[0](_notification_snapshot("latest"))
    assert pending == []
    status(ancs=False, map=False, pbap=False)
    assert controller.notifications[0]["body"] == "latest"
    assert pending == []


@pytest.mark.parametrize("change", [{"enabled": False}, {"content": False}])
def test_notification_snapshot_respects_its_privacy_flags(notification_controller, change):
    controller, pending, _status = notification_controller
    controller.watchNotifications(True)
    pending.pop()[0](_notification_snapshot(**change))
    if change.get("enabled") is False:
        assert controller.notifications == []
    else:
        assert controller.notifications[0]["body"] == ""
        assert controller.notifications[0]["title"] == ""
        assert controller.notifications[0]["subtitle"] == ""
    assert controller.notificationsInfo["content"] is False


def test_notifications_opened_before_backend_ready_load_when_it_returns(notification_controller):
    controller, pending, status = notification_controller
    status(daemon=False)
    controller.watchNotifications(True)
    controller.refreshNotifications()
    assert pending == []
    status()
    pending.pop()[1]("backend restarting")
    assert controller.notificationsInfo["error"] == "backend restarting"
    status(daemon=False)
    assert controller.notificationsInfo["error"] == ""
    status()
    pending.pop()[0](_notification_snapshot())
    assert controller.notifications[0]["body"] == "private notification"


def test_phone_name_comes_from_the_configured_device():
    controller = BridgeController(backend=object(), setup=object(), subscribe=False, autostart=False)
    assert controller.phoneName == "iPhone"
    controller._configuration = ConfigurationState.from_dict({"configured": True, "mac": "AA"})
    controller._devices = [{"mac": "BB", "name": "Other"}, {"mac": "AA", "name": "Josh's iPhone"}]
    assert controller.phoneName == "Josh's iPhone"


def test_phone_card_and_tab_wording_come_from_phone_link_view():
    controller = BridgeController(backend=object(), setup=object(), subscribe=False, autostart=False)
    assert controller.phoneConnection == "BlueFerry service is not running"
    assert controller.dialKeys[10] == ["0", "+"]
    assert controller.dialable("+41 (79) 1-2") == "+417912"
    assert controller.callsHint({"calls_enabled": True}, "ready") == ""
    assert "oFono" in controller.callsHint({"calls_enabled": True}, "unavailable")
    view = controller.notificationsView({"enabled": True, "content": False}, "")
    assert view["title"] == "No Notifications Yet" and view["contentHint"]
    controller._contact_results = [
        {"name": "Kim", "address": "0491570156"}, {"name": "Kim", "address": "kim@example.org"},
    ]
    assert controller.dialSuggestions == [{"name": "Kim", "address": "0491570156"}]


def _inline_controller(monkeypatch, backend):
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)

    def run_inline(operation, on_done=None, on_failed=None, *, busy=True):
        assert busy is False
        try:
            value = operation()
        except Exception as error:
            on_failed(str(error))
        else:
            if on_done is not None:
                on_done(value)

    monkeypatch.setattr(controller, "_run", run_inline)
    return controller


class _PhoneLinkBackend:
    def __init__(self, *, fail_notifications=False):
        self.routes = []
        self.notification_calls = 0
        self.fail_notifications = fail_notifications

    def set_phone_audio_route(self, route):
        self.routes.append(route)
        return route

    def notifications(self, limit=50):
        self.notification_calls += 1
        if self.fail_notifications:
            raise BackendError("local history is locked")
        return {"enabled": True, "content": False, "notifications": [
            {"id": 1, "app_id": "com.example.chat", "app_name": "",
             "time": "2026-10-06T10:00:00+00:00"},
        ]}


def test_photo_load_failure_stops_the_spinner(monkeypatch):
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    from blueferry import photos_view
    controller._photos._runner = InlineRunner()
    monkeypatch.setattr(photos_view, "find_plugin",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    controller.watchPhotos(True)
    assert controller.photos["loaded"] is True and controller.photos["hint"] == "boom"


def test_photos_load_only_while_watched_and_open_the_original(monkeypatch, tmp_path):
    from blueferry import photos_view
    from blueferry.plugin_api.client import Photo
    from blueferry.plugin_api.testing import manifest
    from blueferry.qt.thumbnails import thumbnail_url

    from .photo_fixtures import png
    from .test_photo_thumbnails import png_bomb

    plugin = manifest()
    thumb = tmp_path / "t.webp"
    thumb.write_bytes(png(2, 2))
    bomb = tmp_path / "bomb.png"
    bomb.write_bytes(png_bomb(100_000, 100_000))
    original = tmp_path / "IMG_1.HEIC"
    snapshot = photos_view.PhotosSnapshot(True, True, "1 recent items", [
        Photo("a", "2026-10-06T16:21:00Z", "video", thumb),
        Photo("b", "2026-10-06T16:22:00Z", "image", bomb),
    ])
    monkeypatch.setattr(photos_view, "find_plugin", lambda: plugin)
    monkeypatch.setattr(photos_view, "load_recent", lambda manifest: snapshot)
    fetched = []
    monkeypatch.setattr(photos_view, "fetch_original",
                        lambda manifest, photo_id: fetched.append(photo_id) or original)
    opened = []
    from PySide6.QtGui import QDesktopServices
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    controller._photos._runner = controller._photos._open_runner = InlineRunner()
    controller.refreshPhotos()
    assert controller.photos["loaded"] is False  # not watched: nothing loaded
    controller.watchPhotos(True)
    item = controller.photos["items"][0]
    # Through the image provider: QML never opens the thumbnail path itself.
    assert item["video"] is True and item["thumbnail"] == thumbnail_url(thumb)
    assert item["thumbnail"].startswith("image://blueferry-thumbnail/")
    assert item["original"] == "" and controller.photos["ready"] is True
    assert not controller.busy
    # A thumbnail declaring 10 gigapixels never reaches QML's image loader.
    assert controller.photos["items"][1]["thumbnail"] == ""
    controller.openPhoto("a")
    assert fetched == ["a"] and opened == [str(original)]
    assert not controller.busy
    assert controller.photos["items"][0]["original"].endswith("/IMG_1.HEIC")
    controller.watchPhotos(False)
    assert controller.photos["items"] == []


def test_a_photo_of_a_plugin_disabled_meanwhile_is_not_fetched(monkeypatch, tmp_path):
    from blueferry import photos_view
    from blueferry.plugin_api.client import Photo
    from blueferry.plugin_api.testing import manifest

    plugin = manifest()
    found = [plugin]
    snapshot = photos_view.PhotosSnapshot(True, True, "1 recent items", [
        Photo("a", "2026-10-06T16:21:00Z", "photo", tmp_path / "t.webp"),
    ])
    monkeypatch.setattr(photos_view, "find_plugin", lambda: found[0])
    monkeypatch.setattr(photos_view, "load_recent", lambda manifest: snapshot)
    fetched = []
    monkeypatch.setattr(photos_view, "fetch_original",
                        lambda manifest, photo_id: fetched.append(photo_id) or tmp_path / "a")
    opened = []
    from PySide6.QtGui import QDesktopServices
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url))
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    controller._photos._runner = controller._photos._open_runner = InlineRunner()
    controller.watchPhotos(True)
    found[0] = None  # disabled after the list loaded
    controller.openPhoto("a")
    assert fetched == [] and opened == []

    controller._plugin_set = (("io.example.demo", True),)
    monkeypatch.setattr(controller._plugin_settings, "state",
                        lambda: {"loaded": True,
                                 "plugins": [{"id": "io.example.demo", "enabled": False}]})
    monkeypatch.setattr(photos_view, "load_recent",
                        lambda manifest: photos_view.PhotosSnapshot(False, False, "none", []))
    controller._plugin_set_changed()
    assert controller._photos.plugin is None and controller.photos["items"] == []


def test_installing_the_first_plugin_reloads_cards_and_photos(monkeypatch):
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    reloads = []
    photo_refreshes = []
    monkeypatch.setattr(controller._plugin_surfaces, "schedule_reload",
                        lambda: reloads.append(True))
    monkeypatch.setattr(controller._photos, "plugins_changed",
                        lambda: photo_refreshes.append(True))
    state = {"loaded": False, "plugins": []}
    monkeypatch.setattr(controller._plugin_settings, "state", lambda: dict(state))

    controller._plugin_set_changed()  # list not loaded yet: nothing known
    assert controller._plugin_set is None and reloads == []
    state["loaded"] = True
    controller._plugin_set_changed()  # first load: no plugin installed
    assert controller._plugin_set == () and reloads == []
    state["plugins"] = [{"id": "io.example.demo", "enabled": True}]
    controller._plugin_set_changed()  # the very first plugin was installed
    assert reloads == [True] and photo_refreshes == [True]
    controller._plugin_set_changed()  # unchanged: no second reload
    assert reloads == [True]


def test_manual_reconnect_reports_an_unreachable_phone(monkeypatch):
    from blueferry.reconnect_view import UNREACHABLE_TEXT

    backend = _Backend()
    results = iter(["unreachable", "started"])
    backend.reconnect_phone = lambda: next(results)
    controller = BridgeController(
        backend=backend, setup=object(), subscribe=False, autostart=False,
    )
    monkeypatch.setattr(
        controller, "_run",
        lambda operation, on_done=None, *_args, **_kwargs: on_done(operation()),
    )
    monkeypatch.setattr(controller, "refresh", lambda: None)
    controller._status = {
        "daemon": True, "phone_reconnect_state": "waiting",
        "phone_reconnect_next_in_sec": 120,
    }
    assert controller.reconnect["offered"] is True
    assert controller.reconnect["attention"] is False
    controller.reconnectPhone()
    assert controller.errorText == UNREACHABLE_TEXT
    controller._set_error("")
    controller.reconnectPhone()
    assert controller.reconnect["hint"].startswith("Reconnecting")
    # The started attempt later fails: the same clear message, once.
    controller._status["phone_reconnect_state"] = "unreachable"
    controller._follow_manual_reconnect()
    assert controller.errorText == UNREACHABLE_TEXT


def test_reconnect_banner_names_a_stuck_profile_and_a_hung_bluez():
    controller = BridgeController(
        backend=_Backend(), setup=object(), subscribe=False, autostart=False,
    )
    controller._status = {
        "daemon": True, "phone_reconnect_state": "connected",
        "profile_reset_suggested": "hfp_powered_timeout",
    }
    assert controller.reconnect["attention"] is True
    assert "HFP" in controller.reconnect["hint"]
    controller._status = {
        "daemon": True, "phone_reconnect_state": "waiting",
        "bluez_unresponsive": True, "bluez_unresponsive_reason": "kernel",
    }
    assert controller.reconnect["attention"] is True
    assert "Restart the computer" in controller.reconnect["hint"]


def test_phone_links_only_ask_for_confirmation():
    class DialBackend(_Backend):
        def __init__(self):
            super().__init__()
            self.dialed = []

        def dial(self, number):
            self.dialed.append(number)
            return "voicecall01"

    backend = DialBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _apply_threads(controller, [Thread(
        key="address:phone:15550100000", name="Test Contact", is_group=False,
        recipients=("+15550100000",), reply_ready=True, messages=(), last_ts="",
    )])
    requested = []
    controller.dialLinkRequested.connect(lambda number, problem: requested.append((number, problem)))

    controller.requestDialLink("tel:+1-555-010-0000")
    controller.requestDialLink("tel:*21#")
    controller.requestDialLink("callto:112")
    controller.requestDialLink("tel:7042;phone-context=example.com")
    controller.requestDialLink("tel:+15550100000;ext=7")
    controller.requestDialLink("tel:+15550100000;m-routing=private")
    controller.requestDialLink("Alice 2026")
    controller.requestDialLink("+1 555 123 4567 ext 89")
    controller.requestDialLink("0491570156")
    controller._pool.waitForDone(1000)
    assert requested == [
        ("+15550100000", ""), ("", "invalid"), ("112", "emergency"),
        ("", "invalid"), ("", "invalid"), ("", "invalid"),
        ("", "invalid"), ("", "invalid"), ("0491570156", ""),
    ]
    assert backend.dialed == []
    assert controller.contactNameForNumber("+15550100000") == "Test Contact"
    assert controller.contactNameForNumber("+15550100009") == ""



def test_mute_and_decline_with_message_reach_the_backend(monkeypatch):
    from blueferry.models import CallsSnapshot

    class CallBackend:
        def __init__(self):
            self.requests = []
            self.fail_send = False

        def set_call_muted(self, muted):
            self.requests.append(("mute", muted))

        def decline_call_with_message(self, call_id, text):
            self.requests.append(("decline", call_id, text))
            if self.fail_send:
                raise BackendError("The call was declined, but the message was not sent.")

        def calls(self):
            self.requests.append(("calls",))
            return CallsSnapshot()

    backend = CallBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _inline_runs(controller, monkeypatch)
    controller._status = {"calls_enabled": True, "calls_quick_replies": ["Later"]}
    notices = []
    controller.callNoticeChanged.connect(lambda: notices.append(dict(controller.callNotice)))

    ringing = {"call_id": "voicecall01", "state": "incoming", "number": "+41790000001"}
    decline = controller.declineMessageView(controller.status, ringing)
    assert decline["available"] is True and decline["label"] == "Decline with message"
    assert [choice["label"] for choice in decline["choices"]] == ["Later", "Own text…"]
    assert decline["choices"][-1]["value"] == decline["custom"]
    assert decline["max_chars"] == 1000 and decline["title"] == "Decline with message"
    assert controller.declineMessageView(controller.status, {**ringing, "number": ""})[
        "available"] is False
    assert controller.declineMessageView({}, ringing)["available"] is False
    assert controller.declineMessageError("  ") == "Type a message first."

    backend.requests.clear()
    controller.declineCallWithMessage("voicecall01", "   ")  # nothing to send
    controller.declineCallWithMessage("", "Later")
    assert backend.requests == []
    controller.declineCallWithMessage("voicecall01", " Later ")
    assert backend.requests == [("decline", "voicecall01", "Later"), ("calls",)]
    assert controller.callNotice == {"text": "Call declined and message sent.", "error": False}

    backend.fail_send = True
    controller.declineCallWithMessage("voicecall01", "Later")
    assert controller.callNotice == {
        "text": "The call was declined, but the message was not sent.", "error": True,
    }
    assert backend.requests[-1] == ("calls",)
    controller.clearCallNotice()
    assert controller.callNotice == {}
    assert notices[-1] == {} and len(notices) == 4


def test_mute_shows_the_request_until_the_next_list_and_reports_a_refusal(monkeypatch):
    from blueferry.models import CallsSnapshot

    call = {"call_id": "voicecall01", "state": "active"}

    def snapshot(muted, *extra):
        return CallsSnapshot.from_dict({"state": "ready", "calls": [call, *extra], "audio": {
            "state": "ready", "muted": muted, "input": {"stream": True}}})

    class MuteBackend:
        def __init__(self):
            self.requests = []
            self.listed = snapshot(False)
            self.refuse = ""

        def set_call_muted(self, muted):
            self.requests.append(("mute", muted))
            if self.refuse:
                raise BackendError(self.refuse)
            # A CallsChanged list that was already on its way predates the write.
            controller._apply_calls(snapshot(not muted, {"call_id": "voicecall02", "state": "held"}))

        def calls(self):
            self.requests.append(("calls",))
            return self.listed

    backend = MuteBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _inline_runs(controller, monkeypatch)
    controller._status = {"calls_enabled": True}
    controller._apply_calls(snapshot(False))
    toasts = []
    controller.callToastRequested.connect(toasts.append)
    shown = []
    controller.phoneCallsChanged.connect(
        lambda: shown.append(controller.phoneCallAudio.get("muted")))

    def mute_view():
        return controller.callAudioView(controller.phoneCallAudio, {})["mute"]

    assert mute_view()["available"] is True and mute_view()["label"] == "Mute"
    backend.listed = snapshot(True)
    controller.setCallMuted(True)
    assert backend.requests == [("mute", True), ("calls",)]
    assert shown[0] is True, "the button follows the request at once"
    assert len(shown) >= 2 and False not in shown, "an older list must not undo the request"
    assert controller._mute_pending is None
    assert mute_view()["muted"] is True and mute_view()["label"] == "Unmute"

    # The daemon reported another state: the real one wins.
    shown.clear()
    backend.listed = snapshot(True)
    controller.setCallMuted(False)
    assert shown[-1] is True and mute_view()["muted"] is True

    # NotReady: back to the daemon's state, with a passive notification.
    shown.clear()
    backend.refuse = "The call audio is not ready yet."
    controller.setCallMuted(False)
    assert toasts == ["The call audio is not ready yet."]
    assert shown[:2] == [False, True] and mute_view()["muted"] is True
    assert controller.errorText == ""

    # A mute ends with the call.
    controller._mute_pending = False
    controller._apply_calls(CallsSnapshot.from_dict({"state": "ready", "calls": []}))
    assert controller._mute_pending is None


def test_quick_replies_are_checked_and_saved_from_the_settings(monkeypatch):
    class ReplyBackend:
        def __init__(self):
            self.saved = []

        def set_call_quick_replies(self, replies):
            self.saved.append(list(replies))
            return {"calls_quick_replies": list(replies)}

    backend = ReplyBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _inline_runs(controller, monkeypatch)
    outcomes = []
    controller.quickRepliesSaved.connect(lambda: outcomes.append("saved"))
    controller.quickRepliesSaveFailed.connect(outcomes.append)
    assert controller.quickReplySettingsView({})["supported"] is False
    controller._status = {"daemon": True, "calls_quick_replies": ["A", "B"]}
    changed = []
    controller.statusChanged.connect(lambda: changed.append(True))

    view = controller.quickReplySettingsView(controller.status)
    assert view["supported"] is True and view["replies"] == ["A", "B"]
    assert controller.quickReplyError("B", -1) == "This reply already exists."
    assert controller.quickReplyError("B", 1) == ""  # unchanged while editing it
    assert controller.addQuickReply("A") == "This reply already exists."
    assert backend.saved == []

    assert controller.addQuickReply(" C ") == ""
    assert backend.saved[-1] == ["A", "B", "C"] and outcomes == ["saved"]
    assert controller.status["calls_quick_replies"] == ["A", "B", "C"] and changed
    assert controller.replaceQuickReply(0, "") == "A reply cannot be empty."
    assert controller.replaceQuickReply(0, "Z") == ""
    assert backend.saved[-1] == ["Z", "B", "C"]
    assert controller.replaceQuickReply(7, "Y") == "" and len(backend.saved) == 2
    controller.removeQuickReply(1)
    controller.removeQuickReply(9)
    assert backend.saved[-1] == ["Z", "C"] and len(backend.saved) == 3

    controller._status["calls_quick_replies"] = ["1", "2", "3", "4", "5"]
    assert controller.addQuickReply("6") == "At most 5 replies can be saved."
    assert controller.quickReplySettingsView(controller.status)["can_add"] is False
    controller.removeQuickReply(0)
    controller.removeQuickReply(0)
    controller.removeQuickReply(0)
    controller.removeQuickReply(0)
    controller.removeQuickReply(0)
    assert backend.saved[-1] == []
    view = controller.quickReplySettingsView(controller.status)
    assert view["replies"] == [] and view["max_chars"] == 160

    def refuse(_replies):
        raise BackendError("could not save the quick replies")

    backend.set_call_quick_replies = refuse
    outcomes.clear()
    assert controller.addQuickReply("D") == ""
    assert outcomes == ["could not save the quick replies"]
    assert controller.status["calls_quick_replies"] == []


@pytest.mark.parametrize("read_outcome", ["success", "error", "unsupported"])
def test_tether_read_completion_cannot_release_pending_command(read_outcome):
    import threading
    import time

    from PySide6.QtGui import QGuiApplication

    read_started, release_read = threading.Event(), threading.Event()
    command_started, release_command = threading.Event(), threading.Event()
    delivered = threading.Event()
    commands = []

    class Backend:
        def tether_state(self):
            read_started.set()
            assert release_read.wait(5)
            if read_outcome == "error":
                raise BackendError("status timed out")
            if read_outcome == "unsupported":
                raise TetherUnsupportedError("older daemon")
            return TetherStatus(enabled=True)

        def tether_configure(self, enabled, automatic):
            commands.append((enabled, automatic))
            command_started.set()
            assert release_command.wait(5)
            return TetherStatus(enabled=enabled, autoconnect=automatic)

    application = QGuiApplication.instance() or QGuiApplication([])
    controller = _tether_controller(Backend())
    controller._apply_tether(TetherStatus(enabled=False))
    try:
        controller.refreshTether()
        assert read_started.wait(2)
        controller.setTethering(True, True)
        assert controller.tether["pending"] is True
        controller.tetherChanged.connect(delivered.set)
        controller.errorTextChanged.connect(delivered.set)
        release_read.set()
        assert command_started.wait(2)
        deadline = time.monotonic() + 2
        while not delivered.is_set() and time.monotonic() < deadline:
            application.processEvents()
        assert delivered.is_set()
        if read_outcome == "unsupported":
            assert controller.tether["available"] is False
        else:
            assert controller.tether["pending"] is True
        # Even an unsupported read must not release the outstanding command.
        controller.setTethering(False, False)
    finally:
        release_read.set()
        release_command.set()
        controller._pool.waitForDone(5000)
        application.processEvents()
    assert commands == [(True, True)]
    assert controller.tether["enabled"] is True
    assert controller.tether["autoconnect"] is True
    assert controller.tether["pending"] is False


def _run_inline_any(controller, monkeypatch):
    """Run tasks inline, recording whether each one asked for busy state."""
    busy_flags = []

    def run_inline(operation, on_done=None, on_failed=None, *, busy=True):
        busy_flags.append(busy)
        try:
            value = operation()
        except Exception as error:
            (on_failed or controller._operation_failed)(str(error))
        else:
            if on_done is not None:
                on_done(value)

    monkeypatch.setattr(controller, "_run", run_inline)
    return busy_flags


def test_media_volume_follows_now_playing_and_steps_through_media_commands():
    backend = _MediaBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    assert controller.mediaVolume["visible"] is False

    changes = []
    controller.nowPlayingChanged.connect(lambda: changes.append(True))
    controller._set_now_playing({
        "available": True, "supported_commands_known": True,
        "supported_commands": ["volume-up"], "player": {"volume": 0.4},
    })
    volume = controller.mediaVolume
    assert changes == [True]
    assert volume["visible"] is True
    assert volume["level_text"] == "Volume 40%"
    assert (volume["up_enabled"], volume["down_enabled"]) == (True, False)
    assert "does not offer" in volume["down_tooltip"]

    controller.sendMediaCommand(volume["up_command"])
    controller._pool.waitForDone(1000)
    assert backend.media_commands == ["volume-up"]
    assert controller.busy is False


class _PinBackend(_PhoneLinkBackend):
    def __init__(self, *, muted=()):
        super().__init__()
        self.pin_calls = []
        self.apps_calls = 0
        self.muted = set(muted)
        self.pin_error = None

    def notifications(self, limit=50):
        self.notification_calls += 1
        return {"enabled": True, "content": True, "pins_max": 2, "notifications": [
            {"key": "k1", "id": 1, "app_id": "com.example.chat", "app_name": "Chat",
             "time": "2026-10-06T10:00:00+00:00", "pinned": True, "removed": True,
             "actionable": False, "title": "Hi"},
            {"key": "k2", "id": 2, "app_id": "com.example.mail", "app_name": "Mail",
             "time": "2026-10-06T09:00:00+00:00", "pinned": False, "removed": False,
             "actionable": True},
        ]}

    def notification_apps(self):
        self.apps_calls += 1
        return {"apps": [
            {"app_id": app, "app_name": app.rsplit(".", 1)[-1].title(),
             "muted": app in self.muted, "seen": True}
            for app in ("com.example.chat", "com.example.mail")
        ], "max_muted": 100, "mute_available": True, "all_notifications": True}

    def set_notification_pinned(self, key, pinned):
        self.pin_calls.append((key, pinned))
        if self.pin_error is not None:
            raise self.pin_error
        return pinned

    def set_notification_app_muted(self, app_id, muted):
        if app_id == "fail":
            raise BackendError("local data is locked")
        (self.muted.add if muted else self.muted.discard)(app_id)
        return muted


def _allow_notifications(controller) -> None:
    """A status under which the shared model may read and show the list."""
    controller._notification_history.sync_status({
        "daemon": True, "notification_history_enabled": True,
        "storage_state": "ready", "notification_content_shown": True,
    })


def test_notification_rows_carry_pin_state_and_muted_apps(monkeypatch):
    backend = _PinBackend(muted={"com.example.mail"})
    controller = _inline_controller(monkeypatch, backend)
    _allow_notifications(controller)
    controller._status = {"notification_muted_app_count": 1}
    controller.watchNotifications(True)

    first, second = controller.notifications
    assert first["key"] == "k1" and first["pinned"] is True and first["can_pin"] is True
    assert first["removed_text"] == "Removed on iPhone"
    assert first["pin_label"] == "Unpin" and first["muted"] is False
    assert second["pin_label"] == "Pin" and second["muted"] is True
    info = controller.notificationsInfo
    # One of at most two pinned: pinning stays possible.
    assert info["pinLimitReached"] is False
    assert info["pinLimitText"].startswith("At most 2 notifications")
    assert info["pinError"] == ""
    assert backend.apps_calls == 1

    # A daemon without muting is not asked which apps are muted.
    controller._status = {}
    controller.refreshNotifications()
    assert backend.apps_calls == 1
    assert controller.notifications[1]["muted"] is False


def test_a_dropped_notification_reply_never_pairs_rows_with_other_keys(monkeypatch):
    from blueferry.qt.controller import _NotificationRunner

    backend = _PinBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _allow_notifications(controller)
    pending = []
    monkeypatch.setattr(
        controller, "_run",
        lambda operation, done=None, failed=None, *, busy=True: pending.append(
            (operation, done, failed)),
    )
    controller.watchNotifications(True)
    operation, done, _failed = pending.pop()
    done(operation())
    accepted = controller._notification_reply
    assert [row["key"] for row in controller.notifications] == ["k1", "k2"]

    # A reply the model drops (superseded, or the tab hid meanwhile) must not
    # replace the answer the shown rows came from.
    runner = _NotificationRunner(controller)
    runner.submit(lambda: {"notifications": [{"key": "k9"}]}, lambda _value: None)
    operation, done, _failed = pending.pop()
    done(operation())
    assert controller._notification_reply is accepted
    runner.submit(lambda: {}, None, lambda _message: None)
    operation, _done, failed = pending.pop()
    failed("NoReply")
    assert controller._notification_reply is accepted

    controller.refreshNotifications()
    controller.watchNotifications(False)
    operation, done, _failed = pending.pop()
    done(operation())  # answered after the tab was hidden
    assert controller._notification_reply == {}
    assert controller.notifications == []


def test_hiding_notifications_forgets_the_raw_answer_with_one_change(monkeypatch):
    backend = _PinBackend()
    controller = _inline_controller(monkeypatch, backend)
    _allow_notifications(controller)
    assert {"pinLimitReached", "pinLimitText", "pinError"} <= set(
        controller.notificationsInfo)
    controller.watchNotifications(True)
    assert controller._notification_reply["notifications"]
    changes = []
    controller.notificationsChanged.connect(lambda: changes.append(1))
    controller.watchNotifications(False)
    assert controller._notification_reply == {}
    assert controller.notifications == [] and len(changes) == 1


def test_muted_apps_are_chosen_on_the_gui_thread_before_the_read(monkeypatch):
    backend = _PinBackend(muted={"com.example.mail"})
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _allow_notifications(controller)
    pending = []
    monkeypatch.setattr(
        controller, "_run",
        lambda operation, done=None, failed=None, *, busy=True: pending.append(
            (operation, done, failed)),
    )
    controller._status = {"notification_muted_app_count": 1}
    controller.watchNotifications(True)
    controller._status = {}  # changed after the read was queued
    operation, done, _failed = pending.pop()
    done(operation())
    assert backend.apps_calls == 1
    assert controller.notifications[1]["muted"] is True


def test_pinning_refreshes_the_list_and_explains_a_failure(monkeypatch):
    class DBusFailure(Exception):
        def get_dbus_name(self):
            return "io.weirdware.BlueFerry.Error.InvalidArgs"

        def get_dbus_message(self):
            return "at most 20 notifications can be pinned"

    backend = _PinBackend()
    controller = _inline_controller(monkeypatch, backend)
    _allow_notifications(controller)
    controller.watchNotifications(True)
    calls = backend.notification_calls

    controller.setNotificationPinned("k2", True)
    controller.setNotificationPinned("", True)
    assert backend.pin_calls == [("k2", True)]
    assert backend.notification_calls == calls + 1

    try:
        raise BackendError("at most 20 notifications can be pinned") from DBusFailure()
    except BackendError as error:
        backend.pin_error = error
    controller.setNotificationPinned("k2", True)
    assert controller.notificationsInfo["pinError"] == (
        "The pinned list is full; unpin a notification first."
    )
    # The global error banner stays clean; leaving the tab forgets the error.
    assert controller.errorText == ""
    controller.watchNotifications(False)
    backend.pin_error = None
    controller.watchNotifications(True)
    assert controller.notificationsInfo["pinError"] == ""


def test_muted_apps_are_read_only_while_shown_and_only_from_capable_daemons(monkeypatch):
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QGuiApplication

    from blueferry.qt import controller as controller_module
    from tests.client_fakes import ManualRunner

    # The QTimer below only runs inside an application, also when this test
    # runs on its own.
    _application = QCoreApplication.instance() or QGuiApplication([])

    timers = ManualRunner()
    monkeypatch.setattr(controller_module, "qt_timers", lambda _parent: timers.timer)
    backend = _PinBackend(muted={"com.example.chat"})
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _allow_notifications(controller)
    _run_inline_any(controller, monkeypatch)
    # The first qt_timers timer is the notification list's (contacts and
    # search follow).
    notifications_timer = timers.timers[0]

    assert controller.notificationAppsSupported is False
    controller.watchNotificationApps(True)
    assert backend.apps_calls == 0

    controller._status = {"notification_muted_app_count": 1}
    assert controller.notificationAppsSupported is True
    controller.watchNotificationApps(True)
    apps = controller.notificationApps
    assert apps["loaded"] is True and apps["label"] == "Muted apps"
    assert [row["name"] for row in apps["rows"]] == ["Chat", "Mail"]
    assert apps["rows"][0]["muted"] is True

    controller.watchNotificationApps(False)
    assert controller.notificationApps["rows"] == []
    assert controller.notificationApps["loaded"] is False
    # The content-free signal refetches only what is on screen.
    controller._notificationAppsInvalidated()
    assert not controller._notification_apps_timer.isActive()
    controller.watchNotificationApps(True)
    controller._notificationAppsInvalidated()
    assert controller._notification_apps_timer.isActive()
    assert not notifications_timer.active  # the Notifications tab is hidden
    # A shown Notifications tab reloads too, to dim the newly muted rows.
    controller.watchNotifications(True)
    controller._notificationAppsInvalidated()
    assert notifications_timer.active


def test_muting_an_app_refreshes_the_list_and_reports_failures_in_the_section(monkeypatch):
    backend = _PinBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    busy = _run_inline_any(controller, monkeypatch)
    controller._status = {"notification_muted_app_count": 0}
    controller.watchNotificationApps(True)
    busy.clear()

    controller.setNotificationAppMuted("com.example.mail", True)
    # The setter is busy like the other settings; the reread is not.
    assert busy == [True, False]
    assert backend.muted == {"com.example.mail"}
    assert controller.notificationApps["rows"][1]["muted"] is True

    changes = []
    controller.notificationAppsChanged.connect(lambda: changes.append(True))
    controller.setNotificationAppMuted("fail", True)
    assert controller.notificationApps["error"] == "local data is locked"
    # The error shows at once; the reread for the switches keeps it.
    assert changes == [True, True]
    assert controller.errorText == ""
    controller.setNotificationAppMuted("com.example.mail", False)
    assert controller.notificationApps["error"] == ""
    assert backend.muted == set()


class _ConfigurationFailure(Exception):
    """The D-Bus error behind a refusal while settings.json can't be read."""

    MESSAGE = ("settings.json could not be read, so the change was not saved; "
               "repair or remove the file and try again")

    def get_dbus_name(self):
        return "io.weirdware.BlueFerry.Error.Configuration"

    def get_dbus_message(self):
        return self.MESSAGE


def _configuration_error() -> BackendError:
    try:
        raise BackendError(_ConfigurationFailure.MESSAGE) from _ConfigurationFailure()
    except BackendError as error:
        return error


def test_a_pin_refused_for_an_unreadable_settings_file_says_so(monkeypatch):
    backend = _PinBackend()
    controller = _inline_controller(monkeypatch, backend)
    _allow_notifications(controller)
    controller.watchNotifications(True)
    backend.pin_error = _configuration_error()
    controller.setNotificationPinned("k2", True)
    text = controller.notificationsInfo["pinError"]
    assert text == notification_pin_view.UNREADABLE_SETTINGS_TEXT
    assert controller.errorText == ""
    # The rows stay usable for the next try once the file is repaired.
    assert [row["key"] for row in controller.notifications] == ["k1", "k2"]


def test_a_mute_refused_for_an_unreadable_settings_file_shows_the_list_unavailable(
    monkeypatch,
):
    backend = _PinBackend()
    controller = BridgeController(backend=backend, setup=object(), subscribe=False, autostart=False)
    _run_inline_any(controller, monkeypatch)
    controller._status = {"notification_muted_app_count": 0}
    controller.watchNotificationApps(True)
    assert all(row["enabled"] for row in controller.notificationApps["rows"])

    # settings.json broke after the list was read.
    listed = backend.notification_apps

    def unreadable():
        return {**listed(), "mute_available": False}

    def refuse(_app_id, _muted):
        raise _configuration_error()

    backend.notification_apps = unreadable
    backend.set_notification_app_muted = refuse
    controller.setNotificationAppMuted("com.example.mail", True)
    apps = controller.notificationApps
    assert apps["error"] == _ConfigurationFailure.MESSAGE
    assert apps["available"] is False
    assert not any(row["enabled"] for row in apps["rows"])
    assert "settings.json can't be read" in apps["hint"]
    assert controller.errorText == ""


@pytest.mark.parametrize("change", [
    {"storage_state": "locked"},
    {"notification_content_shown": False},
], ids=["locked", "content-hidden"])
def test_the_raw_notification_answer_keeps_no_titles_or_bodies(monkeypatch, change):
    backend = _PinBackend()
    controller = _inline_controller(monkeypatch, backend)
    _allow_notifications(controller)
    controller.watchNotifications(True)
    assert controller.notifications[0]["key"] == "k1"
    assert "Hi" not in repr(controller._notification_reply)

    controller._notification_history.sync_status({
        "daemon": True, "notification_history_enabled": True,
        "storage_state": "ready", "notification_content_shown": True, **change,
    })
    assert "Hi" not in repr(controller._notification_reply)
    assert all(row["title"] == "" for row in controller.notifications)
    if not controller.notifications:
        assert controller._notification_reply == {}


def test_notification_rows_without_pin_keys_hide_the_pin_control(monkeypatch):
    backend = _PinBackend(muted={"com.example.chat"})
    backend.notifications = lambda limit=50: {
        "enabled": True, "notifications": [{"app_id": "com.example.chat", "time": ""}, "junk"],
    }
    controller = _inline_controller(monkeypatch, backend)
    _allow_notifications(controller)
    controller._status = {"notification_muted_app_count": 1}
    controller.watchNotifications(True)

    rows = controller.notifications
    assert len(rows) == 1
    assert rows[0]["can_pin"] is False and rows[0]["key"] == ""
    assert rows[0]["muted"] is True and rows[0]["app"] == "com.example.chat"

    controller.watchNotifications(False)
    assert controller.notifications == []


class _CardBackend:
    """ListContactCards, GetContact and Search answered from memory."""

    def __init__(self):
        self.pages = []
        self.searches = []

    def contact_cards(self, offset=0, limit=150, query=""):
        self.pages.append((offset, limit, query))
        return {"contacts": [{"id": "c1", "name": "Ada Lovelace", "organization": "",
                              "primary": "+15550001", "has_photo": True}],
                "total": 1, "offset": offset, "query": query}

    def contact(self, contact_id):
        if contact_id == "gone":
            from blueferry.client import ContactNotFoundError

            raise ContactNotFoundError("unknown contact")
        return ({"id": contact_id, "name": "Ada Lovelace", "has_photo": True,
                 "phones": [{"kind": "mobile", "label": "", "value": "+1 555 0001",
                             "number": "+15550001"}]}, b"\x89PNG photo")

    def contact_card_photos(self, ids):
        self.photo_reads = [*getattr(self, "photo_reads", []), list(ids)]
        return {key: b"\x89PNG row" for key in ids if key == "c1"}

    def search(self, query, limit):
        self.searches.append((query, limit))
        return {"query": query, "limit": limit, "messages": {"total": 1, "results": [
            {"thread_key": "t1", "handle": "h1", "thread_name": "Ada",
             "snippet": "at noon", "match_start": 3, "match_length": 4}]}}


def _card_status(epoch=1, photos=True):
    return {"contact_card_count": 1, "contact_card_epoch": epoch, "search_result_limit": 50,
            "contact_photos": photos}


def test_contacts_are_read_while_watched_and_the_card_photo_is_served(monkeypatch):
    backend = _CardBackend()
    controller = _inline_controller(monkeypatch, backend)
    controller._status = _card_status()
    controller.statusChanged.emit()
    assert controller.contactsSupported is True and backend.pages == []
    controller.watchContacts(True)
    assert backend.pages == [(0, 100, "")]
    assert controller.contacts["rows"][0]["title"] == "Ada Lovelace"
    assert controller.contacts["count_text"] == "1 contact"

    controller.openContact("c1")
    card = controller.contactCard
    assert card["open"] is True and card["sections"][0]["id"] == "phones"
    assert card["photo"].startswith("image://blueferry-avatar/")
    from blueferry.qt.avatars import address_from_id

    key = address_from_id(card["photo"].split("image://blueferry-avatar/", 1)[1])
    assert controller.avatar_bytes(key) == b"\x89PNG photo"
    assert controller.avatar_bytes("contact-card:999") is None

    # A new epoch reloads the list and reads the open card again.
    controller._status = _card_status(epoch=2)
    controller.statusChanged.emit()
    assert len(backend.pages) == 2

    controller.openContact("gone")
    assert controller.contactCard["stale"] is True
    assert controller.contactCard["photo"] == ""
    assert controller.avatar_bytes(key) is None

    controller.watchContacts(False)
    assert controller.contacts["rows"] == [] and controller.contactCard["open"] is False


def test_loading_another_contact_preserves_the_first_photo_url(monkeypatch):
    class TwoContacts(_CardBackend):
        def contact_cards(self, offset=0, limit=150, query=""):
            page = super().contact_cards(offset, limit, query)
            page["contacts"].append({**page["contacts"][0], "id": "c2", "name": "Grace"})
            return {**page, "total": 2}

        def contact_card_photos(self, ids):
            return {key: key.encode() for key in ids}

    controller = _inline_controller(monkeypatch, TwoContacts())
    controller._status = {**_card_status(), "contact_photos": True, "contact_photo_revision": 1}
    controller.statusChanged.emit()
    controller.watchContacts(True)
    controller.requestContactPhotos(["c1"])
    url = controller.contactRowPhoto("c1")
    assert url
    controller.requestContactPhotos(["c2"])
    assert controller.contactRowPhoto("c2")
    assert controller.contactRowPhoto("c1") == url


def test_contact_list_row_photos_are_served_by_card_id(monkeypatch):
    backend = _CardBackend()
    controller = _inline_controller(monkeypatch, backend)
    controller._status = {**_card_status(), "contact_photos": True, "contact_photo_revision": 1}
    controller.statusChanged.emit()
    controller.watchContacts(True)
    assert controller.contactRowPhoto("c1") == ""
    revision = controller.contactPhotoRevision
    controller.requestContactPhotos(["c1", "nobody"])
    assert backend.photo_reads == [["c1"]], "only listed rows with a photo"
    url = controller.contactRowPhoto("c1")
    assert url.startswith("image://blueferry-avatar/") and controller.contactPhotoRevision > revision
    from blueferry.qt.avatars import address_from_id

    key = address_from_id(url.split("image://blueferry-avatar/", 1)[1])
    assert controller.avatar_bytes(key) == b"\x89PNG row"
    assert controller.avatar_bytes("contact-row:c2") is None

    # Turning photos off drops them for the provider too.
    controller._status = {**controller._status, "contact_photos": False}
    controller.statusChanged.emit()
    assert controller.contactRowPhoto("c1") == "" and controller.avatar_bytes(key) is None
    controller._status = {**controller._status, "contact_photos": True}
    controller.statusChanged.emit()
    controller.requestContactPhotos(["c1"])
    assert controller.avatar_bytes(key) == b"\x89PNG row"
    controller.watchContacts(False)
    assert controller.avatar_bytes(key) is None


@pytest.mark.parametrize("status", [
    {"contact_photos": False},
    {"contact_photos": True, "contact_photos_state": "unknown"},
], ids=["off", "unknown"])
def test_the_card_photo_goes_once_contact_photos_are_off_or_unknown(monkeypatch, status):
    backend = _CardBackend()
    controller = _inline_controller(monkeypatch, backend)
    controller._status = _card_status()
    controller.statusChanged.emit()
    controller.watchContacts(True)
    controller.openContact("c1")
    photo = controller.contactCard["photo"]
    assert photo.startswith("image://blueferry-avatar/")
    from blueferry.qt.avatars import address_from_id

    key = address_from_id(photo.split("image://blueferry-avatar/", 1)[1])
    assert controller.avatar_bytes(key) == b"\x89PNG photo"

    controller._status = {**_card_status(), **status}
    controller.statusChanged.emit()
    assert controller.contactCard["open"] is True
    assert controller.contactCard["photo"] == ""
    assert controller.avatar_bytes(key) is None
    assert all(not row.get("has_photo") for row in controller.contacts["rows"])


def test_a_new_card_epoch_drops_the_shown_cards_at_once(monkeypatch):
    backend = _CardBackend()
    controller = _inline_controller(monkeypatch, backend)
    queued: list = []
    run_inline = controller._run
    monkeypatch.setattr(controller, "_run", lambda *args, **kwargs: queued.append(
        lambda: run_inline(*args, **kwargs)))

    def drain():
        while queued:
            queued.pop(0)()

    controller._status = _card_status()
    controller.statusChanged.emit()
    controller.watchContacts(True)
    drain()
    controller.openContact("c1")
    drain()
    assert controller.contacts["rows"] and controller.contactCard["photo"]

    controller._status = _card_status(epoch=2)
    controller.statusChanged.emit()
    # Before the new page arrives: nothing of the old epoch is shown.
    assert queued
    assert controller.contacts["rows"] == []
    assert controller.contactCard["photo"] == ""
    drain()
    assert controller.contacts["rows"]


@pytest.mark.parametrize("signal", ["history", "call-history"])
def test_history_signals_drop_the_search_answer_and_search_again(monkeypatch, signal):
    backend = _CardBackend()
    controller = _inline_controller(monkeypatch, backend)
    controller._status = _card_status()
    controller.statusChanged.emit()
    controller.setSearchQuery("noon")
    controller._search._timer._timer.timeout.emit()
    assert backend.searches == [("noon", 20)]
    assert controller.searchResults["sections"]

    if signal == "history":
        controller._historyChanged({})
    else:
        controller._callHistoryInvalidated()
    assert controller.searchResults["sections"] == []
    assert controller.searchResults["loading"] is True
    controller._search._timer._timer.timeout.emit()
    assert backend.searches == [("noon", 20), ("noon", 20)]
    assert controller.searchResults["sections"]


def test_a_status_with_locked_storage_drops_the_search_answer(monkeypatch):
    backend = _CardBackend()
    controller = _inline_controller(monkeypatch, backend)
    controller._status = {**_card_status(), "storage_state": "unlocked"}
    controller.statusChanged.emit()
    controller.setSearchQuery("noon")
    controller._search._timer._timer.timeout.emit()
    assert controller.searchResults["sections"]

    controller._status = {**_card_status(), "storage_state": "locked"}
    controller.statusChanged.emit()
    assert controller.searchResults["sections"] == []


def test_a_searched_call_beyond_the_first_page_is_read(monkeypatch):
    from blueferry.limits import MAX_CALL_HISTORY_QUERY_LIMIT
    from blueferry.models import CallHistoryEntry
    from blueferry.qt.controller import CALL_HISTORY_PAGE

    limits: list[int] = []
    retained = [CallHistoryEntry.from_dict({
        "direction": "incoming", "timestamp": f"2026-10-{1 + n // 100:02d}T10:00:00+00:00",
        "address": f"+1555{n:04d}", "id": f"call-{n}",
    }) for n in range(CALL_HISTORY_PAGE + 1)]

    class Backend:
        def call_history(self, limit=200):
            limits.append(limit)
            return retained[:limit]

    controller = _inline_controller(monkeypatch, Backend())
    controller._status = {"call_history_enabled": True}
    controller.watchCallHistory(True)
    assert limits == [CALL_HISTORY_PAGE]
    # A hit inside the shown page reads nothing more.
    controller.revealCall("call-0")
    assert limits == [CALL_HISTORY_PAGE]

    oldest = f"call-{CALL_HISTORY_PAGE}"
    controller.revealCall(oldest)
    assert limits == [CALL_HISTORY_PAGE, MAX_CALL_HISTORY_QUERY_LIMIT]
    ids = [i for row in controller.callHistoryRows["all"] for i in row["ids"]]
    assert oldest in ids

    # Leaving the page goes back to the first page next time.
    controller.watchCallHistory(False)
    controller.watchCallHistory(True)
    assert limits[-1] == CALL_HISTORY_PAGE


def test_contact_query_waits_for_a_pause(monkeypatch):
    backend = _CardBackend()
    controller = _inline_controller(monkeypatch, backend)
    controller._status = _card_status()
    controller.statusChanged.emit()
    controller.watchContacts(True)
    controller.setContactQuery("ad")
    assert backend.pages == [(0, 100, "")]
    controller._contact_book._timer._timer.timeout.emit()
    assert backend.pages[-1] == (0, 100, "ad")


def test_global_search_waits_for_a_pause_and_exposes_highlights_as_lists(monkeypatch):
    backend = _CardBackend()
    controller = _inline_controller(monkeypatch, backend)
    controller._status = _card_status()
    controller.statusChanged.emit()
    assert controller.searchSupported is True
    controller.setSearchQuery("noon")
    assert backend.searches == [] and controller.searchResults["loading"] is True
    controller._search._timer._timer.timeout.emit()
    assert backend.searches == [("noon", 20)]
    [section] = controller.searchResults["sections"]
    assert section["rows"][0]["highlight"] == [3, 4]
    assert section["rows"][0]["target"] == {"kind": "message", "thread_key": "t1",
                                            "handle": "h1"}
    controller.clearSearch()
    assert controller.searchResults["sections"] == []
