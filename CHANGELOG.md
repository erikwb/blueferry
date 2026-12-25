# Changelog

## Unreleased

### Added

- Plugin levels at a glance (plugin API 1.7, `blueferry-plugin-api`
  1.7.0): a card item may carry a `glance`, a short plain-text level such
  as "100 %" (at most 20 characters). The clients show the item's icon and
  that level next to the iPhone's battery, so an accessory plugin's
  AirPods or watch battery stays in sight while **Plugins & Tools** is
  folded: GTK in the card strip, Qt under the battery in the phone panel,
  the terminal client as one line in the iPhone overview, Quickshell as
  one line in the header, and `blueferry cards` after the item. At most
  two per plugin and four in all, in card order; they come with the card
  (`CardChanged`), with no new signal or polling. Older plugins and older
  BlueFerry releases are unaffected: the key is optional and ignored where
  unknown.
- **Show Charging over USB** (Settings › Calls & Audio in every client,
  `blueferry features on usb_charging_state`, off by default, #427): while
  the paired iPhone is plugged into this computer with a data cable and
  trusts it, all clients and `blueferry phone-status` show "charging",
  "fully charged" or "plugged in, not charging" next to the battery. Bluetooth carries no charging state,
  so it says nothing while the iPhone charges elsewhere. Needs
  libimobiledevice (`ideviceinfo`, `idevice_id`); `blueferry doctor` and the
  switch say when it is missing. While it is on, any iPhone or iPad plugged
  in that does not trust this computer yet may show **Trust This
  Computer?**; tapping **Trust** on your own iPhone is the one-time setup
  (later than about a minute after plugging in: plug in again). Accepting on
  another device never makes BlueFerry show it: only the paired iPhone,
  recognised by its Bluetooth address, counts. `GetStatus` gains
  `phone_usb_charging`, `phone_battery_charging` and `phone_battery_full`.
  When Bluetooth has no exact battery level (the LE link failed, or only
  the 20 % hands-free steps are there), every client shows the exact level
  read over the cable instead (`phone_battery_source` `usb`, no "about");
  an exact LE level still wins, and the value goes with the cable. No
  low-battery warning while the phone charges on this computer's cable.

- **The iPhone's battery from a plugin** (plugin API 1.7,
  `blueferry-plugin-api` 1.7.0): a plugin with the new capability
  `battery` answers `GetPhoneBattery()` with `percent`, `charging`, `full`
  and `age_seconds` and emits the content-free `PhoneBatteryChanged()`
  whenever it read the phone (`PhoneBatteryService.set_phone_battery()` in
  the SDK; `FakeHost.phone_batteries` for tests). When neither Bluetooth LE
  nor USB has an exact level, every client shows the plugin's level as
  exact instead of the hands-free 20 % steps (`phone_battery_source`
  `plugin`); its "charging" or "fully charged" shows when USB says nothing,
  and the low-battery warning uses it. A value counts for three minutes
  after the plugin read it and goes when the plugin stops or is disabled.
  At most one plugin is used, the enabled one whose ID sorts first.
  BlueFerry cannot verify that the value is the paired iPhone's; `GetStatus`
  names the plugin (`phone_battery_plugin`), and `blueferry phone-status`
  and `blueferry doctor` show it. Without such a plugin nothing changes.

- Clicking a Messages popup opens the conversation with the reply field
  focused in Quickshell, Qt and GTK. Existing drafts stay in place.
- Filter recent notifications to **Pinned** in all four clients. Click a
  long entry in GTK or Qt to expand it. The photo grids mark videos and
  downloaded originals, and the terminal keeps your selection when filtering.

- Contact cards put calling and messaging within easy reach. Quickshell
  remembers your place when you go back to search results.
- Qt scrolls to incoming calls, GTK labels call controls when space allows,
  and the terminal only shows actions available for the current call.
  Empty inboxes and searches now offer a way to get started or try again.

- GTK, Qt and Quickshell guide you through finding an iPhone and checking
  the pairing code. Expand **Pairing Options** for adapter-specific choices.
  Qt gives Settings the whole window. Quickshell keeps categories in reach
  while you scroll.
- When the service pauses automatic retries, all four clients show the
  next attempt and a way to reconnect from the main screen. In the terminal,
  press **b** outside a text field.

- **Find a conversation** filters the GTK, Qt and Quickshell inbox by name,
  recipient or latest message. Enter opens the first match. Chats group
  messages by day, and Quickshell now shows long messages in full.
