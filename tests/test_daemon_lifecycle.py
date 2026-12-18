"""Daemon readiness and deferred hardware initialization."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from blueferry import daemon as daemon_mod
from blueferry.bluez_health import BluezHealth


def _idle_recovery():
    """Recovery supervision watches the system bus; these tests run without it."""
    return SimpleNamespace(
        active=False, start=lambda: None,
        adapter=SimpleNamespace(restore_pending=False, cleanup_pending=False),
    )


@pytest.mark.parametrize("photos", [False, True])
def test_start_publishes_dbus_before_scheduling_bluetooth(make_daemon, monkeypatch, photos):
    import os
    from pathlib import Path

    monkeypatch.setattr(daemon_mod.config, "CONTACT_PHOTOS", photos)
    directory = Path(os.environ["XDG_RUNTIME_DIR"]) / "blueferry"
    directory.mkdir(mode=0o700)
    orphan = directory / "avatar-crashed.jpg"
    orphan.write_bytes(b"private avatar")
    instance = make_daemon()
    assert orphan.exists()  # A competing launch must not sweep the live owner's files.
    order = []
    scheduled = []
    periodic = []
    instance.recovery.adapter.reload_journal = lambda: order.append("recovery")

    monkeypatch.setattr(daemon_mod.config, "ensure_dirs", lambda: order.append("dirs"))
    monkeypatch.setattr(
        daemon_mod,
        "claim_bus_name",
        lambda: order.append("claim") or object(),
    )
    monkeypatch.setattr(
        daemon_mod,
        "MessagesService",
        lambda *_args, **_kwargs: order.append("service") or object(),
    )
    monkeypatch.setattr(
        daemon_mod.GLib,
        "timeout_add",
        lambda _delay, callback: scheduled.append(callback) or 1,
    )
    monkeypatch.setattr(
        daemon_mod.GLib,
        "timeout_add_seconds",
        lambda delay, callback: periodic.append((delay, callback)) or len(periodic),
    )
    monkeypatch.setattr(daemon_mod.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(
        instance,
        "_initialize_bluetooth",
        lambda: order.append("bluetooth"),
    )
    monkeypatch.setattr(instance, "_initialize_storage", lambda: order.append("storage"))
    monkeypatch.setattr(instance, "_retry_storage", lambda: order.append("retry") or True)
    instance.phone_audio = SimpleNamespace(
        remove=lambda: order.append("audio")
    )

    instance.start()

    assert not orphan.exists()  # Sweep after claiming the name, even with photos off.
    assert order == ["dirs", "claim", "recovery", "service", "storage"]
    assert len(scheduled) == 1
    storage_ticks = [tick for delay, tick in periodic if delay == daemon_mod.STORAGE_RETRY_SEC]
    assert len(storage_ticks) == 1
    assert storage_ticks[0]() is True
    assert order[-1] == "retry"
    del order[-1]
    assert instance._initializing is True

    scheduled[0]()

    assert order == ["dirs", "claim", "recovery", "service", "storage", "bluetooth"]
    assert instance._initializing is False


@pytest.mark.parametrize("photos", [False, True])
def test_photo_cleanup_retries_on_the_storage_tick(make_daemon, monkeypatch, photos):
    import os
    from pathlib import Path

    monkeypatch.setattr(daemon_mod.config, "CONTACT_PHOTOS", photos)
    directory = Path(os.environ["XDG_RUNTIME_DIR"]) / "blueferry"
    directory.mkdir(mode=0o700)
    orphan = directory / "avatar-crashed.jpg"
    orphan.write_bytes(b"private avatar")
    instance = make_daemon()
    unlink = Path.unlink
    monkeypatch.setattr(Path, "unlink", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        OSError("temporarily unavailable"),
    ))
    instance._avatar_files.sweep_orphans()
    assert orphan.exists() and instance._avatar_files.cleanup_pending
    monkeypatch.setattr(Path, "unlink", unlink)
    instance._retry_storage()
    assert not orphan.exists() and not instance._avatar_files.cleanup_pending


def test_stop_does_not_ask_obexd_to_remove_sessions(make_daemon, monkeypatch):
    instance = make_daemon()
    closed = []
    instance.adapter_class = SimpleNamespace(stop=lambda: None)
    instance.bearers = SimpleNamespace(stop=lambda: None)
    instance.profiles = SimpleNamespace(stop=lambda: None)
    instance.listener = None
    instance.mns_watch = None
    instance.ancs = None
    instance.solicitation = SimpleNamespace(stop=lambda: None)
    instance.events = SimpleNamespace(stop=lambda: None)
    instance._sleep_match = None
    owner_watches_removed = []
    instance._bluez_owner_match = SimpleNamespace(remove=lambda: owner_watches_removed.append(True))
    instance.storage = SimpleNamespace(close=lambda: None)
    instance.sessions = SimpleNamespace(
        close_all=lambda **kwargs: closed.append(kwargs),
        stop_monitoring=lambda: None,
    )
    instance.obex_worker = SimpleNamespace(
        shutdown=lambda **kwargs: kwargs["cleanup"]()
    )
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: None)
    removed = []
    contact_timers_stopped = []
    instance._storage_retry_id = 99
    monkeypatch.setattr(
        instance.contact_sync, "stop", lambda: contact_timers_stopped.append(True),
    )
    monkeypatch.setattr(daemon_mod.GLib, "source_remove", removed.append)

    instance.stop()

    assert closed == [{"remove_remote": False}]
    assert removed == [99]
    assert contact_timers_stopped == [True]
    assert instance._storage_retry_id is None
    assert owner_watches_removed == [True]
    assert instance._bluez_owner_match is None
    instance._on_bluez_owner_changed('org.bluez', ':1.1', ':1.2')
    assert instance._bluez_owner_generation == 0


@pytest.mark.parametrize("owns_name", [False, True])
def test_failed_startup_only_restores_bluetooth_for_bus_owner(make_daemon, monkeypatch, owns_name):
    instance = make_daemon()
    calls = []
    instance.recovery.adapter.reload_journal = lambda: calls.append("reload")
    instance.recovery.adapter.finish_shutdown = lambda: calls.append("restore")
    for name in ("adapter_class", "bearers", "profiles", "solicitation"):
        setattr(instance, name, SimpleNamespace(stop=lambda: None))
    instance.events.stop = lambda: None
    instance.listener = None
    instance.ancs = None
    instance._sleep_match = None
    instance.storage.close = lambda: None
    instance.sessions = SimpleNamespace(
        close_all=lambda **_kwargs: calls.append("close-local-sessions"),
        stop_monitoring=lambda: None,
    )
    instance.obex_worker = SimpleNamespace(
        submit=instance.obex_worker.submit,
        shutdown=lambda **kwargs: kwargs["cleanup"](),
    )
    monkeypatch.setattr(daemon_mod.config, "ensure_dirs", lambda: None)
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: None)

    def fail(*_args, **_kwargs):
        raise RuntimeError("startup failed")

    monkeypatch.setattr(daemon_mod, "claim_bus_name", (lambda: object()) if owns_name else fail)
    monkeypatch.setattr(daemon_mod, "MessagesService", fail)
    with pytest.raises(RuntimeError, match="startup failed"):
        instance.run()
    assert calls == (["reload", "restore", "close-local-sessions"] if owns_name
                     else ["close-local-sessions"])


def test_storage_poll_survives_a_transient_scheduling_failure(make_daemon):
    instance = make_daemon()
    attempts = []

    def retry():
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("wallet worker busy")

    instance._dbus_service = SimpleNamespace(retry_storage_unlock=retry)
    assert instance._retry_storage() is True
    assert instance._retry_storage() is True
    assert len(attempts) == 2


def test_startup_queues_storage_preparation_after_publishing_service(make_daemon):
    instance = make_daemon()
    calls = []
    instance._dbus_service = SimpleNamespace(
        retry_storage_unlock=lambda **kwargs: calls.append(kwargs),
    )
    instance._initialize_storage()
    assert calls == [{"initialize": True}]


def test_completed_phonebook_pull_verifies_contact_permission(make_daemon):
    instance = make_daemon()

    instance._contacts_refreshed()

    assert daemon_mod.CONTACTS in instance.setup_verification.verified


def test_status_exposes_split_ancs_and_last_le_error(make_daemon, monkeypatch):
    instance = make_daemon()
    instance.contacts = SimpleNamespace(count=lambda: 0)
    instance.ancs = SimpleNamespace(
        connected=False, subscribed=True, authorized=False,
    )
    instance.bearers = SimpleNamespace(
        snapshot=lambda: {
            "bredr": True,
            "le": False,
            "last_le_error": "org.bluez.Error.Failed",
            "last_le_error_message": "le-connection-abort-by-local",
        },
        reconnect_snapshot=lambda: {
            "state": "unreachable", "paused": True, "next_in_sec": 540,
        },
        legacy_connected=False,
    )
    instance.setup_verification = SimpleNamespace(verified=())
    monkeypatch.setattr(daemon_mod, "history_count", lambda **_kwargs: 0)
    monkeypatch.setattr(
        daemon_mod.config,
        "current_profile_id",
        lambda _mac: "01234567-89ab-4cde-8fab-0123456789ab",
    )

    status = instance._status()

    assert status["ancs"] is False
    assert status["mns_connected"] is False
    instance.mns_watch = SimpleNamespace(connected=True)
    assert instance._status()["mns_connected"] is True
    assert status["ancs_subscribed"] is True
    assert status["ancs_authorized"] is False
    assert status["contacts_only_notifications"] is False
    assert status["otp_autocopy"] is daemon_mod.config.OTP_AUTOCOPY
    assert isinstance(status["otp_autocopy"], bool)
    assert status["bredr"] is True
    assert status["le"] is False
    assert status["last_le_error"] == "org.bluez.Error.Failed"
    assert status["last_le_error_message"] == "le-connection-abort-by-local"
    assert status["_build_id"] == "0.6.0-6"
    assert status["phone_profile_id"] == "01234567-89ab-4cde-8fab-0123456789ab"
    assert status["phone_reconnect_state"] == "unreachable"
    assert status["phone_reconnect_paused"] is True
    assert status["phone_reconnect_next_in_sec"] == 540


@pytest.mark.parametrize("legacy_profile", [False, True])
def test_status_does_not_report_a_new_phones_profile_before_restart(
    make_daemon, monkeypatch, legacy_profile,
):
    from blueferry import config, pair_setup

    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", config.LOCAL_ENV_PATH)
    monkeypatch.setattr(config, "IPHONE_MAC", "02:00:00:00:00:01")
    pair_setup.write_local_env(config.IPHONE_MAC, "hci0")
    instance = make_daemon()
    initial_id = instance._status()["phone_profile_id"]
    assert initial_id is not None

    # The old daemon can answer GetStatus between saving the new target and
    # its restart (or the periodic target-config check).
    pair_setup.write_local_env("02:00:00:00:00:02", "hci0")
    if legacy_profile:
        config.LOCAL_ENV_PATH.write_text("BLUEFERRY_MAC=02:00:00:00:00:02\n")
    saved = config.read_local_env()
    assert instance.bearers.device_path.endswith("dev_02_00_00_00_00_01")
    assert instance._status()["phone_profile_id"] is None
    assert config.read_local_env() == saved

    # A replacement daemon for the new target receives its own ID.
    monkeypatch.setattr(config, "IPHONE_MAC", "02:00:00:00:00:02")
    new_id = make_daemon()._status()["phone_profile_id"]
    assert new_id is not None and new_id != initial_id


def test_manual_reconnect_is_forwarded_to_the_bearer_supervisor(make_daemon):
    from blueferry.errors import NotReadyError

    instance = make_daemon()
    results = iter(["started", "unavailable"])
    instance.bearers = SimpleNamespace(reconnect_now=lambda: next(results))
    assert instance._reconnect_phone() == "started"
    with pytest.raises(NotReadyError):
        instance._reconnect_phone()


def test_manual_reconnect_during_a_call_reports_the_call(make_daemon):
    instance = make_daemon()
    instance.bearers = SimpleNamespace(reconnect_now=lambda: "connected")
    instance.profile_reset = SimpleNamespace(
        suggested="hfp_powered_timeout", manual_reset=lambda: "call-active",
    )
    assert instance._reconnect_phone() == "call-active"
    instance.profile_reset = SimpleNamespace(
        suggested="hfp_powered_timeout", manual_reset=lambda: "started",
    )
    assert instance._reconnect_phone() == "profile-reset"


def test_auto_profile_reset_opt_out_is_saved_and_applied(make_daemon, tmp_path, monkeypatch):
    from blueferry import config, profile_reset

    monkeypatch.setattr(config, "SETTINGS_JSON", tmp_path / "settings.json")
    instance = make_daemon()
    emitted = []
    # The controller's change callback coalesces through _idle_add.
    instance._idle_add = lambda *_args: 1
    monkeypatch.setattr(instance, "_emit_status", lambda: emitted.append(True))
    assert instance._set_auto_profile_reset(False) == {"profile_reset_auto": False}
    assert instance.profile_reset.enabled is False
    assert profile_reset.auto_reset_enabled(tmp_path / "settings.json") is False
    assert instance._set_auto_profile_reset(True) == {"profile_reset_auto": True}
    assert instance.profile_reset.enabled is True
    assert emitted


def test_manual_reconnect_names_a_stuck_kernel(make_daemon):
    instance = make_daemon()
    instance.bearers = SimpleNamespace(reconnect_now=lambda: "bluez-unresponsive")
    instance.bluez_health = SimpleNamespace(
        snapshot=lambda: {"bluez_unresponsive": True, "bluez_unresponsive_reason": "kernel"},
    )
    assert instance._reconnect_phone() == "bluez-kernel"


@pytest.mark.parametrize("ancs_connected", [False, True])
def test_status_takes_le_from_ancs_when_bluez_cannot_report_it(
    make_daemon, monkeypatch, ancs_connected,
):
    instance = make_daemon()
    instance.contacts = SimpleNamespace(count=lambda: 0)
    instance.ancs = SimpleNamespace(
        connected=ancs_connected, subscribed=True, authorized=ancs_connected,
    )
    instance.bearers = SimpleNamespace(
        snapshot=lambda: {
            "bredr": True, "le": False,
            "last_le_error": "", "last_le_error_message": "",
        },
        reconnect_snapshot=lambda: {"state": "connected", "paused": False, "next_in_sec": 0},
        legacy_connected=True,
    )
    instance.setup_verification = SimpleNamespace(
        verified=(), mark=lambda _task: False,
    )
    monkeypatch.setattr(daemon_mod, "history_count", lambda **_kwargs: 0)

    assert instance._status()["le"] is ancs_connected


def test_failed_hardware_initialization_leaves_control_service_alive(make_daemon, monkeypatch):
    instance = make_daemon()
    scheduled = []

    def fail():
        raise RuntimeError("adapter unavailable")

    monkeypatch.setattr(instance, "_initialize_bluetooth", fail)
    monkeypatch.setattr(
        daemon_mod.GLib,
        "timeout_add_seconds",
        lambda delay, callback: scheduled.append((delay, callback)) or 1,
    )

    assert instance._initialize() is False
    assert instance._initializing is False
    assert instance.connectivity.snapshot()["connectivity_state"] == "degraded"
    assert scheduled[0][0] == 5


def test_missing_bond_never_prepares_or_connects_bluetooth(make_daemon, monkeypatch):
    instance = make_daemon()
    instance.recovery = _idle_recovery()
    prepared = []
    audio = []
    instance.phone_audio = SimpleNamespace(remove=lambda: audio.append("remove"))
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        daemon_mod.bluez_setup,
        "prepare_classic",
        lambda: prepared.append(True),
    )

    with pytest.raises(daemon_mod.PairingRequiredError):
        instance._initialize_bluetooth()

    assert prepared == []
    assert audio == ["remove"]


@pytest.mark.parametrize("bonded", [False, None])
def test_initially_missing_bond_keeps_control_service_and_retries_alive(
    make_daemon, monkeypatch, bonded,
):
    instance = make_daemon()
    instance.recovery = _idle_recovery()
    forgotten = []
    instance.recovery.forget_phone = lambda: forgotten.append("recovery")
    instance.call_history = SimpleNamespace(forget_phone=lambda: forgotten.append("calls"))
    instance.phone_audio = SimpleNamespace(remove=lambda: None)
    instance.adapter_class = SimpleNamespace(
        start=lambda: pytest.fail("must not start Bluetooth without a bond"),
    )
    stopped = []
    scheduled = []
    statuses = []
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "02:00:00:00:00:01")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")
    monkeypatch.setattr(
        daemon_mod.config, "current_target", lambda: ("02:00:00:00:00:01", "hci0"),
    )
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: bonded)
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))
    monkeypatch.setattr(
        daemon_mod.GLib, "timeout_add_seconds",
        lambda delay, callback: scheduled.append((delay, callback)) or len(scheduled),
    )
    monkeypatch.setattr(instance, "_emit_status", lambda: statuses.append(instance._status()))

    # The target check can run before initialization, then between its retries.
    assert instance._check_target_config() is True
    assert instance._initialize() is False
    for index in range(2):
        assert instance._check_target_config() is True
        assert instance._initialization_retry_id == index + 1
        assert scheduled[index][1]() is False
    assert instance._check_target_config() is True
    assert stopped == []
    assert forgotten == (["recovery", "calls"] if bonded is False else [])
    assert [delay for delay, _callback in scheduled] == [5, 10, 20]
    assert len(statuses) == 3
    assert all(status["connectivity_state"] == "degraded" for status in statuses)
    assert all(status["initializing"] is False for status in statuses)

    # Pairing later lets the pending retry advance into Bluetooth setup.
    started = []
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: True)

    def start_adapter():
        started.append(True)
        raise RuntimeError("stop before hardware I/O")

    instance.adapter_class = SimpleNamespace(start=start_adapter)
    assert scheduled[-1][1]() is False
    assert started == [True]

    # The new bond restores removal handling, including cleanup, even though
    # the initial missing bond was already handled and startup is incomplete.
    forgotten.clear()
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: False)
    assert instance._check_target_config() is False
    assert stopped == [True]
    assert forgotten == ["recovery", "calls"]


def test_bonded_start_removes_old_audio_policy_before_adapter_class(make_daemon, monkeypatch):
    instance = make_daemon()
    instance.recovery = _idle_recovery()
    order = []
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: True)
    instance.phone_audio = SimpleNamespace(
        remove=lambda: order.append("audio-removed")
    )
    instance.adapter_class = SimpleNamespace(
        start=lambda: order.append("class") or (_ for _ in ()).throw(RuntimeError("stop"))
    )

    with pytest.raises(RuntimeError, match="stop"):
        instance._initialize_bluetooth()

    assert order == ["audio-removed", "class"]


def test_bond_removed_after_partial_initialization_still_stops_daemon(make_daemon, monkeypatch):
    instance = make_daemon()
    instance.recovery = _idle_recovery()
    forgotten = []
    instance.recovery.forget_phone = lambda: forgotten.append("recovery")
    instance.call_history = SimpleNamespace(forget_phone=lambda: forgotten.append("calls"))
    instance.phone_audio = SimpleNamespace(remove=lambda: None)
    instance.adapter_class = SimpleNamespace(
        start=lambda: (_ for _ in ()).throw(RuntimeError("partial startup")),
    )
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        daemon_mod.config, "current_target",
        lambda: (daemon_mod.config.IPHONE_MAC, daemon_mod.config.ADAPTER),
    )
    stopped = []
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    with pytest.raises(RuntimeError, match="partial startup"):
        instance._initialize_bluetooth()
    assert instance._bluetooth_initialized is False

    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: False)
    assert instance._check_target_config() is False
    assert stopped == [True]
    assert forgotten == ["recovery", "calls"]
    assert instance._restart_after_upgrade is False


def test_busy_adapter_during_root_start_leaves_repair_to_supervisor(
    make_daemon, monkeypatch, caplog,
):
    """btmgmt Busy right after a bluetoothd restart must not degrade startup."""
    instance = make_daemon()
    instance.recovery = _idle_recovery()
    order = []
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: True)
    instance.phone_audio = SimpleNamespace(remove=lambda: None)
    instance.adapter_class = SimpleNamespace(start=lambda: order.append("class"))
    # The BlueZ ping has its own tests; keep its timer and bus calls inert.
    instance.bluez_health = BluezHealth(
        ping=lambda _ok, _err: None, schedule=lambda *_args: 1, cancel=lambda _id: None,
    )

    # The real root path: class differs, btmgmt runs directly and says Busy.
    bluez_setup = daemon_mod.bluez_setup
    monkeypatch.setattr(bluez_setup, "current_cod", lambda _adapter: 0)
    monkeypatch.setattr(bluez_setup.os, "geteuid", lambda: 0)

    def busy(_args, **_kwargs):
        order.append("btmgmt")
        return SimpleNamespace(
            returncode=1, stdout="Set Dev Class failed, status 0x0a (Busy)", stderr="",
        )

    monkeypatch.setattr(bluez_setup, "run_command", busy)
    monkeypatch.setattr(instance, "_watch_bluez_owner", lambda: order.append("owner"))
    instance.solicitation = SimpleNamespace(start=lambda: order.append("solicitation"))
    instance.bearers = SimpleNamespace(
        start=lambda: order.append("bearers") or (_ for _ in ()).throw(RuntimeError("stop"))
    )
    caplog.set_level("INFO", logger=daemon_mod.log.name)

    with pytest.raises(RuntimeError, match="stop"):
        instance._initialize_bluetooth()

    assert order == ["class", "btmgmt", "owner", "solicitation", "bearers"]
    assert "adapter-class supervisor retries" in caplog.text
    assert "adapter preparation reported issues" not in caplog.text


def test_transient_missing_release_marker_does_not_stop_daemon(make_daemon, monkeypatch):
    instance = make_daemon()
    releases = iter([None, "0.6.0-6"])
    stopped = []
    monkeypatch.setattr(daemon_mod, "installed_release", lambda: next(releases))
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    assert instance._check_package_release() is True
    assert instance._check_package_release() is True
    assert instance._release_missing_checks == 0
    assert stopped == []


def test_persistent_missing_release_marker_stops_cleanly(make_daemon, monkeypatch):
    instance = make_daemon()
    stopped = []
    monkeypatch.setattr(daemon_mod, "installed_release", lambda: None)
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    assert instance._check_package_release() is True
    assert instance._check_package_release() is True
    assert instance._check_package_release() is False
    assert instance._restart_after_upgrade is False
    assert stopped == [True]


def test_changed_build_sha_restarts_the_packaged_daemon(make_daemon, monkeypatch):
    instance = make_daemon()
    instance._running_build_sha = "a" * 64
    instance._running_build_id = "0.6.0-6+sha." + "a" * 12
    stopped = []
    monkeypatch.setattr(daemon_mod, "installed_release", lambda: "0.6.0-6")
    monkeypatch.setattr(daemon_mod, "installed_build_sha", lambda: "b" * 64)
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    assert instance._check_package_release() is False
    assert instance._restart_after_upgrade is True
    assert stopped == [True]


def test_clearing_saved_target_stops_daemon_without_restart(make_daemon, monkeypatch):
    instance = make_daemon()
    stopped = []
    monkeypatch.setattr(daemon_mod.config, "current_target", lambda: ("", "hci0"))
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "02:00:00:00:00:01")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    assert instance._check_target_config() is False
    assert instance._restart_after_upgrade is False
    assert stopped == [True]


def test_removing_bond_stops_active_daemon_without_restart(make_daemon, monkeypatch):
    instance = make_daemon()
    stopped = []
    monkeypatch.setattr(
        daemon_mod.config,
        "current_target",
        lambda: ("02:00:00:00:00:01", "hci0"),
    )
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "02:00:00:00:00:01")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    assert instance._check_target_config() is True
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: False)
    assert instance._check_target_config() is False
    assert instance._restart_after_upgrade is False
    assert stopped == [True]


@pytest.mark.parametrize("seen_bond", [False, True])
def test_transient_bond_inspection_failure_keeps_daemon_running(
    make_daemon, monkeypatch, seen_bond,
):
    instance = make_daemon()
    stopped = []
    monkeypatch.setattr(
        daemon_mod.config,
        "current_target",
        lambda: ("02:00:00:00:00:01", "hci0"),
    )
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "02:00:00:00:00:01")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")
    if seen_bond:
        monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: True)
        assert instance._check_target_config() is True

    def unavailable(_mac, _adapter, *, cached):
        assert cached is True
        return None

    monkeypatch.setattr(daemon_mod, "bond_status", unavailable)
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    assert instance._check_target_config() is True
    assert stopped == []


def test_changing_saved_target_requests_restart(make_daemon, monkeypatch):
    instance = make_daemon()
    stopped = []
    monkeypatch.setattr(
        daemon_mod.config,
        "current_target",
        lambda: ("02:00:00:00:00:02", "hci1"),
    )
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "02:00:00:00:00:01")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    assert instance._check_target_config() is False
    assert instance._restart_after_upgrade is True
    assert stopped == [True]


def _schedule_with_id_42(instance, monkeypatch, timer_attr, callback):
    """Register ``callback`` like start() does and return GLib's tick."""
    scheduled = []

    def timeout_add_seconds(_seconds, tick):
        scheduled.append(tick)
        return 42

    monkeypatch.setattr(daemon_mod.GLib, "timeout_add_seconds", timeout_add_seconds)
    instance._schedule_periodic(timer_attr, 1, getattr(instance, callback))
    assert getattr(instance, timer_attr) == 42
    (tick,) = scheduled
    return tick


