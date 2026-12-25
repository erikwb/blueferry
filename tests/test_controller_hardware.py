from __future__ import annotations

import pytest

from blueferry.bluetooth_capabilities import (
    activate_bluez_support,
    ancs_limited_vendor,
    bluez_bearer_api_supported,
    bluez_lacks_bearer_interfaces,
    bluez_stack,
    compatibility,
    controller_hardware,
    controller_vendor_status,
)
from blueferry.errors import PairingError


def _btmgmt(stdout: str):
    return type("Result", (), {"returncode": 0, "stdout": stdout, "stderr": ""})()


def test_realtek_and_broadcom_are_ancs_limited_vendors() -> None:
    assert ancs_limited_vendor("Realtek") is True
    assert ancs_limited_vendor("BROADCOM") is True
    assert ancs_limited_vendor("Cypress") is True
    assert ancs_limited_vendor("Intel") is False
    assert ancs_limited_vendor("MediaTek") is False
    assert ancs_limited_vendor("") is False


def test_controller_vendor_status_detects_rebranded_realtek_and_broadcom() -> None:
    # AzureWave 13d3:3601 carries Realtek silicon under AzureWave's USB ID (#429).
    assert controller_vendor_status({
        "vendor": "AzureWave",
        "usb_manufacturer": "Realtek",
        "manufacturer_id": 93,
    }) == ("Realtek", True)
    # Daemon startup only inspects sysfs (no btmgmt), so usb_manufacturer must suffice.
    assert controller_vendor_status({
        "vendor": "AzureWave",
        "usb_manufacturer": "Realtek",
    }) == ("Realtek", True)
    assert controller_vendor_status({
        "vendor": "AzureWave",
        "usb_manufacturer": "Realtek Semiconductor Corp.",
    }) == ("Realtek", True)
    assert controller_vendor_status({
        "vendor": "AzureWave",
        "manufacturer_id": 93,
    }) == ("Realtek", True)
    assert controller_vendor_status({
        "vendor": "",
        "usb_manufacturer": "Broadcom Corp",
    }) == ("Broadcom", True)
    assert controller_vendor_status({
        "vendor": "",
        "usb_manufacturer": "Cypress Semiconductor",
    }) == ("Cypress", True)
    # AzureWave MediaTek modules must not be marked ANCS-limited.
    assert controller_vendor_status({
        "vendor": "AzureWave",
        "usb_manufacturer": "MediaTek Inc.",
        "manufacturer_id": 70,
    }) == ("AzureWave", False)
    assert controller_vendor_status({
        "vendor": "AzureWave",
        "usb_manufacturer": "MediaTek Inc.",
    }) == ("AzureWave", False)
    assert controller_vendor_status({
        "vendor": "Intel",
        "manufacturer_id": 2,
    }) == ("Intel", False)


def test_compatibility_marks_azurewave_13d3_3601_as_ancs_limited(
    monkeypatch, tmp_path,
) -> None:
    usb = tmp_path / "bus" / "usb" / "1-4"
    iface = usb / "1-4:1.0"
    iface.mkdir(parents=True)
    usb.joinpath("idVendor").write_text("13d3\n")
    usb.joinpath("idProduct").write_text("3601\n")
    usb.joinpath("manufacturer").write_text("Realtek\n")
    usb.joinpath("product").write_text("Bluetooth Radio\n")
    drivers = tmp_path / "bus" / "usb" / "drivers" / "btusb"
    drivers.mkdir(parents=True)
    iface.joinpath("driver").symlink_to(drivers)
    hci = tmp_path / "class" / "bluetooth" / "hci0"
    hci.mkdir(parents=True)
    hci.joinpath("device").symlink_to(iface)

    class Manager:
        @staticmethod
        def GetManagedObjects():
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    def run_command(command, **_kwargs):
        if command[0] == "bluetoothctl" or command[-1] == "--version":
            return _btmgmt("bluetoothctl: 5.87\n")
        return _btmgmt(
            "hci0: Primary controller\n"
            "\taddr 02:00:AA:BB:CC:DD version 12 manufacturer 93 class 0x7c0408\n"
            "\tsupported settings: powered ssp br/edr le advertising secure-conn\n"
            "\tcurrent settings: powered ssp br/edr le secure-conn\n"
        )

    from blueferry import bluetooth_capabilities

    monkeypatch.setattr(
        bluetooth_capabilities,
        "controller_hardware",
        lambda adapter, **kwargs: controller_hardware(
            adapter, sys_root=tmp_path, **kwargs,
        ),
    )

    result = compatibility(
        "hci0",
        adapter_name="hci0",
        object_manager=Manager,
        run_command=run_command,
        support_status=lambda: {"active": True},
    )

    assert result["controller_vendor"] == "Realtek"
    assert result["ancs_limited_controller"] is True
    # Capability-based probe keeps notifications_supported and Connect-first.
    assert result["notifications_supported"] is True
    assert result["explicit_pairing_default"] is False


