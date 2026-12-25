pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

// Settings > Phone: pairing, connection health, diagnostics and contacts.
// Moved from the former single iPhone settings page.
ColumnLayout {
    id: iphonePage
    objectName: "settingsPhone"
    required property var bridge
    signal bluetoothRestartRequested()
    signal pairingIssueRequested()
    signal forgetRequested(string mac)
    signal pairingRequested(string mac, bool paired, bool compatibilityMode, bool explicitPairing)
    spacing: Kirigami.Units.largeSpacing

    property int selectedDevice: -1
    property var device: selectedDevice >= 0 && selectedDevice < iphonePage.bridge.devices.length
        ? iphonePage.bridge.devices[selectedDevice]
        : null
    readonly property bool selectedDeviceSaved: iphonePage.device !== null
        && iphonePage.bridge.targetSaved
        && String(iphonePage.device.mac || "").toUpperCase()
            === iphonePage.bridge.configuredMac.toUpperCase()
    property bool hasMultipleAdapters: (iphonePage.bridge.compatibility.adapters || []).length > 1

    function syncAdapterCombo() {
        const adapters = iphonePage.bridge.compatibility.adapters || []
        const current = iphonePage.bridge.compatibility.adapter
        for (let index = 0; index < adapters.length; ++index) {
            if (adapters[index].name === current) {
                adapterCombo.currentIndex = index
                return
            }
        }
    }
    property var configuredDevice: {
        for (let index = 0; index < iphonePage.bridge.devices.length; ++index) {
            if (iphonePage.bridge.devices[index].mac === iphonePage.bridge.configuredMac)
                return iphonePage.bridge.devices[index]
        }
        return null
    }
    property string effectiveStage: iphonePage.bridge.onboardingStage
    property bool compatibilityModeOverride: false
    property var explicitPairingOverrides: ({})

    component SetupButton: Controls.Button {
        id: actionButton
        property bool primary: true
        implicitHeight: Kirigami.Units.gridUnit * 2.2
        horizontalPadding: Kirigami.Units.largeSpacing * 2
        contentItem: Controls.Label {
            text: actionButton.text
            color: !actionButton.enabled ? Kirigami.Theme.disabledTextColor
                : actionButton.primary ? "white" : Kirigami.Theme.textColor
            font.weight: Font.DemiBold
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            radius: Kirigami.Units.cornerRadius * 2
            color: actionButton.enabled && actionButton.primary
                ? actionButton.down ? "#183f7c" : actionButton.hovered ? "#306ecb" : "#245baf"
                : Qt.alpha(Kirigami.Theme.highlightColor, actionButton.hovered ? 0.22 : 0.10)
            border.width: actionButton.visualFocus ? 2 : 0
            border.color: Kirigami.Theme.focusColor
        }
    }

    readonly property bool needsPairing: !bridge.configured
    readonly property var recovery: bridge.reconnect || ({})
    readonly property bool needsAttention: bridge.configured && recovery.attention === true
    readonly property bool choosing: needsPairing && effectiveStage === "select-device"

    RowLayout {
        Layout.fillWidth: true
        Layout.topMargin: Kirigami.Units.largeSpacing
        spacing: Kirigami.Units.largeSpacing * 1.5
        Rectangle {
            implicitWidth: Kirigami.Units.gridUnit * 3
            implicitHeight: implicitWidth
            radius: width / 2
            color: Qt.alpha(Kirigami.Theme.highlightColor, 0.17)
            Kirigami.Icon {
                anchors.centerIn: parent
                source: "smartphone"
                implicitWidth: Kirigami.Units.iconSizes.medium
                implicitHeight: implicitWidth
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing
            Kirigami.Heading {
                Layout.fillWidth: true
                level: 1
                text: iphonePage.needsPairing ? qsTr("Connect an iPhone")
                    : iphonePage.configuredDevice?.name || iphonePage.bridge.phoneName || qsTr("Your iPhone")
                textFormat: Text.PlainText
                elide: Text.ElideRight
            }
            Controls.Label {
                Layout.fillWidth: true
                visible: iphonePage.choosing || !iphonePage.needsPairing
                text: iphonePage.choosing ? qsTr("Keep your iPhone unlocked with Settings → Bluetooth open. For system notifications, tap Allow when prompted.")
                    : iphonePage.bridge.phoneConnection || ""
                textFormat: Text.PlainText
                color: Qt.alpha(Kirigami.Theme.textColor, 0.76)
                wrapMode: Text.Wrap
            }
        }
    }
    Connections {
        target: iphonePage.bridge
        function onCompatibilityChanged() { iphonePage.syncAdapterCombo() }
        function onDevicesChanged() {
            deviceCombo.currentIndex = iphonePage.bridge.devices.length > 0 ? 0 : -1
            iphonePage.selectedDevice = deviceCombo.currentIndex
        }
    }

    OnboardingSummary {
        id: onboardingSummary
        visible: !iphonePage.choosing
            && !(iphonePage.needsAttention && (iphonePage.effectiveStage === "iphone-settings"
                || iphonePage.effectiveStage === "reconnecting-notifications"))
        Layout.fillWidth: true
        stage: compatibilityMode.checked
            && iphonePage.effectiveStage === "activate-bluetooth"
            ? "select-device" : iphonePage.effectiveStage
        compatibility: iphonePage.bridge.onboardingCompatibility
        status: iphonePage.bridge.status
        storagePolicy: iphonePage.bridge.status.storage_policy || ""
        storageState: iphonePage.bridge.status.storage_state || ""
        bluetoothRestartCommand: iphonePage.bridge.bluetoothRestartCommand
            ?? "sudo systemctl restart bluetooth.service"
    }

    Kirigami.FormLayout {
        Layout.fillWidth: true
        visible: iphonePage.needsPairing && iphonePage.hasMultipleAdapters
        Controls.ComboBox {
            id: adapterCombo
            objectName: "adapterSelector"
            Kirigami.FormData.label: qsTr("Controller:")
            visible: iphonePage.needsPairing && iphonePage.hasMultipleAdapters
            model: iphonePage.bridge.compatibility.adapters || []
            textRole: "label"
            valueRole: "name"
            enabled: !iphonePage.bridge.busy
            onActivated: {
                if (currentValue)
                    iphonePage.bridge.selectAdapter(currentValue)
            }
            Component.onCompleted: iphonePage.syncAdapterCombo()
        }

    }

    RowLayout {
        visible: !iphonePage.bridge.configured
        Controls.Button {
            // BlueFerry cannot switch LE on by itself (#192): with
            // ControllerMode = bredr, bluetoothd starts no LE advertising
            // manager, so the user edits main.conf, restarts bluetoothd
            // and checks again here.
            objectName: "recheckLowEnergyButton"
            visible: iphonePage.bridge.compatibility.le_disabled === true
                && !compatibilityMode.checked
            text: qsTr("Check Again")
            icon.name: "view-refresh"
            enabled: !iphonePage.bridge.busy
            onClicked: iphonePage.bridge.loadSetupState()
        }
        Controls.Button {
            visible: iphonePage.bridge.compatibility.notifications_supported === true
                && !iphonePage.bridge.bluetoothActive
                && !compatibilityMode.checked
            text: qsTr("Restart Bluetooth")
            icon.name: "network-bluetooth"
            enabled: !iphonePage.bridge.busy
            onClicked: iphonePage.bluetoothRestartRequested()
        }
    }

    Rectangle {
        visible: iphonePage.needsPairing
        Layout.fillWidth: true
        implicitHeight: steps.implicitHeight + Kirigami.Units.largeSpacing * 4
        radius: Kirigami.Units.cornerRadius * 3
        color: Kirigami.Theme.alternateBackgroundColor
        ColumnLayout {
            id: steps
            anchors.fill: parent
            anchors.margins: Kirigami.Units.largeSpacing * 2
            spacing: Kirigami.Units.largeSpacing
            RowLayout {
                Layout.fillWidth: true
                Kirigami.Heading {
                    Layout.fillWidth: true
                    level: 3
                    text: qsTr("1. Find your iPhone")
                    wrapMode: Text.Wrap
                }
                Controls.BusyIndicator {
                    running: iphonePage.bridge.busy
                    visible: running
                    Layout.preferredHeight: Kirigami.Units.gridUnit * 1.5
                    Layout.preferredWidth: Layout.preferredHeight
                }
                SetupButton {
                    objectName: "scanPhoneButton"
                    primary: !iphonePage.device
                    text: iphonePage.device ? qsTr("Scan Again") : qsTr("Scan for iPhone")
                    enabled: !iphonePage.bridge.busy
                    onClicked: iphonePage.bridge.loadDevices(true)
                }
            }
            Controls.ComboBox {
                id: deviceCombo
                objectName: "phoneSelector"
                visible: count > 0
                Accessible.name: qsTr("Found iPhone")
                Layout.fillWidth: true
                model: iphonePage.bridge.devices
                textRole: "display_name"
                valueRole: "mac"
                enabled: !iphonePage.bridge.busy
                // org.kde.desktop paints displayText in the StyleItem
                // background. A contentItem Label would overlay a second copy.
                delegate: Controls.ItemDelegate {
                    id: deviceOption
                    required property var modelData
                    width: deviceCombo.width
                    Accessible.name: deviceOption.modelData.display_name
                    contentItem: Controls.Label {
                        text: deviceOption.modelData.display_name
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                    }
                }
                onCurrentIndexChanged: iphonePage.selectedDevice = currentIndex
            }
            Kirigami.Separator { Layout.fillWidth: true }
            Kirigami.Heading {
                Layout.fillWidth: true
                level: 3
                text: qsTr("2. Confirm the pairing code")
                wrapMode: Text.Wrap
            }
            Controls.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: iphonePage.device?.paired ? qsTr("This phone is already paired. You can use its existing connection.")
                    : qsTr("Check that both devices show the same code. It can take about 15 seconds to appear.")
            }
            RowLayout {
                visible: !iphonePage.bridge.configured
                SetupButton {
                    objectName: "pairPhoneButton"
                    text: iphonePage.device !== null && iphonePage.device.paired
                        ? qsTr("Use Existing Pairing") : qsTr("Pair Selected iPhone")
                    enabled: iphonePage.device !== null
                        && iphonePage.bridge.compatibilityLoaded
                        && iphonePage.bridge.compatibility.pairing_ready !== false
                        && !iphonePage.bridge.busy
                    onClicked: {
                        iphonePage.pairingRequested(
                            iphonePage.device.mac, iphonePage.device.paired,
                            compatibilityMode.checked, explicitPairing.checked
                        )
                    }
                }
                Controls.Button {
                    objectName: "forgetSelectedPhoneButton"
                    visible: iphonePage.device?.paired === true && iphonePage.selectedDeviceSaved
                    text: qsTr("Forget")
                    icon.name: "edit-delete-remove"
                    enabled: iphonePage.device !== null
                        && iphonePage.device.paired
                        && iphonePage.selectedDeviceSaved
                        && !iphonePage.bridge.busy
                    onClicked: {
                        iphonePage.forgetRequested(iphonePage.device.mac)
                    }
                }
            }

        }
    }

    Controls.ToolButton {
        id: options
        objectName: "pairingOptions"
        visible: iphonePage.needsPairing
        checkable: true
        text: qsTr("Pairing Options")
        icon.name: checked ? "arrow-down" : "arrow-right"
    }
    Controls.CheckBox {
        id: compatibilityMode
        Layout.fillWidth: true
        visible: iphonePage.needsPairing && options.checked
        text: qsTr("Compatibility pairing for iOS 18 or earlier")
        checked: iphonePage.bridge.compatibilityLoaded
            && (iphonePage.bridge.compatibility.notifications_supported !== true
                || iphonePage.compatibilityModeOverride)
        enabled: iphonePage.bridge.compatibilityLoaded
            && iphonePage.bridge.compatibility.notifications_supported === true
            && !iphonePage.bridge.busy
        onClicked: iphonePage.compatibilityModeOverride = checked
        Accessible.description: qsTr("Connect messages and contacts without iPhone notifications.")
    }

    Controls.CheckBox {
        id: explicitPairing
        objectName: "explicitPairingCheckBox"
        Layout.fillWidth: true
        visible: iphonePage.needsPairing && options.checked
        text: qsTr("Use explicit Bluetooth pairing")
        checked: iphonePage.explicitPairingOverrides[iphonePage.bridge.compatibility.adapter]
            ?? (iphonePage.bridge.compatibility.explicit_pairing_default === true)
        enabled: iphonePage.bridge.compatibilityLoaded && !iphonePage.bridge.busy
        onClicked: {
            const overrides = Object.assign({}, iphonePage.explicitPairingOverrides)
            overrides[iphonePage.bridge.compatibility.adapter] = checked
            iphonePage.explicitPairingOverrides = overrides
        }
        Accessible.description: qsTr("Skips the initial Bluetooth connection attempt and calls Pair immediately. Try this for controllers that cancel normal pairing.")
    }

    Kirigami.FormLayout {
        Layout.fillWidth: true
        visible: iphonePage.needsPairing && options.checked

        Controls.Label {
            Kirigami.FormData.label: qsTr("Controller:")
            visible: !iphonePage.hasMultipleAdapters
            text: iphonePage.bridge.compatibility.adapter || qsTr("Checking…")
            textFormat: Text.PlainText
        }

        Controls.Label {
            Kirigami.FormData.label: qsTr("Hardware:")
            text: !iphonePage.bridge.compatibilityLoaded
                ? qsTr("Checking…")
                : iphonePage.bridge.compatibility.available !== true
                ? qsTr("Could Not Verify — Pairing Still Available")
                : iphonePage.bridge.compatibility.hardware_supported
                    ? qsTr("Compatible")
                    : qsTr("Incompatible")
        }

        Controls.Label {
            Kirigami.FormData.label: qsTr("Messages and Contacts:")
            text: iphonePage.bridge.compatibility.messages_supported
                ? qsTr("Supported") : qsTr("Not Detected")
        }

        Controls.Label {
            Kirigami.FormData.label: qsTr("iPhone Notifications:")
            text: iphonePage.bridge.compatibility.notifications_supported
                ? qsTr("Supported") : qsTr("Unavailable")
        }

        Controls.Label {
            Kirigami.FormData.label: qsTr("Bluetooth Support:")
            text: compatibilityMode.checked
                || !iphonePage.bridge.compatibility.notifications_supported
                ? qsTr("Not Required")
                : iphonePage.bridge.bluetoothActive
                    ? qsTr("Active")
                    : qsTr("Restart Required")
        }
    }

    Controls.Label {
        Layout.fillWidth: true
        visible: !iphonePage.bridge.configured && compatibilityMode.checked
            && iphonePage.bridge.compatibility.pairing_ready !== false
        wrapMode: Text.Wrap
        text: qsTr("Messages and contacts will work without system notifications. Group texts may appear as individual messages.")
    }


    Rectangle {
        objectName: "reconnectRow"
        Layout.fillWidth: true
        visible: !iphonePage.needsPairing && iphonePage.recovery.available === true
            && (iphonePage.recovery.offered || !iphonePage.bridge.status.map)
        implicitHeight: reconnectContent.implicitHeight + Kirigami.Units.largeSpacing * 3
        color: Qt.alpha(iphonePage.needsAttention
            ? Kirigami.Theme.neutralTextColor : Kirigami.Theme.highlightColor, 0.12)
        radius: Kirigami.Units.cornerRadius * 2
        RowLayout {
            id: reconnectContent
            anchors.fill: parent
            anchors.margins: Kirigami.Units.largeSpacing * 1.5
            spacing: Kirigami.Units.largeSpacing
            Controls.Label {
                objectName: "reconnectHint"
                Layout.fillWidth: true
                text: iphonePage.recovery.hint || ""
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
            }
            SetupButton {
                objectName: "reconnectButton"
                visible: iphonePage.recovery.offered === true
                    && iphonePage.bridge.status.bluez_unresponsive !== true
                text: qsTr("Reconnect")
                onClicked: iphonePage.bridge.reconnectPhone()
            }
        }
    }

    component HealthRow: RowLayout {
        id: health
        required property string label
        required property string value
        property bool active: false
        Layout.fillWidth: true
        Layout.minimumHeight: Kirigami.Units.gridUnit * 1.6
        Controls.Label {
            Layout.fillWidth: true
            text: health.label
            wrapMode: Text.Wrap
        }
        Rectangle {
            implicitWidth: Kirigami.Units.smallSpacing * 2
            implicitHeight: implicitWidth
            radius: width / 2
            color: health.active ? Kirigami.Theme.positiveTextColor : Kirigami.Theme.disabledTextColor
        }
        Controls.Label {
            Layout.maximumWidth: Kirigami.Units.gridUnit * 12
            text: health.value
            horizontalAlignment: Text.AlignRight
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
        }
    }

    Kirigami.Heading {
        Layout.topMargin: Kirigami.Units.largeSpacing
        visible: !iphonePage.needsPairing
        text: qsTr("Connection Health")
        level: 2
    }
    ColumnLayout {
        Layout.fillWidth: true
        visible: !iphonePage.needsPairing
        spacing: Kirigami.Units.smallSpacing
        HealthRow {
            label: qsTr("Background Service")
            active: iphonePage.bridge.status.daemon === true
            value: active ? qsTr("Running") : qsTr("Unavailable")
        }
        HealthRow {
            label: qsTr("Messages")
            active: iphonePage.bridge.status.map === true && iphonePage.bridge.status.mns_connected !== false
            value: iphonePage.bridge.status.map_connection_refused === true
                ? qsTr("iPhone is refusing message connections. Is it connected to another computer?")
                : active ? qsTr("Connected")
                : iphonePage.bridge.status.map ? qsTr("Connected for sending. Waiting for incoming messages.")
                : qsTr("Unavailable")
        }
        HealthRow {
            label: qsTr("Contacts")
            active: iphonePage.bridge.status.pbap === true
            value: active ? qsTr("Connected") : qsTr("Unavailable")
        }
        HealthRow {
            label: qsTr("iPhone Notifications")
            active: iphonePage.bridge.status.ancs === true
            value: active ? qsTr("Connected") : qsTr("Unavailable")
        }
        HealthRow {
            label: qsTr("Contact Destinations")
            active: Number(iphonePage.bridge.status.contacts) > 0
            value: String(iphonePage.bridge.status.contacts || 0)
        }
        // Only daemons with the profile reset report its state.
        Controls.CheckBox {
            objectName: "autoProfileResetCheckBox"
            Layout.fillWidth: true
            visible: iphonePage.bridge.status.profile_reset_auto !== undefined
            text: qsTr("Reset a stuck iPhone connection automatically")
            checked: iphonePage.bridge.status.profile_reset_auto === true
            enabled: iphonePage.bridge.status.daemon === true && !iphonePage.bridge.busy
            onClicked: iphonePage.bridge.setAutoProfileReset(checked)
            Accessible.description: qsTr("Briefly disconnects the iPhone when call audio or notifications stay stuck, at most every ten minutes. Reconnect still resets it on request.")
        }
    }
    Kirigami.InlineMessage {
        Layout.fillWidth: true
        visible: iphonePage.bridge.configured === true
            && iphonePage.bridge.onboardingCompatibility.notifications_supported === true
            && iphonePage.bridge.status.map === true
            && iphonePage.bridge.status.pbap === true
            && iphonePage.bridge.status.ancs === false
            && !onboardingSummary.visible && !iphonePage.needsAttention
        type: onboardingSummary.ancsLimitedController()
            ? Kirigami.MessageType.Positive
            : Kirigami.MessageType.Information
        text: onboardingSummary.ancsUnavailableHint()
    }

    Kirigami.Heading { text: qsTr("Diagnostics"); level: 2 }
    Controls.Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: qsTr("Check Bluetooth, your iPhone connection and notification access.")
    }
    RowLayout {
        Controls.Button {
            objectName: "runDoctorButton"
            text: qsTr("Run Diagnostics")
            icon.name: "tools-report-bug"
            enabled: (iphonePage.bridge.doctor || ({})).running !== true
            onClicked: iphonePage.bridge.runDoctor()
        }
        Controls.BusyIndicator {
            running: (iphonePage.bridge.doctor || ({})).running === true
            visible: running
        }
        Controls.Button {
            visible: iphonePage.bridge.pairingIssueReport !== ""
            text: qsTr("Report Pairing Issue")
            icon.name: "help-about"
            onClicked: iphonePage.pairingIssueRequested()
        }
    }
    Kirigami.InlineMessage {
        objectName: "doctorSummary"
        Layout.fillWidth: true
        visible: (iphonePage.bridge.doctor || ({})).ran === true
        // level and summary come from doctor_report.view(), shared with GTK.
        type: (iphonePage.bridge.doctor || ({})).level === "ok" ? Kirigami.MessageType.Positive
            : (iphonePage.bridge.doctor || ({})).level === "warning"
                ? Kirigami.MessageType.Warning : Kirigami.MessageType.Error
        text: (iphonePage.bridge.doctor || ({})).summary || ""
    }
    Controls.TextArea {
        objectName: "doctorReport"
        Layout.fillWidth: true
        visible: (iphonePage.bridge.doctor || ({})).ran === true
        readOnly: true
        wrapMode: TextEdit.Wrap
        textFormat: TextEdit.PlainText
        font.family: "monospace"
        text: (iphonePage.bridge.doctor || ({})).text || ""
    }

    Kirigami.Heading { visible: !iphonePage.needsPairing; text: qsTr("Contacts"); level: 2 }
    RowLayout {
        visible: !iphonePage.needsPairing
        Controls.Button {
            text: qsTr("Sync Contacts")
            icon.name: "view-refresh"
            enabled: !iphonePage.bridge.busy
            onClicked: iphonePage.bridge.syncContacts()
        }
    }

    // Older daemons report the value without a runtime setter.
    Loader {
        objectName: "contactPhotosLoader"
        Layout.fillWidth: true
        active: iphonePage.bridge.status.saved_opt_ins === true
            && iphonePage.bridge.status.contact_photos !== undefined
        visible: active
        sourceComponent: ContactPhotoSettings {
            bridge: iphonePage.bridge
        }
    }
    Kirigami.Separator { Layout.fillWidth: true; visible: !iphonePage.needsPairing }
    RowLayout {
        Layout.fillWidth: true
        visible: iphonePage.bridge.configured

        Controls.Label {
            Layout.fillWidth: true
            text: iphonePage.configuredDevice !== null
                ? iphonePage.configuredDevice.name
                : qsTr("iPhone")
            textFormat: Text.PlainText
        }
        Controls.Button {
            text: qsTr("Unpair")
            icon.name: "network-disconnect"
            enabled: !iphonePage.bridge.busy
            onClicked: {
                iphonePage.forgetRequested(iphonePage.bridge.configuredMac)
            }
        }
    }
}