def _stop_saved_target_by_clearing(_instance, monkeypatch):
    monkeypatch.setattr(daemon_mod.config, "current_target", lambda: ("", "hci0"))


def _stop_saved_target_by_changing(_instance, monkeypatch):
    monkeypatch.setattr(
        daemon_mod.config, "current_target", lambda: ("02:00:00:00:00:02", "hci1"),
    )


def _stop_saved_target_by_removing_bond(instance, monkeypatch):
    # Keep the ANCS recovery budget out of the settings file.
    monkeypatch.setattr(instance.recovery, "forget_phone", lambda: None)
    monkeypatch.setattr(
        daemon_mod.config, "current_target", lambda: ("02:00:00:00:00:01", "hci0"),
    )
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: True)
    assert instance._check_target_config() is True
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: False)


def _stop_package_by_removing_marker(_instance, monkeypatch):
    monkeypatch.setattr(daemon_mod, "installed_release", lambda: None)


def _stop_package_by_upgrading(_instance, monkeypatch):
    monkeypatch.setattr(daemon_mod, "installed_release", lambda: "0.6.0-7")


@pytest.mark.parametrize(
    ("timer_attr", "callback", "arrange"),
    [
        ("_target_config_check_id", "_check_target_config", _stop_saved_target_by_clearing),
        ("_target_config_check_id", "_check_target_config", _stop_saved_target_by_changing),
        ("_target_config_check_id", "_check_target_config",
         _stop_saved_target_by_removing_bond),
        ("_release_check_id", "_check_package_release", _stop_package_by_removing_marker),
        ("_release_check_id", "_check_package_release", _stop_package_by_upgrading),
    ],
)
def test_stop_does_not_remove_a_timer_that_stopped_itself(
    make_daemon, monkeypatch, timer_attr, callback, arrange,
):
    # Returning False makes GLib destroy the source. Removing its ID again
    # during shutdown makes GLib warn "Source ID ... was not found".
    instance = make_daemon()
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "02:00:00:00:00:01")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: None)
    arrange(instance, monkeypatch)
    removed = []
    monkeypatch.setattr(daemon_mod.GLib, "source_remove", removed.append)
    tick = _schedule_with_id_42(instance, monkeypatch, timer_attr, callback)

    # A missing release marker needs consecutive misses before it stops.
    for _ in range(3):
        if not tick():
            break
    else:
        pytest.fail(f"{callback} never stopped itself")
    instance.stop()

    # Other components may own timers of their own; only ours matters here.
    assert 42 not in removed
    assert getattr(instance, timer_attr) is None


