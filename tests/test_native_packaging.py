from __future__ import annotations

import pathlib
import re
import subprocess  # nosec B404

import tomllib

ROOT = pathlib.Path(__file__).parents[1]


def _version() -> str:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)["project"]["version"]


def test_project_license_supports_distribution_setuptools() -> None:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)["project"]

    assert project["license"] == {"text": "GPL-2.0-or-later"}


def test_native_recipes_track_project_version() -> None:
    version = _version()
    package = (ROOT / "src/blueferry/__init__.py").read_text()
    arch_recipe = (ROOT / "packaging/arch/PKGBUILD").read_text()
    debian_changelog = (ROOT / "packaging/deb/changelog").read_text()
    rpm_spec = (ROOT / "packaging/rpm/blueferry.spec").read_text()
    changelog = (ROOT / "CHANGELOG.md").read_text()

    assert f'__version__ = "{version}"' in package
    assert f"pkgver={version}\n" in arch_recipe
    assert debian_changelog.startswith(f"blueferry ({version}-1)")
    assert f"Version:        {version}\n" in rpm_spec
    assert f"## [{version}]" in changelog
    for client in ("Gtk", "Qt", "Quickshell"):
        metainfo = (
            ROOT / f"data/io.weirdware.BlueFerry.{client}.metainfo.xml"
        ).read_text()
        assert f'<release version="{version}"' in metainfo


def test_native_backends_ship_the_project_changelog() -> None:
    arch_recipe = (ROOT / "packaging/arch/PKGBUILD").read_text()
    debian_docs = (ROOT / "packaging/deb/blueferry-backend.docs").read_text()
    rpm_spec = (ROOT / "packaging/rpm/blueferry.spec").read_text()

    assert "install -Dm644 CHANGELOG.md" in arch_recipe
    assert "CHANGELOG.md" in debian_docs.splitlines()
    assert "%doc README.md ARCHITECTURE.md PROTOCOL.md CHANGELOG.md" in rpm_spec


def test_native_packages_bake_and_ship_a_source_build_sha() -> None:
    scripts = [
        (ROOT / "build.sh").read_text(),
        (ROOT / "packaging/build-deb.sh").read_text(),
        (ROOT / "packaging/build-rpm.sh").read_text(),
    ]
    arch = (ROOT / "packaging/arch/PKGBUILD").read_text()
    deb_rules = (ROOT / "packaging/deb/rules").read_text()
    deb_install = (ROOT / "packaging/deb/blueferry-backend.install").read_text()
    rpm = (ROOT / "packaging/rpm/blueferry.spec").read_text()

    for script in scripts:
        assert ".blueferry-build-sha" in script
        assert "sha256sum" in script
    assert "usr/share/blueferry/build-sha" in arch
    assert "usr/share/blueferry/build-sha" in deb_rules
    assert "usr/share/blueferry/build-sha" in deb_install
    assert "%{_datadir}/blueferry/build-sha" in rpm


def test_notification_capable_native_families_use_their_own_bluetoothd_path() -> None:
    arch = (ROOT / "packaging/arch/blueferry-bluetooth.conf").read_text()
    rpm = (ROOT / "packaging/rpm/blueferry-bluetooth.conf").read_text()

    assert "ExecStart=/usr/lib/bluetooth/bluetoothd -E -P hfp\n" in arch
    assert "ExecStart=/usr/libexec/bluetooth/bluetoothd -E -P hfp\n" in rpm
    assert not (ROOT / "packaging/deb/blueferry-bluetooth.conf").exists()


def test_notification_capable_packages_reload_and_restart_running_bluetooth() -> None:
    arch_recipe = (ROOT / "packaging/arch/PKGBUILD").read_text()
    arch_hook = (
        ROOT / "packaging/arch/70-blueferry-restart-bluetooth.hook"
    ).read_text()
    arch_install = (
        ROOT / "packaging/arch/blueferry-backend.install"
    ).read_text()
    rpm_spec = (ROOT / "packaging/rpm/blueferry.spec").read_text()

    assert "'bluez>=5.86'" in arch_recipe
    assert "Requires:       bluez >= 5.86" in rpm_spec
    assert "70-blueferry-restart-bluetooth.hook" in arch_recipe
    assert "install=blueferry-backend.install" in arch_recipe
    assert "post_install()" in arch_install
    assert "post_upgrade()" in arch_install
    assert "systemd-hook daemon-reload-system" in arch_install
    assert arch_install.count("systemd-hook restart bluetooth.service") == 1
    upgrade = arch_install.split("post_upgrade()", maxsplit=1)[1]
    assert "daemon-reload-system" not in upgrade
    assert "_blueferry_reload_bluetooth_unit" in upgrade
    assert "restart bluetooth.service" not in upgrade
    for operation in ("Install", "Upgrade", "Remove"):
        assert f"Operation = {operation}" in arch_hook
    assert "systemd-hook restart bluetooth.service" in arch_hook

    assert rpm_spec.count("/usr/bin/systemctl daemon-reload") == 2
    assert rpm_spec.count("/usr/bin/systemctl try-restart bluetooth.service") == 2
    assert "if [ $1 -eq 0 ]" in rpm_spec