- The Qt header opens the phone panel on demand. GTK puts setup hints in
  Quick Settings, and the terminal hides routine status rows when connected
  and ready.

- Qt, GTK, Quickshell and the terminal keep a separate reply draft for each
  conversation until you quit. A **Draft** label helps you find unfinished
  replies. Conversation previews show who spoke last in a group and which
  messages you sent.

- GTK: **Quick Reply from Message Popups** (Settings › Notifications ›
  Content and Actions, off by default). Clicking a message popup opens a
  small box at the top center of the screen with the last four messages of
  that conversation and a reply field; Enter sends with the same group checks
  as the window, **Sent** shows once the iPhone confirms, and Esc or a click
  elsewhere closes it. A reply that needs a confirmation, and **Open in
  BlueFerry**, open the window with the typed text. The box is pinned with
  gtk4-layer-shell where the compositor supports the layer shell protocol
  (`BLUEFERRY_GTK4_LAYER_SHELL_LIB` names a library outside the linker path)
  and is a small window otherwise. The Debian, Fedora and Arch GTK packages
  recommend gtk4-layer-shell.
- Cover art of the iPhone's current track over AVRCP (Basic Imaging Profile),
  shown in the Qt, GTK and Quickshell clients, reported as `cover` in
  `GetNowPlaying` and `phone_media_cover` in `GetStatus`, and published as
  MPRIS `mpris:artUrl`.
  Images stay local in an owner-only cache; part of the media-control opt-in.
- Fedora packages: `blueferry-quickshell` is now built as an RPM alongside
  the GTK and Qt clients; it requires Fedora's `quickshell` package (Fedora 44
  or newer).
- Terminal client plugins: the iPhone overview shows **From Plugins** (card
  items with their buttons, re-read on `CardChanged` while it is open) and
  **Send to…** with a path field that completes paths; card buttons with
  `sendTo` ask only for paths. Settings › Plugins installs, updates, removes
  and switches plugins (every install shows what it runs first), manages the
  plugin lists, opens the guided settings form (sections, ShowIf, Test
  Connection, browser sign-in, the plugin's own buttons; stored secrets
  never shown) and shows a plugin's log in the terminal (`g`). **Photos** in
  the command palette (while a photo plugin is enabled) lists its newest
  items and opens one in the image viewer. The GTK plugin settings presenter
  moved to `blueferry.plugin_settings_presenter` so the terminal client
  shares it without loading GTK.
- `plugin_card_watch` (dbus-python) hears `CardChanged` from enabled card
  plugins only, one match per plugin bus name checked against its owner, for
  the clients without the GTK or Qt D-Bus stack.
- Quickshell panel: **From Plugins** under the now-playing strip shows the
  enabled card plugins' items (for example AirPods or the calendar) with
  their buttons while the conversations are shown. The bridge serves
  `plugin_cards` and `plugin_action` on the shared `PluginSurfacesModel` and
  forwards `CardChanged` (through `plugin_card_watch`) as
  `plugin-cards-changed`. Buttons that send files are left out: the panel
  has no file picker.