def test_bluez_bearer_api_requires_5_86_or_newer() -> None:
    assert bluez_bearer_api_supported("5.85") is False
    assert bluez_bearer_api_supported("") is False
    assert bluez_bearer_api_supported("unknown") is False
    assert bluez_bearer_api_supported("5.86") is True
    assert bluez_bearer_api_supported("5.87") is True


def test_bearer_interfaces_first_appear_in_bluez_5_84() -> None:
    assert bluez_lacks_bearer_interfaces("5.72") is True
    assert bluez_lacks_bearer_interfaces("5.83") is True
    assert bluez_lacks_bearer_interfaces("5.84") is False
    assert bluez_lacks_bearer_interfaces("5.87") is False
    # An unreadable version proves nothing about the daemon.
    assert bluez_lacks_bearer_interfaces("") is False
    assert bluez_lacks_bearer_interfaces("unknown") is False


@pytest.mark.parametrize("version,support,expected", [
    # Before the bearer interfaces: nothing to activate, with or without -E.
    ("5.72", {}, (True, True, "")),
    ("5.83", {"active": True}, (True, True, "")),
    # Bearer state without a working Disconnect: neither transport applies.
    ("5.84", {"active": True}, (False, False, "per-app notifications are not")),
    ("5.85", {}, (False, False, "per-app notifications are not")),
    # The bearer API proper still needs -E, through the packaged drop-in.
    ("5.86", {}, (False, False, "per-app notifications are not")),
    ("5.86", {"packaged_drop_in": True}, (True, False, "must be activated")),
    ("5.87", {"active": True}, (True, True, "")),
    ("", {"active": True}, (False, False, "per-app notifications are not")),
])
def test_notification_support_follows_the_bluez_transport(
    version, support, expected,
) -> None:
    class Manager:
        @staticmethod
        def GetManagedObjects():
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}}

    def run_command(command, **_kwargs):
        if command[0] == "bluetoothctl" or command[-1] == "--version":
            return _btmgmt(f"bluetoothctl: {version}\n" if version else "\n")
        return _btmgmt(
            "supported settings: powered ssp br/edr le advertising secure-conn\n"
            "current settings: powered ssp br/edr le secure-conn\n"
        )

    result = compatibility(
        "hci0",
        adapter_name="hci0",
        object_manager=Manager,
        run_command=run_command,
        support_status=lambda: support,
    )

    supported, active, issue = expected
    assert result["messages_supported"] is True
    assert result["notifications_supported"] is supported
    assert result["notifications_active"] is active
    assert issue in result["issue"]
    # The bearer flags keep describing the bearer API alone.
    assert result["bearer_api_supported"] is (supported and version >= "5.86")
    assert result["bearer_api_active"] is (active and version >= "5.86")


