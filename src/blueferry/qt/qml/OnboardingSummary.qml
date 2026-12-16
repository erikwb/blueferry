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

    function pendingTasks(storagePolicy, storageState) {
        const verified = status.verified_iphone_setup || []
        const tasks = []
        if (verified.indexOf("message-notifications") < 0)
            tasks.push(qsTr("Enable Show Message Notifications"))
        if (verified.indexOf("contacts") < 0) {
            if (storagePolicy === "encrypted" && storageState !== "ready")
                tasks.push(qsTr("Unlock Local Data, then sync contacts again"))
            else if (storagePolicy === "none")
                tasks.push(qsTr("Choose a Local Data storage option to sync contacts"))
            else
                tasks.push(qsTr("Enable Sync Contacts"))
        }
        if (compatibility.notifications_supported
                && verified.indexOf("notification-access") < 0)
            tasks.push(qsTr("Allow Notification Access when prompted"))
        return tasks
    }

    function pendingTasksText(storagePolicy, storageState) {
        const tasks = pendingTasks(storagePolicy, storageState)
        if (!tasks.length) return qsTr("Your permissions are set. Waiting for the phone to reconnect.")
        let detail = qsTr("On your iPhone, open Settings → Bluetooth and tap ⓘ next to this computer.")
            + "\n• " + tasks.join("\n• ")
        const verified = status.verified_iphone_setup || []
        if (compatibility.notifications_supported
                && verified.indexOf("notification-access") < 0)
            detail += qsTr("\n\nAfter allowing notifications, reopen this computer in the Bluetooth list if a switch is missing. Notification access keeps group texts together.")
        return detail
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
            "select-device": qsTr("Keep Settings → Bluetooth open on your unlocked iPhone while scanning."),
            "starting": qsTr("The configured backend is starting. This normally takes a few seconds."),
            "iphone-settings": pendingTasksText(storagePolicy, storageState),
            "ready": qsTr("Bluetooth services and iPhone permissions have been verified."),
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
        if (!ancsLimitedController() && root.bluetoothRestartCommand === "")
            return qsTr("FYI: If ANCS remains unavailable, BlueZ may be retaining stale Bluetooth state. Try restarting the Bluetooth service, then wait for BlueFerry to reconnect. This briefly disconnects all Bluetooth devices.")
        if (!ancsLimitedController())
            return qsTr("FYI: If ANCS remains unavailable, BlueZ may be retaining stale Bluetooth state. Try running %1, then wait for BlueFerry to reconnect. This briefly disconnects all Bluetooth devices.").arg(root.bluetoothRestartCommand)
        return ancsLimitedDetail()
    }
}
