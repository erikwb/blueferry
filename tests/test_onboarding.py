"""First-run stages are derived without accessing Bluetooth."""

from __future__ import annotations

from blueferry.models import BackendStatus
from blueferry.onboarding import (
    OnboardingStage,
    OnboardingState,
    ancs_unavailable_detail,
    derive_stage,
)
from blueferry.setup_client import ConfigurationState

COMPATIBLE = {
    "hardware_supported": True,
    "notifications_supported": True,
    "bearer_api_active": True,
}


def test_ancs_copy_is_a_success_when_the_adapter_cannot_pair_notifications() -> None:
    repair = ancs_unavailable_detail(status={"bluez_unresponsive": True})
    expected = ancs_unavailable_detail(limited=True, vendor="Realtek")
    assert "Bluetooth is unresponsive" in repair
    assert "sudo systemctl restart bluetooth.service" in repair
    assert "This Realtek adapter does not support iPhone system notifications" in expected
    assert "sudo systemctl restart" not in expected


def test_unconfigured_compatible_install_requests_a_device() -> None:
    assert (
        derive_stage(
            setup_loaded=True,
            configured=False,
            compatibility=COMPATIBLE,
            status={},
        )
        is OnboardingStage.SELECT_DEVICE
    )


def test_unverified_controller_still_requests_a_device() -> None:
    assert (
        derive_stage(
            setup_loaded=True,
            configured=False,
            compatibility={
                "hardware_supported": False,
                "notifications_supported": False,
                "bearer_api_active": False,
            },
            status={},
        )
        is OnboardingStage.SELECT_DEVICE
    )


def test_incompatible_controller_never_prompts_for_iphone_permissions() -> None:
    for configured in (False, True):
        assert derive_stage(
            setup_loaded=True,
            configured=configured,
            compatibility={"pairing_ready": False, "notifications_supported": False},
            status={"daemon": True},
        ) is OnboardingStage.INCOMPATIBLE


def test_notifications_without_a_bearer_api_need_no_activation() -> None:
    legacy = {**COMPATIBLE, "bearer_api_active": False, "notifications_active": True}
    assert derive_stage(
        setup_loaded=True, configured=False, compatibility=legacy, status={},
    ) is OnboardingStage.SELECT_DEVICE


def test_optional_ancs_transport_controls_activation_step() -> None:
    inactive = {**COMPATIBLE, "bearer_api_active": False}
    assert (
        derive_stage(
            setup_loaded=True,
            configured=False,
            compatibility=inactive,
            status={},
        )
        is OnboardingStage.ACTIVATE_BLUETOOTH
    )
    assert (
        derive_stage(
            setup_loaded=True,
            configured=False,
            compatibility={
                **inactive,
                "notifications_supported": False,
                "pairing_ready": True,
            },
            status={},
        )
        is OnboardingStage.SELECT_DEVICE
    )


def test_profiles_are_success_boundary_and_ancs_is_capability_aware() -> None:
    base = dict(
        setup_loaded=True,
        configured=True,
        compatibility=COMPATIBLE,
    )
    assert (
        derive_stage(**base, status={"daemon": True, "map": False})
        is OnboardingStage.IPHONE_SETTINGS
    )
    assert (
        derive_stage(**base, status={"daemon": True, "map": True, "pbap": True})
        is OnboardingStage.IPHONE_SETTINGS
    )
    assert (
        derive_stage(
            **base,
            status={
                "daemon": True,
                "map": True,
                "pbap": True,
                "ancs": True,
                "verified_iphone_setup": [
                    "message-notifications",
                    "contacts",
                    "notification-access",
                ],
            },
        )
        is OnboardingStage.READY
    )
    assert (
        derive_stage(
            **{
                **base,
                "compatibility": {
                    **COMPATIBLE,
                    "notifications_supported": False,
                },
            },
            status={
                "daemon": True,
                "map": True,
                "pbap": True,
                "verified_iphone_setup": ["message-notifications", "contacts"],
            },
        )
        is OnboardingStage.READY_WITHOUT_ANCS
    )