def test_controller_hardware_describes_a_realtek_usb_stick(tmp_path) -> None:
    usb = tmp_path / "bus" / "usb" / "1-4"
    iface = usb / "1-4:1.0"
    iface.mkdir(parents=True)
    usb.joinpath("idVendor").write_text("0bda\n")
    usb.joinpath("idProduct").write_text("c852\n")
    usb.joinpath("manufacturer").write_text("Realtek\n")
    usb.joinpath("product").write_text("RTL8852CE\n")
    drivers = tmp_path / "bus" / "usb" / "drivers" / "btusb"
    drivers.mkdir(parents=True)
    iface.joinpath("driver").symlink_to(drivers)
    hci = tmp_path / "class" / "bluetooth" / "hci0"
    hci.mkdir(parents=True)
    hci.joinpath("device").symlink_to(iface)

    identity = controller_hardware(
        "hci0",
        run_command=lambda *_args, **_kwargs: _btmgmt(
            "hci0: Primary controller\n"
            "\taddr 02:00:AA:BB:CC:DD version 11 manufacturer 93 class 0x7c0408\n"
        ),
        sys_root=tmp_path,
    )

    assert identity["vendor"] == "Realtek"
    assert identity["product"] == "RTL8852CE"
    assert identity["usb_id"] == "0bda:c852"
    assert identity["bus"] == "usb"
    assert identity["driver"] == "btusb"
    assert identity["manufacturer_id"] == 93
    assert identity["hci_version"] == 11
    assert "RTL8852CE" in str(identity["summary"])
    assert "0bda:c852" in str(identity["summary"])
    assert "02:00:AA:BB:CC:DD" not in str(identity)


def test_controller_hardware_describes_an_intel_pci_card(tmp_path) -> None:
    pci = tmp_path / "bus" / "pci" / "0000:00:14.3"
    pci.mkdir(parents=True)
    pci.joinpath("vendor").write_text("0x8086\n")
    pci.joinpath("device").write_text("0x2723\n")
    drivers = tmp_path / "bus" / "pci" / "drivers" / "iwlwifi"
    drivers.mkdir(parents=True)
    pci.joinpath("driver").symlink_to(drivers)
    hci = tmp_path / "class" / "bluetooth" / "hci1"
    hci.mkdir(parents=True)
    hci.joinpath("device").symlink_to(pci)

    identity = controller_hardware(
        "hci1",
        run_command=lambda *_args, **_kwargs: _btmgmt(
            "addr 11:22:33:44:55:66 version 10 manufacturer 2 class 0x7c0408\n"
        ),
        sys_root=tmp_path,
    )

    assert identity["vendor"] == "Intel"
    assert identity["pci_id"] == "8086:2723"
    assert identity["bus"] == "pci"
    assert identity["driver"] == "iwlwifi"
    assert "Intel" in str(identity["summary"])
    assert "11:22:33:44:55:66" not in str(identity)


def test_bluez_stack_reports_version_and_experimental_flag(tmp_path) -> None:
    commands = []
    daemon = tmp_path / "812"
    daemon.mkdir()
    daemon.joinpath("cmdline").write_bytes(
        b"/usr/lib/bluetooth/bluetoothd\0-E\0",
    )

    def run_command(argv, **_kwargs):
        commands.append(list(argv))
        if argv[0] == "bluetoothctl":
            return _btmgmt("bluetoothctl: 5.87\n")
        if "--property=MainPID" in argv:
            return _btmgmt("812\n")
        return _btmgmt(
            "{ path=/usr/lib/bluetooth/bluetoothd ; argv[]=/usr/lib/bluetooth/bluetoothd -E ; }\n"
        )

    stack = bluez_stack(run_command=run_command, proc_root=tmp_path)
    assert stack["bluez_version"] == "5.87"
    assert stack["experimental"] is True
    assert commands[0] == ["bluetoothctl", "--version"]


def test_bluez_stack_reuses_a_known_experimental_flag() -> None:
    commands = []

    def run_command(argv, **kwargs):
        commands.append((list(argv), kwargs.get("timeout")))
        return _btmgmt("bluetoothctl: 5.87\n")

    stack = bluez_stack(run_command=run_command, experimental=True, timeout=2)
    assert stack == {"experimental": True, "bluez_version": "5.87"}
    assert commands == [(["bluetoothctl", "--version"], 2)]