def test_deb_does_not_manage_bluetooth_service() -> None:
    control = (ROOT / "packaging/deb/control").read_text()
    rules = (ROOT / "packaging/deb/rules").read_text()
    install = (ROOT / "packaging/deb/blueferry-backend.install").read_text()
    readme = (ROOT / "packaging/deb/README.md").read_text()

    assert "bluez (>= 5.72)" in control
    assert "gir1.2-secret-1" in control
    assert "libsecret-1-0" in control
    assert "bluetooth.service" not in rules
    assert "bluetooth.service" not in install
    assert not (ROOT / "packaging/deb/blueferry-backend.postinst").exists()
    assert not (ROOT / "packaging/deb/blueferry-backend.postrm").exists()
    assert "MAP messages and PBAP contacts" in readme
    assert "never enables `-E` or" in readme
    assert "**5.86 or newer:**" in readme
    assert "**Before 5.84:** available without `-E`" in readme
    assert "Hardware results on" in readme
    assert "Debian 13 (BlueZ 5.82" in readme
    assert "BlueZ 5.72" in readme


def test_deb_and_rpm_install_secret_service_client_bindings() -> None:
    control = (ROOT / "packaging/deb/control").read_text()
    spec = (ROOT / "packaging/rpm/blueferry.spec").read_text()

    assert "gir1.2-secret-1" in control
    assert "libsecret-1-0" in control
    assert "Requires:       libsecret" in spec


def test_native_backends_install_systemd_privilege_dependencies() -> None:
    control = (ROOT / "packaging/deb/control").read_text()
    arch = (ROOT / "packaging/arch/PKGBUILD").read_text()
    spec = (ROOT / "packaging/rpm/blueferry.spec").read_text()

    assert " polkitd,\n" in control
    assert " systemd,\n" in control
    assert "'polkit'" in arch
    assert "'systemd'" in arch
    assert "Requires:       polkit" in spec
    assert "Requires:       systemd" in spec
    assert "pkexec" not in control
    assert "pkexec" not in arch
    assert "pkexec" not in spec


def test_deb_qt_client_depends_on_every_imported_qml_module() -> None:
    # Debian ships one package per QML module; a missing one only shows when
    # the installed client fails to load.
    packages = {
        "QtQuick": "qml6-module-qtquick",
        "QtQuick.Controls": "qml6-module-qtquick-controls",
        "QtQuick.Dialogs": "qml6-module-qtquick-dialogs",
        "QtQuick.Layouts": "qml6-module-qtquick-layouts",
        "org.kde.kirigami": "qml6-module-org-kde-kirigami",
    }
    imports = {
        module
        for path in (ROOT / "src/blueferry/qt/qml").rglob("*.qml")
        for module in re.findall(r"^\s*import\s+([A-Za-z][\w.]*)", path.read_text(), re.MULTILINE)
    }
    control = (ROOT / "packaging/deb/control").read_text()
    depends = control.split("Package: blueferry-qt\n", 1)[1].split("Description:", 1)[0]

    assert imports <= set(packages), "add the Debian package of each new QML import"
    for module in imports:
        assert f" {packages[module]},\n" in depends