def test_typed_backend_status_is_accepted_by_native_clients() -> None:
    assert (
        derive_stage(
            setup_loaded=True,
            configured=True,
            compatibility=COMPATIBLE,
            status=BackendStatus(
                daemon=True,
                map=True,
                pbap=True,
                ancs=True,
                verified_iphone_setup=(
                    "message-notifications",
                    "contacts",
                    "notification-access",
                ),
            ),
        )
        is OnboardingStage.READY
    )


def test_live_profiles_need_no_first_incoming_sms() -> None:
    assert (
        derive_stage(
            setup_loaded=True,
            configured=True,
            compatibility=COMPATIBLE,
            status={
                "daemon": True,
                "map": True,
                "pbap": True,
                "ancs": True,
                "verified_iphone_setup": ["contacts", "notification-access"],
            },
        )
        is OnboardingStage.READY
    )


def test_onboarding_state_reports_only_transitions_into_ready() -> None:
    state = OnboardingState()
    configuration = ConfigurationState(
        configured=True,
        mac="02:00:00:00:00:01",
        adapter="hci0",
        path="",
    )
    status = BackendStatus(
        daemon=True,
        map=True,
        pbap=True,
        ancs=True,
        verified_iphone_setup=(
            "message-notifications",
            "contacts",
            "notification-access",
        ),
    )

    first = state.update(
        setup_loaded=True,
        compatibility=COMPATIBLE,
        configuration=configuration,
        status=status,
    )
    second = state.update(
        setup_loaded=True,
        compatibility=COMPATIBLE,
        configuration=configuration,
        status=status,
    )

    assert first.current is OnboardingStage.READY
    assert first.became_ready is True
    assert second.became_ready is False

    dropped = BackendStatus(
        daemon=True, map=True, pbap=True, verified_iphone_setup=status.verified_iphone_setup,
        extra={"le": False, "mns_connected": True},
    )
    args = dict(setup_loaded=True, compatibility=COMPATIBLE, configuration=configuration)
    transition = state.update(**args, status=dropped)
    assert transition.current is OnboardingStage.RECONNECTING_NOTIFICATIONS
    assert not transition.became_ready
    assert "Reconnecting iPhone notifications" in ancs_unavailable_detail(status=dropped.to_dict())
    assert not state.update(**args, status=status).became_ready


def test_saved_ancs_opt_out_derives_ready_without_notifications() -> None:
    state = OnboardingState()
    transition = state.update(
        setup_loaded=True,
        compatibility=COMPATIBLE,
        configuration=ConfigurationState(
            configured=True,
            mac="02:00:00:00:00:01",
            adapter="hci0",
            path="",
            ancs_enabled=False,
        ),
        status=BackendStatus(
            daemon=True,
            map=True,
            pbap=True,
            verified_iphone_setup=("message-notifications", "contacts"),
        ),
    )

    assert transition.current is OnboardingStage.READY_WITHOUT_ANCS


def test_le_switched_off_asks_to_turn_it_on_before_activation() -> None:
    le_off = {**COMPATIBLE, "le_disabled": True, "bearer_api_active": False}
    assert derive_stage(
        setup_loaded=True, configured=False, compatibility=le_off, status={},
    ) is OnboardingStage.LE_DISABLED
    # Compatibility mode clears notifications_supported and keeps messaging.
    compat = {**le_off, "notifications_supported": False}
    assert derive_stage(
        setup_loaded=True, configured=False, compatibility=compat, status={},
    ) is OnboardingStage.SELECT_DEVICE
    le_on = {**COMPATIBLE, "le_disabled": False}
    assert derive_stage(
        setup_loaded=True, configured=False, compatibility=le_on, status={},
    ) is OnboardingStage.SELECT_DEVICE