def test_controller_hardware_replaces_a_generic_usb_product(tmp_path) -> None:
    usb = tmp_path / "bus" / "usb" / "1-3"
    iface = usb / "1-3:1.0"
    iface.mkdir(parents=True)
    usb.joinpath("idVendor").write_text("0e8d\n")
    usb.joinpath("idProduct").write_text("7961\n")
    usb.joinpath("manufacturer").write_text("MediaTek\n")
    usb.joinpath("product").write_text("Wireless_Device\n")
    drivers = tmp_path / "bus" / "usb" / "drivers" / "btusb"
    drivers.mkdir(parents=True)
    iface.joinpath("driver").symlink_to(drivers)
    hci = tmp_path / "class" / "bluetooth" / "hci0"
    hci.mkdir(parents=True)
    hci.joinpath("device").symlink_to(iface)

    identity = controller_hardware(
        "hci0",
        run_command=lambda *_args, **_kwargs: _btmgmt(""),
        sys_root=tmp_path,
    )

    assert identity["vendor"] == "MediaTek"
    assert identity["product"] == "MT7921"
    assert identity["usb_id"] == "0e8d:7961"
    assert "Wireless_Device" not in str(identity["summary"])
    assert "MT7921" in str(identity["summary"])


def test_controller_hardware_maps_mediatek_rz616_usb_id(tmp_path) -> None:
    usb = tmp_path / "bus" / "usb" / "1-4"
    iface = usb / "1-4:1.0"
    iface.mkdir(parents=True)
    usb.joinpath("idVendor").write_text("0e8d\n")
    usb.joinpath("idProduct").write_text("e616\n")
    usb.joinpath("manufacturer").write_text("MediaTek Inc.\n")
    usb.joinpath("product").write_text("Wireless_Device\n")
    drivers = tmp_path / "bus" / "usb" / "drivers" / "btusb"
    drivers.mkdir(parents=True)
    iface.joinpath("driver").symlink_to(drivers)
    hci = tmp_path / "class" / "bluetooth" / "hci0"
    hci.mkdir(parents=True)
    hci.joinpath("device").symlink_to(iface)

    identity = controller_hardware(
        "hci0",
        run_command=lambda *_args, **_kwargs: _btmgmt(""),
        sys_root=tmp_path,
    )

    assert identity["vendor"] == "MediaTek"
    assert identity["product"] == "MT7922"
    assert identity["usb_id"] == "0e8d:e616"
    assert "MT7922" in str(identity["summary"])


def test_controller_hardware_ignores_invalid_adapter_names(tmp_path) -> None:
    identity = controller_hardware(
        "../etc",
        run_command=lambda *_args, **_kwargs: _btmgmt(""),
        sys_root=tmp_path,
    )
    assert identity == {"name": "../etc"}


def test_activate_bluez_support_delegates_authorization_to_systemctl(tmp_path) -> None:
    systemctl = tmp_path / "systemctl"
    systemctl.write_text("")
    systemctl.chmod(0o755)
    statuses = iter(
        [
            {"active": False, "packaged_drop_in": True},
            {"active": True, "packaged_drop_in": True},
        ]
    )
    commands = []
    sleeps = []

    result = activate_bluez_support(
        status=lambda: next(statuses),
        run_command=lambda args, **kwargs: commands.append((args, kwargs)),
        systemctl_path=systemctl,
        sleep=sleeps.append,
    )

    assert result["active"] is True
    assert commands == [
        ([str(systemctl), "restart", "bluetooth.service"], {"timeout": 120})
    ]
    assert sleeps == [2]


def test_activate_bluez_support_requires_systemctl(tmp_path) -> None:
    try:
        activate_bluez_support(
            status=lambda: {"active": False, "packaged_drop_in": True},
            run_command=lambda *_args, **_kwargs: None,
            systemctl_path=tmp_path / "missing-systemctl",
        )
    except PairingError as error:
        assert str(error) == "systemctl is unavailable"
    else:
        raise AssertionError("activate_bluez_support accepted a missing systemctl")