- When BlueFerry detects no local call audio after about 8 seconds, the call
  view explains how to choose this computer on the iPhone. The `phone` state
  in `Calls1.ListCalls` indicates missing local streams
  ([#230](https://github.com/erikwb/blueferry/issues/230)).
- A lasting desktop notification while an iPhone call is in progress, with
  the caller, the start time, an **On hold** state, and a **Hang up** button.
  Closing it never ends the call
  ([#230](https://github.com/erikwb/blueferry/issues/230)).
- Decline a ringing call with a text to the caller: saved replies (up to 5,
  translated defaults) or your own text, through
  `Calls1.DeclineWithMessage`, `SetCallQuickReplies`,
  `blueferry calls decline-with-message` and `blueferry calls replies`.
  A text that cannot be sent is reported; the call stays declined.
- The call duration in the clients and in `blueferry calls` now counts from
  the moment the call was answered instead of the first ring, and shows hours
  (`1:02:05`). `Calls1.ListCalls` reports the start as `active_since`
  ([#230](https://github.com/erikwb/blueferry/issues/230)).
- The ringing-call popup can decline with a text: **Reply…** on notification
  servers with inline replies, otherwise the first saved reply.
- Contact cards: the contact cache now keeps each number with its iPhone
  label, labelled email addresses, postal addresses, company and job title,
  inside the encrypted contact records only. `Messages1.ListContactCards`
  pages through the cards (optionally filtered, no photo bytes) and
  `GetContact` returns one card with its photo; `GetStatus` reports
  `contact_card_count` and `contact_card_epoch` (changes when card ids may
  no longer resolve). Card queries ignore case, accents and Unicode forms.
  CLI: `blueferry contacts list|show`.
- Contact list photos: `Messages1.GetContactCardPhotos` returns the photos of
  up to 50 cards by id in one call (bounded reply, no decoding in the
  daemon), and the shared contact list model loads them for the rows on
  screen, in memory only, with initials as the fallback.
- Global search: `Messages1.Search` looks through conversations, messages,
  contact cards and call history in one call and groups the hits with the
  ids to open them. It searches only the decrypted data the daemon already
  holds in memory; there is no search index on disk. `ListCallHistory`
  entries gain an opaque `id`, and `GetStatus` reports `search_result_limit`.
  CLI: `blueferry search`.
- Client models: `contacts_model` and `search_model` hold the paging,
  typing delay, stale-id and busy handling of the contact list and the
  global search for the KDE, GTK and terminal clients, drop contact photos
  once the option is off and search results once their data changes
  (`GlobalSearch.invalidate`); recent-call rows
  from `phone_overview.call_groups` carry the ids of the folded calls.
- KDE client: a **Contacts** tab lists the contact cards with a search
  field (searching after a short pause while typing) and loads more cards
  while scrolling; a card shows every labelled number, email and postal
  address, company, job title and photo, with **Call** (asks first) and
  **Message**, and the list reloads when `contact_card_epoch` changes. A
  global search (header magnifier, `Ctrl+K` or `Ctrl+F`) shows the grouped
  hits and opens the conversation at the message, the contact card or the
  call.
- Quickshell: a search button (and Ctrl+F) opens a popup that lists and
  searches the contact cards and, from two characters on, searches
  conversations, messages, contacts and calls. Hits open their
  conversation or contact card; a card's numbers and addresses and call
  hits offer Call (confirmed first) and Message. Read only while the popup
  is open.
- Mute the desktop popups of single iPhone apps: `Messages1.ListNotificationApps`
  lists the apps seen since the daemon started (memory only) plus the muted
  ones, `SetNotificationAppMuted` saves a choice under the storage policy, and
  `Events1.NotificationAppsChanged` invalidates the list. CLI:
  `blueferry notifications apps|mute|unmute`. The environment allowlist and
  blocklist stay a hard filter in front of it.
- `blueferry media volume up|down` sends one iPhone volume step and confirms
  it with the last reported level; `blueferry media volume` prints the level.
  A shared presenter (`media_volume_view`) prepares the volume buttons for the
  graphical and terminal clients.
- Pin entries of the opt-in iPhone notification list so they stay listed,
  also across restarts, until unpinned (`Messages1.SetNotificationPinned`,
  `blueferry notifications pin`/`unpin`). Pins are saved under the local data
  policy, at most 20; entries removed on the iPhone are marked as such.
- KDE client: volume down/up buttons and the reported level under the
  now-playing transport buttons; **Pin**/**Unpin** on entries of the
  Notifications tab, with a pin marker, greyed-out entries removed on the
  iPhone or from muted apps, and the pin limit and errors shown above the
  list; a **Muted apps** section in Settings › Notifications with a switch per
  app, refreshed on `NotificationAppsChanged` while it is shown.
- Terminal client: `-` and `+` step the iPhone volume, the now-playing line
  shows the reported level, and the iPhone overview has Volume Down,
  Play/Pause and Volume Up buttons. `P` pins or unpins the selected entry of
  iPhone Notifications, which marks pinned entries and dims removed ones and
  those of muted apps. Settings › Notifications › Muted apps mutes single
  apps with a checkbox each.
- Terminal client: `C` (or **Contacts** in the command palette) lists the
  contact cards with a search field and paging, shows every number, email
  and postal address of the selected card, and calls, messages or copies the
  selected entry. `f` (or **Search Everything**) searches conversations,
  messages, contacts and calls as you type and opens the hit: the
  conversation, the contact card or the call in Recent calls. Contact
  photos are not shown.
- Quickshell: volume down/up buttons with the iPhone's level in the
  now-playing strip, **Pin** / **Unpin** in the recent notification list
  (removed entries and entries of muted apps greyed out, the pin limit
  shown), and **Muted apps** under iPhone settings › Notifications. The
  bridge gains `set_notification_pinned`, `notification_apps` and
  `toggle_notification_app` and forwards `NotificationAppsChanged`.
- Shared presenter `file_drop_view` for the drop zones of the KDE and GTK
  main windows (both below). It holds the decisions and texts, so both
  clients send dropped files to a **Send to…** target the same way (the
  only target at once, a picker for several with the session's last pick
  preselected, or an explanation when no `share` plugin is there). Only
  local files, 1 to 64; folders and
  remote URIs are skipped with a note, and a client never runs two
  `SendFiles` at once across "Send to…", card sends and drops.
- KDE client: files dragged anywhere onto the main window go to a
  **Send to…** target (overlay "Drop to send to iPhone"): the only target
  at once with a notice, a picker for several (the session's last pick
  preselected), or an explanation with a button to Settings › Plugins when
  no `share` plugin is there. Only local files, 1 to 64; folders and remote
  URIs are skipped.
- Report the A/V sync delay of the iPhone's audio stream in `GetStatus`
  (`phone_audio_delay_ms`, `phone_audio_delay_reporting`; the delay only while
  the stream is active), show it next to the iPhone sound status, and check
  AVDTP delay reporting in `blueferry doctor`.
- KDE client: the iPhone sound switches in Settings and on the phone card
  show the A/V sync line under the sound status.
- Terminal client: the connection summary shows the A/V sync line next to
  the iPhone sound status.
- Quickshell: the phone settings show the A/V sync line under the iPhone
  sound switch.
- Catch up on incoming messages that arrived while the iPhone was
  disconnected. After each MAP or MNS reconnect, and only while message
  history is kept and unlocked, the backend lists the iPhone's inbox once
  and adds the missing messages to history: no popups, no one-time code
  copies, the iPhone's read state kept. It looks back from shortly before
  the newest stored message, within the retention period and at most 200
  messages, and never restores messages erased locally. MAP cannot say
  whether such a message went to a group, so before you reply to one the
  clients ask whether the reply should go to the sender only, as for other
  messages that may be from a group. Messages sent from the iPhone itself
  remain unavailable (related to
  [#280](https://github.com/erikwb/blueferry/issues/280)).
- GTK client: volume down/up buttons with the reported level on the phone
  card, Pin/Unpin on each Notifications entry (removed and muted-app entries
  dimmed), and a **Muted apps** group under Settings › Notifications.
- GTK client: a **Contacts** tab lists the contact cards with a search
  field (searching after a short pause while typing) and loads more cards
  at the end of the list; a card shows every labelled number, email and
  postal address, company, job title and photo, with **Call** (asks first)
  and **Message**, and the list reloads when `contact_card_epoch` changes.
  A global search (header button, `Ctrl+K` or `Ctrl+F`) shows the grouped
  hits and opens the conversation at the message, the contact card or the
  call.
- GTK client: files dragged anywhere onto the main window go to a
  **Send to…** target (hint "Drop to send to iPhone"): the only target at
  once with a toast, a picker for several (the session's last pick
  preselected), or an explanation with a button to Settings › Plugins when
  no `share` plugin is there. Only local `file://` URIs, 1 to 64 files;
  folders and remote URIs are skipped.
- GTK client: the iPhone sound rows in Settings and the quick switches show
  the A/V sync line under the sound status.
- Choose the speaker and microphone for phone calls, saved for every call or
  switched for the running call only, without changing the system defaults
  (`Calls1.ListCallAudioDevices`, `SetCallAudioDevice`,
  `SetCallAudioDeviceForCall`, `blueferry calls audio`).
- Mute this computer's microphone for the running call only, without muting
  the microphone for other applications (`Calls1.SetCallMuted`, ListCalls
  `audio.muted`, `blueferry calls mute on|off`).
- Qt, GTK and the terminal now offer **Mute** during a call and
  **Decline with message** while the phone rings. Manage saved replies
  under **Calls & Audio**.
- Edit the replies for declining a call in the Quickshell settings
  (Calls & Audio). Declining with a message stays with the other clients.
- The Quickshell panel shows running calls in a compact card with the
  caller, the state or the live duration, **Answer** and **Hang Up**/
  **Decline**; declining with a message stays in the other clients
  ([#230](https://github.com/erikwb/blueferry/issues/230)).
- The Quickshell call card shows the speaker and microphone in use and
  switches them for the running call only, like the Qt client, and offers
  **Mute** once the call's microphone is there. Daemons without the
  ListCalls `audio` part show neither.

### Changed

- One-time code auto-copy no longer always waits five seconds for group
  metadata. As soon as exactly one Apple Messages notification matches the
  new message and shows a one-to-one conversation, the code is checked and
  copied, typically about three seconds sooner. Group, ambiguous or missing
  notifications keep the full five-second wait.
- Plugins are listed by the name you see (case-insensitive, the plugin id
  breaks ties) instead of in manifest file order, which in practice sorted
  them by id: the **From Plugins** section in every client, **Send to…**
  targets, Settings › Plugins and `blueferry plugins list`. With more than
  eight card plugins, the first eight by name are asked.

### Fixed

- Bring notifications and the exact battery level back when bluetoothd keeps
  aborting the LE connection (`le-connection-abort-by-local`) while calls and
  messages still work. After at least two failed LE connections over ten
  minutes with the classic link up, BlueFerry reconnects the phone once, as
  `bluetoothctl disconnect` did by hand; never during a call, a transfer, a
  message send or while Bluetooth tethering is up, at most every 30 minutes, backing off to two hours while it
  does not help, and not while LE recovery is resting. The automatic profile
  reset switch covers it. The log no longer repeats "allowing 3s to settle
  before LE" every five seconds while an LE attempt cannot start anyway.
- The source check that runs during packaging no longer fails on a system
  where a plain `lupdate` is Qt 5's (Arch with `qt5-tools` installed): it
  looks for the Qt 6 `lupdate` and checks the version it reports (#470).
- Debian and Ubuntu packages: the Qt client depends on the Qt Quick Dialogs
  module it needs to start.
- A text that arrives while the iPhone is disconnected is now added to
  history after reconnecting, without a popup, as long as its notification
  is still on the iPhone. Group messages are not recovered this way.
- iPhone notifications that arrive in the first two seconds after Bluetooth
  reconnects are no longer lost. Missed texts could go unrecovered this way.
- iPhone notifications turn on by themselves when BlueFerry was paired while
  this computer's Bluetooth didn't support them, or BlueFerry didn't notice
  that it did, and now it does. They stayed off until you paired again. If you
  chose to pair without notifications, they stay off.
- An iPhone notification no longer pops up again when Bluetooth drops and
  reconnects within a few minutes.
- When pairing fails, setup says what happened and what to do instead of
  showing a Bluetooth error code. It also notices within seconds, not a minute,
  when the iPhone refuses to pair early on.
- Explicit pairing no longer fails with "did not settle" when the iPhone closes
  its idle connection right after pairing. Setup connects again, or carries on
  if this computer has no Bluetooth audio service to keep the connection open
  ([#270](https://github.com/erikwb/blueferry/issues/270)).
- Unpairing no longer hangs and fails when BlueZ misses that one of the two
  Bluetooth links has already closed.
- An inbox catch-up no longer closes a message popup as if the message had
  been read on the iPhone.
- Opening a conversation in Quickshell, Qt or GTK shows the newest message
  straight away instead of jumping to it. Marking it read no longer sends
  the inbox list back to the top (Quickshell, Qt), and the GTK and terminal
  clients update the unread marks in place.
- Unnamed group messages on an iPhone set to French ("À vous, Bob et
  Carol", or "Pour vous, …" in Canadian French) are now filed under their
  group, with its members. They used to open a read-only "named group"
  titled with that line, separate from the sender's other messages.
- iPhone setup checks the incoming message connection and notification
  access without waiting for a text. It shows which permissions still
  need attention and lets contacts connect before retrying refused
  message access. Pairing reports now show individual attempts and retries.
  When BlueZ provides access to its local service database, setup and
  `blueferry doctor` check the incoming message service record.
- The terminal client now opens conversations at the newest message even
  when long replies wrap after the first refresh. Scrolling up still keeps
  your reading position.
- GTK: at the default window size and other medium widths the phone card
  puts now playing on a second line instead of cutting the battery, signal
  and network labels down to one character.
- Catching up on missed messages: the log line now says how many entries
  the iPhone returned, for how many hours back, and how many of them were
  usable. "0 listed" alone did not tell an empty answer from the phone
  from entries BlueFerry could not place (#280).

- Optional phone calls: ignore an oFono `StartTime` without a UTC offset on
  Python 3.15, whose `strptime` `%z` now accepts a missing offset. This also
  fixes the test suite and the RPM `%check` on Fedora 45.

- Suppress the ANCS Notification Center replay that recovery can deliver
  without the `PreExisting` flag, under new UIDs. During the five minutes
  after a UID session ends, an event whose app and text were already
  delivered more than five minutes before that session ended is dropped as a
  replay instead of popping hundreds of stale desktop notifications; content
  repeated moments earlier is still a new notification. The record is in
  memory only, so the first replay after a daemon restart is still delivered.

- Pass BlueZ's `MaxCount` filter key to MAP `ListMessages` instead of
  `MaxListCount`, which obexd ignored. The message query now asks the iPhone
  for only the requested number of messages instead of up to 1024. The
  one-time-code lookup keeps listing up to 1024 inbox entries
  ([#396](https://github.com/erikwb/blueferry/pull/396)).
- Follow the iPhone's battery through BlueZ's `Battery1` when BlueZ's
  battery plugin already reads the GATT Battery Level, instead of reading and
  subscribing to the same characteristic a second time. This removes the
  `ReadValue failed: org.bluez.Error.Failed` and `StartNotify failed:
  org.bluez.Error.InProgress` log lines and the battery value that could stay
  at its first reading. Without that `Battery1`, BlueFerry still reads the
  characteristic itself, and a plugin `Battery1` that survives an LE
  reconnect unchanged is checked against it
  ([#280](https://github.com/erikwb/blueferry/issues/280)).
- Register the ANCS advertisement on controllers that refuse the full
  40-byte payload with `Failed to register advertisement` (MGMT `Invalid
  Parameters`), such as the Intel Wireless-AC 9560. After that refusal the
  next attempt sends the compact payload, once per BlueZ owner. If the
  controller refuses the compact payload too, BlueFerry goes back to the
  full one and keeps retrying it as before
  ([#431](https://github.com/erikwb/blueferry/issues/431)).
- The NixOS module's default `services.blueferry.package` evaluates again on
  current nixpkgs, where `pkgs.src` is an alias that throws. The `src` argument
  of `packaging/nix/package.nix` is now called `source`
  ([#446](https://github.com/erikwb/blueferry/issues/446)).

## [0.9.1](https://github.com/erikwb/blueferry/releases/tag/v0.9.1) - 2026-10-30

### Fixed

- Continue message and contact setup when BlueZ rejects the ANCS advertisement,
  while retaining notification configuration and retries. Keep the backend
  available for pairing when the saved phone's bond is missing at startup
  ([#302](https://github.com/erikwb/blueferry/pull/302)).
- Resume Bluetooth recovery when BlueZ's `Powered` and terminal `PowerState`
  properties disagree, instead of leaving all phone services paused
  ([#303](https://github.com/erikwb/blueferry/pull/303)).
- Reject excessively nested plugin indexes before decoding, independently of
  Python's stack limit. Preserve a valid cached catalogue after a bad download
  ([#304](https://github.com/erikwb/blueferry/pull/304)).

### Diagnostics

- Detect missing local incoming-message service registration in `blueferry
  doctor`, and document the BlueZ workaround and its tradeoffs
  ([#301](https://github.com/erikwb/blueferry/pull/301)).

### Known issues

- Encrypted history authentication can fail after reboot on the Fedora/KDE
  setup reported in [#298](https://github.com/erikwb/blueferry/issues/298).
  The cause remains under investigation; this release does not change history
  encryption or claim to resolve that report.
- BlueZ advertisement rejection and the spontaneous bond loss reported in
  [#300](https://github.com/erikwb/blueferry/issues/300) remain unresolved at
  their source. This release fixes BlueFerry's handling of advertisement failure
  and a bond already missing at startup.
- Some explicit-pairing setups still time out after bonding
  ([#270](https://github.com/erikwb/blueferry/issues/270)). The new MNS diagnostic
  helps identify [#280](https://github.com/erikwb/blueferry/issues/280), but does
  not fix the underlying BlueZ service-registration problem.

## [0.9.0](https://github.com/erikwb/blueferry/releases/tag/v0.9.0) - 2026-10-27

### Added

- Optional iPhone calls through oFono, phone battery and signal information,
  recent calls, and missed-call notifications.
- Optional iPhone media control and an MPRIS player. Explicitly route media to
  the PC or phone, with a saved choice that is reapplied after reconnects.
- Optional contact photos, one-time-code copying, notification action buttons,
  notification click rules, and locking the desktop when the phone moves away.
- Optional Bluetooth tethering through the iPhone Personal Hotspot, with
  NetworkManager integration, separate autoconnect controls, and respect for
  connections managed by other applications.
- A plugin API and CLI management, with support for plugin notifications,
  cards, file sending, and photo providers.
- A shared desktop tray that opens the active client, confirmed dialing from
  `tel:` links, and additional media and call-history controls across clients.
- OpenRC support, English and German documentation, and WSL2 setup guidance.
- Report a stable opaque phone profile ID in `GetStatus` for clients that need
  to scope local per-phone metadata.

### Fixed

- Restore normal desktop Bluetooth audio profiles during pairing and remove
  the previous phone-audio policy that could prevent pairing and notification
  authorization. Audio routing is now an explicit user choice.
- Wait for outstanding disconnect operations before reconnecting. Improve
  Classic and LE recovery, restore ANCS and media subscriptions after drops,
  and detect stale LE bonds and controllers with LE disabled.
- Offer ANCS on supported older BlueZ versions without per-bearer interfaces.
  Recover MAP when the phone drops its incoming-message connection, and delay
  phone read acknowledgements so notification group metadata can arrive.
- Preserve international contact numbers and alphanumeric senders, handle
  oversized and duplicate contact photos, and exclude the owner's PBAP card
  from peer contact matching.
- Load Quickshell conversations correctly on Qt 6.12, restore keyboard thread
  navigation, and avoid empty media placeholders while the phone is idle.
- Harden asynchronous storage, conversation, call, media, and plugin handling
  against stale replies, shutdown, and reconnects.
- Verify caller Unix users in plugin services, reject excessively nested
  plugin catalogs without crashing, and explain plugin permissions before
  installation or updates.
- Fix package smoke tests and path-dependent plugin tests. Optional Qt avatar
  and QML tests now skip when the separate QtTest binding is unavailable.
  Declare Fedora's required wheel-builder and GTK introspection dependencies.
  Include Git and Python virtual-environment support needed to install plugins.

### Upgrading

- Upgrade the backend and installed clients together. The new calls, photos,
  code-copying, proximity-lock, media, tethering, and plugin features are opt-in.
- Arch and Fedora package upgrades restart Bluetooth if it is running; active
  Bluetooth connections will briefly disconnect. Debian packages do not change
  or restart the system Bluetooth service.

### Known issues

- Some explicit-pairing setups still time out after a successful bond when the
  phone drops its idle Classic connection ([#270](https://github.com/erikwb/blueferry/issues/270)).
- Incoming MAP notifications remain unavailable on the setup reported in
  [#280](https://github.com/erikwb/blueferry/issues/280). Investigation is ongoing;
  this release does not claim to fix that report.

## [0.8.1](https://github.com/erikwb/blueferry/releases/tag/v0.8.1) - 2026-09-14

### Added

- Make web links clickable in GTK, Qt, and Quickshell messages while keeping
  message text literal and restricting links to HTTP and HTTPS.

### Changed

- Enable explicit pairing by default for Bluetooth adapters with USB IDs
  `0bda:8771`, `0bda:8922`, and `13d3:3586`, with a per-adapter override.
- Identify adapters that lack the required Classic Bluetooth, LE, or advertising
  support before pairing. Prefer a compatible adapter when choosing automatically
  and keep an existing saved phone when its replacement cannot be paired.

### Fixed

- Recover encrypted storage automatically when the desktop keyring becomes
  available after startup, without restarting the daemon. Validate stored data
  before resuming writes and restore contact and conversation caches.
- Open notification conversations in the active or most recently used desktop
  client, preserve existing GTK windows across upgrades, and launch clients
  outside the daemon's service sandbox.
- Honor GTK pairing options across confirmation dialogs and background work.
  Handle pairing helper pipe failures without hanging and retain diagnostic
  output and report paths in errors.
- Show live message and contact connection status during Quickshell pairing,
  and avoid showing iPhone permission instructions for incompatible adapters.
- Let the installed Qt package smoke test run without a desktop session bus.

## [0.8.0](https://github.com/erikwb/blueferry/releases/tag/v0.8.0) - 2026-09-07

### Added

- Star conversations and keep them at the top of the list, show unread threads,
  and open the matching conversation from notifications and client launches.
- Filter message notifications to known contacts and configure which iPhone
  applications can send ANCS notifications to the desktop.
- Provide separate Fedora 45 RPMs for its Python version.

### Changed

- Group direct conversations across addresses that belong unambiguously to the
  same synced contact, preserving the sender and reply destination.
- Match Quickshell's fonts, colors, and controls to Omarchy themes while keeping
  outgoing message bubbles blue. Improve text selection, long-message layout,
  and single-line composer alignment.
- Use the saved group members directly for Quickshell replies without a separate
  confirmation checkbox.
- Share conversation refresh, routing, and setup logic across clients, and
  extract Qt and Quickshell settings components for easier maintenance.

### Fixed

- Improve Bluetooth pairing and recovery across Classic and LE reconnects,
  adapter resets, and stale ANCS notification subscriptions.
- Apply the WirePlumber phone-audio policy before pairing and avoid unnecessary
  OBEX session cleanup after shutdown or transport loss.
- Preserve conversation scroll, read state, and saved preferences across
  refreshes, contact merges, and storage changes.
- Separate named groups by spelling, migrate legacy routes safely, and prevent
  stale group rosters or delayed responses from enabling incorrect replies.
- Check backend API compatibility after recovering stale packaged daemons and
  provide guidance to install the most recent version when incompatible.
- Build Arch packages with the system Python and give Quickshell tests a private
  runtime directory. Support Ubuntu 24.04's setuptools metadata format and ship
  missing Qt startup dependencies in Debian and Fedora packages.
- Check installed Qt startup with the default KDE style across the supported
  native package matrix.

## [0.7.7](https://github.com/erikwb/blueferry/releases/tag/v0.7.7) - 2026-08-17

### Fixed

- Keep the Debian backend user service compatible with systemd 255 while
  retaining stronger sandboxing in other native packages.

## [0.7.6](https://github.com/erikwb/blueferry/releases/tag/v0.7.6) - 2026-08-17

### Added

- Delete individual local conversations from every client, including their
  retained notification evidence and group metadata.
- Record compatibility-mode and explicit-pairing choices in pairing reports.

### Fixed

- Restore the initial ANCS subscription bootstrap after pairing.
- Avoid stale OBEX session cleanup after the transport is lost.
- Start the backend user service on systemd 255-based distributions.

### Changed

- License BlueFerry under GPL-2.0-or-later.
- Document installation from native GitHub release packages.

## [0.7.5](https://github.com/erikwb/blueferry/releases/tag/v0.7.5) - 2026-08-16

### Fixed

- Recover ANCS when a previously authorized iPhone stops responding after a
  Bluetooth reconnect.

## [0.7.4](https://github.com/erikwb/blueferry/releases/tag/v0.7.4) - 2026-08-16

### Changed

- Make message composers grow, wrap, and scroll in every client.
- Keep GTK message bubbles within the conversation viewport.
- Repair Qt utility pages and expose locked or unavailable conversation
  storage with an unlock retry.

### Fixed

- Recover ANCS after Bluetooth LE reconnects without stale session races.
- Verify contact synchronization after successful empty phonebook pulls.

## [0.7.2](https://github.com/erikwb/blueferry/releases/tag/v0.7.2) - 2026-08-16

### Fixed

- Prevent the privileged Bluetooth setup helper from hanging under systemd.

## [0.7.1](https://github.com/erikwb/blueferry/releases/tag/v0.7.1) - 2026-08-15

### Changed

- Make Bluetooth controller capability checks advisory.
- Use packaged systemd units for privileged Bluetooth setup.
- Polish Qt startup, connection health, and group messaging.

### Fixed

- Correct D-Bus advertisement typing and tagged release publication.

## [0.7.0](https://github.com/erikwb/blueferry/releases/tag/v0.7.0) - 2026-08-14

### Added

- Add native packages for supported Arch, Debian, and Fedora systems.
- Add compatibility and explicit iPhone pairing modes.
- Ship the terminal client as part of every backend package.

### Fixed

- Restart stale backend builds and recover ANCS after BlueZ restarts.

## 0.6.3 - 2026-08-13

### Added

- Let users select a Bluetooth controller and keep pairing, scanning, and
  forgetting the device on that radio.
- Add the initial native package scaffold.

## 0.6.2 - 2026-08-10

### Changed

- Improve interactive Bluetooth pairing and diagnostics.
- Handle devices forgotten outside BlueFerry more clearly.

## 0.6.1 - 2026-08-10

### Added

- Add the Textual terminal client, notification deep links, and KDE tray
  integration.

### Fixed

- Restart the daemon automatically after package upgrades.

## 0.6.0 - 2026-08-09

### Added

- Add backend-owned safe thread routing, group replies, Apple ID contacts,
  reconnect supervision, privacy controls, and split desktop clients.
