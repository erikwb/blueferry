pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io

ShellRoot {
  id: root
  property var threads: []
  property var contactResults: []
  property string selectedThreadKey: ""
  property string pendingThreadKey: ""
  property string pendingMessageHandle: ""
  property var groupParticipantsThread: null
  // The confirm-members editor's {name, address} rows, and the reply it holds
  // back until the members are saved ("" when only editing them).
  property var participantEntries: []
  property string groupParticipantsDraft: ""
  property var rosterChangedThread: null
  // A reply held while asking whether it goes to the sender only, and the
  // conversation as shown when it asked.
  property var senderConfirmThread: null
  property string senderConfirmDraft: ""
  property string errorText: ""
  property bool phoneSettingsVisible: false
  property var backendStatus: ({})
  // Opt-in iPhone now playing as reduced by the bridge; empty while off.
  property var nowPlaying: ({})
  // Running calls as reduced by the bridge (call card wording, duration
  // included); empty while calls are off.
  property var callsView: ({})
  property bool callsWatched: false
  // A per-call speaker/microphone switch or a mute is on its way.
  property bool callAudioForCallBusy: false
  // Host fact from the bridge; kept when backendStatus is reset because the
  // daemon is unavailable. undefined means an older bridge did not send it.
  property var bluetoothRestartCommand: undefined
  property string notificationPolicy: "messages"
  property bool contactsOnlyNotifications: false
  property string storagePolicy: "encrypted"
  property string storageState: "locked"
  property string storageDetail: ""
  property bool storageUnlockAttempted: false
  property string statusErrorText: ""
  property bool statusBusy: false
  property int threadsRequestId: 0
  readonly property bool threadsBusy: threadsRequestId !== 0
  property bool contactsBusy: false
  property bool sendBusy: false
  property var pendingReply: null
  property bool newMessageSendBusy: false
  property bool groupParticipantsBusy: false
  property bool deleteThreadsBusy: false
  property bool notificationPolicyBusy: false
  property bool contactsOnlyNotificationsBusy: false
  property bool ancsActionsBusy: false
  property bool phoneAudioBusy: false
  readonly property SavedChoice mediaControl: SavedChoice {}
  readonly property SavedChoice mprisPlayer: SavedChoice {}
  readonly property SavedChoice autoProfileReset: SavedChoice {}
  readonly property SavedChoice proximityLock: SavedChoice {}
  readonly property SavedChoice callsChoice: SavedChoice {}
  readonly property SavedChoice callHistory: SavedChoice {}
  readonly property SavedChoice missedCallPopups: SavedChoice {}
  property var tether: ({available: false})
  property bool tetherBusy: false
  property bool tetherUnsupported: false
  readonly property SavedChoice contactPhotos: SavedChoice {}
  readonly property SavedChoice otpAutocopy: SavedChoice {}
  readonly property SavedChoice batteryWarning: SavedChoice {}
  readonly property SavedChoice mirrorRemovals: SavedChoice {}
  // local.env switches: the bridge's features view, and a
  // choice being saved (name → value) until SetFeature answers.
  property var features: ({})
  property var featurePending: ({})
  property bool restartBusy: false
  property bool reconnectBusy: false
  readonly property var recovery: backendStatus.reconnect_view || ({})
  property bool syncContactsBusy: false
  property string contactsSyncNotice: ""
  property var doctor: ({})
  // Speaker and microphone for calls: the bridge's settings rows, read
  // when Settings opens while the daemon offers the choice.
  property var callAudio: ({})
  property bool callAudioBusy: false
  readonly property bool callAudioWanted: root.featuresWanted
    && root.backendStatus.calls_audio_output !== undefined
  // StatusChanged also reports choices saved by another client.
  readonly property string callAudioKey: root.callAudioWanted
    ? JSON.stringify([root.backendStatus.calls_audio_output, root.backendStatus.calls_audio_input])
    : ""
  onCallAudioKeyChanged: root.loadCallAudio()

  function loadCallAudio() {
    if (root.callAudioWanted) backendBridge.requestLatest("call_audio_settings", {})
    else {
      backendBridge.cancelLatest("call_audio_settings")
      root.callAudio = ({})
    }
  }
  // Replies offered when declining a call: the bridge's list with its
  // wording, read when Settings opens while the daemon offers them and
  // again when the saved list changes (e.g. from the command line).
  property var quickReplies: ({})
  property bool quickRepliesBusy: false
  readonly property bool quickRepliesWanted: root.featuresWanted
    && root.backendStatus.calls_quick_replies !== undefined
  onQuickRepliesWantedChanged: root.loadQuickReplies()

  function loadQuickReplies() {
    if (root.quickRepliesWanted) backendBridge.requestLatest("quick_replies", {})
    else {
      backendBridge.cancelLatest("quick_replies")
      root.quickReplies = ({})
    }
  }
  // Recent iPhone notifications: private, read only while the settings
  // page shows the list in a visible window, forgotten otherwise.
  property var notificationList: ({})
  property bool notificationPinBusy: false
  // Muted iPhone apps: the bridge's list with its wording, read when
  // Settings opens on a daemon that can mute and again on
  // NotificationAppsChanged; forgotten when Settings closes.
  property var notificationApps: ({})
  property bool notificationAppsBusy: false
  readonly property bool notificationAppsWanted: root.featuresWanted
    && typeof root.backendStatus.notification_muted_app_count === "number"
  onNotificationAppsWantedChanged: root.loadNotificationApps()
  property string notificationPinError: ""
  readonly property bool notificationListWatched: window.visible && root.phoneSettingsVisible
    && phoneSettingsPage.notificationsExpanded
  property bool storagePolicyBusy: false
  property bool storageUnlockBusy: false
  property bool storageResetBusy: false
  property string storageResetNotice: ""
  // Contact cards and the global search: read only while the search popup
  // is open and forgotten when it closes. The epoch changes when card ids
  // may no longer resolve (daemon restart, contact reload).
  property var contactCards: ({})
  property var contactCard: ({})
  property var searchResults: ({})
  property string searchQuery: ""
  property string searchError: ""
  // NotReady answers retried for the current query (search_model.BUSY_RETRIES).
  property int searchBusyRetries: 0
  property bool contactCardsBusy: false
  property bool dialBusy: false
  property var contactCardEpoch: undefined
  // search_model.SOURCE_KEYS of the last status: a change means the shown
  // hits may name data that is gone or locked.
  property string searchSources: ""
  readonly property bool contactCardsSupported:
    typeof root.backendStatus.contact_card_count === "number"
  // Plugin cards (bridge plugin_cards): read only while the window shows
  // the conversations, again on plugin-cards-changed, forgotten when hidden.
  property var pluginCards: ({})
  property bool pluginActionBusy: false
  // Bumped whenever the cards are forgotten (hidden): an action started
  // in an earlier showing must not land in a later one.
  property int pluginCardsGeneration: 0
  property int pluginActionGeneration: -1
  readonly property bool pluginCardsWatched: window.visible && setupController.configured
    && !root.phoneSettingsVisible
  onPluginCardsWatchedChanged: root.refreshPluginCards()
  readonly property bool searchSupported:
    typeof root.backendStatus.search_result_limit === "number"
    && root.backendStatus.search_result_limit > 0

  ConversationLogic { id: conversationLogic }

  Theme { id: theme }
  OnboardingState {
    id: onboarding
    notificationsSupported: setupController.notificationsSupported
                            && setupController.ancsEnabled
                            && !setupController.compatibilityModeOverride
    bluezActive: setupController.bluezActive
    configured: setupController.configured
    backendStatus: root.backendStatus
  }

  Connections {
    target: Quickshell
    function onLastWindowClosed() { Qt.quit() }
  }

  function reload() {
    if (!setupController.configured) return
    if (!threadsBusy) {
      threadsRequestId = backendBridge.request("threads", {limit: 200})
    }
    if (!statusBusy) {
      statusBusy = true
      backendBridge.request("status", {})
    }
    // A daemon that answered without Tether1 is not asked again on every
    // reload; TetherChanged covers updates from one that has it.
    if (!tetherUnsupported) backendBridge.requestLatest("tether_state", {})
  }

  // Like the Qt client: no Media1 call unless the user opted in.
  function refreshNowPlaying() {
    if (root.backendStatus.media_control_enabled === true) {
      backendBridge.requestLatest("now_playing", {})
    } else {
      backendBridge.cancelLatest("now_playing")
      root.nowPlaying = ({})
    }
  }

  // ListCalls only when calls are on: on a calls change, when they are
  // switched on and after each action. The duration ticks via call_cards.
  function refreshCalls() {
    if (root.callsWatched) {
      backendBridge.requestLatest("calls", {})
    } else {
      backendBridge.cancelLatest("calls")
      backendBridge.cancelLatest("call_cards")
      backendBridge.cancelLatest("call_audio_devices")
      root.callsView = ({})
    }
  }

  function applyCalls(result) {
    // Reads, actions and ticks can finish out of order across methods.
    if (result && result.revision < root.callsView.revision) return
    root.callsView = root.callsWatched && typeof result === "object" && result !== null
      ? result : ({})
  }

  function applyNowPlaying(result) {
    root.nowPlaying = root.backendStatus.media_control_enabled === true
      && typeof result === "object" && result !== null ? result : ({})
  }

  function searchContacts(query) {
    contactResults = []
    const selected = query.trim()
    contactsBusy = selected !== ""
    if (contactsBusy) backendBridge.requestLatest("contacts", {query: selected})
    else backendBridge.cancelLatest("contacts")
  }

  function maybeUnlockStorage() {
    if (setupController.configured && storagePolicy === "encrypted" && storageState !== "ready"
        && !storageUnlockAttempted && !storageUnlockBusy) {
      storageUnlockAttempted = true
      storageUnlockBusy = true
      backendBridge.request("unlock_storage", {})
    }
  }

  // Like the other clients: only while the daemon offers the reset, and
  // only from the confirmation popup.
  function resetStorage() {
    if (!storageResetPopup.offered || storageResetBusy || storagePolicyBusy) return
    // The reset obtains its own key, so skip the automatic unlock.
    storageUnlockAttempted = true
    storageResetBusy = true
    storageResetNotice = ""
    backendBridge.request("reset_storage", {confirmed: true})
  }

  // Qt 6.12 hands arrays in a var signal argument over as sequence wrappers,
  // nested ones included, which fail Array.isArray. A JSON round trip gives
  // the handlers the plain JavaScript values the backend sent.
  function plainValue(value) {
    return value === undefined ? value : JSON.parse(JSON.stringify(value))
  }

  function threadByKey(key) {
    return conversationLogic.threadByKey(threads, key)
  }

  function selectedThread() {
    return threadByKey(selectedThreadKey)
  }

  function setThreadStarred(key, starred) {
    if (!key) return
    backendBridge.request("set_thread_starred", {
      thread_key: String(key),
      starred: starred === true
    })
  }

  function threadIsUnread(thread) {
    return conversationLogic.threadIsUnread(thread)
  }

  function markSelectedThreadRead() {
    if (!window.visible || !applicationSurface.Window.active || phoneSettingsVisible) return
    var thread = selectedThread()
    if (!thread || !threadIsUnread(thread)) return
    backendBridge.request("mark_thread_read", {thread_key: String(thread.key)})
  }

  onSelectedThreadKeyChanged: {
    conversationLogic.switchDraft(root.selectedThreadKey, composer)
    root.markSelectedThreadRead()
  }
  onPhoneSettingsVisibleChanged: root.markSelectedThreadRead()
  // Read the switches when Settings opens, or once setup finishes while it
  // is open; configurationUpdated repeats every refresh and would poll.
  readonly property bool featuresWanted: setupController.configured && root.phoneSettingsVisible
  onFeaturesWantedChanged: if (root.featuresWanted) root.loadFeatures()
  onNotificationListWatchedChanged: root.refreshNotificationList()

  function loadNotificationApps() {
    if (root.notificationAppsWanted) {
      backendBridge.requestLatest("notification_apps", {})
    } else {
      backendBridge.cancelLatest("notification_apps")
      root.notificationApps = ({})
    }
  }

  function loadFeatures() {
    if (setupController.configured) backendBridge.requestLatest("features", {})
  }

  // Event-driven like the other clients: on showing, on NotificationsChanged
  // and when the list is switched on or off; never on a timer.
  function refreshNotificationList() {
    if (root.notificationListWatched) {
      backendBridge.requestLatest("notifications", {})
    } else {
      backendBridge.cancelLatest("notifications")
      root.notificationList = ({})
      root.notificationPinError = ""
    }
  }

  // Asking starts the card plugins (D-Bus activation): only while shown.
  function refreshPluginCards() {
    if (root.pluginCardsWatched) {
      backendBridge.requestLatest("plugin_cards", {})
    } else {
      backendBridge.cancelLatest("plugin_cards")
      pluginCardsReload.stop()
      root.pluginCardsGeneration++
      root.pluginCards = ({})
    }
  }

  function runPluginAction(pluginId, itemId, actionId) {
    if (root.pluginActionBusy) return
    root.pluginActionBusy = true
    root.pluginActionGeneration = root.pluginCardsGeneration
    backendBridge.request("plugin_action", {
      plugin_id: pluginId, item_id: itemId, action_id: actionId
    })
  }

  Timer {
    id: pluginCardsReload
    // plugin_surfaces_model.RELOAD_DELAY_MS: one read for a burst of changes.
    interval: 400
    onTriggered: root.refreshPluginCards()
  }

  function applyFeatures(result) {
    root.features = typeof result === "object" && result !== null ? result : ({})
    root.featurePending = ({})
  }

  Timer {
    id: restartFollowUp
    // features_view.RESTART_FEATURES_DELAY_MS: once the restarted service answers.
    interval: 1200
    onTriggered: {
      root.reload()
      root.loadFeatures()
    }
  }

  function selectMessage(handle) {
    const thread = conversationLogic.threadForMessage(threads, handle)
    if (!thread) return false
    pendingThreadKey = ""
    selectedThreadKey = thread.key
    pendingMessageHandle = ""
    phoneSettingsVisible = false
    // Wait for the pane and its draft to follow the selected key. This is
    // a one-shot request, including a second click on the same conversation.
    Qt.callLater(() => {
      if (root.selectedThreadKey !== thread.key || root.pendingMessageHandle
          || !composer.visible || applicationSurface.Overlay.overlay.activeFocus) return
      messageList.stickToBottom = true
      messageList.scrollToBottom()
      if (composer.enabled) composer.forceActiveFocus()
    })
    return true
  }

  // Keep the optional compositor module out of other desktops' imports.
  Loader {
    id: hyprlandFocus
    active: !!Quickshell.env("HYPRLAND_INSTANCE_SIGNATURE")
    source: "HyprlandFocus.qml"
  }

  function presentWindow(reply = false) {
    phoneSettingsVisible = false
    window.visible = true
    backendBridge.request("client_active", {})
    Qt.callLater(function() {
      const surface = applicationSurface.Window.window
      if (!surface) return
      surface.requestActivate()
      if (reply && !surface.active && hyprlandFocus.item)
        hyprlandFocus.item.activate()
    })
  }

  function openThread(key) {
    pendingThreadKey = key
    selectedThreadKey = key
    pendingMessageHandle = ""
    presentWindow()
  }

  function openMessage(handle) {
    // An empty handle (the tray, a plain activation) only shows the window.
    if (!handle) {
      presentWindow()
      return
    }
    pendingThreadKey = ""
    pendingMessageHandle = handle
    presentWindow(true)
    if (!selectMessage(handle)) {
      // While waiting, a keystroke must not go to the previous recipient.
      threadList.forceActiveFocus()
      reload()
    }
  }

  function groupSignature(thread) {
    return conversationLogic.groupSignature(thread)
  }

  function openGroupParticipants(thread, draft) {
    groupParticipantsThread = thread
    groupParticipantsDraft = draft
    groupParticipantsPopup.open()
  }

  function addParticipant(value, name) {
    const next = conversationLogic.addParticipant(participantEntries, value, name)
    if (next === null) return false
    participantEntries = next
    participantSearch.text = ""
    searchContacts("")
    return true
  }

  // Saved members serve as the group approval, so Send confirms the group.
  function sendComposer() {
    var thread = conversationPane.thread
    if (thread.is_group && thread.participants_required === true) {
      openGroupParticipants(thread, composer.text)
      return
    }
    if (conversationLogic.needsSenderConfirmation(thread)) {
      senderConfirmThread = thread
      senderConfirmDraft = composer.text
      senderConfirmPopup.open()
      return
    }
    pendingReply = {key: thread.key, body: composer.text}
    sendBusy = true
    backendBridge.request("send_to_thread", {
      thread_key: thread.key,
      body: composer.text,
      confirm_group: thread.is_group,
      expected_group_token: groupSignature(thread)
    })
  }

  // The answer covers only the messages shown when it asked; the backend
  // refuses it once another message that may be from a group arrives.
  function sendToSenderOnly() {
    const thread = senderConfirmThread
    const selected = selectedThread()
    senderConfirmPopup.close()
    if (!thread || !selected || selected.key !== thread.key
        || composer.text !== senderConfirmDraft) return
    pendingReply = {key: thread.key, body: composer.text}
    sendBusy = true
    backendBridge.request("send_to_thread", {
      thread_key: thread.key,
      body: senderConfirmDraft,
      confirm_group: true,
      expected_group_token: String(thread.sender_reply_token || "")
    })
  }

  function warnAboutRosterChanges() {
    const thread = conversationLogic.nextRosterWarning(threads)
    if (!thread) return
    rosterChangedThread = thread
    rosterChangedPopup.open()
  }

  function markStatusUnavailable(message) {
    backendStatus = ({})
    backendBridge.cancelLatest("now_playing")
    nowPlaying = ({})
    // Likewise the call card: a late calls reply cannot bring it back.
    callsWatched = false
    backendBridge.cancelLatest("calls")
    backendBridge.cancelLatest("call_cards")
    backendBridge.cancelLatest("call_audio_devices")
    callsView = ({})
    statusErrorText = message
  }

  SetupController {
    id: setupController
    onExecuteRequested: (id, kind, command, interactive) => setupTransport.execute(id, kind, command, interactive)
    onCancelRequested: id => setupTransport.cancel(id)
    onInputRequested: (id, text) => setupTransport.write(id, text)
    onConfigurationUpdated: configured => {
      if (!configured) root.phoneSettingsVisible = true
      else root.reload()
    }
    onReloadRequested: root.reload()
    onHistoryReset: {
      root.threadsRequestId = 0
      root.pendingMessageHandle = ""
      root.pendingThreadKey = ""
      root.threads = []
      root.selectedThreadKey = ""
      conversationLogic.retainDrafts([])
      root.pendingReply = null
      root.backendStatus = ({})
      root.phoneSettingsVisible = true
    }
    onConfirmationRequested: root.phoneSettingsVisible = true
    onReplacementRequested: replaceTargetPopup.open()
    onIssueUrlReady: url => Qt.openUrlExternally(url)
  }
  SetupTransport {
    id: setupTransport
    onLineReceived: (id, kind, line) => setupController.receiveLine(id, kind, line)
    onFinished: (id, kind, code, output, diagnostic) => setupController.finish(id, kind, code, output, diagnostic)
  }

  BackendBridge { id: backendBridge; desktopClient: true }
  AvatarCache { id: avatars; bridge: backendBridge; backendStatus: root.backendStatus }

  // An empty or one-letter query lists (or filters) the contact cards; a
  // longer one searches everything when the daemon can.
  function searchesEverything(query) {
    return root.searchSupported && (query.length >= 2 || !root.contactCardsSupported)
  }

  function runSearch(query) {
    root.searchQuery = query
    root.searchError = ""
    if (root.searchesEverything(query)) {
      backendBridge.cancelLatest("contact_cards")
      root.contactCardsBusy = false
      backendBridge.requestLatest("search", {query: query})
    } else {
      backendBridge.cancelLatest("search")
      root.searchResults = ({})
      if (root.contactCardsSupported) root.loadContactCards(0)
    }
  }

  // The searched data changed (search_model.GlobalSearch.invalidate): drop
  // the shown hits and an answer still on its way, then search again after
  // the typing delay, so a burst of change signals searches once.
  function invalidateSearch() {
    if (!searchPopup.visible || !root.searchesEverything(root.searchQuery)) return
    backendBridge.cancelLatest("search")
    root.searchResults = ({})
    root.searchError = ""
    root.searchBusyRetries = 0
    searchTimer.restart()
  }

  function loadContactCards(offset) {
    root.contactCardsBusy = true
    backendBridge.requestLatest("contact_cards", {query: root.searchQuery, offset: offset})
  }

  function applyContactCards(result) {
    root.contactCardsBusy = false
    if (!searchPopup.visible || typeof result !== "object" || result === null) return
    if (result.offset > 0 && root.contactCards.rows) {
      // A further page: append the rows the list does not have yet.
      const seen = {}
      const rows = Array.prototype.slice.call(root.contactCards.rows)
      rows.forEach(row => { seen[row.id] = true })
      Array.prototype.slice.call(result.rows || []).forEach(row => {
        if (!seen[row.id]) rows.push(row)
      })
      root.contactCards = Object.assign({}, result, {rows: rows})
    } else {
      root.contactCards = result
    }
  }

  function forgetSearch() {
    backendBridge.cancelLatest("search")
    backendBridge.cancelLatest("contact_cards")
    backendBridge.cancelLatest("contact_card")
    root.contactCards = ({})
    root.contactCard = ({})
    root.searchResults = ({})
    root.searchQuery = ""
    root.searchError = ""
    root.searchBusyRetries = 0
    root.contactCardsBusy = false
  }

  IpcHandler {
    target: "blueferry"
    function open(): void { root.presentWindow() }
    function openThread(key: string): void { root.openThread(key) }
    function openMessage(handle: string): void { root.openMessage(handle) }
  }

  Connections {
    target: backendBridge

    function onResponse(method, requestId, result) {
      result = root.plainValue(result)
      if (method === "contact_photo") {
        avatars.accept(requestId, result)
      } else if (method === "status") {
        root.statusBusy = false
        if (typeof result !== "object" || result === null) {
          root.markStatusUnavailable("BlueFerry backend returned invalid status data")
          return
        }
        const historyChanged = result.notification_history_enabled
          !== root.backendStatus.notification_history_enabled
        // The service came back: the switches read while it was away are
        // only the local.env fallback.
        const daemonReturned = result.daemon === true && root.backendStatus.daemon !== true
        // A changed saved list rereads the replies; when they only now
        // become wanted, onQuickRepliesWantedChanged reads them.
        const repliesChanged = root.quickRepliesWanted && JSON.stringify(result.calls_quick_replies)
          !== JSON.stringify(root.backendStatus.calls_quick_replies)
        root.backendStatus = result
        if (repliesChanged && !root.quickRepliesBusy) root.loadQuickReplies()
        if (daemonReturned && root.featuresWanted) root.loadFeatures()
        let searchedAgain = false
        if (result.contact_card_epoch !== root.contactCardEpoch) {
          // Card ids from the old epoch may be gone: read the list again.
          const epochWasKnown = root.contactCardEpoch !== undefined
          root.contactCardEpoch = result.contact_card_epoch
          if (epochWasKnown && searchPopup.visible) {
            // The old rows, hits and card go at once, with any card or
            // page still on its way (contacts_model.ContactBook).
            backendBridge.cancelLatest("contact_card")
            backendBridge.cancelLatest("contact_cards")
            root.contactCard = ({})
            root.contactCards = ({})
            if (root.searchesEverything(root.searchQuery)) root.invalidateSearch()
            else root.runSearch(root.searchQuery)
            searchedAgain = true
          }
        }
        const sources = JSON.stringify(["storage_policy", "storage_state",
          "call_history_enabled", "contact_card_epoch", "contact_photos",
          "contact_photos_state"].map(key => result[key]))
        const sourcesChanged = root.searchSources !== "" && sources !== root.searchSources
        root.searchSources = sources
        if (sourcesChanged && !searchedAgain) root.invalidateSearch()
        if (typeof result.bluetooth_restart_command === "string")
          root.bluetoothRestartCommand = result.bluetooth_restart_command
        var policy = result.notification_policy || "messages"
        root.notificationPolicy = ["all", "messages", "none"].indexOf(policy) >= 0
          ? policy : "messages"
        root.contactsOnlyNotifications =
          result.contacts_only_notifications === true
        root.mediaControl.reported(result.media_control_enabled === true)
        root.mprisPlayer.reported(result.media_mpris_enabled === true)
        root.autoProfileReset.reported(result.profile_reset_auto === true)
        root.proximityLock.reported(result.proximity_lock_enabled === true)
        root.callsChoice.reported(result.calls_enabled === true)
        root.callHistory.reported(result.call_history_enabled === true)
        root.missedCallPopups.reported(result.missed_call_notifications !== false)
        root.contactPhotos.reported(result.contact_photos === true)
        root.otpAutocopy.reported(result.otp_autocopy === true)
        root.batteryWarning.reported(result.phone_battery_warning === true)
        root.mirrorRemovals.reported(result.mirror_iphone_removals === true)
        if (result.reconnect_view && result.reconnect_view.error)
          root.errorText = String(result.reconnect_view.error)
        if (historyChanged && root.notificationListWatched) root.refreshNotificationList()
        var storagePolicy = result.storage_policy || "encrypted"
        root.storagePolicy = ["encrypted", "plaintext", "none"].indexOf(storagePolicy) >= 0
          ? storagePolicy : "encrypted"
        root.storageState = result.storage_state || "locked"
        root.storageDetail = result.storage_detail || "Storage status unavailable"
        root.statusErrorText = ""
        root.maybeUnlockStorage()
        root.refreshNowPlaying()
        const callsWanted = result.calls_enabled === true
        if (callsWanted !== root.callsWatched || (daemonReturned && callsWanted)) {
          root.callsWatched = callsWanted
          root.refreshCalls()
        }
      } else if (method === "threads") {
        if (!root.threadsBusy || requestId !== root.threadsRequestId) return
        root.threadsRequestId = 0
        root.threads = Array.isArray(result) ? result : []
        if (root.pendingThreadKey !== "") {
          root.selectedThreadKey = root.pendingThreadKey
          if (root.selectedThread() !== null) root.pendingThreadKey = ""
        }
        const selected = root.selectedThread()
        root.selectedThreadKey = selected ? selected.key : ""
        if (root.pendingMessageHandle !== "")
          root.selectMessage(root.pendingMessageHandle)
        conversationLogic.retainDrafts(root.threads)
        root.warnAboutRosterChanges()
        root.markSelectedThreadRead()
        root.errorText = ""
      } else if (method === "contacts") {
        root.contactsBusy = false
        root.contactResults = Array.isArray(result) ? result : []
      } else if (method === "send_to_thread") {
        root.sendBusy = false
        const sent = root.pendingReply
        root.pendingReply = null
        if (sent) {
          conversationLogic.replySent(sent.key, sent.body, composer)
          if (sent.key === root.selectedThreadKey) messageList.stickToBottom = true
        }
        root.reload()
      } else if (method === "send") {
        root.newMessageSendBusy = false
        newMessagePopup.close()
        newRecipient.text = ""
        newMessageBody.text = ""
        root.reload()
      } else if (method === "set_group_participants") {
        // Reads started before this save completed may still contain the old
        // roster. Apply the authoritative result before enabling replies, then
        // request a fresh snapshot without accepting those earlier reads.
        root.threadsRequestId = 0
        root.threads = root.threads.map(thread => thread.key === result.key ? result : thread)
        root.groupParticipantsBusy = false
        const draft = root.groupParticipantsDraft
        groupParticipantsPopup.close()
        root.reload()
        // The reply that asked for these members goes out now, if it is
        // still the draft of the conversation on screen.
        const selected = root.selectedThread()
        if (draft !== "" && result.reply_ready === true && selected
            && selected.key === result.key && composer.text === draft)
          root.sendComposer()
      } else if (method === "mark_thread_read") {
        // HistoryChanged reloads the thread list.
      } else if (method === "set_thread_starred") {
        // HistoryChanged reloads the thread list.
      } else if (method === "plugin_cards") {
        if (root.pluginCardsWatched && typeof result === "object" && result !== null)
          root.pluginCards = result
      } else if (method === "plugin_action") {
        root.pluginActionBusy = false
        if (root.pluginCardsWatched
            && root.pluginActionGeneration === root.pluginCardsGeneration
            && typeof result === "object" && result !== null)
          root.pluginCards = result
      } else if (method === "now_playing") {
        root.applyNowPlaying(result)
      } else if (method === "calls" || method === "call_cards"
                 || method === "answer_call" || method === "hangup_call"
                 || method === "call_audio_devices"
                 || method === "set_call_audio_device_for_call" || method === "set_call_muted") {
        if (method === "set_call_audio_device_for_call" || method === "set_call_muted")
          root.callAudioForCallBusy = false
        root.applyCalls(result)
      } else if (method === "media_command") {
        // NowPlayingChanged refreshes the strip.
      } else if (method === "delete_threads") {
        root.deleteThreadsBusy = false
        root.reload()
      } else if (method === "set_notification_policy") {
        root.notificationPolicyBusy = false
        root.notificationPolicy = String(result)
        root.reload()
      } else if (method === "set_contacts_only_notifications") {
        root.contactsOnlyNotificationsBusy = false
        root.contactsOnlyNotifications = result === true
        root.reload()
      } else if (method === "set_ancs_notification_actions") {
        root.ancsActionsBusy = false
        root.reload()
      } else if (method === "set_phone_audio_route") {
        root.phoneAudioBusy = false
        root.reload()
      } else if (method === "set_media_control") {
        root.mediaControl.saved(
          typeof result === "object" && result !== null
            ? result.media_control_enabled === true : root.mediaControl.value,
          root.statusBusy)
        root.reload()
      } else if (method === "set_mpris_player") {
        root.mprisPlayer.saved(
          typeof result === "object" && result !== null
            ? result.media_mpris_enabled === true : root.mprisPlayer.value,
          root.statusBusy)
        root.reload()
      } else if (method === "set_auto_profile_reset") {
        root.autoProfileReset.saved(
          typeof result === "object" && result !== null
            ? result.profile_reset_auto === true : root.autoProfileReset.value,
          root.statusBusy)
        root.reload()
      } else if (method === "set_proximity_lock") {
        root.proximityLock.saved(
          typeof result === "object" && result !== null
            ? result.proximity_lock_enabled === true : root.proximityLock.value,
          root.statusBusy)
        root.reload()
      } else if (method === "set_call_history") {
        var historySaved = typeof result === "object" && result !== null
        root.callHistory.saved(
          historySaved ? result.call_history_enabled === true : root.callHistory.value,
          root.statusBusy)
        root.missedCallPopups.saved(
          historySaved ? result.missed_call_notifications !== false
                       : root.missedCallPopups.value,
          root.statusBusy)
        root.reload()
      } else if (method === "set_calls_enabled") {
        root.callsChoice.saved(
          typeof result === "object" && result !== null
            ? result.calls_enabled === true : root.callsChoice.value,
          root.statusBusy)
        root.reload()
      } else if (method.indexOf("tether_") === 0) {
        if (method !== "tether_state") root.tetherBusy = false
        if (typeof result === "object" && result !== null) {
          root.tether = result
          root.tetherUnsupported = result.available === false
        }
      } else if (method === "set_contact_photos") {
        root.contactPhotos.saved(
          typeof result === "object" && result !== null
            ? result.contact_photos === true : root.contactPhotos.value,
          root.statusBusy)
        root.reload()
      } else if (method === "set_otp_autocopy") {
        root.otpAutocopy.saved(
          typeof result === "object" && result !== null
            ? result.otp_autocopy === true : root.otpAutocopy.value,
          root.statusBusy)
        root.reload()
      } else if (method === "set_storage_policy") {
        root.storagePolicyBusy = false
        if (typeof result === "object" && result !== null) {
          root.storagePolicy = result.storage_policy || root.storagePolicy
          root.storageState = result.storage_state || root.storageState
          root.storageDetail = result.storage_detail || root.storageDetail
        }
        root.reload()
      } else if (method === "unlock_storage") {
        root.storageUnlockBusy = false
        if (typeof result === "object" && result !== null) {
          root.storageState = result.storage_state || root.storageState
          root.storageDetail = result.storage_detail || root.storageDetail
        }
        root.reload()
      } else if (method === "reset_storage") {
        root.storageResetBusy = false
        if (typeof result === "object" && result !== null) {
          root.storageState = result.storage_state || root.storageState
          root.storageDetail = result.storage_detail || root.storageDetail
        }
        root.storageResetNotice = "Local storage reset"
        root.reload()
      } else if (method === "set_phone_battery_warning") {
        root.batteryWarning.saved(result === true, root.statusBusy)
        root.reload()
      } else if (method === "set_mirror_notification_removals") {
        root.mirrorRemovals.saved(result === true, root.statusBusy)
        root.reload()
      } else if (method === "reconnect_phone") {
        root.reconnectBusy = false
        if (typeof result === "object" && result !== null && result.error)
          root.errorText = String(result.error)
        root.reload()
      } else if (method === "sync_contacts") {
        root.syncContactsBusy = false
        root.contactsSyncNotice = typeof result === "object" && result !== null
          ? String(result.text || "") : ""
        root.reload()
      } else if (method === "call_audio_settings") {
        root.callAudio = root.callAudioWanted && typeof result === "object" && result !== null ? result : ({})
      } else if (method === "set_call_audio_device") {
        root.callAudioBusy = false
        root.loadCallAudio()
        root.reload()
      } else if (method === "quick_replies") {
        root.quickReplies = root.quickRepliesWanted && typeof result === "object" && result !== null ? result : ({})
      } else if (method === "save_quick_reply" || method === "remove_quick_reply") {
        // The reply is the new list, or the unchanged one with the reason.
        // A saved list goes into the status too, so the next status round
        // does not read the replies a second time.
        root.quickRepliesBusy = false
        root.quickReplies = root.quickRepliesWanted && typeof result === "object" && result !== null ? result : ({})
        if (root.quickReplies.saved === true && Array.isArray(root.quickReplies.replies))
          root.backendStatus = Object.assign({}, root.backendStatus, {
            calls_quick_replies: root.quickReplies.replies
          })
      } else if (method === "features") {
        root.applyFeatures(result)
      } else if (method === "set_feature") {
        root.applyFeatures(result)
      } else if (method === "restart_backend") {
        root.restartBusy = false
        root.features = Object.assign({}, root.features, {notice: ""})
        restartFollowUp.restart()
      } else if (method === "doctor") {
        root.doctor = typeof result === "object" && result !== null
          ? result : ({running: false})
      } else if (method === "notifications") {
        if (root.notificationListWatched)
          root.notificationList = typeof result === "object" && result !== null ? result : ({})
      } else if (method === "notification_apps") {
        if (root.notificationAppsWanted)
          root.notificationApps = typeof result === "object" && result !== null ? result : ({})
      } else if (method === "toggle_notification_app") {
        // The reply is the reread list, with the reason when nothing changed.
        root.notificationAppsBusy = false
        if (root.notificationAppsWanted && typeof result === "object" && result !== null)
          root.notificationApps = result
      } else if (method === "set_notification_pinned") {
        // A saved pin sends NotificationsChanged, which rereads the list;
        // only a refusal rereads it here.
        root.notificationPinBusy = false
        const saved = typeof result === "object" && result !== null && result.saved === true
        root.notificationPinError = typeof result === "object" && result !== null
          ? String(result.error || "") : ""
        if (!saved) root.refreshNotificationList()
      } else if (method === "contact_cards") {
        root.applyContactCards(result)
      } else if (method === "contact_card") {
        if (!searchPopup.visible) return
        root.contactCard = typeof result === "object" && result !== null ? result : ({})
        // A stale id: the shared text is shown and the list is read again.
        if (root.contactCard.found !== true) root.runSearch(root.searchQuery)
      } else if (method === "search") {
        if (!searchPopup.visible || typeof result !== "object" || result === null) return
        if (result.busy === true) {
          // The daemon's search queue is full: the same query again after
          // the typing delay, three times, then the shared busy text.
          if (root.searchBusyRetries < 3) {
            root.searchBusyRetries += 1
            searchTimer.restart()
          } else {
            root.searchError = String(result.error || "")
          }
          return
        }
        root.searchResults = result
      } else if (method === "dial") {
        root.dialBusy = false
        dialConfirmPopup.close()
      }
    }

    function onFailure(method, requestId, message) {
      if (method === "contact_photo") {
        avatars.failed(requestId)
      } else if (method === "status") {
        root.statusBusy = false
        root.markStatusUnavailable(message || "BlueFerry backend is unavailable")
      } else if (method === "threads") {
        if (!root.threadsBusy || requestId !== root.threadsRequestId) return
        root.threadsRequestId = 0
        root.errorText = message || "BlueFerry daemon is unavailable"
      } else if (method === "contacts") {
        root.contactsBusy = false
        root.errorText = message || "Contact search failed"
      } else if (method === "send_to_thread") {
        root.sendBusy = false
        root.pendingReply = null
        root.errorText = message
      } else if (method === "send") {
        root.newMessageSendBusy = false
        root.errorText = message
      } else if (method === "set_group_participants") {
        root.groupParticipantsBusy = false
        root.errorText = message
      } else if (method === "mark_thread_read") {
        // Keep the conversation open even if MAP write-back fails.
      } else if (method === "plugin_cards" || method === "plugin_action") {
        // BackendBridge always supplies a message (its own when the bridge
        // sent none); a hidden panel keeps its cards forgotten.
        if (method === "plugin_action") root.pluginActionBusy = false
        const fromCurrentShowing = method !== "plugin_action"
          || root.pluginActionGeneration === root.pluginCardsGeneration
        if (root.pluginCardsWatched && fromCurrentShowing) root.pluginCards = ({
          cards: root.pluginCards.cards || [], message: message || "", messageOk: false
        })
      } else if (method === "now_playing") {
        root.nowPlaying = ({})
      } else if (method === "calls" || method === "call_cards") {
        root.callsView = ({})
      } else if (method === "answer_call" || method === "hangup_call") {
        root.errorText = message || "Could not control the call"
        // The bridge re-read the calls after the failed action; show that.
        if (root.callsWatched) backendBridge.requestLatest("call_cards", {})
      } else if (method === "set_call_audio_device_for_call" || method === "set_call_muted") {
        root.callAudioForCallBusy = false
        root.errorText = message || (method === "set_call_muted"
          ? "Could not change the microphone for this call." : "Could not control the call")
        // Like a failed call action: show the bridge's re-read.
        if (root.callsWatched) backendBridge.requestLatest("call_cards", {})
      } else if (method === "call_audio_devices") {
        // The pickers keep their lists; "Same as system" is always there.
      } else if (method === "media_command") {
        root.errorText = message || "Could not control iPhone playback"
        root.refreshNowPlaying()
      } else if (method === "set_thread_starred") {
        root.errorText = message || "Could not update starred conversations"
      } else if (method === "delete_threads") {
        root.deleteThreadsBusy = false
        root.errorText = message || "Could not delete local conversations"
      } else if (method === "set_notification_policy") {
        root.notificationPolicyBusy = false
        root.errorText = message || "Could not save notification preference"
      } else if (method === "set_contacts_only_notifications") {
        root.contactsOnlyNotificationsBusy = false
        root.errorText = message || "Could not save notification preference"
        root.reload()
      } else if (method === "set_ancs_notification_actions") {
        root.ancsActionsBusy = false
        root.errorText = message || "Could not save action button preference"
        root.reload()
      } else if (method === "set_phone_audio_route") {
        root.phoneAudioBusy = false
        root.errorText = message || "Could not switch the iPhone's sound"
        root.reload()
      } else if (method === "set_media_control") {
        root.mediaControl.failed(root.backendStatus.media_control_enabled === true)
        root.errorText = message || "Could not save media control preference"
        root.reload()
      } else if (method === "set_mpris_player") {
        root.mprisPlayer.failed(root.backendStatus.media_mpris_enabled === true)
        root.errorText = message || "Could not save desktop media controls preference"
        root.reload()
      } else if (method === "set_auto_profile_reset") {
        root.autoProfileReset.failed(root.backendStatus.profile_reset_auto === true)
        root.errorText = message || "Could not save connection reset preference"
        root.reload()
      } else if (method === "set_proximity_lock") {
        root.proximityLock.failed(root.backendStatus.proximity_lock_enabled === true)
        root.errorText = message || "Could not save away lock preference"
        root.reload()
      } else if (method === "set_call_history") {
        root.callHistory.failed(root.backendStatus.call_history_enabled === true)
        root.missedCallPopups.failed(root.backendStatus.missed_call_notifications !== false)
        root.errorText = message || "Could not save call history preference"
        root.reload()
      } else if (method === "set_calls_enabled") {
        root.callsChoice.failed(root.backendStatus.calls_enabled === true)
        root.errorText = message || "Could not save phone calls preference"
        root.reload()
      } else if (method.indexOf("tether_") === 0) {
        // A failed read keeps the last known state; a refused command
        // reports why and refetches the daemon's view.
        if (method !== "tether_state") {
          root.tetherBusy = false
          root.errorText = message || "Bluetooth tethering request failed"
          backendBridge.requestLatest("tether_state", {})
        }
      } else if (method === "set_contact_photos") {
        root.contactPhotos.failed(root.backendStatus.contact_photos === true)
        root.errorText = message || "Could not save the contact photo preference"
        root.reload()
      } else if (method === "set_otp_autocopy") {
        root.otpAutocopy.failed(root.backendStatus.otp_autocopy === true)
        root.errorText = message || "Could not save the one-time code preference"
        root.reload()
      } else if (method === "set_storage_policy") {
        root.storagePolicyBusy = false
        root.errorText = message
      } else if (method === "unlock_storage") {
        root.storageUnlockBusy = false
        root.errorText = message
      } else if (method === "reset_storage") {
        root.storageResetBusy = false
        // Beside the button: a reload clears the error banner.
        root.storageResetNotice = "Could not reset local storage: "
          + (message || "BlueFerry is unavailable")
        root.reload()
      } else if (method === "set_phone_battery_warning") {
        root.batteryWarning.failed(root.backendStatus.phone_battery_warning === true)
        root.errorText = message || "Could not save the battery warning preference"
        root.reload()
      } else if (method === "set_mirror_notification_removals") {
        root.mirrorRemovals.failed(root.backendStatus.mirror_iphone_removals === true)
        root.errorText = message || "Could not save the notification sync preference"
        root.reload()
      } else if (method === "reconnect_phone") {
        root.reconnectBusy = false
        root.errorText = message || "The reconnect request failed."
      } else if (method === "sync_contacts") {
        root.syncContactsBusy = false
        root.contactsSyncNotice = ""
        root.errorText = "Contact sync failed: " + (message || "BlueFerry is unavailable")
      } else if (method === "call_audio_settings") {
        root.callAudio = ({})
      } else if (method === "set_call_audio_device") {
        root.callAudioBusy = false
        root.errorText = message || "Could not save the call audio device"
        root.loadCallAudio()
      } else if (method === "quick_replies") {
        root.quickReplies = ({})
      } else if (method === "save_quick_reply" || method === "remove_quick_reply") {
        root.quickRepliesBusy = false
        root.errorText = message || "Could not save the replies"
        root.loadQuickReplies()
      } else if (method === "features") {
        root.features = ({})
      } else if (method === "set_feature") {
        root.featurePending = ({})
        root.errorText = message || "Could not save the setting"
        root.loadFeatures()
      } else if (method === "restart_backend") {
        root.restartBusy = false
        root.errorText = message || "Could not restart the BlueFerry service"
      } else if (method === "doctor") {
        root.doctor = {running: false, ran: true, ok: false, level: "error",
                       summary: "One or more checks failed.", text: message}
      } else if (method === "notification_apps") {
        root.notificationApps = ({})
      } else if (method === "toggle_notification_app") {
        // The bridge answers daemon failures in its reply with translated
        // text; what lands here is its own (or the bridge process's) error.
        root.notificationAppsBusy = false
        root.errorText = message
        root.loadNotificationApps()
      } else if (method === "set_notification_pinned") {
        root.notificationPinBusy = false
        root.notificationPinError = message
        root.refreshNotificationList()
      } else if (method === "notifications") {
        if (root.notificationListWatched)
          root.notificationList = {rows: [], failed: true, explanation: message}
      } else if (method === "contact_cards" || method === "contact_card" || method === "search") {
        root.contactCardsBusy = false
        if (searchPopup.visible) root.searchError = message || "Search failed"
      } else if (method === "dial") {
        root.dialBusy = false
        dialConfirmPopup.close()
        root.errorText = message || "Could not start the call"
      } else {
        avatars.disconnected()
        // A restarted bridge begins numbering call replies from one.
        if (!method) {
          root.callsWatched = false
          root.callsView = ({})
        }
        root.statusBusy = false
        root.threadsRequestId = 0
        root.contactsBusy = false
        root.sendBusy = false
        root.pendingReply = null
        root.newMessageSendBusy = false
        root.groupParticipantsBusy = false
        root.deleteThreadsBusy = false
        root.notificationPolicyBusy = false
        root.contactsOnlyNotificationsBusy = false
        root.ancsActionsBusy = false
        root.phoneAudioBusy = false
        root.callAudioBusy = false
        root.callAudioForCallBusy = false
        root.quickRepliesBusy = false
        root.notificationPinBusy = false
        root.notificationAppsBusy = false
        root.contactCardsBusy = false
        root.dialBusy = false
        if (root.mediaControl.busy)
          root.mediaControl.failed(root.backendStatus.media_control_enabled === true)
        if (root.mprisPlayer.busy)
          root.mprisPlayer.failed(root.backendStatus.media_mpris_enabled === true)
        if (root.autoProfileReset.busy)
          root.autoProfileReset.failed(root.backendStatus.profile_reset_auto === true)
        if (root.proximityLock.busy)
          root.proximityLock.failed(root.backendStatus.proximity_lock_enabled === true)
        if (root.callsChoice.busy)
          root.callsChoice.failed(root.backendStatus.calls_enabled === true)
        if (root.callHistory.busy)
          root.callHistory.failed(root.backendStatus.call_history_enabled === true)
        if (root.missedCallPopups.busy)
          root.missedCallPopups.failed(root.backendStatus.missed_call_notifications !== false)
        if (root.contactPhotos.busy)
          root.contactPhotos.failed(root.backendStatus.contact_photos === true)
        if (root.otpAutocopy.busy)
          root.otpAutocopy.failed(root.backendStatus.otp_autocopy === true)
        root.storagePolicyBusy = false
        root.storageUnlockBusy = false
        root.storageResetBusy = false
        if (root.batteryWarning.busy)
          root.batteryWarning.failed(root.backendStatus.phone_battery_warning === true)
        if (root.mirrorRemovals.busy)
          root.mirrorRemovals.failed(root.backendStatus.mirror_iphone_removals === true)
        root.featurePending = ({})
        root.restartBusy = false
        root.reconnectBusy = false
        root.syncContactsBusy = false
        if (root.doctor.running === true) root.doctor = ({})
        root.errorText = message
      }
    }

    function onEventReceived(name, data) {
      data = root.plainValue(data)
      if (name === "open-message") root.openMessage(String(data || ""))
      else if (name === "history-changed" || name === "status-changed") {
        // Messages changed: hits for them may be gone (GlobalSearch.invalidate).
        if (name === "history-changed") root.invalidateSearch()
        root.reload()
      }
      else if (name === "call-history-changed") root.invalidateSearch()
      else if (name === "now-playing-changed") root.refreshNowPlaying()
      else if (name === "calls-changed") root.refreshCalls()
      else if (name === "notifications-changed" && root.notificationListWatched)
        root.refreshNotificationList()
      else if (name === "notification-apps-changed") {
        // Muting also dims the app's rows in a shown list.
        if (root.notificationAppsWanted) root.loadNotificationApps()
        if (root.notificationListWatched) root.refreshNotificationList()
      }
      else if (name === "host" && data && typeof data.bluetooth_restart_command === "string")
        root.bluetoothRestartCommand = data.bluetooth_restart_command
      else if (name === "tether-changed") backendBridge.requestLatest("tether_state", {})
      else if (name === "plugin-cards-changed" && root.pluginCardsWatched)
        pluginCardsReload.restart()
    }
  }

  Timer {
    interval: 3000
    repeat: true
    running: true
    triggeredOnStart: true
    onTriggered: {
      root.reload()
      setupController.refreshConfiguration()
    }
  }

  // The call duration: the bridge formats it from its cached ListCalls, so
  // this asks no D-Bus question; only while an answered call is shown.
  Timer {
    objectName: "callTicker"
    interval: 1000
    repeat: true
    // A reopened window shows the current duration at once.
    triggeredOnStart: true
    running: root.callsWatched && root.callsView.ticking === true && window.visible
    onTriggered: backendBridge.requestLatest("call_cards", {})
  }

  Component.onCompleted: {
    setupController.start()
    var messageHandle = String(Quickshell.env("BLUEFERRY_OPEN_MESSAGE_HANDLE") || "")
    var threadKey = String(Quickshell.env("BLUEFERRY_OPEN_THREAD_KEY") || "")
    if (messageHandle !== "") root.openMessage(messageHandle)
    else if (threadKey !== "") root.openThread(threadKey)
  }

  FloatingWindow {
    id: window
    title: "BlueFerry"
    implicitWidth: 1000
    implicitHeight: 700
    color: theme.windowSurface

    Pane {
      id: applicationSurface
      Window.onActiveChanged: {
        root.markSelectedThreadRead()
        if (applicationSurface.Window.active) backendBridge.request("client_active", {})
      }
      anchors.fill: parent
      padding: 0
      font.family: theme.fontFamily
      font.pixelSize: theme.baseFontSize
      palette.window: theme.windowSurface
      palette.windowText: theme.windowText
      palette.base: theme.windowSurface
      palette.alternateBase: theme.alternate
      palette.text: theme.windowText
      palette.button: theme.control
      palette.buttonText: theme.windowText
      palette.highlight: theme.accent
      palette.highlightedText: theme.highlightedText
      palette.placeholderText: theme.muted
      palette.mid: theme.surfaceBorder
      palette.toolTipBase: theme.surface
      palette.toolTipText: theme.surfaceText

      background: Rectangle {
        radius: theme.panelRadius
        color: theme.windowSurface
      }

      ColumnLayout {
        anchors.fill: parent
        anchors.margins: theme.panelPadding
        spacing: theme.scaled(8)

        RowLayout {
          Layout.fillWidth: true
          spacing: theme.scaled(8)
          FerryLabel {
            ferryTheme: theme
            text: "BlueFerry"
            font.pixelSize: theme.displaySize
            font.bold: true
            color: theme.accent
          }
          Item { Layout.fillWidth: true }
          QuickshellPhoneStatus {
            ferryTheme: theme
            status: root.backendStatus
          }
          QuickshellPluginGlances {
            objectName: "pluginGlances"
            ferryTheme: theme
            Layout.maximumWidth: theme.scaled(260)
            visible: root.pluginCardsWatched && summary !== ""
            view: root.pluginCards
          }
          Rectangle {
            implicitWidth: theme.scaled(8)
            implicitHeight: implicitWidth
            radius: width / 2
            color: root.backendStatus.map ? theme.accent : theme.muted
          }
          FerryLabel {
            ferryTheme: theme
            text: root.backendStatus.map ? "iPhone connected"
              : !setupController.configured ? "Set up iPhone"
              : root.recovery.attention ? "iPhone offline" : "Connecting"
            color: theme.windowText
          }
        }

        QuickshellCalls {
          objectName: "calls"
          ferryTheme: theme
          Layout.fillWidth: true
          view: root.callsView
          busy: root.callAudioForCallBusy
          onAnswerRequested: callId => backendBridge.request("answer_call", {call_id: callId})
          onHangupRequested: callId => backendBridge.request("hangup_call", {call_id: callId})
          onAudioDeviceRequested: (direction, name) => {
            root.callAudioForCallBusy = true
            backendBridge.request("set_call_audio_device_for_call", {direction: direction, name: name})
          }
          onAudioDevicesWanted: backendBridge.requestLatest("call_audio_devices", {})
          onMuteRequested: muted => {
            root.callAudioForCallBusy = true
            backendBridge.request("set_call_muted", {muted: muted})
          }
        }

        QuickshellNowPlaying {
          objectName: "nowPlaying"
          ferryTheme: theme
          Layout.fillWidth: true
          view: root.nowPlaying
          onCommandRequested: command => backendBridge.request("media_command", {command: command})
        }

        QuickshellPluginCards {
          objectName: "pluginCards"
          ferryTheme: theme
          Layout.fillWidth: true
          visible: root.pluginCardsWatched && (cards.length > 0 || message !== "")
          view: root.pluginCards
          busy: root.pluginActionBusy
          onActionRequested: (pluginId, itemId, actionId) =>
            root.runPluginAction(pluginId, itemId, actionId)
          onRefreshRequested: root.refreshPluginCards()
        }

        FerryLabel {
          ferryTheme: theme
          visible: root.errorText !== "" || root.statusErrorText !== ""
          text: root.errorText !== "" ? root.errorText : root.statusErrorText
          textFormat: Text.PlainText
          color: theme.urgent
          wrapMode: Text.Wrap
          Layout.fillWidth: true
          leftPadding: theme.scaled(14)
          rightPadding: theme.scaled(14)
          topPadding: theme.scaled(10)
          bottomPadding: theme.scaled(10)

          background: Rectangle {
            color: Qt.rgba(theme.urgent.r, theme.urgent.g, theme.urgent.b, 0.12)
            border.color: theme.urgent
            radius: theme.controlRadius
          }
        }

        Rectangle {
          id: reconnectBanner
          objectName: "reconnectBanner"
          Layout.fillWidth: true
          implicitHeight: recoveryRow.implicitHeight + theme.scaled(16)
          visible: !root.phoneSettingsVisible && setupController.configured
            && root.recovery.attention === true
          color: theme.control
          radius: theme.controlRadius
          RowLayout {
            id: recoveryRow
            anchors.fill: parent
            anchors.margins: theme.scaled(8)
            FerryLabel {
              ferryTheme: theme
              Layout.fillWidth: true
              wrapMode: Text.Wrap
              color: theme.warning
              text: root.recovery.hint || ""
            }
            FerryButton {
              id: reconnectNow
              objectName: "reconnectNow"
              ferryTheme: theme
              visible: root.recovery.offered === true && root.backendStatus.bluez_unresponsive !== true
              enabled: !root.reconnectBusy
              highlighted: true
              text: root.reconnectBusy ? "Reconnecting…" : "Reconnect"
              onClicked: phoneSettingsPage.operationRequested("reconnect_phone", {})
            }
          }
        }

        Rectangle {
          Layout.fillWidth: true
          implicitHeight: mapRefusedLabel.implicitHeight + theme.scaled(16)
          visible: !root.phoneSettingsVisible && onboarding.mapConnectionRefused()
          color: Qt.rgba(theme.warning.r, theme.warning.g, theme.warning.b, 0.14)
          border.color: theme.warning
          radius: theme.controlRadius

          FerryLabel {
            ferryTheme: theme
            id: mapRefusedLabel
            anchors.fill: parent
            anchors.margins: theme.scaled(8)
            text: "iPhone is refusing message connections; is it connected to another computer?"
            textFormat: Text.PlainText
            color: theme.windowText
            font.bold: true
            wrapMode: Text.Wrap
          }
        }

        Rectangle {
          objectName: "leBondSuspectBanner"
          Layout.fillWidth: true
          implicitHeight: leBondSuspectLabel.implicitHeight + theme.scaled(16)
          visible: !root.phoneSettingsVisible && onboarding.leBondSuspect()
          color: Qt.rgba(theme.warning.r, theme.warning.g, theme.warning.b, 0.14)
          border.color: theme.warning
          radius: theme.controlRadius

          FerryLabel {
            ferryTheme: theme
            id: leBondSuspectLabel
            anchors.fill: parent
            anchors.margins: theme.scaled(8)
            text: "iPhone notifications keep failing to connect; the Bluetooth pairing may be outdated. Forget this computer on the iPhone, remove the iPhone here, and pair again. Details: blueferry doctor"
            textFormat: Text.PlainText
            color: theme.windowText
            wrapMode: Text.Wrap
          }
        }

        SplitView {
          visible: !root.phoneSettingsVisible
          Layout.fillWidth: true
          Layout.fillHeight: true
          // Keep the space between the panes draggable.
          handle: Item {
            implicitWidth: theme.scaled(10)
          }

          Rectangle {
            SplitView.preferredWidth: theme.scaled(312)
            SplitView.minimumWidth: theme.scaled(200)
            color: theme.control
            radius: theme.panelRadius

            ColumnLayout {
              anchors.fill: parent
              anchors.margins: theme.scaled(10)
              spacing: theme.scaled(6)

              RowLayout {
                Layout.fillWidth: true
                FerryLabel {
                  ferryTheme: theme
                  Layout.fillWidth: true
                  text: "Conversations"
                  elide: Text.ElideRight
                  color: theme.windowText
                  font.pixelSize: theme.headingSize
                  font.bold: true
                  leftPadding: theme.scaled(4)
                }
                FerryButton {
                  objectName: "searchButton"
                  ferryTheme: theme
                  text: "⌕"
                  implicitWidth: implicitHeight
                  visible: root.contactCardsSupported || root.searchSupported
                  Accessible.name: root.searchSupported ? "Search" : "Contacts"
                  ToolTip.visible: hovered
                  ToolTip.text: (root.searchSupported
                    ? "Search messages, contacts and calls" : "Search contacts") + " (Ctrl+F)"
                  onClicked: searchPopup.open()
                }
                FerryButton {
                  ferryTheme: theme
                  text: "+"
                  implicitWidth: implicitHeight
                  highlighted: true
                  Accessible.name: "New message"
                  ToolTip.visible: hovered
                  ToolTip.text: "New message"
                  onClicked: newMessagePopup.open()
                }
              }

              FerryTextField {
                id: threadSearch
                objectName: "conversationFilter"
                ferryTheme: theme
                Layout.fillWidth: true
                Layout.bottomMargin: theme.scaled(4)
                implicitHeight: theme.scaled(34)
                placeholderText: "Find a conversation"
                Accessible.name: placeholderText
                rightPadding: clearFilter.width
                Keys.onEscapePressed: clear()
                onAccepted: {
                  if (threadList.count === 0) return
                  root.pendingMessageHandle = ""
                  root.selectedThreadKey = threadList.rows[0].key
                  composer.forceActiveFocus()
                }
                FerryButton {
                  id: clearFilter
                  ferryTheme: theme
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  visible: threadSearch.text.length > 0
                  text: "×"
                  bare: true
                  Accessible.name: "Clear filter"
                  onClicked: {
                    threadSearch.clear()
                    threadSearch.forceActiveFocus()
                  }
                }
              }

              ListView {
                id: threadList
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: theme.scaled(5)
                // Replacing an array model resets ListView to the first row
                // even when a refresh only clears the selected unread badge.
                readonly property var rows: conversationLogic.filterThreads(root.threads, threadSearch.text)
                model: rows.length
                activeFocusOnTab: true
                Component.onCompleted: forceActiveFocus()
                // Selection is keyed so a refresh/reorder cannot open another
                // conversation just because ListView resets its current index.
                currentIndex: threadList.rows.findIndex(thread => thread.key === root.selectedThreadKey)
                keyNavigationEnabled: false
                Keys.onUpPressed: moveSelection(-1)
                Keys.onDownPressed: moveSelection(1)

                function moveSelection(step) {
                  if (threadList.rows.length === 0) return
                  const selected = threadList.rows.findIndex(thread => thread.key === root.selectedThreadKey)
                  const next = selected < 0 ? (step > 0 ? 0 : threadList.rows.length - 1)
                    : Math.max(0, Math.min(threadList.rows.length - 1, selected + step))
                  root.pendingMessageHandle = ""
                  root.selectedThreadKey = threadList.rows[next].key
                  positionViewAtIndex(next, ListView.Contain)
                }

                delegate: ItemDelegate {
                  id: threadDelegate
                  required property int index
                  // Filtered-out delegates can briefly outlive their rows.
                  readonly property var modelData: threadList.rows[index]
                    || {key: "", name: "", messages: []}
                  width: threadList.width
                  implicitHeight: Math.max(theme.scaled(60), threadContent.implicitHeight + theme.scaled(14))
                  highlighted: modelData.key === root.selectedThreadKey
                  leftPadding: theme.scaled(8)
                  rightPadding: theme.scaled(8)
                  onClicked: {
                    root.pendingMessageHandle = ""
                    root.selectedThreadKey = modelData.key
                    threadList.forceActiveFocus()
                  }
                  contentItem: Row {
                    clip: true
                    spacing: theme.scaled(10)

                    ContactAvatar {
                      ferryTheme: theme
                      photos: avatars
                      thread: threadDelegate.modelData
                      width: implicitWidth
                      height: implicitHeight
                      anchors.verticalCenter: parent.verticalCenter
                    }

                    Column {
                      id: threadContent
                      width: parent.width - x - theme.scaled(28)
                      anchors.verticalCenter: parent.verticalCenter
                      spacing: theme.scaled(3)
                      Item {
                        width: parent.width
                        height: threadName.implicitHeight
                        Text {
                          id: inboxTime
                          anchors.right: parent.right
                          anchors.baseline: threadName.baseline
                          readonly property bool draft: conversationLogic.hasDraft(threadDelegate.modelData.key)
                          text: draft ? "Draft" : (threadDelegate.modelData.inbox_timestamp || "")
                          textFormat: Text.PlainText
                          color: draft || root.threadIsUnread(threadDelegate.modelData) ? theme.accent : theme.muted
                          font.family: theme.fontFamily
                          font.pixelSize: theme.captionSize
                          width: Math.min(implicitWidth, parent.width * 0.45)
                          elide: Text.ElideRight
                        }
                        Text {
                          id: threadName
                          width: Math.max(0, parent.width - inboxTime.width - theme.scaled(5))
                          text: threadDelegate.modelData.name
                          textFormat: Text.PlainText
                          color: theme.windowText
                          font.family: theme.fontFamily
                          font.pixelSize: Math.round(theme.baseFontSize * 1.08)
                          font.bold: threadDelegate.highlighted || root.threadIsUnread(threadDelegate.modelData)
                          wrapMode: Text.NoWrap
                          maximumLineCount: 1
                          elide: Text.ElideRight
                          clip: true
                        }
                      }
                      QuickshellThreadPreview {
                        width: parent.width
                        thread: threadDelegate.modelData
                        ferryTheme: theme
                      }
                    }
                    Text {
                      anchors.verticalCenter: parent.verticalCenter
                      text: threadDelegate.modelData.starred ? "★" : "☆"
                      opacity: threadDelegate.modelData.starred || threadDelegate.hovered ? 1 : 0.68
                      textFormat: Text.PlainText
                      color: threadDelegate.modelData.starred
                        ? theme.accent : theme.muted
                      font.family: theme.fontFamily
                      font.pixelSize: theme.headingSize
                      Accessible.name: threadDelegate.modelData.starred
                        ? "Unstar conversation" : "Star conversation"
                      MouseArea {
                        anchors.fill: parent
                        anchors.margins: -theme.scaled(6)
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                          root.setThreadStarred(
                            threadDelegate.modelData.key,
                            !threadDelegate.modelData.starred
                          )
                        }
                      }
                    }
                  }
                  background: Rectangle {
                    color: threadDelegate.highlighted ? theme.selectedSurface
                      : threadDelegate.hovered ? theme.hoverSurface : "transparent"
                    border.color: "transparent"
                    Rectangle {
                      width: 2
                      height: parent.height
                      color: theme.accent
                      visible: threadDelegate.highlighted
                    }
                    radius: theme.controlRadius
                  }
                  TapHandler {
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

                Column {
                  anchors.centerIn: parent
                  visible: threadList.count === 0
                  spacing: theme.scaled(6)
                  FerryLabel {
                    ferryTheme: theme
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: threadSearch.text.trim() ? "No matches" : "No conversations"
                    color: theme.windowText
                    font.bold: true
                    font.letterSpacing: 1
                  }
                  FerryLabel {
                    ferryTheme: theme
                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: !threadSearch.text.trim()
                    text: "New iPhone messages will appear here."
                    color: theme.muted
                    font.pixelSize: theme.captionSize
                  }
                  FerryButton {
                    objectName: "clearConversationSearch"
                    ferryTheme: theme
                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: threadSearch.text.trim() !== ""
                    text: "Clear search"
                    onClicked: {
                      threadSearch.clear()
                      threadSearch.forceActiveFocus()
                    }
                  }
                }
              }

              RowLayout {
                Layout.fillWidth: true
                FerryButton {
                  ferryTheme: theme
                  text: "iPhone settings"
                  labelSize: theme.baseFontSize
                  labelBold: true
                  bare: true
                  subtle: true
                  leftPadding: theme.scaled(4)
                  Accessible.name: "iPhone settings"
                  ToolTip.visible: hovered
                  ToolTip.text: "iPhone settings"
                  onClicked: root.phoneSettingsVisible = true
                }
                Item { Layout.fillWidth: true }
              }
            }
          }

          Rectangle {
            id: conversationPane
            SplitView.fillWidth: true
            SplitView.minimumWidth: theme.scaled(320)
            property var thread: root.selectedThread()
            color: theme.windowSurface

            ColumnLayout {
              anchors.fill: parent
              anchors.margins: theme.scaled(12)
              spacing: theme.scaled(10)

              RowLayout {
                Layout.fillWidth: true
                ContactAvatar {
                  id: conversationAvatar
                  objectName: "conversationAvatar"
                  ferryTheme: theme
                  photos: avatars
                  thread: conversationPane.thread
                  visible: conversationPane.thread !== null
                }
                ColumnLayout {
                  Layout.fillWidth: true
                  spacing: theme.scaled(2)
                  FerryLabel {
                    ferryTheme: theme
                    Layout.fillWidth: true
                    text: conversationPane.thread ? conversationPane.thread.name : "Messages"
                    textFormat: Text.PlainText
                    color: theme.windowText
                    font.bold: true
                    font.pixelSize: theme.headingSize
                    elide: Text.ElideRight
                  }
                  FerryLabel {
                    ferryTheme: theme
                    Layout.fillWidth: true
                    visible: conversationPane.thread !== null
                    text: visible
                      ? (conversationPane.thread.is_group ? "To: " : "Reply to: ")
                        + conversationPane.thread.recipients.join(", ")
                      : ""
                    textFormat: Text.PlainText
                    color: theme.muted
                    font.pixelSize: theme.bodySmallSize
                    elide: Text.ElideRight
                    ToolTip.visible: recipientHover.hovered
                    ToolTip.text: text
                    HoverHandler { id: recipientHover }
                  }
                }
                FerryButton {
                  ferryTheme: theme
                  visible: conversationPane.thread
                    && (conversationPane.thread.group_origin === "named"
                        || conversationPane.thread.group_origin === "unnamed")
                  text: "Members"
                  bare: true
                  onClicked: root.openGroupParticipants(conversationPane.thread, "")
                }
              }

              Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: theme.divider
              }

              Label {
                Layout.fillWidth: true
                visible: conversationPane.thread !== null
                  && conversationPane.thread.messages_truncated === true
                text: "Showing recent messages. Older messages remain in local history."
                wrapMode: Text.Wrap
                color: theme.windowText
              }

              ListView {
                id: messageList
                property bool stickToBottom: true
                property string threadKey: conversationPane.thread
                  ? conversationPane.thread.key : ""

                function scrollToBottom() {
                  if (stickToBottom && count > 0) positionViewAtBeginning()
                }

                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: theme.scaled(8)
                // Start layout at the newest bubble, even before ListView knows
                // the heights of earlier rows. Keep the backend order intact.
                verticalLayoutDirection: ListView.BottomToTop
                readonly property var messages: conversationPane.thread
                  ? conversationPane.thread.messages : []
                model: messages.length
                onThreadKeyChanged: {
                  stickToBottom = true
                  scrollToBottom()
                }
                onCountChanged: scrollToBottom()
                onMovementStarted: stickToBottom = false
                onMovementEnded: stickToBottom = atYEnd
                delegate: Item {
                  id: messageRow
                  required property int index
                  // A shorter snapshot can arrive before old rows are removed.
                  readonly property var modelData: messageList.messages[
                    messageList.messages.length - 1 - index] || {body: "", outgoing: false}
                  width: messageList.width
                  height: dayLabel.height + bubble.height

                  FerryLabel {
                    id: dayLabel
                    ferryTheme: theme
                    anchors.horizontalCenter: parent.horizontalCenter
                    height: text ? implicitHeight + theme.scaled(14) : 0
                    text: messageRow.modelData.display_day || ""
                    textFormat: Text.PlainText
                    verticalAlignment: Text.AlignVCenter
                    color: theme.muted
                    font.bold: true
                    font.pixelSize: theme.bodySmallSize
                  }

                  QuickshellMessageBubble {
                    id: bubble
                    y: dayLabel.height
                    message: messageRow.modelData
                    availableWidth: messageList.width
                    availableHeight: messageList.height
                    expandBody: true
                    showSender: conversationPane.thread
                      && conversationPane.thread.is_group
                    ferryTheme: theme
                    anchors.right: messageRow.modelData.outgoing ? parent.right : undefined
                    anchors.left: messageRow.modelData.outgoing ? undefined : parent.left
                  }
                }

                Column {
                  anchors.centerIn: parent
                  visible: conversationPane.thread === null
                  spacing: theme.scaled(8)
                  FerryLabel {
                    ferryTheme: theme
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: "✉"
                    color: theme.accent
                    font.pixelSize: theme.scaled(32)
                  }
                  FerryLabel {
                    ferryTheme: theme
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: root.threads.length ? "Choose a conversation" : "Start a conversation"
                    color: theme.windowText
                    font.bold: true
                    font.letterSpacing: 1
                  }
                  FerryLabel {
                    ferryTheme: theme
                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: root.threads.length > 0
                    text: "Select a chat to read and reply."
                    color: theme.muted
                  }
                  FerryButton {
                    objectName: "startConversation"
                    anchors.horizontalCenter: parent.horizontalCenter
                    ferryTheme: theme
                    highlighted: true
                    text: "New message"
                    onClicked: newMessagePopup.open()
                  }
                }
              }

              Rectangle {
                Layout.fillWidth: true
                implicitHeight: groupRosterPrompt.implicitHeight + theme.scaled(20)
                visible: conversationPane.thread
                  && conversationPane.thread.participants_required === true
                color: theme.control
                border.color: theme.accent
                radius: theme.controlRadius

                RowLayout {
                  id: groupRosterPrompt
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.margins: theme.scaled(10)
                  spacing: theme.scaled(10)

                  FerryLabel {
                    ferryTheme: theme
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: conversationPane.thread
                      ? conversationPane.thread.roster_changed
                        ? (conversationPane.thread.unexpected_sender || "Someone new")
                          + " is not in BlueFerry's saved participant list for "
                          + conversationPane.thread.name
                          + ". Review the list before replying."
                        : (conversationPane.thread.prompt_sender || "Someone")
                          + " has sent a message to the group "
                          + conversationPane.thread.name
                          + ". BlueFerry needs its participant list before you can reply."
                      : ""
                  }
                  FerryButton {
                    ferryTheme: theme
                    text: "Add participants"
                    highlighted: true
                    onClicked: root.openGroupParticipants(conversationPane.thread, "")
                  }
                }
              }

              Rectangle {
                Layout.fillWidth: true
                visible: conversationPane.thread !== null
                implicitHeight: composerRow.implicitHeight + theme.scaled(16)
                color: theme.control
                border.color: composer.activeFocus ? theme.accent : theme.divider
                radius: theme.controlRadius

                RowLayout {
                  id: composerRow
                  anchors.fill: parent
                  anchors.margins: theme.scaled(6)
                  FerryMessageComposer {
                    ferryTheme: theme
                    id: composer
                    Layout.fillWidth: true
                    placeholderText: "Write a message…"
                    flat: true
                    // Send asks for unconfirmed group members first.
                    enabled: conversationLogic.canCompose(conversationPane.thread)
                    onAccepted: {
                      if (sendMessageButton.enabled) sendMessageButton.clicked()
                    }
                  }
                  FerryButton {
                    ferryTheme: theme
                    id: sendMessageButton
                    Layout.alignment: composer.multiline ? Qt.AlignBottom : Qt.AlignVCenter
                    text: root.sendBusy ? "Sending…" : "Send ↵"
                    implicitHeight: theme.scaled(34)
                    background: Rectangle {
                      radius: theme.controlRadius
                      color: !sendMessageButton.enabled ? theme.control
                        : sendMessageButton.down ? "#183f7c"
                        : sendMessageButton.hovered ? "#306ecb" : theme.outgoingBubble
                      border.width: sendMessageButton.activeFocus ? 2 : 0
                      border.color: theme.accent
                    }
                    contentItem: FerryLabel {
                      ferryTheme: theme
                      text: sendMessageButton.text
                      color: sendMessageButton.enabled ? theme.outgoingText : theme.muted
                      font.bold: true
                      horizontalAlignment: Text.AlignHCenter
                      verticalAlignment: Text.AlignVCenter
                    }
                    highlighted: true
                    enabled: composer.enabled && composer.text.trim() !== "" &&
                             !root.groupParticipantsBusy && !root.sendBusy
                    onClicked: root.sendComposer()
                  }
                }
              }
            }
          }
        }

        PhoneSettingsPage {
          id: phoneSettingsPage
          ferryTheme: theme
          setup: setupController
          status: Object.assign({}, root.backendStatus, {
            notification_policy: root.notificationPolicy,
            contacts_only_notifications: root.contactsOnlyNotifications,
            proximity_lock_enabled: root.proximityLock.value,
            storage_policy: root.storagePolicy,
            bluetooth_restart_command: root.bluetoothRestartCommand
          }, root.backendStatus.media_control_enabled === undefined ? {} : {
            media_control_enabled: root.mediaControl.value
          }, root.backendStatus.media_mpris_enabled === undefined ? {} : {
            media_mpris_enabled: root.mprisPlayer.value
          }, root.backendStatus.profile_reset_auto === undefined ? {} : {
            profile_reset_auto: root.autoProfileReset.value
          }, root.backendStatus.calls_enabled === undefined ? {} : {
            calls_enabled: root.callsChoice.value
          }, root.backendStatus.call_history_enabled === undefined ? {} : {
            call_history_enabled: root.callHistory.value,
            missed_call_notifications: root.missedCallPopups.value
          }, root.backendStatus.contact_photos === undefined ? {} : {
            contact_photos: root.contactPhotos.value
          }, root.backendStatus.otp_autocopy === undefined ? {} : {
            otp_autocopy: root.otpAutocopy.value
          }, root.backendStatus.phone_battery_warning === undefined ? {} : {
            phone_battery_warning: root.batteryWarning.value
          }, typeof root.backendStatus.mirror_iphone_removals !== "boolean" ? {} : {
            mirror_iphone_removals: root.mirrorRemovals.value
          })
          tether: root.tether
          features: root.features
          featurePending: root.featurePending
          doctor: root.doctor
          callAudio: root.callAudio
          quickReplies: root.quickReplies
          notificationList: root.notificationList
          notificationPinError: root.notificationPinError
          notificationApps: root.notificationApps
          contactsSyncNotice: root.contactsSyncNotice
          storageResetNotice: root.storageResetNotice
          busy: ({notifications: root.notificationPolicyBusy,
                  contactsOnly: root.contactsOnlyNotificationsBusy,
                  ancsActions: root.ancsActionsBusy,
                  mediaControl: root.mediaControl.busy,
                  mprisPlayer: root.mprisPlayer.busy,
                  phoneAudio: root.phoneAudioBusy,
                  autoProfileReset: root.autoProfileReset.busy,
                  proximityLock: root.proximityLock.busy,
                  calls: root.callsChoice.busy,
                  callAudio: root.callAudioBusy,
                  quickReplies: root.quickRepliesBusy,
                  callHistory: root.callHistory.busy || root.missedCallPopups.busy,
                  tether: root.tetherBusy,
                  photos: root.contactPhotos.busy,
                  otp: root.otpAutocopy.busy,
                  batteryWarning: root.batteryWarning.busy,
                  mirrorRemovals: root.mirrorRemovals.busy,
                  reconnect: root.reconnectBusy,
                  syncContacts: root.syncContactsBusy,
                  features: Object.keys(root.featurePending).length > 0,
                  restart: root.restartBusy,
                  pin: root.notificationPinBusy,
                  notificationApps: root.notificationAppsBusy,
                  storage: root.storagePolicyBusy || root.storageResetBusy,
                  storageReset: root.storageResetBusy})
          visible: root.phoneSettingsVisible
          Layout.fillWidth: true
          Layout.fillHeight: true
          onCloseRequested: root.phoneSettingsVisible = false
          onPairingIssueRequested: pairingIssuePopup.open()
          onStorageResetRequested: if (storageResetPopup.offered) storageResetPopup.open()
          onErrorRequested: message => root.errorText = message
          onReloadRequested: root.reload()
          onOperationRequested: (method, args) => {
            if (method === "set_notification_policy") root.notificationPolicyBusy = true
            if (method === "set_contact_photos") root.contactPhotos.request(args.enabled)
            if (method === "set_otp_autocopy") root.otpAutocopy.request(args.enabled)
            if (method === "set_phone_battery_warning") root.batteryWarning.request(args.enabled)
            if (method === "set_mirror_notification_removals") root.mirrorRemovals.request(args.enabled)
            if (method === "reconnect_phone") root.reconnectBusy = true
            if (method === "sync_contacts") {
              root.contactsSyncNotice = ""
              root.syncContactsBusy = true
            }
            if (method === "set_feature") {
              const pending = Object.assign({}, root.featurePending)
              pending[args.name] = args.enabled === true
              root.featurePending = pending
            }
            if (method === "restart_backend") root.restartBusy = true
            if (method === "toggle_notification_app") {
              if (root.notificationAppsBusy) return
              root.notificationAppsBusy = true
            }
            if (method === "set_notification_pinned") {
              if (root.notificationPinBusy) return
              root.notificationPinBusy = true
              root.notificationPinError = ""
            }
            if (method === "doctor") {
              if (root.doctor.running === true) return
              root.doctor = Object.assign({}, root.doctor, {running: true})
            }
            if (method === "set_contacts_only_notifications") {
              root.contactsOnlyNotifications = args.enabled
              root.contactsOnlyNotificationsBusy = true
            }
            if (method === "set_ancs_notification_actions") root.ancsActionsBusy = true
            if (method === "set_phone_audio_route") root.phoneAudioBusy = true
            if (method === "set_media_control") root.mediaControl.request(args.enabled)
            if (method === "set_mpris_player") root.mprisPlayer.request(args.enabled)
            if (method === "set_auto_profile_reset") root.autoProfileReset.request(args.enabled)
            if (method === "set_proximity_lock") root.proximityLock.request(args.enabled)
            if (method === "set_calls_enabled") root.callsChoice.request(args.enabled)
            if (method === "set_call_audio_device") root.callAudioBusy = true
            if (method === "save_quick_reply" || method === "remove_quick_reply")
              root.quickRepliesBusy = true
            if (method === "set_call_history") {
              root.callHistory.request(args.enabled)
              root.missedCallPopups.request(args.missed_call_notifications)
            }
            if (method.indexOf("tether_") === 0) {
              if (root.tetherBusy) return
              root.tetherBusy = true
            }
            if (method === "set_storage_policy") {
              if (args.policy === "encrypted") root.storageUnlockAttempted = true
              root.storagePolicyBusy = true
            }
            backendBridge.request(method, args)
          }
        }
      }

      Popup {
        id: replaceTargetPopup
        onClosed: setupController.pendingReplacement = null
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(440), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(12)
          FerryLabel {
            ferryTheme: theme
            text: "Replace the saved iPhone?"
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: "Pairing this iPhone will remove BlueFerry's saved phone and its local Bluetooth bond. Before continuing, also forget this computer in the old iPhone's Bluetooth settings."
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              ferryTheme: theme
              text: "Cancel"
              onClicked: replaceTargetPopup.close()
            }
            FerryButton {
              ferryTheme: theme
              text: "Replace and pair"
              highlighted: true
              onClicked: {
                setupController.confirmReplacement()
                replaceTargetPopup.close()
              }
            }
          }
        }
      }

      Popup {
        id: pairingIssuePopup
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(440), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(12)
          FerryLabel {
            ferryTheme: theme
            text: "Report pairing issue"
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: "A pairing report was saved at " + setupController.pairingIssueReport
              + ". Attach that file to a GitHub issue and include the iPhone model and iOS version."
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              ferryTheme: theme
              text: "Cancel"
              onClicked: pairingIssuePopup.close()
            }
            FerryButton {
              ferryTheme: theme
              text: "Open GitHub"
              highlighted: true
              onClicked: {
                pairingIssuePopup.close()
                setupController.openPairingIssue()
              }
            }
          }
        }
      }

      Popup {
        id: storageResetPopup
        objectName: "storageResetPopup"
        // The popup goes away with the offer, such as when the data opens
        // again or the daemon stops, so a stale one cannot erase anything.
        readonly property bool offered: root.backendStatus.daemon === true
          && root.backendStatus.storage_reset === true
        onOfferedChanged: if (!offered) close()
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(440), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(12)
          FerryLabel {
            ferryTheme: theme
            text: "Reset local storage?"
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: "This permanently deletes local message history, cached contacts, call history and conversation preferences, and replaces BlueFerry's keyring key. Nothing is deleted from the iPhone."
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              id: storageResetCancelButton
              objectName: "storageResetCancelButton"
              ferryTheme: theme
              text: "Cancel"
              onClicked: storageResetPopup.close()
            }
            FerryButton {
              id: storageResetConfirmButton
              objectName: "storageResetConfirmButton"
              ferryTheme: theme
              text: "Erase and start over"
              highlighted: true
              enabled: storageResetPopup.offered && !root.storageResetBusy
                && !root.storagePolicyBusy
              onClicked: {
                root.resetStorage()
                storageResetPopup.close()
              }
            }
          }
        }
      }

      Popup {
        id: deleteThreadsPopup
        property string threadKey: ""
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(440), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(12)
          FerryLabel {
            ferryTheme: theme
            text: "Delete conversation?"
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: "This permanently deletes this local message history and group metadata. Nothing is deleted from your iPhone. A new message can create the conversation again."
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              ferryTheme: theme
              text: "Cancel"
              onClicked: deleteThreadsPopup.close()
            }
            FerryButton {
              ferryTheme: theme
              text: root.deleteThreadsBusy ? "Deleting…" : "Delete locally"
              highlighted: true
              enabled: !root.deleteThreadsBusy
              onClicked: {
                root.deleteThreadsBusy = true
                backendBridge.request("delete_threads", {
                  thread_keys: [deleteThreadsPopup.threadKey]
                })
                deleteThreadsPopup.close()
              }
            }
          }
        }
      }

      Menu {
        id: threadContextMenu
        property string threadKey: ""

        MenuItem {
          text: {
            var thread = root.threadByKey(threadContextMenu.threadKey)
            return thread && thread.starred
              ? "Unstar Conversation" : "Star Conversation"
          }
          onTriggered: {
            var thread = root.threadByKey(threadContextMenu.threadKey)
            root.setThreadStarred(
              threadContextMenu.threadKey,
              !(thread && thread.starred)
            )
          }
        }
        MenuItem {
          text: "Delete Conversation"
          onTriggered: {
            deleteThreadsPopup.threadKey = threadContextMenu.threadKey
            deleteThreadsPopup.open()
          }
        }
      }

      Shortcut {
        // Find has several bindings (Ctrl+F, F3 …); bind every one of them.
        sequences: [StandardKey.Find]
        enabled: root.contactCardsSupported || root.searchSupported
        onActivated: searchPopup.open()
      }

      Popup {
        id: searchPopup
        objectName: "searchPopup"
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(560), applicationSurface.width - theme.scaled(24))
        height: Math.min(theme.scaled(560), applicationSurface.height - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        onOpened: {
          searchPanel.clear()
          root.contactCard = ({})
          root.runSearch("")
          searchPanel.focusField()
        }
        onClosed: {
          searchTimer.stop()
          root.forgetSearch()
        }

        Timer {
          id: searchTimer
          // search_view.TYPING_DELAY_MS
          interval: 250
          onTriggered: root.runSearch(searchPanel.query)
        }

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(8)
          RowLayout {
            Layout.fillWidth: true
            FerryLabel {
              ferryTheme: theme
              Layout.fillWidth: true
              text: root.searchSupported ? "Search" : "Contacts"
              font.bold: true
              font.pixelSize: theme.headingSize
            }
            FerryButton {
              ferryTheme: theme
              text: "Close"
              onClicked: searchPopup.close()
            }
          }
          QuickshellSearch {
            id: searchPanel
            objectName: "searchPanel"
            ferryTheme: theme
            Layout.fillWidth: true
            Layout.fillHeight: true
            contacts: root.contactCards
            results: root.searchResults
            card: root.contactCard
            searchSupported: root.searchSupported
            contactsSupported: root.contactCardsSupported
            busy: root.contactCardsBusy
            error: root.searchError
            dialHint: String(root.backendStatus.dial_hint || "")
            onQueryEdited: {
              root.searchBusyRetries = 0
              searchTimer.restart()
            }
            onMoreContactsRequested: root.loadContactCards(Number(root.contactCards.next_offset || 0))
            onContactRequested: contactId => backendBridge.requestLatest("contact_card", {id: contactId})
            onCardClosed: {
              backendBridge.cancelLatest("contact_card")
              root.contactCard = ({})
            }
            onConversationRequested: (threadKey, handle) => {
              searchPopup.close()
              if (handle !== "") root.openMessage(handle)
              else root.openThread(threadKey)
            }
            onCallRequested: number => {
              dialConfirmPopup.number = number
              dialConfirmPopup.open()
            }
            onMessageRequested: address => {
              searchPopup.close()
              newMessagePopup.presetRecipient = address
              newMessagePopup.open()
            }
          }
        }
      }

      // Confirm before dialing, as in the other clients.
      Popup {
        id: dialConfirmPopup
        objectName: "dialConfirmPopup"
        property string number: ""
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(420), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(12)
          FerryLabel {
            ferryTheme: theme
            text: "Call " + dialConfirmPopup.number + "?"
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: "The iPhone places the call. Answer, hold and hang up on the iPhone or in another BlueFerry client."
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              ferryTheme: theme
              text: "Cancel"
              onClicked: dialConfirmPopup.close()
            }
            FerryButton {
              objectName: "dialConfirmCall"
              ferryTheme: theme
              text: root.dialBusy ? "Calling…" : "Call"
              highlighted: true
              enabled: !root.dialBusy && dialConfirmPopup.number !== ""
              onClicked: {
                root.dialBusy = true
                backendBridge.request("dial", {number: dialConfirmPopup.number})
              }
            }
          }
        }
      }

      Popup {
        id: newMessagePopup
        // A recipient chosen elsewhere (the contact search) for the next opening.
        property string presetRecipient: ""
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(440), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        onOpened: {
          newRecipient.text = newMessagePopup.presetRecipient
          newMessagePopup.presetRecipient = ""
          newMessageBody.text = ""
          root.searchContacts("")
          if (newRecipient.text !== "") newMessageBody.forceActiveFocus()
          else newRecipient.forceActiveFocus()
        }

        Timer {
          id: contactSearchTimer
          interval: 180
          onTriggered: root.searchContacts(newRecipient.text)
        }

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(8)

          FerryLabel {
            ferryTheme: theme
            text: "New message"
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            text: "To"
            color: theme.muted
          }
          FerryTextField {
            ferryTheme: theme
            id: newRecipient
            Layout.fillWidth: true
            placeholderText: "Contact, phone number, or email address"
            Accessible.name: "Recipient"
            onTextEdited: contactSearchTimer.restart()
          }
          ListView {
            id: newContactResults
            Layout.fillWidth: true
            Layout.preferredHeight: count > 0
              ? Math.min(contentHeight, theme.scaled(180)) : 0
            visible: count > 0
            clip: true
            model: root.contactResults
            delegate: ItemDelegate {
              id: newContactDelegate
              required property var modelData
              width: newContactResults.width
              implicitHeight: newContactText.implicitHeight + theme.scaled(12)
              contentItem: Column {
                id: newContactText
                Text {
                  text: newContactDelegate.modelData.name
                  textFormat: Text.PlainText
                  color: theme.windowText
                  font.family: theme.fontFamily
                  font.pixelSize: theme.baseFontSize
                }
                Text {
                  text: newContactDelegate.modelData.address
                  textFormat: Text.PlainText
                  color: theme.muted
                  font.family: theme.fontFamily
                  font.pixelSize: theme.captionSize
                }
              }
              onClicked: {
                newRecipient.text = modelData.address
                root.searchContacts("")
                newMessageBody.forceActiveFocus()
              }
            }
          }
          FerryLabel {
            ferryTheme: theme
            text: "Message"
            color: theme.muted
          }
          FerryMessageComposer {
            ferryTheme: theme
            id: newMessageBody
            Layout.fillWidth: true
            placeholderText: "Write a message"
            Accessible.name: "Message text"
            onAccepted: {
              if (newMessageSendButton.enabled) newMessageSendButton.clicked()
            }
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              ferryTheme: theme
              text: "Cancel"
              onClicked: newMessagePopup.close()
            }
            FerryButton {
              ferryTheme: theme
              id: newMessageSendButton
              text: root.newMessageSendBusy ? "Sending…" : "Send"
              highlighted: true
              enabled: newRecipient.text.trim() !== ""
                && newMessageBody.text.trim() !== ""
                && !root.newMessageSendBusy
              onClicked: {
                root.newMessageSendBusy = true
                backendBridge.request("send", {
                  recipient: newRecipient.text,
                  body: newMessageBody.text
                })
              }
            }
          }
        }
      }

      Popup {
        id: senderConfirmPopup
        objectName: "senderConfirmPopup"
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(500), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(12)
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: root.senderConfirmThread
              ? "Reply to " + root.senderConfirmThread.name + " only?" : ""
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: root.senderConfirmThread
              ? "The latest message may have been sent in a group. Your reply goes only to "
                + (root.senderConfirmThread.recipients || []).join(", ") + "."
              : ""
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              ferryTheme: theme
              text: "Cancel"
              onClicked: senderConfirmPopup.close()
            }
            FerryButton {
              ferryTheme: theme
              objectName: "senderConfirmSend"
              text: "Reply only to sender"
              highlighted: true
              onClicked: root.sendToSenderOnly()
            }
          }
        }
      }

      Popup {
        id: rosterChangedPopup
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(500), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.warning
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(12)
          FerryLabel {
            ferryTheme: theme
            text: "Group membership may have changed"
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: root.rosterChangedThread
              ? (root.rosterChangedThread.unexpected_sender || "Someone new")
                + " sent a message to " + root.rosterChangedThread.name
                + ", but is not in BlueFerry's saved participant list. Replies are disabled until you review the list. This can also happen if you have multiple groups named "
                + root.rosterChangedThread.name
                + ", because BlueFerry cannot distinguish them."
              : ""
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              ferryTheme: theme
              text: "Not now"
              onClicked: rosterChangedPopup.close()
            }
            FerryButton {
              ferryTheme: theme
              text: "Review participants"
              highlighted: true
              onClicked: {
                const thread = root.rosterChangedThread
                rosterChangedPopup.close()
                root.openGroupParticipants(thread, "")
              }
            }
          }
        }
      }

      Popup {
        id: groupParticipantsPopup
        parent: applicationSurface
        x: Math.max(0, (applicationSurface.width - width) / 2)
        y: Math.max(0, (applicationSurface.height - height) / 2)
        width: Math.min(theme.scaled(520), applicationSurface.width - theme.scaled(24))
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: theme.scaled(18)
        readonly property var thread: root.groupParticipantsThread
        readonly property var missing: conversationLogic.missingMembers(
          groupParticipantsPopup.thread, root.participantEntries)
        // The query the current contact results answer. Results for an earlier
        // query are never offered while the debounced search is pending.
        property string searchedText: ""
        readonly property var suggestions: participantSearch.text.trim() === ""
          || participantSearch.text !== groupParticipantsPopup.searchedText
          ? [] : conversationLogic.participantSuggestions(root.contactResults, root.participantEntries)

        onOpened: {
          root.participantEntries = conversationLogic.participantDraft(root.groupParticipantsThread)
          participantSearch.text = ""
          root.searchContacts("")
          participantSearch.forceActiveFocus()
        }
        // Cancel leaves the draft in the composer and sends nothing.
        onClosed: root.groupParticipantsDraft = ""

        Timer {
          id: participantSearchTimer
          interval: 180
          onTriggered: {
            groupParticipantsPopup.searchedText = participantSearch.text
            root.searchContacts(participantSearch.text)
          }
        }

        background: Rectangle {
          color: theme.windowSurface
          border.color: theme.divider
          radius: theme.panelRadius
        }

        Overlay.modal: Rectangle {
          color: Qt.rgba(theme.windowSurface.r, theme.windowSurface.g,
                         theme.windowSurface.b, 0.72)
        }

        contentItem: ColumnLayout {
          spacing: theme.scaled(10)

          FerryLabel {
            ferryTheme: theme
            text: groupParticipantsPopup.thread
              ? "Who is in " + groupParticipantsPopup.thread.name + "?" : "Group participants"
            font.bold: true
            font.pixelSize: theme.headingSize
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: !groupParticipantsPopup.thread ? ""
              : groupParticipantsPopup.thread.group_origin === "unnamed"
                ? "BlueFerry couldn't match everyone in this group to one phone number or email. Add everyone else in it so you can reply from here."
                : "BlueFerry can't tell who is in " + groupParticipantsPopup.thread.name
                  + ". Add everyone else in it so you can reply from here."
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: theme.muted
            text: "This changes only BlueFerry, not the group on your iPhone."
          }
          Repeater {
            model: root.participantEntries
            delegate: RowLayout {
              id: participantRow
              required property var modelData
              Layout.fillWidth: true
              spacing: theme.scaled(8)
              Column {
                Layout.fillWidth: true
                Text {
                  width: parent.width
                  text: participantRow.modelData.name || participantRow.modelData.address
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  color: theme.windowText
                  font.family: theme.fontFamily
                  font.pixelSize: theme.baseFontSize
                }
                Text {
                  width: parent.width
                  visible: participantRow.modelData.name !== ""
                  text: participantRow.modelData.address
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  color: theme.muted
                  font.family: theme.fontFamily
                  font.pixelSize: theme.captionSize
                }
              }
              FerryButton {
                ferryTheme: theme
                text: "Remove"
                bare: true
                Accessible.name: "Remove " + (participantRow.modelData.name
                  || participantRow.modelData.address)
                onClicked: root.participantEntries = conversationLogic.removeParticipant(
                  root.participantEntries, participantRow.modelData.address)
              }
            }
          }
          FerryLabel {
            ferryTheme: theme
            objectName: "missingMembersHint"
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            visible: groupParticipantsPopup.missing.length > 0
            color: theme.warning
            text: "Still needed: " + groupParticipantsPopup.missing.join(", ")
          }
          FerryTextField {
            ferryTheme: theme
            id: participantSearch
            Layout.fillWidth: true
            placeholderText: "Add a contact, phone number, or email"
            Accessible.name: "Add participant"
            onTextEdited: participantSearchTimer.restart()
            // A typed address first; otherwise the best contact match.
            onAccepted: {
              const suggestions = groupParticipantsPopup.suggestions
              if (!root.addParticipant(text, "") && suggestions.length > 0)
                root.addParticipant(suggestions[0].address, suggestions[0].name)
            }
          }
          ListView {
            id: participantSuggestions
            Layout.fillWidth: true
            Layout.preferredHeight: count > 0
              ? Math.min(contentHeight, theme.scaled(160)) : 0
            visible: count > 0
            clip: true
            model: groupParticipantsPopup.suggestions
            delegate: ItemDelegate {
              id: participantSuggestion
              required property var modelData
              width: participantSuggestions.width
              implicitHeight: participantSuggestionText.implicitHeight + theme.scaled(12)
              contentItem: Column {
                id: participantSuggestionText
                Text {
                  text: participantSuggestion.modelData.name
                  textFormat: Text.PlainText
                  color: theme.windowText
                  font.family: theme.fontFamily
                  font.pixelSize: theme.baseFontSize
                }
                Text {
                  text: participantSuggestion.modelData.address
                  textFormat: Text.PlainText
                  color: theme.muted
                  font.family: theme.fontFamily
                  font.pixelSize: theme.captionSize
                }
              }
              onClicked: root.addParticipant(
                participantSuggestion.modelData.address, participantSuggestion.modelData.name)
            }
          }
          FerryLabel {
            ferryTheme: theme
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            visible: groupParticipantsPopup.thread !== null
              && groupParticipantsPopup.thread.group_origin !== "unnamed"
            color: theme.warning
            text: "Groups with the same name share this list."
          }
          RowLayout {
            Layout.alignment: Qt.AlignRight
            FerryButton {
              ferryTheme: theme
              text: "Cancel"
              onClicked: groupParticipantsPopup.close()
            }
            FerryButton {
              ferryTheme: theme
              id: saveParticipantsButton
              text: root.groupParticipantsBusy ? "Saving…" : "Save participants"
              highlighted: true
              enabled: groupParticipantsPopup.thread !== null
                && root.participantEntries.length >= 2
                && root.participantEntries.length <= conversationLogic.maxParticipants
                && !root.groupParticipantsBusy
              onClicked: {
                root.groupParticipantsBusy = true
                backendBridge.request("set_group_participants", {
                  thread_key: root.groupParticipantsThread.key,
                  recipients: root.participantEntries.map(entry => entry.address)
                })
              }
            }
          }
        }
      }
    }
  }

}
