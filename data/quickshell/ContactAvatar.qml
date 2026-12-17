pragma ComponentBehavior: Bound

import QtQuick

Rectangle {
  id: avatar
  required property var ferryTheme
  required property var photos
  property var thread: null
  property int avatarSize: ferryTheme.scaled(36)
  readonly property int decodeSize: Math.min(512, Math.ceil(avatarSize * Screen.devicePixelRatio))
  readonly property string address: thread && !thread.is_group
    && thread.reply_ready !== false
    && thread.recipients && thread.recipients.length === 1 ? thread.recipients[0] : ""
  readonly property string photoSource: photos.revision >= 0 ? photos.cachedSource(address) : ""
  readonly property bool photoReady: photo.status === Image.Ready && photo.source.toString() !== ""
  implicitWidth: avatarSize
  implicitHeight: avatarSize
  radius: ferryTheme.controlRadius
  readonly property string name: String(thread && thread.name || "?").trim() || "?"
  readonly property color tint: Qt.hsla((name.length * 0.17 + name.charCodeAt(0) * 0.31) % 1,
                                       0.68, 0.54, 0.25)
  color: Qt.tint(ferryTheme.control, tint)
  clip: true

  // Requesting a photo mutates the bridge's request counter. Keep that work
  // outside the image binding so it cannot re-enter its own evaluation.
  function requestPhoto() { photos.source(address) }
  onAddressChanged: Qt.callLater(requestPhoto)
  Component.onCompleted: Qt.callLater(requestPhoto)
  Connections {
    target: avatar.photos
    function onRevisionChanged() { Qt.callLater(avatar.requestPhoto) }
  }

  Text {
    anchors.centerIn: parent
    visible: !avatar.photoReady
    text: {
      if (avatar.thread && avatar.thread.is_group) return "#"
      const words = avatar.name.split(/\s+/)
      const last = words.length > 1 ? Array.from(words[words.length - 1])[0] : ""
      return String(Array.from(words[0])[0] + last).toUpperCase()
    }
    width: parent.width * 0.9
    horizontalAlignment: Text.AlignHCenter
    fontSizeMode: Text.HorizontalFit
    minimumPixelSize: 8
    textFormat: Text.PlainText
    color: avatar.ferryTheme.windowText
    font.family: avatar.ferryTheme.fontFamily
    font.pixelSize: avatar.ferryTheme.baseFontSize
    font.bold: true
  }
  Image {
    id: photo
    anchors.fill: parent
    source: avatar.photoSource
    sourceSize: Qt.size(avatar.decodeSize, avatar.decodeSize)
    fillMode: Image.PreserveAspectCrop
    asynchronous: true
    cache: false
    visible: avatar.photoReady
  }
}
