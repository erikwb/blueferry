import QtQuick

Text {
  id: root

  required property var thread
  required property var ferryTheme

  readonly property var latestMessage: thread.messages.length
    ? thread.messages[thread.messages.length - 1] : null

  text: {
    if (!latestMessage) return "No messages"
    const sender = latestMessage.outgoing ? "You" : (thread.is_group ? latestMessage.sender : "")
    return ((sender ? sender + ": " : "") + latestMessage.body).replace(/\s+/g, " ").trim()
  }
  textFormat: Text.PlainText
  color: Qt.alpha(ferryTheme.windowText, 0.76)
  font.family: ferryTheme.fontFamily
  font.pixelSize: ferryTheme.bodySmallSize
  wrapMode: Text.NoWrap
  maximumLineCount: 1
  elide: Text.ElideRight
  clip: true
}
