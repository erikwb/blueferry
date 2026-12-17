pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

// Levels card plugins offer at a glance (PLUGINS.md, ApiVersion 1.7), such
// as the battery of AirPods or a watch: each item's icon and its short
// glance, next to the iPhone's battery on the phone card, so they show
// without scrolling to "From Plugins". `glances` is the plugin surfaces'
// state.glances: already ordered and capped by the shared code
// (plugin_surfaces.glance_rows). Every text is plain; the tooltip comes
// escaped for the tooltip's rich-text detection. No I/O happens here.
Flow {
    id: chips
    objectName: "pluginGlanceChips"
    property var glances: []

    readonly property var rows: chips.listOf(chips.glances)

    // Lists may arrive as sequence wrappers that fail Array.isArray.
    function listOf(value: var): var {
        return value !== null && typeof value === "object" && typeof value.length === "number"
            ? Array.prototype.slice.call(value) : []
    }

    spacing: Kirigami.Units.largeSpacing
    visible: chips.rows.length > 0

    Repeater {
        model: chips.rows

        delegate: RowLayout {
            id: chip
            required property var modelData
            readonly property string accessibleName: chip.modelData.accessibleName || ""
            // Escaped by the shared code: the attached tooltip detects rich text.
            readonly property string toolTipText: chip.modelData.tooltip || ""
            objectName: "pluginGlance_" + (chip.modelData.itemId || "")
            spacing: Kirigami.Units.smallSpacing

            Accessible.role: Accessible.StaticText
            Accessible.name: chip.accessibleName
            Controls.ToolTip.text: chip.toolTipText
            Controls.ToolTip.visible: hover.hovered && chip.toolTipText !== ""
            Controls.ToolTip.delay: Kirigami.Units.toolTipDelay

            HoverHandler { id: hover }

            Kirigami.Icon {
                source: chip.modelData.icon || "preferences-plugin"
                implicitWidth: Kirigami.Units.iconSizes.small
                implicitHeight: implicitWidth
            }
            Controls.Label {
                objectName: "pluginGlanceText"
                text: chip.modelData.text || ""
                textFormat: Text.PlainText
                opacity: 0.8
            }
        }
    }
}