@pytest.mark.parametrize(
    ("timer_attr", "callback", "target"),
    [
        ("_release_check_id", "_check_package_release", "installed_release"),
        ("_target_config_check_id", "_check_target_config", "bond_status"),
    ],
)
def test_stop_does_not_remove_a_timer_whose_callback_raised(
    make_daemon, monkeypatch, timer_attr, callback, target,
):
    # PyGObject logs the exception and destroys the source, as for False.
    instance = make_daemon()
    monkeypatch.setattr(
        daemon_mod.config, "current_target", lambda: ("02:00:00:00:00:01", "hci0"),
    )
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "02:00:00:00:00:01")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")

    def fail(*_args, **_kwargs):
        raise ValueError("half-written marker")

    monkeypatch.setattr(daemon_mod, target, fail)
    removed = []
    monkeypatch.setattr(daemon_mod.GLib, "source_remove", removed.append)
    tick = _schedule_with_id_42(instance, monkeypatch, timer_attr, callback)

    with pytest.raises(ValueError, match="half-written marker"):
        tick()
    assert getattr(instance, timer_attr) is None
    instance.stop()

    assert 42 not in removed


def test_stop_removes_a_target_check_that_keeps_running(make_daemon, monkeypatch):
    instance = make_daemon()
    monkeypatch.setattr(
        daemon_mod.config, "current_target", lambda: ("02:00:00:00:00:01", "hci0"),
    )
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "02:00:00:00:00:01")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: None)
    removed = []
    monkeypatch.setattr(daemon_mod.GLib, "source_remove", removed.append)
    tick = _schedule_with_id_42(
        instance, monkeypatch, "_target_config_check_id", "_check_target_config",
    )

    assert tick() is True
    instance.stop()

    assert removed.count(42) == 1
    assert instance._target_config_check_id is None


