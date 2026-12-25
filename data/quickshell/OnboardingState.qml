import QtQuick

QtObject {
  required property bool notificationsSupported
  required property bool bluezActive
  required property bool configured
  required property var backendStatus
  property bool pairingReady: true
  property bool ancsLimitedController: false

  readonly property string stage: {
    if (!pairingReady) return "incompatible"
    if (notificationsSupported && !bluezActive) return "activate-bluetooth"
    if (!configured) return "select-device"
    if (backendStatus.map && backendStatus.pbap) {
      if (pendingIphoneSetupTasks().length > 0) return "iphone-settings"
      if (notificationsSupported && !backendStatus.ancs) {
        if (ancsLimited()
            && (backendStatus.verified_iphone_setup || []).indexOf("notification-access") < 0)
          return "ready-without-ancs"
        return "reconnecting-notifications"
      }
      return notificationsSupported ? "ready" : "ready-without-ancs"
    }
    return backendStatus.daemon ? "iphone-settings" : "starting"
  }

  function ancsLimited() {
    return ancsLimitedController || backendStatus.ancs_limited_controller === true
  }

  function mapConnectionRefused() {
    return backendStatus.map_connection_refused === true
  }

  function leBondSuspect() {
    return backendStatus.le_bond_suspect === true
  }

  function bluetoothRestartHint() {
    // shell.qml passes the bridge's bluetooth_restart_command: the init
    // system's command, or "" when unknown. Older bridges omit it.
    var command = backendStatus.bluetooth_restart_command;
    if (typeof command !== "string")
      command = "sudo systemctl restart bluetooth.service";
    return "Bluetooth is unresponsive. "
      + (command === "" ? "Try restarting the Bluetooth service" : "Try running " + command)
      + ", then wait for BlueFerry to reconnect. This briefly disconnects all Bluetooth devices.";
  }

  function notificationHint() {
    if (backendStatus.bluez_unresponsive === true)
      return bluetoothRestartHint()
    if (leBondSuspect())
      return "The Bluetooth LE connection keeps dropping. Run blueferry doctor to check the pairing."
    if (backendStatus.ancs_subscribed && !backendStatus.ancs_authorized) {
      if ((backendStatus.verified_iphone_setup || []).indexOf("notification-access") >= 0)
        return "Notification access was working before. Check Share System Notifications in this computer’s Bluetooth settings on the iPhone."
      return "Waiting for notification access. Keep the iPhone unlocked in Settings and tap Allow when prompted. If you declined, enable Share System Notifications for this computer."
    }
    if ((backendStatus.verified_iphone_setup || []).indexOf("notification-access") >= 0)
      return "Reconnecting iPhone notifications…"
    if (backendStatus.le)
      return "Waiting for the iPhone notification service. Keep the iPhone unlocked in Settings until the prompt appears."
    return "Waiting for Bluetooth LE. Keep the iPhone nearby and unlocked in Settings until the notification prompt appears."
  }

  function needsNotificationSetup() {
    return notificationsSupported && !backendStatus.ancs
        && !ancsLimited()
        && (backendStatus.verified_iphone_setup || []).indexOf("notification-access") < 0
  }

  function pendingIphoneSetupTasks() {
    const verified = backendStatus.verified_iphone_setup || []
    const failures = backendStatus.obex_open_failures || {}
    const tasks = []
    if (backendStatus.map && backendStatus.mns_connected === false)
      tasks.push("Waiting for incoming messages to connect. Check Show Message Notifications. If this persists, run blueferry doctor.")
    else if (!backendStatus.map && !mapConnectionRefused()
        && (failures.map === "forbidden" || verified.indexOf("message-notifications") < 0))
      tasks.push("Check Show Message Notifications")
    if (!backendStatus.pbap
        && (failures.pbap === "forbidden" || verified.indexOf("contacts") < 0))
      tasks.push("Check Sync Contacts")
    if (needsNotificationSetup())
      tasks.push(notificationHint())
    return tasks
  }

  function pendingIphoneSetupText() {
    const tasks = pendingIphoneSetupTasks()
    if (!tasks.length) return ""
    if (tasks.length === 1 && needsNotificationSetup()) return tasks[0]
    return "On your iPhone, open Settings → Bluetooth and tap ⓘ next to this computer."
      + "\n• " + tasks.join("\n• ")
      + "\n\nIf a switch is missing, reopen the entry. Check both entries if listed twice."
  }
}
