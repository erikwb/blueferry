pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
  id: root
  required property var ferryTheme
  required property var setup
  required property var status
  property var busy: ({})
  // Tether1 state from the bridge; the section stays hidden without it.
  property var tether: ({available: false})
  readonly property bool tetherEnabled: root.tether.enabled === true
  // Like Qt and GTK, tethering controls need a reachable daemon.
  readonly property bool tetherReachable: root.setup.configured && root.status.map !== undefined
  readonly property bool tetherTransitioning: root.busy.tether === true
    || root.tether.state === "connecting" || root.tether.state === "disconnecting"
  // The bridge's features view, a choice being saved, the
  // diagnostics run and the recent-notification list (see shell.qml).
  property var features: ({})
  property var featurePending: ({})
  property var doctor: ({})
  // The bridge's call_audio_view.settings_view (speaker and microphone).
  property var callAudio: ({})
  readonly property bool callAudioShown: root.status.calls_audio_output !== undefined
    && root.callAudio.supported === true
  // The bridge's quick_reply_view.settings_view: the replies offered
  // when declining a call. quickReplyEditing is -2 while no editor is
  // open, -1 while adding and the row index while editing.
  property var quickReplies: ({})
  readonly property bool quickRepliesShown: root.status.calls_quick_replies !== undefined
    && root.quickReplies.supported === true
  readonly property var quickReplyList: root.quickRepliesShown ? (root.quickReplies.replies || []) : []
  property int quickReplyEditing: -2
  property string quickReplyError: ""
  // The list the open editor's index refers to. A list changed elsewhere
  // (e.g. with the command line) closes an editor for an existing entry,
  // so it never saves over the wrong one; a new reply can still be added.
  property string quickReplySignature: ""
  onQuickRepliesChanged: {
    const signature = JSON.stringify(root.quickReplies.replies || [])
    const changedElsewhere = signature !== root.quickReplySignature
      && root.quickReplies.saved !== true && root.quickReplyEditing >= 0
    root.quickReplySignature = signature
    root.quickReplyError = String(root.quickReplies.error || "")
    if (root.quickReplies.saved === true || changedElsewhere) root.closeQuickReplyEditor()
  }
  onQuickRepliesShownChanged: if (!root.quickRepliesShown) root.closeQuickReplyEditor()
  property var notificationList: ({})
  // The bridge's refusal of the last pin request (shared wording).
  property string notificationPinError: ""
  // The bridge's notification_apps_view.list_view: muted iPhone apps,
  // only for daemons reporting notification_muted_app_count.
  property var notificationApps: ({})
  readonly property bool notificationAppsShown: typeof root.status.notification_muted_app_count === "number"
    && root.notificationApps.supported === true
  readonly property var notificationAppRows: root.notificationAppsShown
    && root.notificationApps.rows && root.notificationApps.rows.length !== undefined
    ? Array.prototype.slice.call(root.notificationApps.rows) : []
  property string contactsSyncNotice: ""
  property string storageResetNotice: ""
  // The list is private: shell.qml reads it only while this is set, and
  // hiding the page collapses it, so it is forgotten.
  property bool notificationsExpanded: false
  readonly property var reconnect: root.status.reconnect_view || ({})
  readonly property bool featuresAllowed: root.setup.configured
    && root.status.daemon === true && !root.busy.features
  readonly property var knownFeatures: ["show_notification_content", "mark_read_on_dismiss", "notification_history", "usb_charging_state"]
  readonly property var theme: ferryTheme
  readonly property var connectionStatus: root.setup.pairing
    ? root.setup.pairingTransports : root.status
  readonly property bool showIphoneSetup: root.setup.compatibilityLoaded && !root.reconnect.attention
    && onboarding.stage === "iphone-settings" && onboarding.pendingIphoneSetupTasks().length > 0
  signal closeRequested
  signal pairingIssueRequested
  signal storageResetRequested
  signal operationRequested(string method, var args)
  signal errorRequested(string message)
  signal reloadRequested

  function openQuickReplyEditor(index) {
    root.quickReplyError = ""
    root.quickReplyEditing = index
    quickReplyField.text = index >= 0 ? String(root.quickReplyList[index] || "") : ""
    quickReplyField.forceActiveFocus()
  }

  function closeQuickReplyEditor() {
    root.quickReplyEditing = -2
    root.quickReplyError = ""
    quickReplyField.text = ""
  }

  function saveQuickReply() {
    if (root.quickReplyEditing < -1 || root.busy.quickReplies) return
    root.operationRequested("save_quick_reply", {
      text: quickReplyField.text, index: root.quickReplyEditing
    })
  }

  OnboardingState {
    id: onboarding
    notificationsSupported: root.setup.notificationsSupported && root.setup.ancsEnabled && !root.setup.compatibilityModeOverride
    bluezActive: root.setup.bluezActive
    configured: root.setup.configured
    backendStatus: root.connectionStatus
    pairingReady: root.setup.pairingReady
  }

  function ancsLimited() {
    return root.status.ancs_limited_controller === true || root.setup.ancsLimitedController;
  }

  function ancsVendorName() {
    return String(root.status.controller_vendor || root.setup.controllerVendor || "");
  }

  function ancsExpectedDetail() {
    var vendor = root.ancsVendorName();
    if (vendor !== "")
      return "Messages and contacts are connected. This " + vendor + " adapter does not support iPhone system notifications. Group texts will appear as separate messages from their sender.";
    return "Messages and contacts are connected. This Bluetooth adapter does not support iPhone system notifications. Group texts will appear as separate messages from their sender.";
  }

  function ancsUnavailableHint() {
    if (root.ancsLimited())
      return root.ancsExpectedDetail();
    if (root.status.bluez_unresponsive !== true)
      return onboarding.notificationHint();
    return bluetoothRestartHint();
  }

  function bluetoothRestartHint() {
    // shell.qml passes the bridge's bluetooth_restart_command: the init
    // system's command, or "" when unknown. Older bridges omit it.
    var command = root.status.bluetooth_restart_command;
    if (typeof command !== "string")
      command = "sudo systemctl restart bluetooth.service";
    return "Bluetooth is unresponsive. "
      + (command === "" ? "Try restarting the Bluetooth service" : "Try running " + command)
      + ", then wait for BlueFerry to reconnect. This briefly disconnects all Bluetooth devices.";
  }

  onVisibleChanged: if (!visible) root.notificationsExpanded = false

  color: root.theme.windowSurface
  radius: root.theme.panelRadius

  readonly property var sections: [phoneSection, notificationsSection, callsSection,
    securitySection, aboutSection]

  function jumpTo(index) {
    const view = iphoneScroll.viewport
    const last = Math.max(0, view.contentHeight - view.height)
    view.contentY = index === 0 ? 0 : Math.min(last, sections[index].y)
  }

  ColumnLayout {
    anchors.fill: parent
    anchors.margins: root.theme.scaled(10)
    spacing: root.theme.scaled(6)

    RowLayout {
      Layout.fillWidth: true
      Layout.maximumWidth: root.theme.scaled(660)
      Layout.alignment: Qt.AlignHCenter
      spacing: root.theme.scaled(4)
      FerryButton {
        ferryTheme: root.theme
        text: "‹ Messages"
        bare: true
        Accessible.name: "Back to messages"
        onClicked: root.closeRequested()
      }
      Item { Layout.fillWidth: true }
      RowLayout {
        visible: root.width >= root.theme.scaled(650)
        spacing: root.theme.scaled(2)
        Repeater {
          model: root.sections
          delegate: FerryButton {
            required property var modelData
            required property int index
            objectName: "jump_" + modelData.objectName
            ferryTheme: root.theme
            text: modelData.text
            checked: iphoneScroll.activeSection === index
            bare: !checked
            labelBold: checked
            onClicked: root.jumpTo(index)
          }
        }
      }
      FerryComboBox {
        ferryTheme: root.theme
        visible: root.width < root.theme.scaled(650)
        Accessible.name: "Settings category"
        model: root.sections.map(section => section.text)
        currentIndex: iphoneScroll.activeSection
        onActivated: index => root.jumpTo(index)
      }
    }
    ScrollView {
      id: iphoneScroll
      objectName: "settingsScroll"
      readonly property Flickable viewport: contentItem as Flickable
      readonly property int activeSection: {
        if (!viewport) return 0
        if (viewport.atYEnd && viewport.contentY > 0) return root.sections.length - 1
        for (let index = root.sections.length - 1; index > 0; index--) {
          if (viewport.contentY + 1 >= root.sections[index].y) return index
        }
        return 0
      }
      clip: true
      Layout.fillWidth: true
      Layout.fillHeight: true
      contentWidth: availableWidth

      ColumnLayout {
        width: Math.min(iphoneScroll.availableWidth, root.theme.scaled(620))
        x: Math.max(0, (iphoneScroll.availableWidth - width) / 2)
        spacing: root.theme.scaled(12)

        // A switch that needs a restart: features_view's notice.
        RowLayout {
          objectName: "restartNotice"
          Layout.fillWidth: true
          visible: root.features.restart_pending === true
          FerryLabel {
            ferryTheme: root.theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: root.theme.warning
            text: String(root.features.restart_notice || "")
          }
          FerryButton {
            objectName: "restartServiceButton"
            ferryTheme: root.theme
            text: root.busy.restart ? "Restarting…" : "Restart Service"
            enabled: !root.busy.restart
            onClicked: root.operationRequested("restart_backend", {})
          }
        }
        FerryCategoryHeading {
          id: phoneSection
          objectName: "phoneCategory"
          ferryTheme: root.theme
          text: "Phone"
          visible: false // The pinned category bar names this section.
        }
        FerryLabel {
          ferryTheme: root.theme
          Layout.fillWidth: true
          Layout.topMargin: root.theme.scaled(14)
          text: root.setup.configured
            ? root.setup.configuredPairingDevice()?.name || "Your iPhone" : "Connect an iPhone"
          font.pixelSize: root.theme.displaySize
          font.bold: true
          elide: Text.ElideRight
        }
        FerryLabel {
          ferryTheme: root.theme
          text: root.setup.configurationError || root.setup.pairingStatus
          textFormat: Text.PlainText
          wrapMode: Text.Wrap
          Layout.fillWidth: true
          visible: text !== ""
        }
        FerryLabel {
          ferryTheme: root.theme
          objectName: "hardwareCompatibilityMessage"
          text: root.setup.compatibilityIssue
          textFormat: Text.PlainText
          wrapMode: Text.Wrap
          Layout.fillWidth: true
          visible: root.setup.compatibilityLoaded && !root.setup.pairingReady
        }
        FerryLabel {
          ferryTheme: root.theme
          visible: !root.reconnect.attention && root.setup.pairingReady
          text: !root.setup.configured
            ? "Keep your iPhone unlocked with Settings → Bluetooth open. For system notifications, tap Allow when prompted."
            : onboarding.stage === "ready" ? "Messages, contacts and system notifications are connected."
            : onboarding.stage === "ready-without-ancs"
              ? (root.ancsLimited() ? root.ancsExpectedDetail()
                : "Messages and contacts are ready. Without system notifications, group texts may appear as individual conversations.")
            : onboarding.stage === "starting" ? "Waiting for the background service…"
            : root.showIphoneSetup ? "Finish the remaining permissions on your iPhone."
            : "Waiting for iPhone…"
          wrapMode: Text.Wrap
          Layout.fillWidth: true
        }
        FerryCheckBox {
          id: confirmBluetoothRestart
          ferryTheme: root.theme
          visible: !root.setup.configured && root.setup.notificationsSupported && !root.setup.bluezActive && !compatibilityMode.checked
          text: "I understand this briefly disconnects all Bluetooth devices"
        }
        FerryButton {
          ferryTheme: root.theme
          visible: !root.setup.configured && root.setup.notificationsSupported && !root.setup.bluezActive && !compatibilityMode.checked
          text: root.setup.activating ? "Activating…" : "Activate Bluetooth support"
          enabled: confirmBluetoothRestart.checked && !root.setup.activating
          onClicked: {
            root.setup.activateBluetooth();
            confirmBluetoothRestart.checked = false;
          }
        }
        FerryComboBox {
          id: adapterCombo
          ferryTheme: root.theme
          objectName: "adapterSelector"
          enabled: !root.setup.changingPhone && !root.setup.activating
          visible: !root.setup.configured && root.setup.adapters.length > 1
          Layout.fillWidth: true
          model: root.setup.adapters
          textRole: "label"
          currentIndex: root.setup.adapters.findIndex(adapter => adapter.name === root.setup.adapterName)
          onActivated: {
            var option = root.setup.adapters[currentIndex];
            if (option && option.name && option.name !== root.setup.adapterName)
              root.setup.loadCompatibility(option.name);
          }
        }
        Rectangle {
          visible: !root.setup.configured
          Layout.fillWidth: true
          color: root.theme.control
          radius: root.theme.panelRadius
          implicitHeight: steps.implicitHeight + root.theme.scaled(32)
          ColumnLayout {
            id: steps
            anchors.fill: parent
            anchors.margins: root.theme.scaled(16)
            spacing: root.theme.scaled(12)
            RowLayout {
              Layout.fillWidth: true
              FerryLabel {
                ferryTheme: root.theme
                Layout.fillWidth: true
                text: "1. Find your iPhone"
                font.bold: true
                wrapMode: Text.Wrap
              }
              FerryButton {
                ferryTheme: root.theme
                highlighted: !root.setup.scanning && !root.setup.selectedPairingDevice()
                objectName: "scanButton"
                text: root.setup.scanning ? "Cancel scan" : root.setup.selectedPairingDevice() ? "Scan again" : "Scan for iPhone"
                enabled: root.setup.compatibilityLoaded && !root.setup.changingPhone && !root.setup.activating
                onClicked: root.setup.scanning ? root.setup.cancelScan() : root.setup.loadDevices(true)
              }
            }
            FerryComboBox {
              id: pairingDeviceCombo
              ferryTheme: root.theme
              objectName: "phoneSelector"
              visible: count > 0
              Layout.fillWidth: true
              model: root.setup.pairingDevices
              textRole: "label"
              currentIndex: root.setup.selectedDeviceIndex
              onActivated: root.setup.selectedDeviceIndex = currentIndex
            }
            Rectangle {
              Layout.fillWidth: true
              implicitHeight: 1
              color: root.theme.divider
            }
            FerryLabel {
              ferryTheme: root.theme
              text: "2. Confirm the pairing code"
              font.bold: true
              Layout.fillWidth: true
              wrapMode: Text.Wrap
            }
            FerryLabel {
              ferryTheme: root.theme
              text: root.setup.selectedPairingDevice()?.paired
                ? "This phone is already paired. You can use its existing connection."
                : "Check that both devices show the same code. It can take about 15 seconds to appear."
              Layout.fillWidth: true
              wrapMode: Text.Wrap
            }
            FerryButton {
              ferryTheme: root.theme
              highlighted: enabled
              text: root.setup.pairing ? "Pairing…" : root.setup.selectedPairingDevice() && root.setup.selectedPairingDevice().paired ? "Use existing pairing" : "Pair selected iPhone"
              objectName: "pairPhoneButton"
              enabled: root.setup.canPair
              onClicked: {
                root.setup.requestPairing();
              }
            }
          }
        }
        FerryButton {
          id: pairingOptions
          objectName: "pairingOptions"
          visible: !root.setup.configured
          ferryTheme: root.theme
          checkable: true
          bare: true
          text: checked ? "⌄ Pairing options" : "› Pairing options"
        }
        FerryCheckBox {
          id: compatibilityMode
          ferryTheme: root.theme
          visible: !root.setup.configured && pairingOptions.checked
          text: "Compatibility pairing for iOS 18 or earlier"
          checked: root.setup.compatibilityLoaded && (!root.setup.notificationsSupported || root.setup.compatibilityModeOverride)
          enabled: root.setup.compatibilityLoaded && root.setup.notificationsSupported && !root.setup.pairing
          onClicked: root.setup.compatibilityModeOverride = checked
        }
        FerryCheckBox {
          id: explicitPairing
          objectName: "explicitPairingCheckBox"
          ferryTheme: root.theme
          visible: !root.setup.configured && pairingOptions.checked
          text: "Use explicit Bluetooth pairing"
          checked: root.setup.explicitPairing
          enabled: root.setup.compatibilityLoaded && !root.setup.pairing
          onClicked: root.setup.setExplicitPairing(checked)
        }
        FerryLabel {
          ferryTheme: root.theme
          visible: !root.setup.configured && pairingOptions.checked
          text: "Bluetooth controller: " + (root.setup.adapterName || "Checking…")
          color: root.theme.muted
        }
        FerryLabel {
          ferryTheme: root.theme
          visible: !root.setup.configured && compatibilityMode.checked && root.setup.pairingReady
          text: "Messages and contacts remain available. System notifications will be disabled; group texts may appear as individual conversations."
          wrapMode: Text.Wrap
          Layout.fillWidth: true
        }
        FerryButton {
          ferryTheme: root.theme
          visible: root.setup.pairingIssueReport !== ""
          text: "Report Pairing Issue"
          onClicked: root.pairingIssueRequested()
        }
        FerryLabel {
          ferryTheme: root.theme
          id: confirmation
          objectName: "pairingConfirmation"
          onVisibleChanged: {
            // Pairing can finish while the user is looking at another category.
            if (visible) Qt.callLater(() => {
              if (!confirmation.visible) return
              const view = iphoneScroll.viewport
              view.contentY = Math.max(0, Math.min(confirmation.y - root.theme.scaled(12),
                view.contentHeight - view.height))
            })
          }
          text: root.setup.pairingConfirmationPurpose === "forget" ? "Confirm unpairing" : root.setup.pairingPasskey === "" ? "Pairing confirmation" : root.setup.pairingPasskey
          font.bold: true
          font.pixelSize: root.setup.pairingPasskey === "" ? root.theme.baseFontSize : root.theme.headingSize
          horizontalAlignment: Text.AlignHCenter
          Layout.fillWidth: true
          visible: root.setup.pairingConfirmationPending
        }
        RowLayout {
          Layout.fillWidth: true
          visible: root.setup.pairingConfirmationPending
          FerryButton {
            ferryTheme: root.theme
            text: root.setup.pairingConfirmationPurpose === "forget" ? "Cancel" : "Cancel Pairing"
            Layout.fillWidth: true
            onClicked: {
              root.setup.answerConfirmation(false);
            }
          }
          FerryButton {
            ferryTheme: root.theme
            text: root.setup.pairingConfirmationPurpose === "forget" ? "Unpair" : root.setup.pairingPasskey === "" ? "Approve Pairing" : "Codes Match"
            Layout.fillWidth: true
            highlighted: true
            onClicked: {
              root.setup.answerConfirmation(true);
            }
          }
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          objectName: "iphoneSetupHeading"
          text: "Finish Setup on the iPhone"
          visible: root.showIphoneSetup
        }
        FerryLabel {
          ferryTheme: root.theme
          objectName: "iphoneSetupInstructions"
          text: onboarding.pendingIphoneSetupText()
          wrapMode: Text.Wrap
          Layout.fillWidth: true
          visible: root.showIphoneSetup
        }
        // Manual reconnect, as in the other clients: the automatic backoff
        // can wait up to ten minutes. Hint and outcome are the shared
        // reconnect_view texts the bridge adds to the status.
        RowLayout {
          objectName: "reconnectRow"
          Layout.fillWidth: true
          visible: root.setup.configured && root.reconnect.available === true
          FerryLabel {
            objectName: "reconnectHint"
            ferryTheme: root.theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: root.reconnect.attention === true ? root.theme.warning : root.theme.windowText
            text: String(root.reconnect.hint || "")
          }
          FerryButton {
            objectName: "reconnectButton"
            highlighted: root.reconnect.attention === true
            ferryTheme: root.theme
            visible: root.reconnect.offered === true && root.status.bluez_unresponsive !== true
            text: root.busy.reconnect ? "Reconnecting…" : "Reconnect"
            enabled: root.setup.configured && !root.busy.reconnect
            onClicked: root.operationRequested("reconnect_phone", {})
          }
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "Connection health"
          visible: root.setup.configured || root.setup.pairing
        }
        FerryInfoRow {
          ferryTheme: root.theme
          objectName: "messagesConnection"
          visible: root.setup.configured || root.setup.pairing
          label: "Messages"
          value: onboarding.mapConnectionRefused() ? "Connection refused"
            : !root.connectionStatus.map ? "Unavailable"
            : root.connectionStatus.mns_connected === false ? "Connected for sending. Waiting for incoming messages."
            : "Connected"
          Layout.fillWidth: true
        }
        FerryLabel {
          ferryTheme: root.theme
          visible: onboarding.mapConnectionRefused()
          text: "iPhone is refusing message connections; is it connected to another computer?"
          textFormat: Text.PlainText
          color: root.theme.warning
          wrapMode: Text.Wrap
          Layout.fillWidth: true
        }
        FerryInfoRow {
          ferryTheme: root.theme
          objectName: "contactsConnection"
          visible: root.setup.configured || root.setup.pairing
          label: "Contacts"
          value: root.connectionStatus.pbap ? "Connected" : "Unavailable"
          Layout.fillWidth: true
        }
        FerryInfoRow {
          ferryTheme: root.theme
          objectName: "notificationsConnection"
          visible: root.setup.configured || root.setup.pairing
          label: "Notifications"
          value: root.connectionStatus.ancs ? "Connected" : "Unavailable"
          Layout.fillWidth: true
        }
        FerryLabel {
          ferryTheme: root.theme
          visible: !root.showIphoneSetup && !root.reconnect.attention && root.setup.configured && onboarding.notificationsSupported && root.connectionStatus.map === true && root.connectionStatus.pbap === true && !root.connectionStatus.ancs
          text: root.ancsUnavailableHint()
          color: root.ancsLimited() ? root.theme.surfaceText : root.theme.warning
          wrapMode: Text.Wrap
          Layout.fillWidth: true
        }
        FerryLabel {
          ferryTheme: root.theme
          visible: root.setup.configured || pairingOptions.checked
          text: !root.setup.notificationsSupported ? "Bluetooth support: not required" : root.setup.bluezActive ? "Bluetooth support: active" : "Bluetooth support: restart required before pairing"
          color: root.setup.bluezActive || !root.setup.notificationsSupported ? root.theme.surfaceText : root.theme.warning
        }
        FerryCheckBox {
          objectName: "autoProfileResetCheckBox"
          ferryTheme: root.theme
          visible: root.status.profile_reset_auto !== undefined
          text: "Reset a stuck iPhone connection automatically"
          checked: root.status.profile_reset_auto === true
          enabled: root.setup.configured && !root.busy.autoProfileReset
          Accessible.description: "Briefly disconnects the iPhone when call audio stays stuck, at most every ten minutes. Reconnect still resets it on request."
          onClicked: root.operationRequested("set_auto_profile_reset", {enabled: checked})
        }
        // Opt-in Bluetooth tethering, matching the Qt client's section.
        // Until "Enable Bluetooth tethering" is ticked the daemon ignores
        // Bluetooth network links entirely, so only that box is shown.
        ColumnLayout {
          objectName: "tetherSection"
          Layout.fillWidth: true
          visible: root.tether.available === true
          spacing: root.theme.scaled(6)

          FerrySectionLabel {
            ferryTheme: root.theme
            text: "Internet sharing"
          }
          FerryCheckBox {
            objectName: "tetherEnableCheckBox"
            ferryTheme: root.theme
            Layout.fillWidth: true
            text: "Enable Bluetooth tethering"
            checked: root.tetherEnabled
            enabled: root.tetherReachable && root.busy.tether !== true
            Accessible.description: "While this is off, BlueFerry ignores Bluetooth network connections, including ones started from the network applet"
            onClicked: {
              root.operationRequested("tether_configure", {
                enabled: checked,
                autoconnect: root.tether.autoconnect === true
              });
              checked = Qt.binding(() => root.tetherEnabled);
            }
          }
          FerryLabel {
            ferryTheme: root.theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: root.tetherEnabled
              ? "Use the iPhone's Personal Hotspot over Bluetooth. Turn on Personal Hotspot on the iPhone first. BlueFerry connects only when you switch this on."
              : "Lets BlueFerry use the iPhone's Personal Hotspot over Bluetooth. While this is off, BlueFerry leaves Bluetooth network connections alone, including ones started from the network applet."
          }
          FerryCheckBox {
            objectName: "tetherSwitch"
            ferryTheme: root.theme
            Layout.fillWidth: true
            visible: root.tetherEnabled
            text: "Share iPhone Internet"
            checked: root.tether.state === "connected" || root.tether.state === "connecting"
            enabled: root.tetherReachable && !root.tetherTransitioning
            onClicked: {
              root.operationRequested(checked ? "tether_connect" : "tether_disconnect", {});
              // Follow the daemon's state, not the click, until it reports back.
              checked = Qt.binding(() => root.tether.state === "connected" || root.tether.state === "connecting");
            }
          }
          FerryCheckBox {
            objectName: "tetherAutoconnectCheckBox"
            ferryTheme: root.theme
            Layout.fillWidth: true
            visible: root.tetherEnabled
            text: "Connect automatically when the iPhone is connected"
            checked: root.tether.autoconnect === true
            enabled: root.tetherReachable && root.busy.tether !== true
            onClicked: {
              root.operationRequested("tether_configure", {
                enabled: true,
                autoconnect: checked
              });
              checked = Qt.binding(() => root.tether.autoconnect === true);
            }
          }
          FerryLabel {
            objectName: "tetherSummary"
            ferryTheme: root.theme
            Layout.fillWidth: true
            visible: root.tetherEnabled
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: String(root.tether.summary || "")
            color: root.tether.state === "failed" ? root.theme.warning : root.theme.surfaceText
          }
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "Diagnostics"
        }
        FerryLabel {
          ferryTheme: root.theme
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: "Check Bluetooth, your iPhone connection and notification access."
        }
        FerryButton {
          objectName: "runDoctorButton"
          ferryTheme: root.theme
          text: root.doctor.running === true ? "Running Diagnostics…" : "Run Diagnostics"
          enabled: root.doctor.running !== true
          onClicked: root.operationRequested("doctor", {})
        }
        // level and summary come from doctor_report.view(), shared with Qt
        // and GTK. The report is local diagnostics, shown as plain text.
        FerryLabel {
          objectName: "doctorSummary"
          ferryTheme: root.theme
          Layout.fillWidth: true
          visible: root.doctor.ran === true
          wrapMode: Text.Wrap
          font.bold: true
          color: root.doctor.level === "ok" ? root.theme.windowText : root.theme.warning
          text: String(root.doctor.summary || "")
        }
        TextEdit {
          objectName: "doctorReport"
          Layout.fillWidth: true
          visible: root.doctor.ran === true
          readOnly: true
          selectByMouse: true
          textFormat: TextEdit.PlainText
          wrapMode: TextEdit.Wrap
          color: root.theme.windowText
          selectionColor: root.theme.accent
          selectedTextColor: root.theme.highlightedText
          font.family: root.theme.fontFamily
          font.pixelSize: root.theme.captionSize
          text: String(root.doctor.text || "")
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "Contacts"
          visible: root.setup.configured
        }
        RowLayout {
          visible: root.setup.configured
          Layout.fillWidth: true
          FerryButton {
            objectName: "syncContactsButton"
            ferryTheme: root.theme
            text: root.busy.syncContacts ? "Syncing…" : "Sync Contacts"
            enabled: root.setup.configured && root.status.daemon === true && !root.busy.syncContacts
            onClicked: root.operationRequested("sync_contacts", {})
          }
          FerryLabel {
            objectName: "syncContactsNotice"
            ferryTheme: root.theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            visible: text !== ""
            text: root.contactsSyncNotice
          }
        }
        // Only daemons that report contact_photos offer the setting.
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "Contact photos"
          visible: root.status.saved_opt_ins === true && root.status.contact_photos !== undefined
        }
        FerryCheckBox {
          objectName: "contactPhotosCheckBox"
          ferryTheme: root.theme
          text: "Show contact photos from the iPhone"
          visible: root.status.saved_opt_ins === true && root.status.contact_photos !== undefined
          checked: root.status.contact_photos === true
          // While settings.json can't be read the saved choice is unknown.
          enabled: root.setup.configured && !root.busy.photos
            && root.status.contact_photos_state !== "unknown"
          Accessible.description: root.status.contact_photos_state === "unknown" ? "Unavailable while settings.json cannot be read." : "Photos are kept with your contacts and arrive with the next contact sync. Turning this off erases them."
          onClicked: {
            root.operationRequested("set_contact_photos", {
              enabled: checked
            });
          }
        }
        FerryLabel {
          objectName: "contactPhotosUnavailable"
          ferryTheme: root.theme
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          visible: root.status.saved_opt_ins === true && root.status.contact_photos_state === "unknown"
          text: "Unavailable while settings.json cannot be read."
        }
        RowLayout {
          visible: root.setup.targetSaved
          Layout.fillWidth: true
          FerryLabel {
            ferryTheme: root.theme
            Layout.fillWidth: true
            text: root.setup.configuredPairingDevice() ? root.setup.configuredPairingDevice().name : "iPhone"
            font.bold: true
          }
          FerryButton {
            ferryTheme: root.theme
            text: root.setup.forgetting ? "Removing…" : root.setup.bondStateKnown && !root.setup.targetBonded ? "Clear Saved Phone" : "Unpair"
            enabled: root.setup.configuredMac !== "" && !root.setup.changingPhone && !root.setup.activating
            onClicked: {
              root.setup.forgetPhone();
            }
          }
        }
        FerryCategoryHeading {
          id: notificationsSection
          objectName: "notificationsCategory"
          ferryTheme: root.theme
          text: "Notifications"
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "Desktop notifications"
        }
        FerryComboBox {
          id: notificationPolicyCombo
          ferryTheme: root.theme
          Layout.fillWidth: true
          model: ["All iPhone notifications", "Messages only", "None"]
          currentIndex: root.status.notification_policy === "all" ? 0 : root.status.notification_policy === "none" ? 2 : 1
          enabled: root.setup.configured && !root.busy.notifications
          onActivated: {
            var values = ["all", "messages", "none"];
            root.operationRequested("set_notification_policy", {
              policy: values[currentIndex]
            });
          }
        }
        FerryCheckBox {
          ferryTheme: root.theme
          text: "Only notify for contacts"
          checked: root.status.contacts_only_notifications
          enabled: root.setup.configured && root.status.notification_policy !== "none" && !root.busy.contactsOnly
          Accessible.description: "Unknown senders remain available in message history"
          onClicked: {
            root.operationRequested("set_contacts_only_notifications", {
              enabled: checked
            });
          }
        }
        // Muted apps: no desktop popup, nothing changes on the iPhone. The
        // wording and rows come from the bridge (notification_apps_view); a
        // toggle names the row by index and app ID, and the bridge rereads
        // the list before it writes.
        FerrySectionLabel {
          objectName: "notificationAppsLabel"
          ferryTheme: root.theme
          visible: root.notificationAppsShown
          text: String(root.notificationApps.label || "")
        }
        FerryLabel {
          objectName: "notificationAppsDescription"
          ferryTheme: root.theme
          visible: root.notificationAppsShown && text !== ""
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          text: String(root.notificationApps.description || "")
        }
        Repeater {
          objectName: "notificationAppRows"
          model: root.notificationAppRows
          delegate: RowLayout {
            id: appRow
            required property var modelData
            required property int index
            readonly property var row: appRow.modelData || ({})
            Layout.fillWidth: true
            spacing: root.theme.scaled(6)
            ColumnLayout {
              Layout.fillWidth: true
              spacing: 0
              FerryLabel {
                objectName: "notificationAppName" + appRow.index
                ferryTheme: root.theme
                Layout.fillWidth: true
                elide: Text.ElideRight
                textFormat: Text.PlainText
                color: appRow.row.muted === true ? root.theme.muted : root.theme.windowText
                text: String(appRow.row.name || "")
              }
              FerryLabel {
                objectName: "notificationAppSubtitle" + appRow.index
                ferryTheme: root.theme
                Layout.fillWidth: true
                visible: text !== ""
                elide: Text.ElideRight
                textFormat: Text.PlainText
                color: root.theme.muted
                font.pixelSize: root.theme.captionSize
                text: String(appRow.row.subtitle || "")
              }
            }
            FerryButton {
              objectName: "notificationAppToggle" + appRow.index
              ferryTheme: root.theme
              text: String(appRow.row.toggle_label || "")
              enabled: root.setup.configured && appRow.row.enabled === true
                && root.busy.notificationApps !== true
              Accessible.name: text + ": " + String(appRow.row.name || "")
              onClicked: root.operationRequested("toggle_notification_app", {
                index: appRow.index, app_id: String(appRow.row.app_id || "")
              })
            }
          }
        }
        FerryLabel {
          objectName: "notificationAppsHint"
          ferryTheme: root.theme
          visible: root.notificationAppsShown && text !== ""
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          color: root.theme.muted
          text: String(root.notificationApps.hint || "")
        }
        FerryLabel {
          objectName: "notificationAppsError"
          ferryTheme: root.theme
          visible: root.notificationAppsShown && text !== ""
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          color: root.theme.warning
          text: String(root.notificationApps.error || "")
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "Content and actions"
        }
        // Why the switches below fall back to their local.env variables. Only
        // while the service is away: an older daemon without GetFeatures is
        // explained by each row's note, as in the Qt and GTK clients.
        FerryLabel {
          objectName: "featuresError"
          ferryTheme: root.theme
          Layout.fillWidth: true
          visible: text !== "" && root.status.daemon !== true
          wrapMode: Text.Wrap
          color: root.theme.warning
          text: root.features.error ? "Could not read the service's switches: " + String(root.features.error) : ""
        }
        FerryFeatureSwitch {
          ferryTheme: root.theme
          features: root.features
          pending: root.featurePending
          allowed: root.featuresAllowed
          feature: "show_notification_content"
          text: "Show message content in popups"
          description: "Off: popups name the sender only."
          onToggledTo: (feature, enabled) => root.operationRequested("set_feature", {name: feature, enabled: enabled})
        }
        // Opt-in; only daemons that report the preference support it.
        FerryCheckBox {
          objectName: "ancsActionsCheckBox"
          ferryTheme: root.theme
          visible: root.status.ancs_actions_preference !== undefined
          text: "Show iPhone action buttons (Accept, Decline, Clear…)"
          checked: root.status.ancs_actions_preference === true
          // A saved "on" can always be switched off; switching on needs All
          // iPhone Notifications with content shown.
          enabled: root.setup.configured && !root.busy.ancsActions && (checked || (root.status.notification_policy === "all" && root.status.notification_content_shown !== false))
          Accessible.description: root.status.notification_content_shown === false ? "Unavailable while notification content is hidden." : "Clicking a button runs that action on the iPhone, for example answering or declining a call. Applies to All iPhone notifications."
          onClicked: {
            root.operationRequested("set_ancs_notification_actions", {
              enabled: checked
            });
          }
        }
        // Opt-in; only daemons that report mirror_iphone_removals support it.
        FerryCheckBox {
          objectName: "mirrorRemovalsCheckBox"
          ferryTheme: root.theme
          visible: typeof root.status.mirror_iphone_removals === "boolean"
          text: "Sync notifications with iPhone"
          checked: root.status.mirror_iphone_removals === true
          enabled: root.setup.configured && !root.busy.mirrorRemovals
          Accessible.description: mirrorRemovalsNote.text
          onClicked: root.operationRequested("set_mirror_notification_removals", {enabled: checked})
        }
        FerryLabel {
          id: mirrorRemovalsNote
          ferryTheme: root.theme
          visible: typeof root.status.mirror_iphone_removals === "boolean"
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: "A notification removed or dismissed on the iPhone also closes its popup here. Applies to All iPhone notifications."
        }
        FerryFeatureSwitch {
          ferryTheme: root.theme
          features: root.features
          pending: root.featurePending
          allowed: root.featuresAllowed
          feature: "mark_read_on_dismiss"
          text: "Mark read when a popup is dismissed"
          onToggledTo: (feature, enabled) => root.operationRequested("set_feature", {name: feature, enabled: enabled})
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "History"
        }
        FerryFeatureSwitch {
          ferryTheme: root.theme
          features: root.features
          pending: root.featurePending
          allowed: root.featuresAllowed
          feature: "notification_history"
          text: "Keep recent iPhone notifications"
          description: "Lists other apps' notifications under Recent notifications below (memory only)."
          onToggledTo: (feature, enabled) => root.operationRequested("set_feature", {name: feature, enabled: enabled})
        }
        // Switches a newer service reports that this shell has no wording for.
        Repeater {
          objectName: "otherFeatureSwitches"
          model: root.features.switches && root.features.switches.length !== undefined
            ? Array.prototype.slice.call(root.features.switches) : []
          delegate: FerryFeatureSwitch {
            required property var modelData
            readonly property var row: modelData || ({})
            ferryTheme: root.theme
            features: root.features
            pending: root.featurePending
            allowed: root.featuresAllowed
            feature: String(row.name || "")
            visible: root.knownFeatures.indexOf(feature) < 0
            onToggledTo: (feature, enabled) => root.operationRequested("set_feature", {name: feature, enabled: enabled})
          }
        }
        // Private: read only while shown, forgotten when hidden (the page
        // collapses it whenever it is hidden), as in the other clients.
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "Recent notifications"
        }
        FerryButton {
          objectName: "notificationListButton"
          ferryTheme: root.theme
          text: root.notificationsExpanded ? "Hide Recent Notifications" : "Show Recent Notifications"
          enabled: root.setup.configured
          onClicked: root.notificationsExpanded = !root.notificationsExpanded
        }
        QuickshellNotificationList {
          objectName: "notificationList"
          ferryTheme: root.theme
          Layout.fillWidth: true
          visible: root.notificationsExpanded
          view: root.notificationList
          pinBusy: root.busy.pin === true
          pinError: root.notificationPinError
          onPinRequested: (key, pinned) => root.operationRequested("set_notification_pinned", {key: key, pinned: pinned})
        }
        FerryCategoryHeading {
          id: callsSection
          objectName: "callsCategory"
          ferryTheme: root.theme
          text: "Calls & Audio"
        }
        // Shown only when the status carries calls_enabled, as in the Qt client.
        FerrySectionLabel {
          ferryTheme: root.theme
          visible: root.status.calls_enabled !== undefined
          text: "Phone calls"
        }
        FerryCheckBox {
          objectName: "callsEnabledCheckBox"
          ferryTheme: root.theme
          visible: root.status.calls_enabled !== undefined
          text: "Enable phone calls through this computer"
          checked: root.status.calls_enabled === true
          enabled: root.setup.configured && !root.busy.calls
          Accessible.description: "Experimental. Needs oFono and extra setup."
          onClicked: {
            root.operationRequested("set_calls_enabled", {
              enabled: checked
            });
          }
        }
        FerryLabel {
          ferryTheme: root.theme
          visible: root.status.calls_enabled !== undefined
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: "Experimental. While this is on, the iPhone's hands-free link stays connected to this computer, so calls can ring and be answered here and their audio plays here. Music stays on the iPhone. Working calls also need oFono set as the hands-free backend and BlueZ's own HFP plugin disabled; see \"Phone calls\" in the BlueFerry documentation. Make emergency calls on the iPhone itself."
        }
        // Speaker and microphone for calls; only while calls are on and the
        // daemon reports the saved choices. Rows and wording come from the
        // bridge (call_audio_view); the panel has no running-call view.
        FerrySectionLabel {
          ferryTheme: root.theme
          visible: root.callAudioShown
          text: "Call speaker and microphone"
        }
        Repeater {
          model: root.callAudioShown ? (root.callAudio.rows || []) : []
          delegate: ColumnLayout {
            id: callAudioRow
            required property var modelData
            Layout.fillWidth: true
            spacing: root.theme.scaled(4)
            FerryLabel {
              ferryTheme: root.theme
              text: callAudioRow.modelData.label || ""
              textFormat: Text.PlainText
            }
            FerryComboBox {
              id: callAudioCombo
              objectName: "callAudioCombo_" + (callAudioRow.modelData.direction || "")
              ferryTheme: root.theme
              Layout.fillWidth: true
              model: callAudioRow.modelData.options || []
              textRole: "label"
              currentIndex: callAudioRow.modelData.index ?? 0
              enabled: root.setup.configured && !root.busy.callAudio
              Accessible.name: callAudioRow.modelData.label || ""
              onActivated: index => {
                const choice = (callAudioRow.modelData.options || [])[index]
                if (choice)
                  root.operationRequested("set_call_audio_device", {
                    direction: callAudioRow.modelData.direction, name: choice.value
                  });
                callAudioCombo.currentIndex = Qt.binding(function() {
                  return callAudioRow.modelData.index ?? 0
                });
              }
            }
          }
        }
        FerryLabel {
          objectName: "callAudioHint"
          ferryTheme: root.theme
          visible: root.callAudioShown
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          text: root.callAudio.hint || ""
        }
        // Replies offered when declining a call; only while calls are on and
        // the daemon reports them. The wording and the checks come from the
        // bridge (quick_reply_view); declining itself needs a call view,
        // which the panel does not have.
        FerrySectionLabel {
          objectName: "quickRepliesLabel"
          ferryTheme: root.theme
          visible: root.quickRepliesShown
          text: root.quickReplies.label || ""
        }
        FerryLabel {
          objectName: "quickRepliesHint"
          ferryTheme: root.theme
          visible: root.quickRepliesShown
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          text: root.quickReplies.hint || ""
        }
        FerryLabel {
          objectName: "quickRepliesEmpty"
          ferryTheme: root.theme
          visible: root.quickRepliesShown && root.quickReplyList.length === 0
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          color: root.theme.muted
          text: root.quickReplies.empty || ""
        }
        Repeater {
          model: root.quickReplyList
          delegate: RowLayout {
            id: quickReplyRow
            required property var modelData
            required property int index
            Layout.fillWidth: true
            spacing: root.theme.scaled(6)
            FerryLabel {
              ferryTheme: root.theme
              Layout.fillWidth: true
              text: String(quickReplyRow.modelData)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              font.bold: root.quickReplyEditing === quickReplyRow.index
            }
            FerryButton {
              objectName: "quickReplyEdit_" + quickReplyRow.index
              ferryTheme: root.theme
              text: "Edit"
              enabled: root.setup.configured && !root.busy.quickReplies
              Accessible.name: "Edit reply: " + String(quickReplyRow.modelData)
              onClicked: root.openQuickReplyEditor(quickReplyRow.index)
            }
            FerryButton {
              objectName: "quickReplyRemove_" + quickReplyRow.index
              ferryTheme: root.theme
              text: "Remove"
              enabled: root.setup.configured && !root.busy.quickReplies
              Accessible.name: "Remove reply: " + String(quickReplyRow.modelData)
              onClicked: root.operationRequested("remove_quick_reply", {index: quickReplyRow.index})
            }
          }
        }
        RowLayout {
          objectName: "quickReplyEditor"
          Layout.fillWidth: true
          visible: root.quickRepliesShown && root.quickReplyEditing >= -1
          spacing: root.theme.scaled(6)
          FerryTextField {
            id: quickReplyField
            objectName: "quickReplyField"
            ferryTheme: root.theme
            Layout.fillWidth: true
            // The presenter's limit (quick_reply_view.MAX_REPLY_CHARS) from
            // the bridge; until it is known, TextInput's own default.
            maximumLength: root.quickReplies.max_chars > 0 ? root.quickReplies.max_chars : 32767
            placeholderText: root.quickReplyEditing === -1 ? (root.quickReplies.add_label || "") : ""
            Accessible.name: root.quickReplies.label || ""
            enabled: !root.busy.quickReplies
            onTextEdited: root.quickReplyError = ""
            onAccepted: root.saveQuickReply()
          }
          FerryButton {
            objectName: "quickReplySave"
            ferryTheme: root.theme
            text: "Save"
            highlighted: true
            enabled: root.setup.configured && !root.busy.quickReplies
            onClicked: root.saveQuickReply()
          }
          FerryButton {
            objectName: "quickReplyCancel"
            ferryTheme: root.theme
            text: "Cancel"
            enabled: !root.busy.quickReplies
            onClicked: root.closeQuickReplyEditor()
          }
        }
        FerryLabel {
          objectName: "quickReplyError"
          ferryTheme: root.theme
          visible: root.quickRepliesShown && root.quickReplyEditing >= -1 && root.quickReplyError !== ""
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          textFormat: Text.PlainText
          color: root.theme.warning
          text: root.quickReplyError
        }
        FerryButton {
          objectName: "quickReplyAdd"
          ferryTheme: root.theme
          visible: root.quickRepliesShown && root.quickReplyEditing < -1
            && root.quickReplies.can_add === true
          text: root.quickReplies.add_label || ""
          enabled: root.setup.configured && !root.busy.quickReplies
          onClicked: root.openQuickReplyEditor(-1)
        }
        // Only daemons that report the call-history keys support the settings.
        FerrySectionLabel {
          ferryTheme: root.theme
          visible: root.status.call_history_enabled !== undefined
          text: "Call history"
        }
        FerryCheckBox {
          objectName: "callHistoryCheckBox"
          ferryTheme: root.theme
          visible: root.status.call_history_enabled !== undefined
          text: "Keep the iPhone's recent calls"
          checked: root.status.call_history_enabled === true
          enabled: root.setup.configured && !root.busy.callHistory
          Accessible.description: callHistoryNote.text
          onClicked: {
            root.operationRequested("set_call_history", {
              enabled: checked,
              missed_call_notifications: missedCallPopupsCheckBox.checked
            });
          }
        }
        FerryCheckBox {
          id: missedCallPopupsCheckBox
          objectName: "missedCallPopupsCheckBox"
          ferryTheme: root.theme
          visible: root.status.call_history_enabled !== undefined
          text: "Notify me about missed calls"
          checked: root.status.missed_call_notifications !== false
          // Only offered while call history is on, as in the Qt client.
          enabled: root.setup.configured && !root.busy.callHistory
            && root.status.call_history_enabled === true
          onClicked: {
            root.operationRequested("set_call_history", {
              enabled: true,
              missed_call_notifications: checked
            });
          }
        }
        FerryLabel {
          id: callHistoryNote
          objectName: "callHistoryNote"
          ferryTheme: root.theme
          visible: root.status.call_history_enabled !== undefined
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: "Keeps the iPhone's recent calls (who called and when) under your local storage setting and can notify you about missed calls. It uses the iPhone's Sync Contacts permission and never places, answers, or listens to calls. Turning it off erases the retained calls."
        }
        // BackendStatus always fills phone_battery_warning; only daemons
        // that offer the warning report its threshold.
        FerrySectionLabel {
          ferryTheme: root.theme
          visible: root.status.phone_battery_warning_percent !== undefined
          text: "Battery"
        }
        FerryCheckBox {
          objectName: "phoneBatteryWarningCheckBox"
          ferryTheme: root.theme
          visible: root.status.phone_battery_warning_percent !== undefined
          text: "Warn when the iPhone's battery runs low"
          checked: root.status.phone_battery_warning === true
          enabled: root.setup.configured && !root.busy.batteryWarning
          Accessible.description: batteryWarningNote.text
          onClicked: root.operationRequested("set_phone_battery_warning", {enabled: checked})
        }
        FerryLabel {
          id: batteryWarningNote
          objectName: "phoneBatteryWarningNote"
          ferryTheme: root.theme
          visible: root.status.phone_battery_warning_percent !== undefined
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: "One desktop notification per discharge, at " + (Number(root.status.phone_battery_warning_percent) || 20) + " % or less."
        }
        // A feature switch; its wording comes from the bridge (usb_charging_view).
        FerryFeatureSwitch {
          ferryTheme: root.theme
          features: root.features
          pending: root.featurePending
          allowed: root.featuresAllowed
          feature: "usb_charging_state"
          text: root.status.usb_charging_view ? String(root.status.usb_charging_view.title || "") : ""
          description: root.status.usb_charging_view ? String(root.status.usb_charging_view.description || "") : ""
          onToggledTo: (feature, enabled) => root.operationRequested("set_feature", {name: feature, enabled: enabled})
        }
        // Only daemons that report the audio-route keys can switch the sound.
        // An action, not a saved preference: it follows the reported route.
        FerrySectionLabel {
          ferryTheme: root.theme
          visible: root.status.phone_audio_route !== undefined
          text: "iPhone sound"
        }
        FerryCheckBox {
          objectName: "phoneAudioCheckBox"
          ferryTheme: root.theme
          readonly property var view: root.status.phone_audio_view || ({})
          visible: root.status.phone_audio_route !== undefined
          text: "Play the iPhone's sound on this computer"
          checked: root.status.phone_audio_route === "pc"
          enabled: root.setup.configured && !root.busy.phoneAudio && view.available === true
          // The hint and, while a stream is open, the A/V sync line.
          Accessible.description: [phoneAudioHint.text, phoneAudioSync.text]
              .filter(line => line !== "").join(" ")
          onClicked: root.operationRequested("set_phone_audio_route", {route: checked ? "pc" : "phone"})
        }
        FerryLabel {
          id: phoneAudioHint
          objectName: "phoneAudioHint"
          ferryTheme: root.theme
          visible: root.status.phone_audio_route !== undefined && text !== ""
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: (root.status.phone_audio_view || {}).hint || ""
        }
        // A/V sync of the open stream; empty while none is open.
        FerryLabel {
          id: phoneAudioSync
          objectName: "phoneAudioSync"
          ferryTheme: root.theme
          visible: root.status.phone_audio_route !== undefined && text !== ""
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: (root.status.phone_audio_view || {}).sync || ""
        }

        // Only daemons that report the media-control keys support the settings.
        FerrySectionLabel {
          ferryTheme: root.theme
          visible: root.status.media_control_enabled !== undefined
          text: "Media control"
        }
        FerryCheckBox {
          objectName: "mediaControlCheckBox"
          ferryTheme: root.theme
          visible: root.status.media_control_enabled !== undefined
          text: "Show and control what the iPhone is playing"
          checked: root.status.media_control_enabled === true
          enabled: root.setup.configured && !root.busy.mediaControl
          Accessible.description: "Uses the Bluetooth LE link that also carries notifications."
          onClicked: root.operationRequested("set_media_control", {enabled: checked})
        }
        FerryCheckBox {
          objectName: "mprisPlayerCheckBox"
          ferryTheme: root.theme
          visible: root.status.media_mpris_enabled !== undefined
          text: "Also show it in the desktop media controls (MPRIS)"
          checked: root.status.media_mpris_enabled === true
          // The player needs media control, as in the Qt client.
          enabled: root.setup.configured && !root.busy.mprisPlayer
            && !root.busy.mediaControl && root.status.media_control_enabled === true
          Accessible.description: mprisPlayerWarning.text
          onClicked: root.operationRequested("set_mpris_player", {enabled: checked})
        }
        FerryLabel {
          id: mprisPlayerWarning
          objectName: "mprisPlayerWarning"
          ferryTheme: root.theme
          visible: root.status.media_mpris_enabled !== undefined
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: "Like any desktop music player, every application in your session can then read the title, artist and album."
        }
        FerryCategoryHeading {
          id: securitySection
          objectName: "securityCategory"
          ferryTheme: root.theme
          text: "Security"
        }
        // Only daemons that report otp_autocopy offer the setting.
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "One-time codes"
          visible: root.status.saved_opt_ins === true && root.status.otp_autocopy !== undefined
        }
        FerryCheckBox {
          objectName: "otpAutocopyCheckBox"
          ferryTheme: root.theme
          text: "Copy one-time codes to the clipboard"
          visible: root.status.saved_opt_ins === true && root.status.otp_autocopy !== undefined
          checked: root.status.otp_autocopy === true
          enabled: root.setup.configured && !root.busy.otp
          Accessible.description: "Only new messages from senders not in your contacts, never group chats. Turning this off clears a copied code still on the clipboard."
          onClicked: {
            root.operationRequested("set_otp_autocopy", {
              enabled: checked
            });
          }
        }
        // Only daemons that report the away-lock keys support the setting.
        FerrySectionLabel {
          ferryTheme: root.theme
          visible: root.status.proximity_lock !== undefined
          text: "Away lock"
        }
        FerryCheckBox {
          objectName: "proximityLockCheckBox"
          ferryTheme: root.theme
          visible: root.status.proximity_lock !== undefined
          text: "Lock the desktop when my iPhone goes away"
          checked: root.status.proximity_lock_enabled === true
          enabled: root.setup.configured && !root.busy.proximityLock
          Accessible.description: "A convenience, not a security feature. BlueFerry never unlocks the desktop."
          onClicked: {
            // The checkbox only opts in or out; the saved grace period is kept.
            root.operationRequested("set_proximity_lock", {
              enabled: checked,
              grace_seconds: root.status.proximity_lock_grace_sec || 60
            });
          }
        }
        FerryLabel {
          ferryTheme: root.theme
          visible: root.status.proximity_lock !== undefined
          Layout.fillWidth: true
          wrapMode: Text.Wrap
          text: "Locks after " + (root.status.proximity_lock_grace_sec || 60) + " seconds away. A convenience, not a security feature: Bluetooth presence can be spoofed, and BlueFerry never unlocks the desktop."
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "Local data"
        }
        FerryComboBox {
          id: storagePolicyCombo
          objectName: "storagePolicySelector"
          ferryTheme: root.theme
          Layout.fillWidth: true
          model: ["Encrypted with desktop keyring", "Unencrypted local data", "Do not retain local data"]
          currentIndex: root.status.storage_policy === "plaintext" ? 1 : root.status.storage_policy === "none" ? 2 : 0
          enabled: root.setup.configured && !root.busy.storage
          onActivated: {
            var values = ["encrypted", "plaintext", "none"];
            if (values[currentIndex] !== root.status.storage_policy && !confirmStorageChange.checked) {
              currentIndex = Qt.binding(() => root.status.storage_policy === "plaintext" ? 1 : root.status.storage_policy === "none" ? 2 : 0);
              root.errorRequested("Confirm clearing local messages and contacts first");
              root.reloadRequested();
              return;
            }
            root.operationRequested("set_storage_policy", {
              policy: values[currentIndex]
            });
            confirmStorageChange.checked = false;
          }
        }
        FerryCheckBox {
          id: confirmStorageChange
          ferryTheme: root.theme
          text: "I understand that changing storage mode clears local messages and contacts"
        }
        // The way out when the saved data can't be opened. Like the other
        // clients, only while the daemon offers it; older daemons don't.
        FerryLabel {
          objectName: "storageResetDetail"
          ferryTheme: root.theme
          Layout.fillWidth: true
          visible: root.status.storage_reset === true && text !== ""
          wrapMode: Text.Wrap
          color: root.theme.warning
          text: String(root.status.storage_detail || "")
        }
        RowLayout {
          Layout.fillWidth: true
          FerryButton {
            objectName: "storageResetButton"
            ferryTheme: root.theme
            visible: root.status.storage_reset === true
            text: root.busy.storageReset ? "Resetting…" : "Reset Local Storage…"
            enabled: root.status.daemon === true && !root.busy.storage
            onClicked: root.storageResetRequested()
          }
          FerryLabel {
            objectName: "storageResetNotice"
            ferryTheme: root.theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            visible: text !== ""
            text: root.storageResetNotice
          }
        }
        FerryCategoryHeading {
          id: aboutSection
          objectName: "aboutCategory"
          ferryTheme: root.theme
          text: "About"
        }
        FerrySectionLabel {
          ferryTheme: root.theme
          text: "BlueFerry"
        }
        FerryInfoRow {
          objectName: "serviceState"
          ferryTheme: root.theme
          label: "Background service"
          value: root.status.daemon === true ? "Running" : "Unavailable"
          Layout.fillWidth: true
        }
        FerryInfoRow {
          ferryTheme: root.theme
          visible: root.status.daemon === true && typeof root.status.backend_release === "string"
          label: "Service version"
          value: String(root.status.backend_release || "")
          Layout.fillWidth: true
        }
        FerryButton {
          objectName: "aboutRestartButton"
          ferryTheme: root.theme
          text: root.busy.restart ? "Restarting…" : "Restart Service"
          enabled: !root.busy.restart
          onClicked: root.operationRequested("restart_backend", {})
        }
      }
    }

  }
}