def test_stop_removes_a_release_check_that_keeps_running(make_daemon, monkeypatch):
    instance = make_daemon()
    removed = []
    monkeypatch.setattr(daemon_mod.GLib, "source_remove", removed.append)
    tick = _schedule_with_id_42(
        instance, monkeypatch, "_release_check_id", "_check_package_release",
    )

    # make_daemon reports the release the daemon is running.
    assert tick() is True
    assert instance._release_check_id == 42
    instance.stop()

    assert removed.count(42) == 1
    assert instance._release_check_id is None


def test_classic_reachable_accepts_an_open_obex_session() -> None:
    bearers = SimpleNamespace(bredr_connected=False)
    sessions = SimpleNamespace(map=object(), pbap=None)
    assert daemon_mod.classic_reachable(bearers, sessions) is True
    sessions = SimpleNamespace(map=None, pbap=None)
    assert daemon_mod.classic_reachable(bearers, sessions) is False
    bearers = SimpleNamespace(bredr_connected=True)
    assert daemon_mod.classic_reachable(bearers, sessions) is True


def test_mns_loss_reconnects_map_once_per_outage():
    from types import SimpleNamespace

    from blueferry import daemon

    reconnects = []
    backfills = []
    instance = daemon.Daemon.__new__(daemon.Daemon)
    instance.pairing_trace = daemon.PairingTrace()
    instance.profiles = SimpleNamespace(reconnect=reconnects.append)
    instance.backfill = SimpleNamespace(request=backfills.append)
    instance._mns_reconnect_spent = False
    updates = []
    instance._emit_status = lambda: updates.append(True)

    instance._mns_missing("the iPhone closed MAP notifications")
    # The fresh MAP session did not bring MNS back either.
    instance._mns_missing("the iPhone did not open MAP notifications")
    assert reconnects == ["the iPhone closed MAP notifications"]

    instance._mns_present()
    # Each MNS connection also lists the inbox for messages missed meanwhile.
    assert backfills == ["MAP notifications connected"]
    assert updates == [True, True]
    instance._mns_missing("the iPhone closed MAP notifications")
    assert reconnects == ["the iPhone closed MAP notifications"] * 2


