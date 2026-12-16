pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import "ui"

// Recent iPhone app notifications (opt-in, kept only in the daemon's
// memory). Main asks the bridge to fetch them only while this tab is shown.
// Every field comes from the iPhone and is rendered as plain text.
ColumnLayout {
    id: tab
    objectName: "notificationsTab"
    required property var bridge
    readonly property var info: tab.bridge.notificationsInfo || ({})
    readonly property string optInHint: (tab.bridge.featureHints || {}).notifications || ""
    readonly property var rows: tab.bridge.notifications || []
    property bool pinnedOnly: false
    readonly property bool canPin: tab.rows.some(row => row.can_pin)
    readonly property var pinned: tab.rows.filter(row => row.pinned)
    onCanPinChanged: if (!canPin) pinnedOnly = false
    // Placeholder and content notice (phone_link_view.notifications_view).
    readonly property var view: tab.bridge.notificationsView(tab.info, tab.optInHint) || ({})
    spacing: 0

    SectionHeader {
        text: qsTr("Notifications")
        hideText: tab.canPin && tab.width < Kirigami.Units.gridUnit * 20
        FilterBar {
            visible: tab.canPin
            options: [
                {key: "all", label: qsTr("All"), objectName: "allNotifications"},
                {key: "pinned", label: qsTr("Pinned (%1)").arg(tab.pinned.length),
                 objectName: "pinnedNotifications"}
            ]
            current: tab.pinnedOnly ? "pinned" : "all"
            onPicked: key => tab.pinnedOnly = key === "pinned"
        }
        Controls.ToolButton {
            objectName: "notificationsRefresh"
            icon.name: "view-refresh"
            text: qsTr("Refresh")
            display: Controls.AbstractButton.IconOnly
            enabled: tab.optInHint === ""
            Accessible.name: text
            Controls.ToolTip.text: text
            Controls.ToolTip.visible: hovered
            onClicked: tab.bridge.refreshNotifications()
        }
    }

    Kirigami.InlineMessage {
        objectName: "notificationContentHint"
        Layout.fillWidth: true
        Layout.leftMargin: Kirigami.Units.largeSpacing
        Layout.rightMargin: Kirigami.Units.largeSpacing
        Layout.bottomMargin: Kirigami.Units.smallSpacing
        visible: (tab.view.contentHint || "") !== ""
        type: Kirigami.MessageType.Information
        text: tab.view.contentHint || ""
    }

    // Pin results and the pin limit; texts from notification_pin_view.
    Kirigami.InlineMessage {
        objectName: "notificationPinError"
        Layout.fillWidth: true
        Layout.leftMargin: Kirigami.Units.largeSpacing
        Layout.rightMargin: Kirigami.Units.largeSpacing
        Layout.bottomMargin: Kirigami.Units.smallSpacing
        visible: (tab.info.pinError || "") !== ""
        type: Kirigami.MessageType.Error
        text: tab.info.pinError || ""
    }
    Kirigami.InlineMessage {
        objectName: "notificationPinLimit"
        Layout.fillWidth: true
        Layout.leftMargin: Kirigami.Units.largeSpacing
        Layout.rightMargin: Kirigami.Units.largeSpacing
        Layout.bottomMargin: Kirigami.Units.smallSpacing
        visible: tab.info.pinLimitReached === true && (tab.info.pinLimitText || "") !== ""
        type: Kirigami.MessageType.Information
        text: tab.info.pinLimitText || ""
    }

    Controls.ScrollView {
        Layout.leftMargin: Kirigami.Units.smallSpacing
        Layout.rightMargin: Kirigami.Units.smallSpacing
        Layout.fillWidth: true
        Layout.fillHeight: true
        Controls.ScrollBar.horizontal.policy: Controls.ScrollBar.AlwaysOff

        ListView {
            id: notificationList
            objectName: "notificationList"
            model: tab.pinnedOnly ? tab.pinned : tab.rows
            clip: true
            spacing: Kirigami.Units.smallSpacing
            topMargin: Kirigami.Units.smallSpacing
            bottomMargin: topMargin

            delegate: ListRow {
                id: row
                required property var modelData
                readonly property bool pinned: row.modelData.pinned === true
                partPrefix: "notification"
                avatarSize: Kirigami.Units.gridUnit * 2
                leading: Component {
                    CardAvatar {
                        displayName: row.title
                        initials: (Array.from(row.title.trim())[0] || "").toUpperCase()
                    }
                }
                highlighted: row.pinned
                wrapSubtitle: true
                bodyLines: row.expanded ? 1000 : 3
                property bool expanded: false
                onClicked: expanded = !expanded
                // Pinned rows carry a pin badge; removed and muted ones are dimmed.
                badgeIcon: row.pinned ? "pin" : ""
                dimmed: row.modelData.removed === true || row.modelData.muted === true
                pinActions: true
                title: row.modelData.app
                bold: true
                meta: row.modelData.time
                subtitle: [row.modelData.removed_text || "", row.modelData.summary || ""]
                    .filter(part => part !== "").join(" · ")
                body: row.modelData.body
                Accessible.name: [row.modelData.app, row.modelData.time,
                                  row.modelData.pinned_text || "", row.modelData.removed_text || ""]
                    .filter(part => part !== "").join(", ")

                Controls.ToolButton {
                    objectName: "notificationPin"
                    visible: row.modelData.can_pin === true
                    icon.name: row.pinned ? "window-unpin" : "window-pin"
                    text: row.modelData.pin_label || ""
                    display: Controls.AbstractButton.IconOnly
                    // Unpinning always works; pinning stops at the limit.
                    enabled: row.pinned || tab.info.pinLimitReached !== true
                    Accessible.name: text
                    Accessible.description: row.modelData.pin_tooltip || ""
                    Controls.ToolTip.text: row.modelData.pin_tooltip || text
                    Controls.ToolTip.visible: hovered
                    onClicked: tab.bridge.setNotificationPinned(row.modelData.key, !row.pinned)
                }
            }

            EmptyState {
                objectName: "notificationsPlaceholder"
                anchors.centerIn: parent
                visible: notificationList.count === 0
                dimmed: tab.optInHint !== ""
                icon.name: tab.pinnedOnly ? "pin" : "notifications"
                text: tab.pinnedOnly ? qsTr("No pinned notifications") : tab.view.title || ""
                explanation: tab.pinnedOnly ? qsTr("Pin a notification to keep it here.")
                    : tab.view.explanation || ""
                helpfulAction: tab.pinnedOnly ? showAll : null
                Kirigami.Action {
                    id: showAll
                    text: qsTr("Show All Notifications")
                    onTriggered: tab.pinnedOnly = false
                }
            }
        }
    }
}