def test_deb_disables_user_manager_capability_changes() -> None:
    unit = (ROOT / "systemd/blueferry.service").read_text()
    override_name = "20-capability-compat.conf"
    override = (ROOT / "packaging/deb" / override_name).read_text()
    deb_rules = (ROOT / "packaging/deb/rules").read_text()
    deb_install = (ROOT / "packaging/deb/blueferry-backend.install").read_text()
    arch = (ROOT / "packaging/arch/PKGBUILD").read_text()
    rpm = (ROOT / "packaging/rpm/blueferry.spec").read_text()

    capability_changing_options = (
        "PrivateDevices",
        "ProtectClock",
        "ProtectKernelLogs",
        "ProtectKernelModules",
    )
    for option in capability_changing_options:
        assert f"{option}=true" in unit
        assert f"{option}=false" in override

    assert "CapabilityBoundingSet=" not in unit + override
    assert f"packaging/deb/{override_name}" in deb_rules
    installed_override = f"blueferry.service.d/{override_name}"
    assert installed_override in deb_rules
    assert installed_override in deb_install
    assert override_name not in arch
    assert override_name not in rpm


def test_native_backends_ship_the_btmgmt_system_unit_template() -> None:
    unit_name = "blueferry-btmgmt-set-class@.service"
    unit = (ROOT / "systemd" / unit_name).read_text()
    deb_rules = (ROOT / "packaging/deb/rules").read_text()
    deb_install = (ROOT / "packaging/deb/blueferry-backend.install").read_text()
    arch = (ROOT / "packaging/arch/PKGBUILD").read_text()
    spec = (ROOT / "packaging/rpm/blueferry.spec").read_text()

    assert "Type=oneshot" in unit
    helper = (ROOT / "systemd/blueferry-set-cod").read_text()
    rule = (ROOT / "systemd/49-blueferry-cod.rules").read_text()

    assert "ExecStart=/usr/lib/blueferry/blueferry-set-cod %i" in unit
    assert "NoNewPrivileges=true" in unit
    assert "CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW" in unit
    assert "ProtectSystem=strict" in unit
    assert "RestrictAddressFamilies=AF_BLUETOOTH" in unit
    assert "/bin/sh -c" not in unit
    assert "*[!0-9]*" in helper
    assert (
        ': | /usr/bin/env -i LC_ALL=C /usr/bin/btmgmt --index "$1" class 4 8'
        in helper
    )
    assert "org.freedesktop.systemd1.manage-units" in rule
    assert "polkit.Result.YES" in rule
    assert "AUTH_ADMIN" not in rule
    assert "@[0-9]+\\.service" in rule
    assert "[Install]" not in unit
    assert f"systemd/{unit_name}" in deb_rules
    assert f"usr/lib/systemd/system/{unit_name}" in deb_install
    assert f"systemd/{unit_name}" in arch
    assert f"%{{_unitdir}}/{unit_name}" in spec
    assert "usr/lib/blueferry/blueferry-set-cod" in deb_install
    assert "usr/share/polkit-1/rules.d/49-blueferry-cod.rules" in deb_install
    assert "systemd/blueferry-set-cod" in arch
    assert "systemd/49-blueferry-cod.rules" in arch
    assert "%{_prefix}/lib/blueferry/blueferry-set-cod" in spec
    assert "%{_datadir}/polkit-1/rules.d/49-blueferry-cod.rules" in spec


def test_openrc_user_service_mirrors_the_systemd_unit() -> None:
    unit = (ROOT / "systemd/blueferry.service").read_text()
    script_path = ROOT / "packaging/openrc/blueferry"
    script = script_path.read_text()

    assert script.startswith("#!/sbin/openrc-run\n")
    assert script_path.stat().st_mode & 0o111
    assert "ExecStart=/usr/bin/blueferry run" in unit
    assert 'command="${BLUEFERRY_BIN:-/usr/bin/blueferry}"' in script
    assert 'command_args="run"' in script
    assert "supervisor=supervise-daemon" in script
    # ConditionPathExists=%h/.config/blueferry/local.env
    assert "ConditionPathExists=%h/.config/blueferry/local.env" in unit
    assert '"${XDG_CONFIG_HOME:-${HOME}/.config}/blueferry/local.env"' in script
    assert "RestartSec=5" in unit
    assert "respawn_delay=5" in script
    assert "UMask=0077" in unit
    assert "umask=077" in script
    assert "NoNewPrivileges=true" in unit
    assert "no_new_privs=" in script
    assert "TimeoutStopSec=180" in unit
    assert 'retry="SIGTERM/180/' in script
    # User services cannot hard-depend on a session bus they may not manage,
    # and must never source the owner-only configuration as shell.
    assert "need dbus" not in script
    assert "\n. " not in script and "\tsource " not in script


