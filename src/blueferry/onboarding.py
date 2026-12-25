"""Toolkit-neutral first-run state derivation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from blueferry.i18n import _
from blueferry.models import BackendStatus
from blueferry.pairing_policy import notifications_active
from blueferry.reconnect_view import bluez_text
from blueferry.service_manager import bluetooth_restart_command
from blueferry.setup_verification import NOTIFICATION_ACCESS, message_profiles_ready


def ancs_unavailable_detail(
    *, status: Mapping | None = None, limited: bool = False, vendor: str = "",
) -> str:
    """A subscription can precede consent. A refused probe cannot tell us why."""
    values = status or {}
    if not limited:
        if values.get("bluez_unresponsive"):
            if values.get("bluez_unresponsive_reason") == "kernel":
                return bluez_text(values)
            command = bluetooth_restart_command()
            if command is None:
                return _(
                    "Bluetooth is unresponsive. Try restarting the Bluetooth service, "
                    "then wait for BlueFerry to reconnect. This briefly disconnects all "
                    "Bluetooth devices."
                )
            return _(
                "Bluetooth is unresponsive. Try running {command}, then wait for "
                "BlueFerry to reconnect. This briefly disconnects all Bluetooth devices."
            ).format(command=command)
        if values.get("le_bond_suspect"):
            return _(
                "The Bluetooth LE connection keeps dropping. "
                "Run blueferry doctor to check the pairing."
            )
        if values.get("ancs_subscribed") and not values.get("ancs_authorized"):
            if NOTIFICATION_ACCESS in values.get("verified_iphone_setup", ()):
                return _(
                    "Notification access was working before. Check Share System "
                    "Notifications for this computer in Bluetooth settings on the iPhone."
                )
            return _(
                "Waiting for notification access. Keep the iPhone unlocked in Settings "
                "and tap Allow when prompted. If you declined, enable Share System "
                "Notifications for this computer."
            )
        if NOTIFICATION_ACCESS in values.get("verified_iphone_setup", ()):
            return _("Reconnecting iPhone notifications…")
        if values.get("le"):
            return _(
                "Waiting for the iPhone notification service. Keep the iPhone unlocked "
                "in Settings until the prompt appears."
            )
        return _(
            "Waiting for Bluetooth LE. Keep the iPhone nearby and unlocked in Settings "
            "until the notification prompt appears."
        )
    name = str(vendor or "").strip()
    if name:
        return _(
            "Messages and contacts are connected. This {vendor} adapter "
            "does not support iPhone system notifications. Group texts "
            "will appear as separate messages from their sender."
        ).format(vendor=name)
    return _(
        "Messages and contacts are connected. This Bluetooth adapter "
        "does not support iPhone system notifications. Group texts "
        "will appear as separate messages from their sender."
    )


class CompatibilityState(Protocol):
    def to_dict(self) -> dict[str, Any]: ...


class ConfigurationState(Protocol):
    configured: bool
    ancs_enabled: bool


def effective_compatibility(
    compatibility: CompatibilityState | Mapping[str, Any] | None,
    configuration: ConfigurationState | None,
    *,
    compatibility_mode: bool = False,
) -> dict[str, Any]:
    """Return setup capabilities after applying the selected pairing policy."""
    if isinstance(compatibility, Mapping):
        effective = dict(compatibility)
    elif compatibility is not None:
        effective = compatibility.to_dict()
    else:
        effective = {}
    if compatibility_mode or (
        configuration is not None
        and configuration.configured
        and not configuration.ancs_enabled
    ):
        effective["notifications_supported"] = False
    return effective


class OnboardingStage(str, Enum):
    CHECKING = "checking"
    INCOMPATIBLE = "incompatible"
    LE_DISABLED = "le-disabled"
    ACTIVATE_BLUETOOTH = "activate-bluetooth"
    SELECT_DEVICE = "select-device"
    STARTING = "starting"
    IPHONE_SETTINGS = "iphone-settings"
    RECONNECTING_NOTIFICATIONS = "reconnecting-notifications"
    READY = "ready"
    READY_WITHOUT_ANCS = "ready-without-ancs"

    def __str__(self) -> str:
        return self.value


_READY_STAGES = {
    OnboardingStage.READY,
    OnboardingStage.READY_WITHOUT_ANCS,
}


@dataclass(frozen=True, slots=True)
class OnboardingTransition:
    previous: OnboardingStage
    current: OnboardingStage

    @property
    def became_ready(self) -> bool:
        return (
            self.current in _READY_STAGES and self.previous not in _READY_STAGES
            and self.previous != OnboardingStage.RECONNECTING_NOTIFICATIONS
        )


class OnboardingState:
    """Reduce typed setup and daemon snapshots to one presentation stage."""

    def __init__(self) -> None:
        self.setup_loaded = False
        self.compatibility: dict[str, Any] = {}
        self.effective_compatibility: dict[str, Any] = {}
        self.configuration: ConfigurationState | None = None
        self.status = BackendStatus()
        self.compatibility_mode = False
        self.stage = OnboardingStage.CHECKING

    def update(
        self,
        *,
        setup_loaded: bool,
        compatibility: CompatibilityState | Mapping[str, Any] | None,
        configuration: ConfigurationState | None,
        status: BackendStatus,
        compatibility_mode: bool = False,
    ) -> OnboardingTransition:
        previous = self.stage
        self.setup_loaded = setup_loaded
        self.compatibility = effective_compatibility(compatibility, None)
        self.configuration = configuration
        self.status = status
        self.compatibility_mode = compatibility_mode
        effective = effective_compatibility(
            self.compatibility,
            configuration,
            compatibility_mode=compatibility_mode,
        )
        self.effective_compatibility = effective
        self.stage = derive_stage(
            setup_loaded=setup_loaded,
            configured=bool(configuration and configuration.configured),
            compatibility=effective,
            status=status,
        )
        return OnboardingTransition(previous, self.stage)


def derive_stage(
    *,
    setup_loaded: bool,
    configured: bool,
    compatibility: Mapping,
    status: Mapping | BackendStatus,
) -> OnboardingStage:
    """Return the user-facing setup stage from observable state only."""
    status_values = status.to_dict() if isinstance(status, BackendStatus) else status
    if not setup_loaded:
        return OnboardingStage.CHECKING
    if compatibility.get("pairing_ready") is False:
        return OnboardingStage.INCOMPATIBLE
    # Compatibility mode clears notifications_supported and skips this stage.
    if compatibility.get("le_disabled") and compatibility.get("notifications_supported"):
        return OnboardingStage.LE_DISABLED
    if compatibility.get("notifications_supported") and not notifications_active(compatibility):
        return OnboardingStage.ACTIVATE_BLUETOOTH
    if not configured:
        return OnboardingStage.SELECT_DEVICE
    # Stored evidence survives disconnects. Only live sessions and an
    # authorized ANCS round trip can establish current readiness.
    if message_profiles_ready(status_values):
        if not compatibility.get("notifications_supported"):
            return OnboardingStage.READY_WITHOUT_ANCS
        if status_values.get("ancs"):
            return OnboardingStage.READY
        if NOTIFICATION_ACCESS in status_values.get("verified_iphone_setup", ()):
            return OnboardingStage.RECONNECTING_NOTIFICATIONS
        if (
            compatibility.get("ancs_limited_controller")
            or status_values.get("ancs_limited_controller")
        ):
            return OnboardingStage.READY_WITHOUT_ANCS
        return OnboardingStage.IPHONE_SETTINGS
    if status_values.get("daemon"):
        return OnboardingStage.IPHONE_SETTINGS
    return OnboardingStage.STARTING