def test_previous_notification_access_does_not_mask_current_loss() -> None:
    status = {
        "daemon": True, "map": True, "pbap": True, "ancs": False,
        "ancs_subscribed": True, "ancs_authorized": False,
        "verified_iphone_setup": ["message-notifications", "contacts", "notification-access"],
    }
    assert derive_stage(
        setup_loaded=True, configured=True, compatibility=COMPATIBLE, status=status,
    ) is OnboardingStage.RECONNECTING_NOTIFICATIONS
    hint = ancs_unavailable_detail(status=status)
    assert "Share System Notifications" in hint
    assert "working before" in hint
    assert "restart" not in hint


def test_ancs_guidance_distinguishes_transport_discovery_and_consent() -> None:
    assert "Bluetooth LE" in ancs_unavailable_detail(status={"le": False})
    assert "notification service" in ancs_unavailable_detail(status={"le": True})
    pending = ancs_unavailable_detail(status={"ancs_subscribed": True, "ancs_authorized": False})
    assert "tap Allow" in pending and "Share System Notifications" in pending
    assert "restart" not in pending
    assert "doctor" in ancs_unavailable_detail(status={"le_bond_suspect": True})
    assert "restart" in ancs_unavailable_detail(status={"bluez_unresponsive": True})


def test_fresh_sessions_do_not_require_incoming_sms_or_cached_contacts() -> None:
    status = {"daemon": True, "map": True, "pbap": True, "ancs": True}
    assert derive_stage(
        setup_loaded=True, configured=True, compatibility=COMPATIBLE, status=status,
    ) is OnboardingStage.READY
    status["ancs"] = False
    assert derive_stage(
        setup_loaded=True, configured=True,
        compatibility={"notifications_supported": False}, status=status,
    ) is OnboardingStage.READY_WITHOUT_ANCS


def test_map_sending_alone_does_not_verify_incoming_delivery() -> None:
    base = dict(setup_loaded=True, configured=True, compatibility=COMPATIBLE)
    status = {"daemon": True, "map": True, "pbap": True, "ancs": True, "mns_connected": False}
    assert derive_stage(**base, status=status) is OnboardingStage.IPHONE_SETTINGS
    status["mns_connected"] = True
    assert derive_stage(**base, status=status) is OnboardingStage.READY


def test_ancs_limited_controller_reaches_ready_without_ancs_once_profiles_connect() -> None:
    limited = {**COMPATIBLE, "ancs_limited_controller": True, "controller_vendor": "Realtek"}
    assert derive_stage(
        setup_loaded=True,
        configured=True,
        compatibility=limited,
        status={"daemon": True, "map": False, "pbap": True, "ancs": False},
    ) is OnboardingStage.IPHONE_SETTINGS
    assert derive_stage(
        setup_loaded=True,
        configured=True,
        compatibility=limited,
        status={"daemon": True, "map": True, "pbap": True, "ancs": False, "mns_connected": False},
    ) is OnboardingStage.IPHONE_SETTINGS
    assert derive_stage(
        setup_loaded=True,
        configured=True,
        compatibility=limited,
        status={"daemon": True, "map": True, "pbap": True, "ancs": False, "mns_connected": True},
    ) is OnboardingStage.READY_WITHOUT_ANCS
    assert derive_stage(
        setup_loaded=True,
        configured=True,
        compatibility=COMPATIBLE,
        status={
            "daemon": True, "map": True, "pbap": True, "ancs": False,
            "mns_connected": True, "ancs_limited_controller": True,
        },
    ) is OnboardingStage.READY_WITHOUT_ANCS
    # If ANCS actually connects or worked previously, keep normal full/reconnect states.
    assert derive_stage(
        setup_loaded=True,
        configured=True,
        compatibility=limited,
        status={"daemon": True, "map": True, "pbap": True, "ancs": True, "mns_connected": True},
    ) is OnboardingStage.READY
    assert derive_stage(
        setup_loaded=True,
        configured=True,
        compatibility=limited,
        status={
            "daemon": True, "map": True, "pbap": True, "ancs": False,
            "mns_connected": True, "verified_iphone_setup": ["notification-access"],
        },
    ) is OnboardingStage.RECONNECTING_NOTIFICATIONS