def test_deb_and_rpm_backend_ship_private_textual_runtime() -> None:
    control = (ROOT / "packaging/deb/control").read_text().lower()
    deb_install = (ROOT / "packaging/deb/blueferry-backend.install").read_text()
    spec = (ROOT / "packaging/rpm/blueferry.spec").read_text().lower()
    vendor = ROOT / "packaging/vendor/textual"

    assert "package: blueferry-tui" not in control
    assert "requires:       python3dist(textual)" not in spec
    assert "usr/bin/blueferry-tui" in deb_install
    assert "usr/bin/blueferry-quickshell-bridge" in deb_install
    assert "usr/lib/blueferry/vendor" in deb_install
    assert "%{_bindir}/blueferry-tui" in spec
    assert "%{_bindir}/blueferry-quickshell-bridge" in spec
    assert "%{_prefix}/lib/blueferry/vendor" in spec
    if vendor.is_dir():
        assert "textual-8.2.8-py3-none-any.whl" in (
            vendor / "SHA256SUMS"
        ).read_text()
        assert len(list((vendor / "wheels").glob("*.whl"))) == 10
    else:
        # Arch source snapshots deliberately omit the DEB/RPM-only bundle.
        assert not (ROOT / "packaging/vendor").exists()


def test_arch_snapshot_excludes_deb_rpm_only_vendor_bundle() -> None:
    build_script = (ROOT / "build.sh").read_text()
    arch_recipe = (ROOT / "packaging/arch/PKGBUILD").read_text()

    assert '[[ "$file" == packaging/vendor/textual/* ]]' in build_script
    assert "packaging/vendor/textual" not in arch_recipe
    assert build_script.index('rm -rf -- "$snapshot_work"') < build_script.index(
        'exec makepkg --cleanbuild --force "$@"'
    )


def test_package_workflow_installs_identical_artifacts_on_targets() -> None:
    workflow = (ROOT / ".github/workflows/packages.yml").read_text()

    for target in (
        "Debian 13",
        "Ubuntu 24.04",
        "Ubuntu 26.04",
        "PikaOS IV",
        "Linux Mint 22.3",
        "Pop!_OS 24.04",
        "Fedora 43",
        "Fedora 44",
        "Fedora 45",
    ):
        assert target in workflow
    assert "cachyos/cachyos:latest" in workflow
    assert "linuxmintd/mint22.3-amd64:latest" in workflow
    assert "http://apt.pop-os.org/release noble main" in workflow
    assert "name: packages-arch" in workflow
    assert "name: packages-deb" in workflow
    assert "artifact: packages-rpm-fc43" in workflow
    assert "artifact: packages-rpm-fc45" in workflow
    assert "name: ${{ matrix.artifact }}" in workflow
    assert "Smoke-test the Arch backend and bundled TUI" in workflow
    assert "install the blueferry-tui package" not in workflow
    assert workflow.count("smoke_tui blueferry-tui") == 6
    assert workflow.count("smoke_tui blueferry tui") == 6
    assert workflow.count('gi.require_version("Secret", "1")') == 4
    assert workflow.count('safe.directory "$GITHUB_WORKSPACE"') == 2
    assert workflow.count("packaging/install-rpms.sh") == 2
    install_rpms = (ROOT / "packaging/install-rpms.sh").read_text()
    assert 'dnf install -y --allowerasing "${packages[@]}"' in install_rpms
    assert workflow.count(
        "systemd-analyze verify --man=no bluetooth.service"
    ) == 3
    assert workflow.count(
        "systemd-analyze --user verify --recursive-errors=no --man=no"
    ) == 6
    assert workflow.count(
        "systemd-analyze verify --recursive-errors=no --man=no"
    ) == 6
    assert workflow.count("blueferry-btmgmt-set-class@hci0.service") == 6
    assert workflow.count("compatibility_override=/usr/lib/systemd/user/") == 2
    assert "GH_REPO: ${{ github.repository }}" in workflow


def test_package_workflow_does_not_run_for_each_commit() -> None:
    workflow = (ROOT / ".github/workflows/packages.yml").read_text()
    triggers = workflow.split("permissions:", maxsplit=1)[0]

    assert "pull_request:" not in triggers
    assert "branches:" not in triggers
    assert 'tags: ["v*"]' in triggers
    assert "schedule:" in triggers
    assert "workflow_dispatch:" in triggers


