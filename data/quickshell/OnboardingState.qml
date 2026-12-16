import QtQuick

QtObject {
  required property bool notificationsSupported
  required property bool bluezActive
  required property bool configured
  required property var backendStatus
  property bool pairingReady: true

  readonly property string stage: {
    if (!pairingReady) return "incompatible"
    if (notificationsSupported && !bluezActive) return "activate-bluetooth"
    if (!configured) return "select-device"
    if (backendStatus.map && backendStatus.pbap) {
      if (pendingIphoneSetupTasks().length > 0) return "iphone-settings"
      return notificationsSupported ? "ready" : "ready-without-ancs"
    }
    return backendStatus.daemon ? "iphone-settings" : "starting"
  }

  function mapConnectionRefused() {
    return backendStatus.map_connection_refused === true
  }

  function leBondSuspect() {
    return backendStatus.le_bond_suspect === true
  }

  function pendingIphoneSetupTasks() {
    var verified = backendStatus.verified_iphone_setup || []
    var tasks = []
    if (verified.indexOf("message-notifications") < 0)
      tasks.push("Enable Show Message Notifications")
    if (verified.indexOf("contacts") < 0)
      tasks.push("Enable Sync Contacts")
    if (notificationsSupported && verified.indexOf("notification-access") < 0)
      tasks.push("Allow Notification Access when prompted")
    return tasks
  }

  function pendingIphoneSetupText() {
    const tasks = pendingIphoneSetupTasks()
    if (!tasks.length) return ""
    let text = "On your iPhone, open Settings → Bluetooth and tap ⓘ next to this computer."
      + "\n• " + tasks.join("\n• ")
    const verified = backendStatus.verified_iphone_setup || []
    if (notificationsSupported && verified.indexOf("notification-access") < 0)
      text += "\n\nAfter allowing notifications, reopen this computer in the Bluetooth list if a switch is missing. Notification access keeps group texts together."
    return text
  }
}
