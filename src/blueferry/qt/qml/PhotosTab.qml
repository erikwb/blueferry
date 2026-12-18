pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import "ui"

// Newest photos from a photos plugin (PLUGINS.md), loaded only while this
// tab is shown. Without a plugin, or before its setup, the tab shows a dimmed
// hint with the setup command instead. Labels are plain text; images are
// local cache files the bridge has already checked.
ColumnLayout {
    id: tab
    objectName: "photosTab"
    required property var bridge
    readonly property var photos: tab.bridge.photos || ({})
    property string filter: "all"
    readonly property var items: (tab.photos.items || []).filter(item =>
        tab.filter === "all" || (tab.filter === "videos") === (item.video === true))
    spacing: 0

    SectionHeader {
        text: qsTr("Recent Photos")
        hideText: tab.photos.ready === true && tab.width < Kirigami.Units.gridUnit * 21
        Controls.BusyIndicator {
            objectName: "photosBusyIndicator"
            running: tab.photos.busy === true
            visible: running
            Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
            Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
        }
        FilterBar {
            objectName: "photosFilter"
            visible: tab.photos.ready === true
            options: [
                { "key": "all", "label": qsTr("All") },
                { "key": "photos", "label": qsTr("Photos") },
                { "key": "videos", "label": qsTr("Videos") }
            ]
            current: tab.filter
            onPicked: key => tab.filter = key
        }
        Controls.ToolButton {
            objectName: "photosRefresh"
            icon.name: "view-refresh"
            text: qsTr("Refresh")
            display: Controls.AbstractButton.IconOnly
            enabled: tab.photos.present === true && tab.photos.busy !== true
            Accessible.name: text
            Controls.ToolTip.visible: hovered
            Controls.ToolTip.text: text
            onClicked: tab.bridge.refreshPhotos()
        }
    }
    Controls.Label {
        objectName: "photosSummary"
        Layout.fillWidth: true
        Layout.leftMargin: Kirigami.Units.largeSpacing
        Layout.rightMargin: Kirigami.Units.largeSpacing
        Layout.bottomMargin: Kirigami.Units.smallSpacing
        visible: tab.photos.ready === true && text !== ""
        text: tab.photos.hint || ""
        textFormat: Text.PlainText
        elide: Text.ElideRight
        font: Kirigami.Theme.smallFont
        color: Kirigami.Theme.disabledTextColor
    }

    Item {
        Layout.fillWidth: true
        Layout.fillHeight: true
        visible: tab.photos.loaded === true && (tab.photos.ready !== true || tab.items.length === 0)
        EmptyState {
            anchors.centerIn: parent
            objectName: "photosPlaceholder"
            dimmed: tab.photos.ready !== true
            icon.name: "folder-pictures"
            text: tab.photos.ready === true ? (tab.filter === "videos" ? qsTr("No videos") : qsTr("No photos"))
                : tab.photos.present === true ? qsTr("Photos are not available") : qsTr("No photo plugin")
            explanation: tab.photos.ready === true ? "" : (tab.photos.hint || "")
            helpfulAction: tab.photos.ready && tab.filter !== "all" && tab.photos.items.length
                ? showAll : null
            Kirigami.Action {
                id: showAll
                objectName: "showAllPhotos"
                text: qsTr("Show All")
                onTriggered: tab.filter = "all"
            }
        }
    }

    Controls.BusyIndicator {
        Layout.alignment: Qt.AlignCenter
        Layout.fillHeight: true
        visible: tab.photos.loaded !== true
        running: visible
    }

    Controls.ScrollView {
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.leftMargin: Kirigami.Units.smallSpacing
        Layout.rightMargin: Kirigami.Units.smallSpacing
        visible: tab.photos.ready === true && tab.items.length > 0
        Controls.ScrollBar.horizontal.policy: Controls.ScrollBar.AlwaysOff

        GridView {
            id: grid
            objectName: "photosGrid"
            enabled: tab.photos.busy !== true
            clip: true
            activeFocusOnTab: true
            keyNavigationEnabled: true
            currentIndex: -1
            Keys.onReturnPressed: if (currentIndex >= 0) tab.bridge.openPhoto(tab.items[currentIndex].id)
            Keys.onEnterPressed: if (currentIndex >= 0) tab.bridge.openPhoto(tab.items[currentIndex].id)
            model: tab.items
            readonly property int columns: Math.max(1, Math.round(width / (Kirigami.Units.gridUnit * 10)))
            cellWidth: Math.max(1, Math.floor(width / columns))
            cellHeight: cellWidth + Kirigami.Units.gridUnit * 1.5

            delegate: Item {
                id: cell
                required property var modelData
                required property int index
                width: grid.cellWidth
                height: grid.cellHeight
                readonly property bool downloaded: !!cell.modelData.original
                Accessible.name: cell.modelData.label
                Accessible.role: Accessible.Button
                Accessible.description: cell.downloaded ? qsTr("Downloaded") : qsTr("Download and open")
                Accessible.onPressAction: if (grid.enabled) tab.bridge.openPhoto(cell.modelData.id)

                Rectangle {
                    id: frame
                    anchors.fill: parent
                    anchors.margins: Kirigami.Units.smallSpacing
                    radius: Kirigami.Units.cornerRadius
                    // Same tint and focus line as the list rows.
                    color: hover.hovered ? Qt.alpha(Kirigami.Theme.highlightColor, 0.1) : "transparent"
                    border.width: grid.activeFocus && grid.currentIndex === cell.index ? 2 : 0
                    border.color: Kirigami.Theme.focusColor

                    Image {
                        id: thumbnail
                        anchors.top: parent.top
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.margins: Kirigami.Units.smallSpacing
                        height: width
                        // image://blueferry-thumbnail (qt/thumbnails.py): read
                        // without waiting on a FIFO, never opened by path here.
                        source: cell.modelData.thumbnail
                        sourceSize.width: 256
                        sourceSize.height: 256
                        fillMode: Image.PreserveAspectCrop
                        asynchronous: true
                        cache: false
                    }
                    Rectangle {
                        anchors.fill: thumbnail
                        visible: thumbnail.status !== Image.Ready
                        color: Qt.alpha(Kirigami.Theme.textColor, 0.06)
                        Kirigami.Icon {
                            anchors.centerIn: parent
                            width: Kirigami.Units.iconSizes.medium
                            height: width
                            source: "image-x-generic"
                        }
                    }
                    component MediaBadge: Rectangle {
                        required property string symbol
                        height: width
                        radius: width / 2
                        color: "#b0000000"
                        Controls.Label {
                            anchors.centerIn: parent
                            text: parent.symbol
                            textFormat: Text.PlainText
                            font.pixelSize: Math.round(parent.width * 0.56)
                            font.bold: true
                            color: "white"
                        }
                    }
                    MediaBadge {
                        anchors.centerIn: thumbnail
                        width: Kirigami.Units.gridUnit * 2
                        visible: cell.modelData.video === true
                        symbol: "▶"
                    }
                    MediaBadge {
                        anchors.right: thumbnail.right
                        anchors.bottom: thumbnail.bottom
                        anchors.margins: Kirigami.Units.smallSpacing
                        width: Kirigami.Units.gridUnit * 1.3
                        visible: cell.downloaded
                        symbol: "✓"
                    }
                    Controls.Label {
                        id: caption
                        anchors.bottom: parent.bottom
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.margins: Kirigami.Units.smallSpacing
                        text: cell.modelData.taken || cell.modelData.label
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        horizontalAlignment: Text.AlignHCenter
                        font: Kirigami.Theme.smallFont
                    }

                    HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
                    TapHandler {
                        onTapped: tab.bridge.openPhoto(cell.modelData.id)
                    }
                    // Drag the original into other apps once it is downloaded
                    // (opening a photo downloads it).
                    DragHandler {
                        id: drag
                        enabled: cell.downloaded
                        target: null
                    }
                    Drag.active: drag.active
                    Drag.dragType: Drag.Automatic
                    Drag.supportedActions: Qt.CopyAction
                    Drag.mimeData: ({"text/uri-list": cell.modelData.original})

                    Controls.ToolTip.visible: hover.hovered
                    Controls.ToolTip.delay: Kirigami.Units.toolTipDelay
                    Controls.ToolTip.text: cell.downloaded
                        ? qsTr("Click to open, or drag the file into another app")
                        : qsTr("Click to download and open")
                }
            }
        }
    }
}
