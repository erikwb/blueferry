pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Running iPhone calls: caller, state or duration, Answer while it rings and
// Hang Up/Decline. Every word comes from the bridge's "calls" reply
// (phone_link_view.call_card, like the Qt, GTK and terminal clients), the
// duration included: while a call is active the shell asks the bridge for
// "call_cards" once a second, which formats the cached ListCalls without a
// D-Bus call. Caller names are shown verbatim as plain text.
//
// Under the calls, the speaker and microphone in use with a switch for
// this call only, and Mute (call_audio_view.call_view through the bridge,
// like the Qt client): only for daemons that report the ListCalls audio
// part. Device names are local plain text.
ColumnLayout {
  id: root

  required property var ferryTheme
  property var view: ({})
  // A device switch or a mute is on its way.
  property bool busy: false
  signal answerRequested(string callId)
  signal hangupRequested(string callId)
  signal audioDeviceRequested(string direction, string name)
  signal audioDevicesWanted()
  signal muteRequested(bool muted)

  // A list from the bridge or a QVariantList (tests); see shell.qml plainValue.
  readonly property var rows: root.view.calls && root.view.calls.length !== undefined
    ? root.view.calls : []
  readonly property var audio: root.view.audio || ({})
  readonly property var audioRows: root.audio.rows && root.audio.rows.length !== undefined
    ? root.audio.rows : []
  readonly property var mute: root.audio.mute || ({})
  readonly property bool callActive: root.rows.some(row => row.active === true)

  visible: root.view.visible === true && root.rows.length > 0
  spacing: root.ferryTheme.scaled(4)

  Repeater {
    model: root.rows

    delegate: RowLayout {
      id: callRow
      required property var modelData
      objectName: "callRow"
      Layout.fillWidth: true
      spacing: root.ferryTheme.scaled(6)

      ColumnLayout {
        Layout.fillWidth: true
        spacing: 0
        FerryLabel {
          objectName: "callTitle"
          ferryTheme: root.ferryTheme
          Layout.fillWidth: true
          elide: Text.ElideRight
          textFormat: Text.PlainText
          text: "📞  " + String(callRow.modelData.title || "")
          font.bold: true
        }
        FerryLabel {
          objectName: "callSubtitle"
          ferryTheme: root.ferryTheme
          Layout.fillWidth: true
          elide: Text.ElideRight
          textFormat: Text.PlainText
          text: String(callRow.modelData.subtitle || "")
          color: root.ferryTheme.muted
          font.pixelSize: root.ferryTheme.captionSize
        }
      }
      FerryButton {
        objectName: "callAnswer"
        ferryTheme: root.ferryTheme
        visible: callRow.modelData.ringing === true
        highlighted: true
        text: String(callRow.modelData.answer || "")
        onClicked: root.answerRequested(String(callRow.modelData.call_id))
      }
      FerryButton {
        objectName: "callHangup"
        ferryTheme: root.ferryTheme
        text: String(callRow.modelData.hangup || "")
        onClicked: root.hangupRequested(String(callRow.modelData.call_id))
      }
    }
  }

  ColumnLayout {
    objectName: "callAudioRows"
    Layout.fillWidth: true
    visible: root.rows.length > 0 && root.audio.supported === true
    spacing: root.ferryTheme.scaled(2)

    Repeater {
      // A count, so the duration tick (a new view every second) keeps the
      // pickers mounted and an open list stays open.
      model: root.audioRows.length

      delegate: ColumnLayout {
        id: audioRow
        required property int index
        readonly property var modelData: root.audioRows[audioRow.index] || ({})
        readonly property string direction: String(audioRow.modelData.direction || "")
        // The options only change when their content does (see above).
        readonly property string optionsKey: JSON.stringify(audioRow.modelData.options || [])
        Layout.fillWidth: true
        spacing: 0

        RowLayout {
          Layout.fillWidth: true
          spacing: root.ferryTheme.scaled(6)
          FerryLabel {
            objectName: "callAudioLabel_" + audioRow.direction
            ferryTheme: root.ferryTheme
            textFormat: Text.PlainText
            text: String(audioRow.modelData.label || "")
          }
          FerryComboBox {
            id: deviceCombo
            objectName: "callAudioCombo_" + audioRow.direction
            ferryTheme: root.ferryTheme
            Layout.fillWidth: true
            model: JSON.parse(audioRow.optionsKey)
            textRole: "label"
            currentIndex: audioRow.modelData.index ?? 0
            enabled: !root.busy
            Accessible.name: String(audioRow.modelData.label || "")
            Accessible.description: String(root.audio.call_hint || "")
            ToolTip.text: String(root.audio.call_hint || "")
            ToolTip.visible: hovered && ToolTip.text !== ""
            // Read the devices again: one may have been plugged in.
            popup.onAboutToShow: root.audioDevicesWanted()
            onActivated: index => {
              const choice = (audioRow.modelData.options || [])[index]
              if (choice) root.audioDeviceRequested(audioRow.direction, String(choice.value))
              // Follow the daemon: the reread call reports the new choice.
              deviceCombo.currentIndex = Qt.binding(function() {
                return audioRow.modelData.index ?? 0
              })
            }
          }
          // Mutes this computer's microphone for the call; offered once the
          // call's microphone stream exists (the daemon refuses before).
          FerryButton {
            objectName: "callMuteButton"
            ferryTheme: root.ferryTheme
            visible: audioRow.direction === "input" && root.mute.available === true
              && root.callActive
            highlighted: root.mute.muted === true
            enabled: !root.busy
            text: String(root.mute.label || "")
            Accessible.description: String(root.mute.hint || "")
            ToolTip.text: String(root.mute.hint || "")
            ToolTip.visible: hovered && ToolTip.text !== ""
            onClicked: root.muteRequested(root.mute.muted !== true)
          }
        }
        FerryLabel {
          objectName: "callAudioUsing_" + audioRow.direction
          ferryTheme: root.ferryTheme
          Layout.fillWidth: true
          elide: Text.ElideRight
          textFormat: Text.PlainText
          text: String(audioRow.modelData.using || "")
          color: root.ferryTheme.muted
          font.pixelSize: root.ferryTheme.captionSize
        }
      }
    }
  }

  FerryLabel {
    objectName: "callAudioHint"
    ferryTheme: root.ferryTheme
    Layout.fillWidth: true
    visible: text !== ""
    wrapMode: Text.Wrap
    textFormat: Text.PlainText
    text: typeof root.view.audio_hint === "string" ? root.view.audio_hint : ""
    color: root.ferryTheme.muted
    font.pixelSize: root.ferryTheme.captionSize
  }
}