def test_set_cod_helper_runs_btmgmt_with_an_empty_environment(tmp_path):
    # Run as root through sudo, btmgmt must not see a caller's HOME or
    # XDG_CACHE_HOME (readline history, inputrc). Swap in a fake btmgmt.
    fake = tmp_path / "btmgmt"
    seen = tmp_path / "seen"
    fake.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"HOME=${HOME-unset}\" \"XDG=${XDG_CACHE_HOME-unset}\" "
        "\"INPUTRC=${INPUTRC-unset}\" \"LC_ALL=${LC_ALL-unset}\" "
        f"\"args:$*\" > {seen}\n"
    )
    fake.chmod(0o755)
    helper = tmp_path / "blueferry-set-cod"
    helper.write_text(
        (ROOT / "systemd/blueferry-set-cod").read_text().replace(
            "/usr/bin/btmgmt", str(fake),
        )
    )
    helper.chmod(0o755)

    subprocess.run(
        [str(helper), "3"],
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": "/home/alice",
            "XDG_CACHE_HOME": "/home/alice/.cache",
            "INPUTRC": "/home/alice/.inputrc",
        },
    )

    assert seen.read_text().splitlines() == [
        "HOME=unset",
        "XDG=unset",
        "INPUTRC=unset",
        "LC_ALL=C",
        "args:--index 3 class 4 8",
    ]


def test_rpm_quickshell_package_mirrors_the_arch_package() -> None:
    rpm = (ROOT / "packaging/rpm/blueferry.spec").read_text()
    arch = (ROOT / "packaging/arch/PKGBUILD").read_text()
    rpm_files = rpm.split("%files -n blueferry-quickshell", 1)[1].split("%changelog", 1)[0]
    arch_package = arch.split("package_blueferry-quickshell()", 1)[1]

    assert "%package -n blueferry-quickshell" in rpm
    assert "Requires:       quickshell" in rpm
    for path in (
        "/blueferry-quickshell",
        "/blueferry/quickshell",
        "io.weirdware.BlueFerry.Quickshell.desktop",
        "io.weirdware.BlueFerry.Quickshell.metainfo.xml",
    ):
        assert path in rpm_files and path in arch_package
    # Both install the shared ConversationLogic over the development wrapper.
    shared = "src/blueferry/qt/qml/ConversationLogic.qml"
    assert shared in rpm and shared in arch_package
    assert rpm.index("data/quickshell/*.qml") < rpm.index(shared)
    for check in (
        "desktop-file-validate data/io.weirdware.BlueFerry.Quickshell.desktop",
        "appstreamcli validate --no-net data/io.weirdware.BlueFerry.Quickshell.metainfo.xml",
    ):
        assert check in rpm and check in arch
    # Fedora 43 has no quickshell: CI installs the client only where it exists.
    install_rpms = (ROOT / "packaging/install-rpms.sh").read_text()
    assert "blueferry-quickshell-*" in install_rpms
    assert "$(dnf -q repoquery quickshell)" in install_rpms


def test_qt_packages_ship_the_tray_without_a_system_autostart_entry() -> None:
    from blueferry import tray_autostart

    launcher = "io.weirdware.BlueFerry.Tray.desktop"
    project = (ROOT / "pyproject.toml").read_text()
    deb = (ROOT / "packaging/deb/blueferry-qt.install").read_text()
    rules = (ROOT / "packaging/deb/rules").read_text()
    rpm = (ROOT / "packaging/rpm/blueferry.spec").read_text()
    rpm_qt = rpm.split("%files -n blueferry-qt", 1)[1].split("%changelog", 1)[0]
    arch = (ROOT / "packaging/arch/PKGBUILD").read_text()
    arch_qt = arch.split("package_blueferry-qt()", 1)[1].split("package_blueferry-quickshell()", 1)[0]

    assert 'blueferry-tray = "blueferry.qt.tray:main"' in project
    assert "usr/bin/blueferry-tray" in deb and f"usr/share/applications/{launcher}" in deb
    assert f"data/{launcher}" in rules
    assert "%{_bindir}/blueferry-tray" in rpm_qt and launcher in rpm_qt
    assert f"desktop-file-validate data/{launcher}" in rpm
    assert "usr/bin/blueferry-tray" in arch_qt and launcher in arch_qt
    assert f"desktop-file-validate data/{launcher}" in arch
    # Autostart is the user's choice (tray menu or --autostart on).
    for recipe in (deb, rules, rpm, arch):
        assert "xdg/autostart" not in recipe
    # The tray's autostart copy is the launcher the packages install.
    assert (ROOT / "data" / launcher).read_text() == tray_autostart.ENTRY_TEXT
