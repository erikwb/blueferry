import QtQuick

Rectangle {
  id: root

  required property var message
  required property real availableWidth
  required property real availableHeight
  // A scrolling list can lay out a whole message taller than the viewport.
  property bool expandBody: false
  required property bool showSender
  required property var ferryTheme

  readonly property int bubblePadding: ferryTheme.scaled(10)
  readonly property int contentSpacing: ferryTheme.scaled(5)
  readonly property real maximumHeight: Math.max(
    0, availableHeight - ferryTheme.scaled(3))
  readonly property real bodyFontLineHeight: Math.max(
    1, Math.ceil(Math.max(bodyFontMetrics.height, bodyFontMetrics.lineSpacing)))
  readonly property real bodyLineHeight: messageBody.lineCount > 0
    ? Math.max(bodyFontLineHeight,
               messageBody.contentHeight / messageBody.lineCount)
    : bodyFontLineHeight
  readonly property real minimumBodyHeight: bubblePadding * 2 + bodyLineHeight
  readonly property bool canRenderBody: maximumHeight >= minimumBodyHeight
  readonly property bool showSenderChrome: canRenderBody && showSender
    && maximumHeight >= minimumBodyHeight
      + messageSender.implicitHeight + contentSpacing
  readonly property bool showTimestampChrome: canRenderBody
    && messageTimestamp.text !== ""
    && maximumHeight >= minimumBodyHeight
      + (showSenderChrome
         ? messageSender.implicitHeight + contentSpacing : 0)
      + messageTimestamp.implicitHeight + contentSpacing
  readonly property real naturalContentWidth: Math.max(
    showSenderChrome ? senderMetrics.advanceWidth : 0,
    Math.max(bodyMetrics.advanceWidth,
             showTimestampChrome ? timestampMetrics.advanceWidth : 0))
  readonly property real nonBodyHeight: bubblePadding * 2
    + (showSenderChrome
       ? messageSender.implicitHeight + contentSpacing : 0)
    + (showTimestampChrome
       ? messageTimestamp.implicitHeight + contentSpacing : 0)
  readonly property real maximumBodyHeight: canRenderBody
    ? Math.max(0, maximumHeight - nonBodyHeight) : 0
  readonly property int maximumBodyLines: canRenderBody
    ? Math.max(1, Math.floor(maximumBodyHeight / bodyLineHeight)) : 1
  readonly property real renderedBodyHeight: expandBody
    ? Math.ceil(messageBody.contentHeight)
    : canRenderBody
    ? Math.min(maximumBodyHeight,
               Math.min(Math.ceil(messageBody.contentHeight),
                        maximumBodyLines * bodyLineHeight))
    : 0
  readonly property bool bodyTruncated: canRenderBody
    && messageBody.contentHeight > renderedBodyHeight
  readonly property real naturalHeight: canRenderBody
    ? nonBodyHeight + renderedBodyHeight : 0

  width: Math.min(availableWidth * 0.76,
                  Math.max(ferryTheme.scaled(92),
                           naturalContentWidth + bubblePadding * 2))
  height: expandBody ? naturalHeight : Math.min(maximumHeight, naturalHeight)
  visible: canRenderBody
  clip: true
  color: message.outgoing
    ? ferryTheme.outgoingBubble : ferryTheme.alternate
  radius: ferryTheme.controlRadius

  readonly property color messageText: message.outgoing ? ferryTheme.outgoingText : ferryTheme.windowText

  TextMetrics {
    id: senderMetrics
    font: messageSender.font
    text: messageSender.text
  }

  TextMetrics {
    id: bodyMetrics
    font: messageBody.font
    text: root.message.body
  }

  TextMetrics {
    id: timestampMetrics
    font: messageTimestamp.font
    text: messageTimestamp.text
  }

  FontMetrics {
    id: bodyFontMetrics
    font: messageBody.font
  }

  Column {
    id: bubbleContent
    objectName: "bubbleContent"
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.top: parent.top
    anchors.margins: root.bubblePadding
    spacing: root.contentSpacing

    Text {
      id: messageSender
      width: parent.width
      visible: root.showSenderChrome
      text: root.message.outgoing ? "You" : (root.message.sender || "")
      textFormat: Text.PlainText
      color: root.messageText
      font.family: root.ferryTheme.fontFamily
      font.pixelSize: root.ferryTheme.captionSize
      font.bold: true
    }

    TextEdit {
      id: messageBody
      objectName: "messageBody"
      width: parent.width
      height: root.renderedBodyHeight
      text: root.message.body_markup !== undefined
        ? "<style>a { color: " + root.messageText + "; }</style>"
          + "<span style=\"white-space: pre-wrap;\">"
          + root.message.body_markup + "</span>"
        : root.message.body
      textFormat: root.message.body_markup !== undefined
        ? TextEdit.RichText : TextEdit.PlainText
      color: root.messageText
      selectionColor: root.message.outgoing
        ? root.ferryTheme.outgoingText : root.ferryTheme.accent
      selectedTextColor: root.message.outgoing
        ? root.ferryTheme.outgoingBubble : root.ferryTheme.highlightedText
      font.family: root.ferryTheme.fontFamily
      font.pixelSize: Math.round(root.ferryTheme.baseFontSize * 1.08)
      wrapMode: TextEdit.Wrap
      visible: root.canRenderBody
      readOnly: true
      selectByMouse: true
      activeFocusOnTab: false
      persistentSelection: true
      clip: true
      Accessible.name: "Message body"
      onLinkActivated: link => {
        if (/^https?:\/\//i.test(link)) Qt.openUrlExternally(link)
      }

      HoverHandler {
        cursorShape: messageBody.hoveredLink ? Qt.PointingHandCursor : Qt.IBeamCursor
      }

      Rectangle {
        id: overflowIndicator
        objectName: "messageOverflowIndicator"
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        width: overflowGlyph.implicitWidth + root.ferryTheme.scaled(4)
        height: overflowGlyph.implicitHeight
        visible: root.bodyTruncated
        color: root.color
        z: 1

        Text {
          id: overflowGlyph
          objectName: "messageOverflowGlyph"
          anchors.right: parent.right
          anchors.bottom: parent.bottom
          text: "…"
          color: root.messageText
          font: messageBody.font
        }
      }
    }

    Text {
      id: messageTimestamp
      objectName: "messageTimestamp"
      width: parent.width
      visible: root.showTimestampChrome
      text: root.message.display_time || root.message.display_timestamp || ""
      textFormat: Text.PlainText
      color: root.message.outgoing
        ? root.ferryTheme.outgoingMuted
        : root.ferryTheme.muted
      font.family: root.ferryTheme.fontFamily
      font.pixelSize: root.ferryTheme.captionSize
      horizontalAlignment: Text.AlignRight
    }
  }
}