def test_ancs_actions_are_off_by_default(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.config, "ANCS_ACTIONS", False)
    instance = make_daemon()
    instance.contacts = SimpleNamespace(count=lambda: 0)
    instance.setup_verification = SimpleNamespace(verified=())
    monkeypatch.setattr(daemon_mod, "history_count", lambda **_kwargs: 0)

    assert instance.events.ancs_actions_enabled() is False
    status = instance._status()
    assert status["ancs_actions"] is False
    assert status["ancs_actions_preference"] is False


def test_saved_ancs_actions_choice_applies_live(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.config, "ANCS_ACTIONS", False)
    monkeypatch.setattr(daemon_mod.config, "SHOW_NOTIFICATION_CONTENT", True)
    instance = make_daemon()
    changed = []
    instance.ancs = SimpleNamespace(
        notification_actions_changed=lambda: changed.append(True),
    )
    monkeypatch.setattr(instance, "_emit_status", lambda: None)

    instance.notification_policy.set_ancs_actions(True)
    instance._notification_policy_changed()
    assert instance.events.ancs_actions_enabled() is True
    assert changed == [True]

    instance.notification_policy.set_ancs_actions(False)
    instance._notification_policy_changed()
    assert instance.events.ancs_actions_enabled() is False


def test_enabled_ancs_actions_forward_clicks_to_the_live_client(
    make_daemon, monkeypatch,
):
    monkeypatch.setattr(daemon_mod.config, "ANCS_ACTIONS", True)
    monkeypatch.setattr(daemon_mod.config, "SHOW_NOTIFICATION_CONTENT", True)
    instance = make_daemon()
    results = []
    perform = instance.events.perform_ancs_action

    assert perform is not None
    assert perform(42, True, 5, results.append) is False
    assert results == ["disconnected"]

    calls = []
    instance.ancs = SimpleNamespace(
        perform_notification_action=lambda *args: calls.append(args) or True,
    )
    assert perform(42, False, 5, results.append) is True
    assert calls == [(42, False, 5, results.append)]


