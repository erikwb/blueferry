pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import "ui"

Kirigami.ApplicationWindow {
    id: root

    ConversationLogic { id: conversationLogic }

    required property var bridge
    property string selectedThreadKey: ""
    onSelectedThreadKeyChanged: {
        conversationLogic.switchDraft(root.selectedThreadKey, composer)
        root.markSelectedThreadRead()
    }
    onActiveChanged: root.markSelectedThreadRead()
    property bool firstRunRedirected: false
    property var iphoneSettingsPage: null
    property string pendingMessageHandle: ""
    // A conversation or message chosen in the search that was not loaded yet.
    property string pendingThreadKey: ""
    // The message a search hit pointed at: scrolled to and marked.
    property string focusedMessageHandle: ""
    // The recent call a search hit pointed at (a ListCallHistory id).
    property string focusedCallId: ""
    // Conversation list filter: "all", "unread" or "starred".
    property string threadFilter: "all"

    visible: true
    width: Kirigami.Units.gridUnit * 62
    height: Kirigami.Units.gridUnit * 38
    minimumWidth: 420
    minimumHeight: 480
    title: qsTr("BlueFerry")

    function threadByKey(key) {
        return conversationLogic.threadByKey(bridge.threads, key)
    }

    function selectedThread() {
        return threadByKey(selectedThreadKey)
    }

    function threadIsUnread(thread) {
        return conversationLogic.threadIsUnread(thread)
    }

    function visibleThreads() {
        const threads = conversationLogic.filterThreads(bridge.threads || [], conversationFilter.text)
        if (root.threadFilter === "unread")
            return threads.filter(thread => root.threadIsUnread(thread))
        if (root.threadFilter === "starred")
            return threads.filter(thread => thread.starred === true)
        return threads
    }

    function markSelectedThreadRead() {
        if (!root.visible || !root.active || !root.tabsVisible
                || root.iphoneSettingsPage !== null || root.currentTab !== root.messagesTab)
            return
        const thread = selectedThread()
        if (thread && threadIsUnread(thread))
            bridge.markThreadRead(thread.key)
    }

    function selectMessage(handle) {
        const thread = conversationLogic.threadForMessage(bridge.threads, handle)
        if (!thread) return false
        const notification = pendingMessageHandle === handle
        showTab(messagesTab)
        selectedThreadKey = thread.key
        pendingMessageHandle = ""
        if (notification) {
            focusedMessageHandle = ""
            Qt.callLater(() => {
                if (root.selectedThreadKey !== thread.key || root.pendingMessageHandle
                        || !composer.visible || root.Controls.Overlay.overlay.activeFocus) return
                messageList.positionViewAtBeginning()
                if (composer.enabled) composer.forceActiveFocus()
            })
        }
        return true
    }

    function selectThreadKey(key) {
        showTab(messagesTab)
        if (threadByKey(key)) {
            selectedThreadKey = key
            pendingThreadKey = ""
            return true
        }
        pendingThreadKey = key
        bridge.refresh()
        return false
    }

    function openSearch() {
        searchDialog.open()
    }

    // Where a search_view target lives: conversation, message, contact or call.
    function openSearchTarget(target) {
        if (!target)
            return
        if (target.kind === "conversation") {
            focusedMessageHandle = ""
            selectThreadKey(target.thread_key)
        } else if (target.kind === "message") {
            // Cleared first, so picking the same hit again scrolls to it again.
            focusedMessageHandle = ""
            focusedMessageHandle = target.handle
            if (!selectMessage(target.handle))
                selectThreadKey(target.thread_key)
        } else if (target.kind === "contact") {
            showTab(contactsTab)
            bridge.openContact(target.contact_id)
        } else if (target.kind === "call") {
            focusedCallId = ""  // the same hit again scrolls to it again
            focusedCallId = target.call_id
            // Search covers every retained call; the page reads the newest.
            bridge.revealCall(target.call_id)
            openRecentCalls()
        }
    }

    // Message from the contact card: the existing direct conversation with
    // that number or address, else a new message to it.
    function messageAddress(address) {
        const threads = bridge.threads || []
        for (let index = 0; index < threads.length; ++index) {
            const thread = threads[index]
            if (!thread.is_group && (thread.recipients || []).length === 1
                    && thread.recipients[0] === address) {
                focusedMessageHandle = ""
                selectThreadKey(thread.key)
                return
            }
        }
        newMessageDialog.recipient = address
        newMessageDialog.open()
    }

    function dialable(value) {
        return String(value || "").replace(/[^0-9+*#]/g, "").slice(0, 32)
    }

    function htmlEscape(value) {
        return String(value || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
    }

    function previewLine(value) {
        // One calm line per conversation, however the message is formatted.
        return String(value || "").replace(/\s+/g, " ").trim()
    }

    function escapedRichText(value) {
        // SelectableLabel uses AutoText. The wrapper makes escaped entities
        // render as text instead of appearing literally as "&amp;".
        return "<span>" + value + "</span>"
    }

    function mapConnectionRefused() {
        const status = bridge.status || ({})
        return status.map_connection_refused === true
    }

    function leBondSuspect() {
        const status = bridge.status || ({})
        return status.le_bond_suspect === true
    }

    function retainedStorageUnavailable() {
        const status = bridge.status || ({})
        return status.daemon === true
            && status.storage_policy !== undefined
            && status.storage_policy !== "none"
            && status.storage_state !== "ready"
    }

    function storageDetail() {
        const status = bridge.status || ({})
        if (status.storage_detail)
            return status.storage_detail
        return qsTr("Local conversation history is unavailable.")
    }

    function openPhoneSettings() {
        // Utility pages belong in Kirigami's PageRow. Its modal layers are an
        // anchored StackView internally: animated pushes warn about those
        // anchors, while forcing an Immediate push can create an empty layer.
        if (iphoneSettingsPage !== null) {
            pageStack.currentIndex = pageStack.depth - 1
            return
        }
        iphoneSettingsPage = pageStack.push(iphonePageLoader.item)
    }

    function openPluginSettings() {
        openPhoneSettings()
        const page = iphonePageLoader.item as SettingsPage
        if (page)
            page.open("plugins")
    }

    function closePhoneSettings() {
        if (iphoneSettingsPage === null)
            return
        const page = iphoneSettingsPage
        iphoneSettingsPage = null
        pageStack.removePage(page)
    }

    // Tabs of the main page. Opt-in data is fetched only while its tab is
    // shown and forgotten when it is left.
    readonly property real paneHeaderHeight: Kirigami.Units.gridUnit * 3.5
    readonly property int messagesTab: 0
    readonly property int contactsTab: 1
    readonly property int callsTab: 2
    readonly property int notificationsTab: 3
    readonly property int photosTab: 4
    property int currentTab: messagesTab
    property bool contactsWatched: false
    property bool callHistoryWatched: false
    property bool notificationsWatched: false
    property bool photosWatched: false
    readonly property bool tabsVisible: root.visible && root.visibility !== Window.Minimized
        && root.iphoneSettingsPage === null && tabsContent.visible
    onCurrentTabChanged: {
        if (root.currentTab !== root.callsTab)
            root.focusedCallId = ""
        root.syncWatches()
        Qt.callLater(root.markSelectedThreadRead)
    }
    onTabsVisibleChanged: {
        root.syncWatches()
        Qt.callLater(root.markSelectedThreadRead)
    }

    function syncWatches() {
        const contacts = root.tabsVisible && root.currentTab === root.contactsTab
            && bridge.contactsSupported === true
        if (contacts !== root.contactsWatched) {
            root.contactsWatched = contacts
            bridge.watchContacts(contacts)
        }
        const calls = root.tabsVisible && root.currentTab === root.callsTab
            && bridge.callHistoryEnabled === true
        if (calls !== root.callHistoryWatched) {
            root.callHistoryWatched = calls
            bridge.watchCallHistory(calls)
        }
        const notifications = root.tabsVisible && root.currentTab === root.notificationsTab
        if (notifications !== root.notificationsWatched) {
            root.notificationsWatched = notifications
            bridge.watchNotifications(notifications)
        }
        const photos = root.tabsVisible && root.currentTab === root.photosTab
        if (photos !== root.photosWatched) {
            root.photosWatched = photos
            bridge.watchPhotos(photos)
        }
    }

    function showTab(tab) {
        closePhoneSettings()
        messagesPage.cardOpen = false
        pageStack.currentIndex = 0
        currentTab = tab
    }

    function openRecentCalls() {
        showTab(callsTab)
    }

    function togglePhoneSettings() {
        if (iphoneSettingsPage !== null)
            closePhoneSettings()
        else
            openPhoneSettings()
    }

    function warnAboutRosterChanges() {
        const thread = conversationLogic.nextRosterWarning(bridge.threads)
        if (!thread) return
        rosterChangedDialog.thread = thread
        rosterChangedDialog.open()
    }

    Connections {
        target: root.bridge

        function onThreadsChanged() {
            const selected = root.selectedThread()
            root.selectedThreadKey = selected ? selected.key : ""
            if (root.pendingMessageHandle !== "")
                root.selectMessage(root.pendingMessageHandle)
            if (root.pendingThreadKey !== "" && root.threadByKey(root.pendingThreadKey)) {
                root.selectedThreadKey = root.pendingThreadKey
                root.pendingThreadKey = ""
            }
            conversationLogic.retainDrafts(root.bridge.threads || [])
            root.warnAboutRosterChanges()
            root.markSelectedThreadRead()
        }

        function onDialLinkRequested(number, problem) {
            dialLinkDialog.request(number, problem)
        }

        // A refused call mute (no call audio yet, PipeWire unreadable).
        function onCallToastRequested(text) {
            root.showPassiveNotification(String(text || ""))
        }

        function onMessageOpenRequested(handle) {
            root.pendingThreadKey = ""
            root.pendingMessageHandle = handle
            if (!root.selectMessage(handle)) {
                if (composer.activeFocus) root.contentItem.forceActiveFocus()
                root.bridge.refresh()
            }
        }

        function onStatusChanged() {
            root.syncWatches()
        }

        function onSetupLoadedChanged() {
            if (root.bridge.setupLoaded && !root.bridge.configured && !root.firstRunRedirected) {
                root.firstRunRedirected = true
                root.openPhoneSettings()
                const page = iphonePageLoader.item as SettingsPage
                if (page) page.open("phone")
            }
        }

    }

    Shortcut {
        sequences: [StandardKey.Refresh]
        onActivated: root.bridge.refresh()
    }
    Shortcut {
        sequence: "Ctrl+Q"
        onActivated: Qt.quit()
    }
    Shortcut {
        sequence: "Ctrl+?"
        onActivated: shortcutsDialog.open()
    }
    Shortcut {
        objectName: "searchShortcut"
        sequences: ["Ctrl+K", StandardKey.Find]
        onActivated: root.openSearch()
    }

    // During an active call, 0-9, * and # (number pad included) are keypad
    // tones. Text fields claim printable keys first (ShortcutOverride), so
    // typing a message, a search or a number is unaffected.
    component ToneShortcut: Shortcut {
        required property string key
        sequences: root.toneSequences(key)
        enabled: (root.bridge.activeCallId || "") !== ""
        onActivated: root.bridge.pressCallTone(key)
    }
    function toneSequences(key: string): var {
        return key === "#" ? [key] : [key, "Num+" + key]
    }
    ToneShortcut { key: "1" }
    ToneShortcut { key: "2" }
    ToneShortcut { key: "3" }
    ToneShortcut { key: "4" }
    ToneShortcut { key: "5" }
    ToneShortcut { key: "6" }
    ToneShortcut { key: "7" }
    ToneShortcut { key: "8" }
    ToneShortcut { key: "9" }
    ToneShortcut { key: "0" }
    ToneShortcut { key: "*" }
    ToneShortcut { key: "#" }

    // Settings has its own navigation. Keep the inbox out of its sidebar.
    pageStack.defaultColumnWidth: root.width
    Binding {
        target: root.pageStack.globalToolBar
        property: "showNavigationButtons"
        when: root.iphoneSettingsPage !== null
        value: Kirigami.ApplicationHeaderStyle.NoNavigationButtons
    }
    pageStack.initialPage: messagesPage

    // Files dragged anywhere onto the window go to a "Send to…" target
    // (file_drop_view.py). Below the pages: a plugin card item that takes
    // files keeps its own DropArea.
    DropArea {
        id: windowDropArea
        objectName: "windowDropArea"
        anchors.fill: parent
        z: -1
        onEntered: drag => {
            if (!drag.hasUrls)
                drag.accepted = false
        }
        onDropped: drop => {
            if (!drop.hasUrls)
                return
            drop.acceptProposedAction()
            root.bridge.dropFiles(drop.urls)
        }
    }

    FileDropLayer {
        id: fileDropLayer
        anchors.fill: parent
        z: 1000
        bridge: root.bridge
        active: windowDropArea.containsDrag
        onPluginSettingsRequested: root.openPluginSettings()
    }

    Connections {
        target: root.bridge
        // Older or test bridges have no drop zone.
        ignoreUnknownSignals: true
        function onFileDropNotice(text, ok) {
            root.showPassiveNotification(text, ok ? "short" : "long")
        }
    }

    Kirigami.PromptDialog {
        id: rosterChangedDialog
        property var thread: null
        title: qsTr("Group Membership May Have Changed")
        subtitle: thread
            ? root.escapedRichText(
                qsTr("%1 sent a message to %2, but is not in BlueFerry's saved participant list. Replies are disabled until you review the list. This can also happen if you have multiple groups named %2, because BlueFerry cannot distinguish them.")
                    .arg(root.htmlEscape(thread.unexpected_sender || qsTr("Someone new")))
                    .arg(root.htmlEscape(thread.name))
              )
            : ""
        dialogType: Kirigami.PromptDialog.Warning
        standardButtons: Kirigami.Dialog.Cancel
        customFooterActions: [Kirigami.Action {
            text: qsTr("Review Participants")
            icon.name: "system-users"
            onTriggered: {
                const selected = rosterChangedDialog.thread
                rosterChangedDialog.close()
                groupParticipantsDialog.request(selected, "")
            }
        }]
    }

    Kirigami.PromptDialog {
        id: clearDialog
        title: qsTr("Clear Local History?")
        subtitle: qsTr("This deletes local message history and group metadata. Nothing is deleted from the iPhone.")
        dialogType: Kirigami.PromptDialog.Warning
        standardButtons: Kirigami.Dialog.Cancel
        customFooterActions: [Kirigami.Action {
            text: qsTr("Clear History")
            icon.name: "edit-clear-history"
            onTriggered: {
                root.bridge.clearHistory()
                clearDialog.close()
            }
        }]
    }

    Kirigami.PromptDialog {
        id: storageResetDialog
        objectName: "storageResetDialog"
        title: qsTr("Reset Local Storage?")
        subtitle: qsTr("This permanently deletes local message history, cached contacts, call history and conversation preferences, and replaces BlueFerry's keyring key. Nothing is deleted from the iPhone.")
        dialogType: Kirigami.PromptDialog.Warning
        standardButtons: Kirigami.Dialog.Cancel
        customFooterActions: [Kirigami.Action {
            text: qsTr("Erase and Start Over")
            icon.name: "edit-delete"
            onTriggered: {
                root.bridge.resetStorage()
                storageResetDialog.close()
            }
        }]
    }

    Kirigami.PromptDialog {
        id: deleteThreadsDialog
        property string threadKey: ""
        title: qsTr("Delete Conversation?")
        subtitle: qsTr("This permanently deletes this local message history and group metadata. Nothing is deleted from your iPhone. A new message can create the conversation again.")
        dialogType: Kirigami.PromptDialog.Warning
        standardButtons: Kirigami.Dialog.Cancel
        customFooterActions: [Kirigami.Action {
            text: qsTr("Delete Locally")
            icon.name: "edit-delete"
            enabled: !root.bridge.busy
            onTriggered: {
                root.bridge.deleteThreads([deleteThreadsDialog.threadKey])
                deleteThreadsDialog.close()
            }
        }]
    }

    Controls.Menu {
        id: threadContextMenu
        property string threadKey: ""

        Controls.MenuItem {
            text: {
                const thread = root.threadByKey(threadContextMenu.threadKey)
                return thread && thread.starred
                    ? qsTr("Unstar Conversation") : qsTr("Star Conversation")
            }
            icon.name: {
                const thread = root.threadByKey(threadContextMenu.threadKey)
                return thread && thread.starred
                    ? "non-starred-symbolic" : "starred-symbolic"
            }
            onTriggered: {
                const thread = root.threadByKey(threadContextMenu.threadKey)
                root.bridge.setThreadStarred(
                    threadContextMenu.threadKey,
                    !(thread && thread.starred)
                )
            }
        }
        Controls.MenuItem {
            text: qsTr("Delete Conversation")
            icon.name: "edit-delete"
            onTriggered: {
                deleteThreadsDialog.threadKey = threadContextMenu.threadKey
                deleteThreadsDialog.open()
            }
        }
    }

    PhoneSettingsDialogs {
        id: phoneSettingsDialogs
        anchors.fill: parent
        bridge: root.bridge
    }

    Kirigami.PromptDialog {
        id: shortcutsDialog
        title: qsTr("Keyboard Shortcuts")
        subtitle: qsTr("Search — Ctrl+K or Ctrl+F\nRefresh — Ctrl+R\nQuit — Ctrl+Q\nKeyboard Shortcuts — Ctrl+?")
        standardButtons: Kirigami.Dialog.Close
    }

    GroupConfirmationDialog {
        id: confirmGroupDialog
        objectName: "confirmGroupDialog"
        bridge: root.bridge
    }

    SenderConfirmationDialog {
        id: confirmSenderDialog
        objectName: "confirmSenderDialog"
        bridge: root.bridge
    }

    GroupParticipantsDialog {
        id: groupParticipantsDialog
        objectName: "groupParticipantsDialog"
        bridge: root.bridge
    }

    NewMessageDialog {
        id: newMessageDialog
        objectName: "newMessageDialog"
        bridge: root.bridge
    }

    SearchDialog {
        id: searchDialog
        objectName: "searchDialog"
        bridge: root.bridge
        onTargetActivated: target => root.openSearchTarget(target)
    }

    // A clicked tel:/callto: link or a contact card's Call; asks before
    // dialing, and explains when calls are off, so it exists whether or not
    // calls are enabled.
    DialLinkDialog {
        id: dialLinkDialog
        bridge: root.bridge
        onPhoneSettingsRequested: root.openPhoneSettings()
    }

    component WorkspaceTab: Controls.TabButton {
        id: tab
        implicitHeight: Kirigami.Units.gridUnit * 2.2
        width: (mainTabs.availableWidth - mainTabs.spacing * (mainTabs.count - 1))
            / Math.max(1, mainTabs.count)
        contentItem: RowLayout {
            Item { Layout.fillWidth: true }
            Kirigami.Icon {
                source: tab.icon.name
                implicitWidth: Kirigami.Units.iconSizes.small
                implicitHeight: implicitWidth
            }
            Controls.Label {
                visible: tab.display !== Controls.AbstractButton.IconOnly
                text: tab.text
                font: tab.font
                elide: Text.ElideRight
            }
            Item { Layout.fillWidth: true }
        }
        display: width < Kirigami.Units.gridUnit * 7.5
            ? Controls.AbstractButton.IconOnly : Controls.AbstractButton.TextBesideIcon
        Controls.ToolTip.visible: hovered && display === Controls.AbstractButton.IconOnly
        Controls.ToolTip.text: text
        font.weight: checked ? Font.DemiBold : Font.Normal
        background: Rectangle {
            radius: Kirigami.Units.cornerRadius * 2
            color: Qt.alpha(Kirigami.Theme.highlightColor,
                tab.checked ? 0.20 : tab.hovered ? 0.09 : 0)
            border.width: tab.visualFocus ? 2 : 0
            border.color: Kirigami.Theme.highlightColor
        }
    }

    Kirigami.Page {
        id: messagesPage
        objectName: "messagesPage"
        visible: false
        title: qsTr("BlueFerry")
        padding: 0
        // The phone panel shares space with the tabs on wide windows.
        property bool compact: width < Kirigami.Units.gridUnit * 56
        property bool cardOpen: false
        property bool narrow: messagesSplit.width < Kirigami.Units.gridUnit * 30
        property var thread: root.selectedThread()

        actions: [
            Kirigami.Action {
                objectName: "phonePanelAction"
                text: root.bridge.phoneConnection || qsTr("Phone")
                tooltip: qsTr("Phone controls")
                icon.name: "smartphone"
                checkable: true
                checked: messagesPage.cardOpen
                displayHint: messagesPage.compact ? Kirigami.DisplayHint.IconOnly
                    : Kirigami.DisplayHint.KeepVisible
                onToggled: messagesPage.cardOpen = checked
            },
            Kirigami.Action {
                text: qsTr("Search")
                icon.name: "edit-find"
                displayHint: Kirigami.DisplayHint.IconOnly
                visible: root.bridge.searchSupported === true
                onTriggered: root.openSearch()
            },
            Kirigami.Action {
                text: qsTr("New Message")
                icon.name: "list-add"
                displayHint: Kirigami.DisplayHint.IconOnly
                onTriggered: newMessageDialog.open()
            },
            Kirigami.Action {
                text: qsTr("Settings")
                icon.name: "configure"
                displayHint: Kirigami.DisplayHint.IconOnly
                onTriggered: root.togglePhoneSettings()
            }
        ]

        ColumnLayout {
            anchors.fill: parent
            spacing: 0

                Kirigami.InlineMessage {
                    Layout.fillWidth: true
                    visible: root.bridge.errorText !== ""
                    text: root.htmlEscape(root.bridge.errorText)
                    type: Kirigami.MessageType.Error
                    position: Kirigami.InlineMessage.Position.Header
                    actions: [
                        Kirigami.Action {
                            text: qsTr("Open iPhone Settings")
                            onTriggered: root.openPhoneSettings()
                        }
                    ]
                }

                Kirigami.InlineMessage {
                    Layout.fillWidth: true
                    visible: root.mapConnectionRefused()
                    text: qsTr("iPhone is refusing message connections; is it connected to another computer?")
                    type: Kirigami.MessageType.Warning
                    position: Kirigami.InlineMessage.Position.Header
                    actions: [
                        Kirigami.Action {
                            text: qsTr("Open iPhone Settings")
                            onTriggered: root.openPhoneSettings()
                        }
                    ]
                }

                Kirigami.InlineMessage {
                    // The iPhone is out of reach, a profile is stuck, or
                    // bluetoothd does not answer; plain automatic
                    // reconnecting does not get a banner.
                    objectName: "reconnectMessage"
                    Layout.fillWidth: true
                    visible: root.bridge.configured === true
                        && (root.bridge.reconnect || ({})).attention === true
                    text: root.htmlEscape((root.bridge.reconnect || ({})).hint || "")
                    type: root.bridge.status.bluez_unresponsive === true
                        ? Kirigami.MessageType.Error
                        : Kirigami.MessageType.Warning
                    position: Kirigami.InlineMessage.Position.Header
                    actions: [
                        Kirigami.Action {
                            objectName: "reconnectAction"
                            visible: root.bridge.status.bluez_unresponsive !== true
                                && root.bridge.reconnect.offered === true
                            text: qsTr("Reconnect")
                            icon.name: "view-refresh"
                            onTriggered: root.bridge.reconnectPhone()
                        }
                    ]
                }

                Kirigami.InlineMessage {
                    objectName: "leBondSuspectMessage"
                    Layout.fillWidth: true
                    visible: root.leBondSuspect()
                    text: qsTr("iPhone notifications keep failing to connect; the Bluetooth pairing may be outdated. On the iPhone, open Settings > Bluetooth and forget this computer; then forget the iPhone here and pair again.")
                    type: Kirigami.MessageType.Warning
                    position: Kirigami.InlineMessage.Position.Header
                    actions: [
                        Kirigami.Action {
                            text: qsTr("Open iPhone Settings")
                            onTriggered: root.openPhoneSettings()
                        }
                    ]
                }

                Kirigami.InlineMessage {
                    Layout.fillWidth: true
                    visible: root.retainedStorageUnavailable()
                    text: root.htmlEscape(root.storageDetail())
                    type: Kirigami.MessageType.Warning
                    position: Kirigami.InlineMessage.Position.Header
                    actions: [
                        Kirigami.Action {
                            visible: root.bridge.status.storage_policy === "encrypted"
                            text: qsTr("Unlock Local Data")
                            icon.name: "document-decrypt"
                            enabled: !root.bridge.busy
                            onTriggered: root.bridge.unlockStorage()
                        },
                        Kirigami.Action {
                            text: qsTr("Open Settings")
                            onTriggered: root.openPhoneSettings()
                        }
                    ]
                }

                RowLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 0

                    PhoneCard {
                        bridge: root.bridge
                        Layout.fillHeight: true
                        Layout.fillWidth: messagesPage.compact
                        Layout.preferredWidth: messagesPage.compact
                            ? messagesPage.width : Kirigami.Units.gridUnit * 17
                        visible: messagesPage.cardOpen
                    }

                    Kirigami.Separator {
                        Layout.fillHeight: true
                        visible: !messagesPage.compact && messagesPage.cardOpen
                    }

                    ColumnLayout {
                        id: tabsContent
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        visible: !messagesPage.compact || !messagesPage.cardOpen
                        spacing: 0

                        Controls.TabBar {
                            id: mainTabs
                            padding: Kirigami.Units.smallSpacing
                            spacing: Kirigami.Units.smallSpacing
                            background: Rectangle { color: Kirigami.Theme.alternateBackgroundColor }
                            objectName: "mainTabs"
                            Layout.fillWidth: true
                            currentIndex: root.currentTab
                            onCurrentIndexChanged: root.currentTab = currentIndex

                            WorkspaceTab {
                                objectName: "messagesTabButton"
                                text: qsTr("Messages")
                                icon.name: "dialog-messages"
                            }
                            WorkspaceTab {
                                objectName: "contactsTabButton"
                                text: qsTr("Contacts")
                                icon.name: "view-pim-contacts"
                            }
                            WorkspaceTab {
                                objectName: "callsTabButton"
                                text: qsTr("Calls")
                                icon.name: "call-start"
                            }
                            WorkspaceTab {
                                objectName: "notificationsTabButton"
                                text: qsTr("Notifications")
                                icon.name: "notifications"
                            }
                            WorkspaceTab {
                                objectName: "photosTabButton"
                                text: qsTr("Photos")
                                icon.name: "folder-pictures"
                            }
                        }

                        StackLayout {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            currentIndex: root.currentTab

                            Controls.SplitView {
                                id: messagesSplit
                                objectName: "messagesSplit"
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                orientation: Qt.Horizontal

                                handle: Item {
                                    implicitWidth: messagesPage.narrow
                                        ? 0 : Kirigami.Units.smallSpacing
                                    visible: !messagesPage.narrow

                                    Kirigami.Separator {
                                        anchors.centerIn: parent
                                        height: parent.height
                                    }
                                }

                                ColumnLayout {
                                    objectName: "threadPane"
                                    Controls.SplitView.fillWidth: messagesPage.narrow
                                    Controls.SplitView.preferredWidth: messagesPage.narrow
                                        ? messagesSplit.width : Math.min(messagesSplit.width * 0.38, Kirigami.Units.gridUnit * 19)
                                    Controls.SplitView.minimumWidth: messagesPage.narrow
                                        ? 0 : Kirigami.Units.gridUnit * 12
                                    visible: !messagesPage.narrow || root.selectedThreadKey === ""
                                    spacing: 0

                                    Kirigami.SearchField {
                                        id: conversationFilter
                                        objectName: "conversationFilter"
                                        Layout.fillWidth: true
                                        Layout.margins: Kirigami.Units.largeSpacing
                                        Layout.bottomMargin: 0
                                        placeholderText: qsTr("Find a conversation")
                                        Keys.onEscapePressed: clear()
                                        onAccepted: {
                                            if (!threadList.count) return
                                            root.pendingMessageHandle = ""
                                            root.focusedMessageHandle = ""
                                            root.selectedThreadKey = threadList.rows[0].key
                                            composer.forceActiveFocus()
                                        }
                                    }
                                    Item {
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: Kirigami.Units.gridUnit * 2.5
                                        FilterBar {
                                            objectName: "threadFilter"
                                            anchors.centerIn: parent
                                            segmentWidth: Math.floor((parent.width - Kirigami.Units.largeSpacing * 2) / 3)
                                            options: [
                                                { "key": "all", "label": qsTr("All") },
                                                { "key": "unread", "label": qsTr("Unread") },
                                                { "key": "starred", "label": qsTr("Starred") }
                                            ]
                                            current: root.threadFilter
                                            onPicked: key => root.threadFilter = key
                                        }
                                    }
                                    Kirigami.Separator { Layout.fillWidth: true }

                                    ListView {
                                        id: threadList
                                        objectName: "threadList"
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        clip: true
                                        // A new array resets the viewport even for a read receipt.
                                        readonly property var rows: root.visibleThreads()
                                        model: rows.length
                                        currentIndex: -1
                                        topMargin: Kirigami.Units.smallSpacing
                                        bottomMargin: Kirigami.Units.smallSpacing
                                        leftMargin: Kirigami.Units.smallSpacing
                                        rightMargin: Kirigami.Units.smallSpacing
                                        spacing: Kirigami.Units.smallSpacing / 2
                                        Controls.ScrollBar.vertical: Controls.ScrollBar {}

                                        delegate: ListRow {
                                            id: threadDelegate
                                            objectName: "threadDelegate"
                                            required property int index
                                            readonly property var modelData: threadList.rows[index]
                                                || {key: "", name: "", messages: [], recipients: [], is_group: false}
                                            readonly property var lastMessage: modelData.messages.length
                                                ? modelData.messages[modelData.messages.length - 1] : null
                                            partPrefix: "thread"
                                            avatarSize: Kirigami.Units.gridUnit * 2.2
                                            topPadding: Kirigami.Units.largeSpacing * 1.3
                                            highlighted: root.selectedThreadKey === modelData.key
                                            readonly property bool hasDraft: conversationLogic.hasDraft(modelData.key)
                                            bold: unread || highlighted
                                            unread: root.threadIsUnread(modelData)
                                            title: threadDelegate.modelData.name
                                            emphasizeMeta: hasDraft
                                            meta: hasDraft ? qsTr("Draft") : modelData.inbox_timestamp
                                                || (lastMessage ? lastMessage.display_timestamp || "" : "")
                                            subtitle: {
                                                if (!lastMessage) return qsTr("No Messages")
                                                const sender = lastMessage.outgoing ? qsTr("You")
                                                    : (modelData.is_group ? lastMessage.sender : "")
                                                return root.previewLine((sender ? sender + ": " : "") + lastMessage.body)
                                            }
                                            pinActions: threadDelegate.modelData.starred === true
                                            leading: Component {
                                                ContactAvatar {
                                                    bridge: root.bridge
                                                    displayName: threadDelegate.modelData.name
                                                    group: threadDelegate.modelData.is_group
                                                    address: !threadDelegate.modelData.is_group
                                                        && threadDelegate.modelData.reply_ready !== false
                                                        && threadDelegate.modelData.recipients.length === 1
                                                        ? threadDelegate.modelData.recipients[0] : ""
                                                }
                                            }
                                            onClicked: {
                                                root.pendingMessageHandle = ""
                                                root.focusedMessageHandle = ""
                                                root.selectedThreadKey = modelData.key
                                            }

                                            Controls.ToolButton {
                                                icon.name: threadDelegate.modelData.starred
                                                    ? "starred-symbolic" : "non-starred-symbolic"
                                                text: threadDelegate.modelData.starred
                                                    ? qsTr("Unstar Conversation")
                                                    : qsTr("Star Conversation")
                                                display: Controls.AbstractButton.IconOnly
                                                Accessible.name: text
                                                Controls.ToolTip.text: text
                                                Controls.ToolTip.visible: hovered
                                                onClicked: root.bridge.setThreadStarred(
                                                    threadDelegate.modelData.key,
                                                    !threadDelegate.modelData.starred
                                                )
                                            }
                                            TapHandler {
                                                // ListRow's default children belong to its
                                                // trailing actions; handle the whole row here.
                                                parent: threadDelegate
                                                acceptedButtons: Qt.RightButton
                                                onTapped: eventPoint => {
                                                    threadContextMenu.threadKey = threadDelegate.modelData.key
                                                    threadContextMenu.popup(
                                                        threadDelegate,
                                                        eventPoint.position.x,
                                                        eventPoint.position.y
                                                    )
                                                }
                                            }
                                        }

                                        EmptyState {
                                            anchors.centerIn: parent
                                            visible: threadList.count === 0
                                            helpfulAction: conversationFilter.text.trim() ? clearFilter
                                                : root.threadFilter !== "all" ? showAllThreads
                                                : messagesPage.narrow ? startChat : null
                                            Kirigami.Action {
                                                id: clearFilter
                                                text: qsTr("Clear Search")
                                                onTriggered: {
                                                    conversationFilter.clear()
                                                    conversationFilter.forceActiveFocus()
                                                }
                                            }
                                            Kirigami.Action {
                                                id: showAllThreads
                                                text: qsTr("Show All")
                                                onTriggered: root.threadFilter = "all"
                                            }
                                            icon.name: root.threadFilter !== "all" ? "view-filter" : "mail-message-new"
                                            text: conversationFilter.text.trim() ? qsTr("No matching conversations")
                                                : root.threadFilter === "unread" && (root.bridge.threads || []).length > 0
                                                ? qsTr("No Unread Conversations")
                                                : root.threadFilter === "starred" && (root.bridge.threads || []).length > 0
                                                ? qsTr("No Starred Conversations")
                                                : root.bridge.status.storage_policy === "none"
                                                ? qsTr("Conversation History Disabled")
                                                : root.retainedStorageUnavailable()
                                                    ? qsTr("Conversation History Unavailable")
                                                    : qsTr("No Conversations Yet")
                                            explanation: conversationFilter.text.trim() ? qsTr("Try another name or number.")
                                                : root.threadFilter !== "all" && (root.bridge.threads || []).length > 0
                                                ? qsTr("Choose All to see every conversation.")
                                                : root.bridge.status.storage_policy === "none"
                                                ? qsTr("Local messages are not being retained. Choose a storage option in Settings to keep conversation history.")
                                                : root.retainedStorageUnavailable()
                                                    ? root.storageDetail()
                                                    : qsTr("New iPhone messages will appear here.")
                                        }
                                    }
                                }

                                ColumnLayout {
                                    objectName: "chatPane"
                                    Kirigami.Theme.colorSet: Kirigami.Theme.View
                                    Kirigami.Theme.inherit: false
                                    Controls.SplitView.fillWidth: true
                                    Controls.SplitView.minimumWidth: messagesPage.narrow
                                        ? 0 : Kirigami.Units.gridUnit * 18
                                    visible: !messagesPage.narrow || root.selectedThreadKey !== ""
                                    spacing: 0

                                    RowLayout {
                                        id: chatHeader
                                        objectName: "chatHeader"
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: root.paneHeaderHeight
                                        Layout.leftMargin: messagesPage.narrow ? Kirigami.Units.smallSpacing
                                                                              : Kirigami.Units.largeSpacing * 2
                                        Layout.rightMargin: Kirigami.Units.smallSpacing
                                        spacing: Kirigami.Units.largeSpacing

                                        Controls.ToolButton {
                                            visible: messagesPage.narrow
                                            icon.name: "go-previous"
                                            text: qsTr("Back")
                                            display: Controls.AbstractButton.IconOnly
                                            Accessible.name: text
                                            Controls.ToolTip.text: text
                                            Controls.ToolTip.visible: hovered
                                            onClicked: root.selectedThreadKey = ""
                                        }
                                        ContactAvatar {
                                            Layout.preferredWidth: Kirigami.Units.iconSizes.medium
                                            Layout.preferredHeight: Kirigami.Units.iconSizes.medium
                                            visible: messagesPage.thread !== null
                                            bridge: root.bridge
                                            displayName: messagesPage.thread ? messagesPage.thread.name : ""
                                            group: messagesPage.thread !== null && messagesPage.thread.is_group
                                            address: messagesPage.thread !== null && !messagesPage.thread.is_group
                                                && messagesPage.thread.reply_ready !== false
                                                && messagesPage.thread.recipients.length === 1
                                                ? messagesPage.thread.recipients[0] : ""
                                        }
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 0
                                            Kirigami.Heading {
                                                objectName: "chatTitle"
                                                Layout.fillWidth: true
                                                level: 2
                                                text: messagesPage.thread ? messagesPage.thread.name : qsTr("Conversation")
                                                textFormat: Text.PlainText
                                                elide: Text.ElideRight
                                            }
                                            Controls.Label {
                                                objectName: "chatSubtitle"
                                                Layout.fillWidth: true
                                                visible: messagesPage.thread !== null && !messagesPage.thread.is_group
                                                text: visible ? qsTr("Reply to: %1").arg(messagesPage.thread.recipients.join(", ")) : ""
                                                textFormat: Text.PlainText
                                                elide: Text.ElideRight
                                                font: Kirigami.Theme.smallFont
                                                color: Qt.alpha(Kirigami.Theme.textColor, 0.72)
                                            }
                                        }
                                        Controls.ToolButton {
                                            visible: messagesPage.thread !== null
                                                && (messagesPage.thread.group_origin === "named"
                                                    || messagesPage.thread.group_origin === "unnamed")
                                            icon.name: "system-users"
                                            text: qsTr("Edit Group Participants")
                                            display: Controls.AbstractButton.IconOnly
                                            Accessible.name: text
                                            Controls.ToolTip.text: text
                                            Controls.ToolTip.visible: hovered
                                            onClicked: {
                                                groupParticipantsDialog.request(messagesPage.thread, "")
                                            }
                                        }
                                    }
                                    Kirigami.Separator { Layout.fillWidth: true }

                                    Controls.Label {
                                        Layout.fillWidth: true
                                        Layout.leftMargin: Kirigami.Units.largeSpacing
                                        Layout.rightMargin: Kirigami.Units.largeSpacing
                                        Layout.topMargin: Kirigami.Units.smallSpacing
                                        visible: messagesPage.thread !== null
                                            && messagesPage.thread.messages_truncated === true
                                        text: qsTr("Showing recent messages. Older messages remain in local history.")
                                        horizontalAlignment: Text.AlignHCenter
                                        wrapMode: Text.Wrap
                                        font: Kirigami.Theme.smallFont
                                        color: Kirigami.Theme.disabledTextColor
                                    }

                                    ListView {
                                        id: messageList
                                        objectName: "messageList"
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        clip: true
                                        spacing: Kirigami.Units.largeSpacing
                                        Layout.bottomMargin: Kirigami.Units.largeSpacing
                                        // Lay out from the newest bubble on the first frame.
                                        verticalLayoutDirection: ListView.BottomToTop
                                        Layout.topMargin: Kirigami.Units.largeSpacing
                                        readonly property var messages: messagesPage.thread
                                            ? messagesPage.thread.messages : []
                                        readonly property string threadKey: messagesPage.thread
                                            ? messagesPage.thread.key : ""
                                        model: messages.length
                                        onThreadKeyChanged: positionViewAtBeginning()
                                        Controls.ScrollBar.vertical: Controls.ScrollBar {}
                                        // A message picked in the search is shown in the
                                        // middle once (it stays marked); otherwise, and on
                                        // every later change, the newest message is.
                                        readonly property string focusHandle: root.focusedMessageHandle
                                        property bool focusPending: false
                                        onFocusHandleChanged: {
                                            focusPending = focusHandle !== ""
                                            Qt.callLater(settle)
                                        }

                                        function settle() {
                                            if (focusPending) {
                                                for (let index = 0; index < messages.length; ++index) {
                                                    if (messages[index].handle === focusHandle) {
                                                        focusPending = false
                                                        const row = messages.length - 1 - index
                                                        positionViewAtIndex(row, ListView.Center)
                                                        // A distant hit first uses estimated row heights.
                                                        const hit = itemAtIndex(row)
                                                        if (hit) Qt.callLater(() => {
                                                            if (hit && hit.modelData.handle === focusHandle)
                                                                positionViewAtIndex(row, ListView.Center)
                                                        })
                                                        return
                                                    }
                                                }
                                            }
                                            positionViewAtBeginning()
                                        }

                                        delegate: Item {
                                            id: messageDelegate
                                            required property int index
                                            readonly property var modelData: messageList.messages[
                                                messageList.messages.length - 1 - index]
                                                || {body: "", outgoing: false, sender: ""}
                                            width: messageList.width
                                            height: dayLabel.height + bubble.implicitHeight

                                            Controls.Label {
                                                id: dayLabel
                                                anchors.horizontalCenter: parent.horizontalCenter
                                                height: text ? implicitHeight + Kirigami.Units.largeSpacing * 2 : 0
                                                verticalAlignment: Text.AlignVCenter
                                                text: messageDelegate.modelData.display_day || ""
                                                textFormat: Text.PlainText
                                                font.weight: Font.DemiBold
                                                color: Qt.alpha(Kirigami.Theme.textColor, 0.72)
                                            }

                                            Rectangle {
                                                objectName: "focusedMessageMark"
                                                anchors.fill: parent
                                                visible: messageList.focusHandle !== ""
                                                    && messageDelegate.modelData.handle === messageList.focusHandle
                                                color: Qt.alpha(Kirigami.Theme.highlightColor, 0.15)
                                                radius: Kirigami.Units.cornerRadius
                                            }

                                            MessageBubble {
                                                id: bubble
                                                y: dayLabel.height
                                                message: messageDelegate.modelData
                                                availableWidth: messageList.width - Kirigami.Units.largeSpacing * 2
                                                showSender: messagesPage.thread !== null
                                                    && messagesPage.thread.is_group
                                                anchors.right: messageDelegate.modelData.outgoing ? parent.right : undefined
                                                anchors.left: messageDelegate.modelData.outgoing ? undefined : parent.left
                                                anchors.leftMargin: Kirigami.Units.largeSpacing * 2
                                                anchors.rightMargin: Kirigami.Units.largeSpacing * 2
                                            }
                                        }

                                        EmptyState {
                                            anchors.centerIn: parent
                                            visible: messagesPage.thread === null || messageList.count === 0
                                            icon.name: "dialog-messages"
                                            text: messagesPage.thread !== null ? qsTr("No Messages")
                                                : root.bridge.threads.length ? qsTr("Select a Conversation")
                                                : qsTr("Start a Conversation")
                                            helpfulAction: messagesPage.thread === null ? startChat : null
                                            Kirigami.Action {
                                                id: startChat
                                                objectName: "startConversation"
                                                text: qsTr("New Message")
                                                icon.name: "mail-message-new"
                                                onTriggered: newMessageDialog.open()
                                            }
                                        }

                                        onCountChanged: Qt.callLater(settle)
                                        onMessagesChanged: if (focusPending) Qt.callLater(settle)
                                    }

                                    Kirigami.InlineMessage {
                                        Layout.fillWidth: true
                                        Layout.margins: Kirigami.Units.smallSpacing
                                        visible: messagesPage.thread !== null
                                            && messagesPage.thread.participants_required === true
                                        type: Kirigami.MessageType.Information
                                        text: messagesPage.thread
                                            ? messagesPage.thread.roster_changed
                                                ? root.escapedRichText(
                                                    qsTr("%1 is not in BlueFerry's saved participant list for %2. Review the list before replying.")
                                                        .arg(root.htmlEscape(messagesPage.thread.unexpected_sender || qsTr("Someone new")))
                                                        .arg(root.htmlEscape(messagesPage.thread.name))
                                                  )
                                                : root.escapedRichText(
                                                    qsTr("%1 has sent a message to the group %2. BlueFerry needs its participant list before you can reply.")
                                                        .arg(root.htmlEscape(messagesPage.thread.prompt_sender || qsTr("Someone")))
                                                        .arg(root.htmlEscape(messagesPage.thread.name))
                                                  )
                                            : ""
                                        actions: [Kirigami.Action {
                                            text: qsTr("Add Participants")
                                            icon.name: "list-add-user"
                                            onTriggered: {
                                                groupParticipantsDialog.request(messagesPage.thread, "")
                                            }
                                        }]
                                    }

                                    Kirigami.Separator {
                                        Layout.fillWidth: true
                                        visible: messagesPage.thread !== null
                                    }

                                    RowLayout {
                                        objectName: "composerRow"
                                        visible: messagesPage.thread !== null
                                        Layout.fillWidth: true
                                        Layout.margins: Kirigami.Units.largeSpacing * 1.5
                                        spacing: Kirigami.Units.largeSpacing

                                        ExpandingMessageComposer {
                                            id: composer
                                            objectName: "messageComposer"
                                            Connections {
                                                target: root.bridge
                                                function onThreadSendSucceeded(key: string, body: string): void {
                                                    conversationLogic.replySent(key, body, composer)
                                                }
                                            }
                                            placeholderText: qsTr("Write a Message")
                                            // Send asks for unconfirmed group members first.
                                            enabled: conversationLogic.canCompose(messagesPage.thread)
                                                && !root.bridge.busy
                                            Accessible.name: qsTr("Message Text")
                                            onAccepted: if (sendButton.enabled) sendButton.clicked()
                                        }
                                        Controls.Button {
                                            id: sendButton
                                            objectName: "sendButton"
                                            Layout.minimumHeight: composer.Layout.minimumHeight
                                            Layout.minimumWidth: Kirigami.Units.gridUnit * 4
                                            contentItem: Controls.Label {
                                                text: sendButton.text
                                                color: sendButton.enabled ? "white" : Kirigami.Theme.disabledTextColor
                                                font.weight: Font.DemiBold
                                                horizontalAlignment: Text.AlignHCenter
                                                verticalAlignment: Text.AlignVCenter
                                            }
                                            background: Rectangle {
                                                radius: Kirigami.Units.cornerRadius * 3
                                                color: !sendButton.enabled ? Kirigami.Theme.alternateBackgroundColor
                                                    : sendButton.down ? "#183f7c"
                                                    : sendButton.hovered ? "#306ecb" : "#245baf"
                                                border.width: sendButton.visualFocus ? 2 : 0
                                                border.color: Kirigami.Theme.focusColor
                                            }
                                            Layout.alignment: Qt.AlignBottom
                                            text: qsTr("Send")
                                            enabled: composer.enabled && composer.text.trim() !== ""
                                            Accessible.name: qsTr("Send Message")
                                            onClicked: {
                                                root.bridge.sendThread(
                                                    messagesPage.thread.key,
                                                    composer.text,
                                                    false
                                                )
                                            }
                                        }
                                    }
                                }
                            }

                            ContactsTab {
                                bridge: root.bridge
                                // Asks first, like a tel: link (dialLinkDialog).
                                onCallRequested: number => root.bridge.requestDialLink(
                                    "tel:" + root.dialable(number))
                                onMessageRequested: address => root.messageAddress(address)
                            }

                            CallsTab {
                                bridge: root.bridge
                                focusedCallId: root.focusedCallId
                                onSettingsRequested: {
                                    root.openPhoneSettings()
                                    const page = iphonePageLoader.item as SettingsPage
                                    if (page) page.open("calls")
                                }
                                onMessageRequested: address => {
                                    newMessageDialog.recipient = address
                                    newMessageDialog.open()
                                }
                            }

                            Item {
                                NotificationsTab {
                                    anchors.centerIn: parent
                                    width: Math.min(parent.width, Kirigami.Units.gridUnit * 41)
                                    height: parent.height
                                    bridge: root.bridge
                                }
                            }

                            PhotosTab {
                                bridge: root.bridge
                            }
                        }
                    }
                }
        }
    }

    Component {
        id: aboutPage

        Kirigami.AboutPage {
            aboutData: ({
                displayName: qsTr("BlueFerry"),
                productName: "BlueFerry",
                componentName: "BlueFerry",
                shortDescription: qsTr("Messages, contacts, and notifications from a paired iPhone"),
                homepage: "https://github.com/erikwb/blueferry",
                bugAddress: "https://github.com/erikwb/blueferry/issues",
                version: root.bridge.version,
                otherText: "",
                authors: [],
                credits: [],
                translators: [],
                licenses: [{name: "GPL-2.0-or-later", text: "", spdx: "GPL-2.0-or-later"}],
                copyrightStatement: qsTr("Copyright © 2026 Erik Bourget <erik@ebourget.net>\nCopyright © 2026 Gabe Shatunovsky <gabriel@shatunovsky.com>"),
                desktopFileName: "io.weirdware.BlueFerry.Qt"
            })
        }
    }

    Loader {
        id: iphonePageLoader
        // PageRow creates Component-backed pages under an internal QtObject.
        // Keep this page visually parented and alive so Qt does not warn while
        // Kirigami is still incubating its toolbar delegates.
        asynchronous: false
        visible: false
        sourceComponent: iphonePageComponent
    }

    Component {
        id: iphonePageComponent

        SettingsPage {
            bridge: root.bridge
            onCloseRequested: root.closePhoneSettings()
            onClearHistoryRequested: clearDialog.open()
            onStorageResetRequested: storageResetDialog.open()
            onShortcutsRequested: shortcutsDialog.open()
            onAboutRequested: {
                root.closePhoneSettings()
                root.pageStack.layers.push(aboutPage)
            }
            onBluetoothRestartRequested: phoneSettingsDialogs.requestBluetoothRestart()
            onPairingIssueRequested: phoneSettingsDialogs.showPairingIssue()
            onForgetRequested: mac => phoneSettingsDialogs.requestForget(mac)
            onStoragePolicyRequested: policy => phoneSettingsDialogs.requestStoragePolicy(policy)
            onPairingRequested: (mac, paired, compatibilityMode, explicitPairing) =>
                phoneSettingsDialogs.requestPairing(mac, paired, compatibilityMode, explicitPairing)
        }
    }
}
