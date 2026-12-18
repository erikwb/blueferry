pragma ComponentBehavior: Bound

import QtQuick
import Quickshell
import Quickshell.Hyprland

// A running qs cannot pass the launcher's activation token to Qt Wayland.
// Use the compositor's window handle, matching only our own process.
Item {
  // Hyprland fills in process IDs asynchronously, sometimes after the
  // window first appears. Never raise a window on a later unrelated update.
  Timer { id: deadline; interval: 500 }
  readonly property var target: {
    if (!deadline.running) return null
    const own = Hyprland.toplevels.values.find(top =>
      top.lastIpcObject.pid === Quickshell.processId)
    return own ? own.wayland : null
  }
  // Stopping the timer changes target. Leave its binding before doing so.
  onTargetChanged: if (target) Qt.callLater(activateReady)

  function activateReady(): void {
    const window = target
    if (!window) return
    deadline.stop()
    window.activate()
  }

  function activate(): void {
    deadline.restart()
    if (!target) Hyprland.refreshToplevels()
  }
}