def test_ancs_removal_reaches_the_current_dispatcher(make_daemon):
    instance = make_daemon()
    removed = []
    instance.events = SimpleNamespace(ancs_removed=removed.append)

    instance._ancs_notification_removed(42)
    instance.events = SimpleNamespace()  # dispatchers without the hook are skipped
    instance._ancs_notification_removed(43)

    assert removed == [42]


def test_hidden_content_keeps_ancs_actions_off(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.config, "ANCS_ACTIONS", True)
    monkeypatch.setattr(daemon_mod.config, "SHOW_NOTIFICATION_CONTENT", False)
    instance = make_daemon()
    instance.contacts = SimpleNamespace(count=lambda: 0)
    instance.setup_verification = SimpleNamespace(verified=())
    monkeypatch.setattr(daemon_mod, "history_count", lambda **_kwargs: 0)

    instance.notification_policy.set_ancs_actions(True)
    assert instance.events.ancs_actions_enabled() is False
    status = instance._status()
    assert status["ancs_actions"] is False
    assert status["ancs_actions_preference"] is True
    assert status["notification_content_shown"] is False


def test_ancs_session_reset_reaches_the_current_dispatcher(make_daemon):
    instance = make_daemon()
    resets = []
    instance.events = SimpleNamespace(ancs_actions_reset=lambda: resets.append(True))

    instance._ancs_actions_reset()
    instance.events = SimpleNamespace()
    instance._ancs_actions_reset()

    assert resets == [True]


