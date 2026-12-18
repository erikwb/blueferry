pragma ComponentBehavior: Bound

import QtQuick

// Levels card plugins offer at a glance (PLUGINS.md, ApiVersion 1.7), such
// as the battery of AirPods or a watch, as one caption next to the iPhone's
// battery in the header. `view` is the bridge's plugin_cards reply; its
// glanceSummary is plain text from the shared code ("AirPods Pro 90 % ·
// Watch 100 %"), names cut short, already capped. The panel loads no icon
// theme, so the item titles name the values. Plugin text stays as sent,
// not upper-cased like the shell's own words.
FerryLabel {
  id: root

  property var view: ({})
  readonly property string summary: typeof root.view.glanceSummary === "string"
    ? root.view.glanceSummary : ""

  visible: root.summary !== ""
  text: root.summary
  elide: Text.ElideRight
  color: root.ferryTheme.muted
  font.pixelSize: root.ferryTheme.captionSize
  Accessible.name: root.summary
}
