import QtQuick
import org.kde.kirigami as Kirigami

Kirigami.InlineMessage {
    id: root

    required property string stage
    required property var compatibility
    required property var status
    property string storagePolicy: ""
    property string storageState: ""
    // Supplied by the controller for the host's init system; empty if unknown.
    property string bluetoothRestartCommand: "sudo systemctl restart bluetooth.service"

    visible: true
    text: htmlEscape(titleForStage()) + "\n"
        + htmlEscape(detailForStage(storagePolicy, storageState))
    type: stage === "ready" || stage === "ready-without-ancs"
        ? Kirigami.MessageType.Positive
        : stage === "incompatible" ? Kirigami.MessageType.Error
        : Kirigami.MessageType.Information

    function htmlEscape(value) {
        return String(value || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
    }

    function needsNotificationSetup() {
        return compatibility.notifications_supported && !status.ancs
            && !ancsLimitedController()
            && (status.verified_iphone_setup || []).indexOf("notification-access") < 0
    }

    function pendingTasks(storagePolicy, storageState) {
        const verified = status.verified_iphone_setup || []
        const failures = status.obex_open_failures || {}
        const tasks = []
        if (status.map && status.mns_connected === false)
            tasks.push(qsTr("Waiting for incoming messages to connect. Check Show Message Notifications. If this persists, run blueferry doctor."))
        else if (!status.map && !status.map_connection_refused
                && (failures.map === "forbidden" || verified.indexOf("message-notifications") < 0))
            tasks.push(qsTr("Check Show Message Notifications"))
        if (!status.pbap
                && (failures.pbap === "forbidden" || verified.indexOf("contacts") < 0)) {
            if (failures.pbap === "forbidden")
                tasks.push(qsTr("Check Sync Contacts"))
            else if (storagePolicy === "encrypted" && storageState !== "ready")
                tasks.push(qsTr("Unlock Local Data, then sync contacts again"))
            else if (storagePolicy === "none")
                tasks.push(qsTr("Choose a Local Data storage option to sync contacts"))
            else
                tasks.push(qsTr("Check Sync Contacts"))
        }
        if (needsNotificationSetup())
            tasks.push(ancsUnavailableHint())
        return tasks
    }

    function pendingTasksText(storagePolicy, storageState) {
        const tasks = pendingTasks(storagePolicy, storageState)
        if (!tasks.length) return qsTr("Waiting for the phone to reconnect.")
        if (tasks.length === 1 && needsNotificationSetup())
            return tasks[0]
        return qsTr("On your iPhone, open Settings → Bluetooth and tap ⓘ next to this computer.")
            + "\n• " + tasks.join("\n• ")
            + "\n\n" + qsTr("If a switch is missing, reopen the entry. Check both entries if listed twice.")
    }

    function titleForStage() {
        if (stage === "iphone-settings" && !pendingTasks(storagePolicy, storageState).length)
            return qsTr("Waiting for iPhone")
        const titles = {
            "checking": qsTr("Checking Bluetooth Support"),
            "incompatible": qsTr("Incompatible Bluetooth Adapter"),
            "le-disabled": qsTr("Bluetooth LE Is Switched Off"),
            "activate-bluetooth": qsTr("Activate Bluetooth Support"),
            "select-device": qsTr("Pair an iPhone"),
            "starting": qsTr("Starting the Background Service"),
            "iphone-settings": qsTr("Finish Setup on the iPhone"),
            "reconnecting-notifications": qsTr("Messages and Contacts Are Connected"),
            "ready": qsTr("BlueFerry Is Connected"),
            "ready-without-ancs": qsTr("Messages Are Connected")
        }
        return titles[stage] || qsTr("Set Up BlueFerry")
    }

    function detailForStage(storagePolicy, storageState) {
        const details = {
            "checking": qsTr("Inspecting the selected Bluetooth controller without changing it."),
            "incompatible": compatibility.issue || "",
            "le-disabled": compatibility.issue || "",
            "activate-bluetooth": qsTr("The packaged BlueZ bearer support needs one authorized Bluetooth restart."),
            "select-device": qsTr("Keep your iPhone unlocked with Settings → Bluetooth open. For system notifications, tap Allow when prompted."),
            "starting": qsTr("The configured backend is starting. This normally takes a few seconds."),
            "iphone-settings": pendingTasksText(storagePolicy, storageState),
            "reconnecting-notifications": ancsUnavailableHint(),
            "ready": qsTr("Messages, contacts and system notifications are connected."),
            "ready-without-ancs": ancsLimitedDetail()
        }
        return details[stage] || ""
    }

    function ancsLimitedController() {
        return compatibility.ancs_limited_controller === true
            || status.ancs_limited_controller === true
    }

    function controllerVendor() {
        return String(status.controller_vendor || compatibility.controller_vendor || "")
    }

    function ancsLimitedDetail() {
        if (!ancsLimitedController())
            return qsTr("Messages and contacts have been verified. System notifications are unavailable, so group texts may appear as individual conversations.")
        const vendor = controllerVendor()
        if (vendor !== "")
            return qsTr("Messages and contacts are connected. This %1 adapter does not support iPhone system notifications. Group texts will appear as separate messages from their sender.").arg(vendor)
        return qsTr("Messages and contacts are connected. This Bluetooth adapter does not support iPhone system notifications. Group texts will appear as separate messages from their sender.")
    }

    function ancsUnavailableHint() {
        if (ancsLimitedController())
            return ancsLimitedDetail()
        if (status.bluez_unresponsive === true) {
            if (root.bluetoothRestartCommand === "")
                return qsTr("Bluetooth is unresponsive. Try restarting the Bluetooth service, then wait for BlueFerry to reconnect. This briefly disconnects all Bluetooth devices.")
            return qsTr("Bluetooth is unresponsive. Try running %1, then wait for BlueFerry to reconnect. This briefly disconnects all Bluetooth devices.").arg(root.bluetoothRestartCommand)
        }
        if (status.le_bond_suspect === true)
            return qsTr("The Bluetooth LE connection keeps dropping. Run blueferry doctor to check the pairing.")
        if (status.ancs_subscribed && !status.ancs_authorized) {
            if ((status.verified_iphone_setup || []).indexOf("notification-access") >= 0)
                return qsTr("Notification access was working before. Check Share System Notifications in this computer’s Bluetooth settings on the iPhone.")
            return qsTr("Waiting for notification access. Keep the iPhone unlocked in Settings and tap Allow when prompted. If you declined, enable Share System Notifications for this computer.")
        }
        if ((status.verified_iphone_setup || []).indexOf("notification-access") >= 0)
            return qsTr("Reconnecting iPhone notifications…")
        if (status.le)
            return qsTr("Waiting for the iPhone notification service. Keep the iPhone unlocked in Settings until the prompt appears.")
        return qsTr("Waiting for Bluetooth LE. Keep the iPhone nearby and unlocked in Settings until the notification prompt appears.")
    }
}