def test_ancs_action_timeout_is_a_bounded_local_setting(monkeypatch):
    from blueferry import config

    assert "BLUEFERRY_ANCS_ACTION_TIMEOUT_MS" in config.LOCAL_ENV_KEYS
    for raw, expected in (("500", 1_000), ("45000", 45_000), ("999999", 120_000),
                          ("junk", 30_000)):
        monkeypatch.setenv("BLUEFERRY_ANCS_ACTION_TIMEOUT_MS", raw)
        assert config._env_int(
            "BLUEFERRY_ANCS_ACTION_TIMEOUT_MS", 30_000, 1_000, 120_000
        ) == expected


def test_iphone_removals_close_popups_only_when_opted_in(make_daemon):
    instance = make_daemon()
    calls = []
    instance.events = SimpleNamespace(
        ancs_mirror_removed=lambda uid: calls.append(("close", uid)),
        ancs_session_reset=lambda: calls.append(("forget",)),
    )
    assert instance.notification_policy.mirror_removals is False  # opt-in
    instance._ancs_removed_on_iphone(5)
    instance.notification_policy.set_mirror_removals(True)
    instance._ancs_removed_on_iphone(6)
    # Session bookkeeping happens either way, so UIDs never cross sessions.
    instance.notification_policy.set_mirror_removals(False)
    instance._ancs_session_reset()
    assert calls == [("close", 6), ("forget",)]
