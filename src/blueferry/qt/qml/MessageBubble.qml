pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

Rectangle {
    id: root

    required property var message
    required property real availableWidth
    required property bool showSender
    readonly property color ink: message.outgoing
        ? "#ffffff" : Kirigami.Theme.textColor
    readonly property color linkInk: message.outgoing ? ink : Kirigami.Theme.linkColor
    readonly property real inset: Kirigami.Units.largeSpacing * 1.5

    readonly property bool richBody: message.body_markup !== undefined
    readonly property string bodyText: richBody
        ? "<style>a { color: " + root.linkInk + "; }</style>"
            + "<span style=\"white-space: pre-wrap;\">"
            + message.body_markup + "</span>"
        : message.body
    readonly property real maximumWidth: Math.min(
        availableWidth * (availableWidth < Kirigami.Units.gridUnit * 24 ? 0.88 : 0.78),
        Kirigami.Units.gridUnit * 32
    )
    readonly property real naturalContentWidth: Math.max(
        naturalBody.implicitWidth + messageBody.leftPadding + messageBody.rightPadding,
        senderLabel.visible ? senderLabel.implicitWidth : 0,
        timestampLabel.implicitWidth
    )

    // A wrapping TextArea reports the width it is given, not the width its
    // text needs. This unwrapped copy measures the line length instead.
    Text {
        id: naturalBody
        visible: false
        text: root.bodyText
        textFormat: root.richBody ? Text.RichText : Text.PlainText
        font: messageBody.font
    }

    width: Math.min(root.maximumWidth, Math.ceil(root.naturalContentWidth) + root.inset * 2 + 2)
    implicitHeight: bodyColumn.implicitHeight + root.inset * 2
    radius: Kirigami.Units.cornerRadius * 4
    color: message.outgoing
        ? "#245baf"
        : Kirigami.Theme.alternateBackgroundColor

    ColumnLayout {
        id: bodyColumn
        anchors.fill: parent
        anchors.margins: root.inset
        spacing: Kirigami.Units.smallSpacing / 2

        Controls.Label {
            id: senderLabel
            Layout.fillWidth: true
            elide: Text.ElideRight
            text: root.message.outgoing ? qsTr("You") : (root.message.sender || "")
            visible: root.showSender
            textFormat: Text.PlainText
            font.pixelSize: Kirigami.Theme.smallFont.pixelSize
            font.weight: Font.DemiBold
            color: root.ink
        }
        Controls.TextArea {
            id: messageBody
            objectName: "messageBody"
            Layout.fillWidth: true
            leftPadding: 0
            rightPadding: 0
            topPadding: 0
            bottomPadding: 0
            text: root.bodyText
            textFormat: root.richBody ? TextEdit.RichText : TextEdit.PlainText
            font.pixelSize: Math.round(Kirigami.Theme.defaultFont.pixelSize * 1.1)
            readOnly: true
            selectByMouse: true
            wrapMode: Text.Wrap
            background: null
            color: root.ink
            Accessible.name: qsTr("Message: ") + root.message.body
            onLinkActivated: link => {
                if (/^https?:\/\//i.test(link)) Qt.openUrlExternally(link)
            }
            HoverHandler {
                cursorShape: parent.hoveredLink ? Qt.PointingHandCursor : Qt.IBeamCursor
            }
        }
        Controls.Label {
            id: timestampLabel
            Layout.alignment: Qt.AlignRight
            text: root.message.display_time || root.message.display_timestamp || ""
            visible: text !== ""
            textFormat: Text.PlainText
            font: Kirigami.Theme.smallFont
            color: Qt.alpha(root.ink, 0.85)
        }
    }
}
