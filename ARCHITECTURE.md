# Architecture

BlueFerry is a per-user Bluetooth bridge from a paired iPhone to the Linux
desktop, with several interchangeable presentation clients. One unprivileged
backend daemon owns every long-lived iPhone profile session (MAP, PBAP, ANCS)
and all persistent message state; clients talk to it over a private session
D-Bus API.

```text
GTK client ───────┐
Qt client ────────┤
TUI client ───────┼── session D-Bus ── backend daemon ── BlueZ system D-Bus
Quickshell client ┘                         │
                                           ├── BlueZ OBEX session D-Bus
                                           └── private state and notifications
```

Empirical iPhone and BlueZ behavior is recorded in `PROTOCOL.md`; test safety
rules are in `TESTING.md`.

## Module map

All paths are relative to `src/blueferry/` unless noted.

### Backend core

| Module | Responsibility |
| --- | --- |
| `daemon.py` | Orchestrates lifecycle: publishes D-Bus, then starts Bluetooth, supervisors, state, and sinks; builds `BackendDependencies`. |
| `backend_operations.py` | Toolkit- and transport-neutral application operations: validation, thread routing, and policy. |
| `dbus_service.py` | Session D-Bus adapter (`Messages1`/`Events1`/`Presence1`/`CallHistory1`) that maps operations to wire types; claims the bus name. |
| `dbus_security.py` | Caller UID validation and per-connection/daemon-wide rate limits. |
| `dbus_call.py` | Asynchronous dbus-python calls with an explicit input signature (`call_async`), plus typed `ay`/`a{sv}` builders. |
| `dbus_object.py` | `StrictObject`: base class for every exported dbus-python object; rejects a call whose argument types differ from the method's declared `in_signature` with `InvalidArgs`. |
| `protocol.py` | Stable D-Bus identifiers and the API-generation compatibility check. |
| `event_dispatcher.py` | Builds messages from MAP/ANCS events and fans them out to persistence, desktop, and D-Bus sinks. |
| `events.py` | Normalized MAP event dataclasses (`SmsEvent`) and address/timestamp normalization. |
| `threads.py` | Backend-owned conversation projection, thread keys, and reply-routing metadata. |
| `grouping.py` | Correlates MAP iMessages with ANCS Messages notification metadata to recover group membership. |
| `named_groups.py` | Group identity keys (named groups by name, unnamed ones by member names) and saved reply routes. |
| `confirmed_groups.py` | Persistent confirmed group rosters in the owner-only settings document. |
| `group_routes.py` | Saved group reply rosters in the settings document, outside history retention. |
| `starred_threads.py` | Persistent starred-conversation keys in the settings document. |
| `notification_policy.py` | Persistent desktop notification preferences, including per-app click rules. |
| `notification_log.py` | Opt-in, memory-only ring of recent non-Messages ANCS notifications for `ListNotifications` (content-gated), with opaque record keys, removal marking, session-reset detaching and pins. |
| `notification_pins.py` | Pinned notification records in the settings document under the storage policy (bounded count and size, malformed entries dropped). |
| `notification_apps.py` | iPhone apps seen sending notifications (memory only, bounded) joined with the muted apps saved under the storage policy; the live popup check. |
| `notification_open_map.py` | Strict validation and exact-match resolution of notification click rules (bundle ID to http(s) URL or desktop-entry ID). |
| `private_preferences.py` | Encrypts a whole preference collection under the storage policy. |
| `settings_store.py` | Small atomic store shared by daemon-owned preferences. |
| `glib_timers.py` | `schedule_periodic`: a repeating GLib timer whose owner forgets the source id once GLib destroys the source (false return or exception). |
| `read_receipts.py` | Delays MAP read acknowledgements so ANCS can still deliver group metadata. |
| `message_backfill.py` | After each MAP/MNS (re)connect, lists the inbox on the OBEX worker and stores missed incoming messages straight to history (no sinks), deduplicated against history and live MNS messages; inert unless message history is kept and unlocked. Also stores texts recovered from replayed iPhone notifications. |
| `recipients.py` | Recipient validation, group confirmation and sender-only reply tokens (shared by backend and Python clients). |
| `connectivity.py` | MAP/PBAP connectivity state machine and retry policy, independent of GLib and BlueZ. |
| `profile_supervisor.py` | Owns MAP/PBAP open, close, retry, loss, and resume transitions. |
| `background_worker.py` | Bounded local jobs completed on the owning GLib loop. |
| `bus.py` | Lazy D-Bus connections and GLib integration, including the OBEX worker's private bus. |
| `limits.py` | Central safety and resource limits. |
| `errors.py` | Application error hierarchy shared across transport and presentation. |
| `commands.py` | The only path for running external commands (argv, absolute paths, normalized failures); `run_bounded` kills a tool whose output passes a size limit, for tools that print device data. |
| `service_manager.py` | Detects the init system; maps backend start/restart/stop onto `systemctl --user`, `rc-service --user`, or D-Bus activation plus bus-verified SIGTERM. |
| `config.py` | Environment-backed configuration (`local.env`) and private runtime paths. |
| `private_files.py` | Race-resistant owner-only reads and atomic writes for small files. |
| `build_info.py` | Package release + source-SHA build identity. |
| `wireplumber_policy.py` | Manages one WirePlumber fragment that keeps iPhone audio on the phone (keeps the hands-free roles when calls are enabled). |
| `proximity_lock.py` | Opt-in lock-only desktop lock after the iPhone's bearers stay down for a grace period; lock dispatch via ScreenSaver, then logind. |
| `media.py` | Opt-in now-playing projection, media command policy, coalesced change listeners, and the persisted opt-in (`MediaControlSettings`). |
| `cover_art.py` | AVRCP cover art: holds one BIP session per phone (`bip-avrcp` on `MediaPlayer1.ObexPort`, on a private session-bus connection because obexd ends a session with its D-Bus client), fetches `Track.ImgHandle` thumbnails into the owner-only, bounded `CoverCache`, validates them as JPEG and reports the current file to `media.py` (`cover`, `mpris:artUrl`, `phone_media_cover`). Follows the media-control opt-in. |
| `phone_audio_route.py` | Content-free iPhone A2DP route (`pc`/`phone`/`unavailable`) and A/V sync delay (`MediaTransport1.Delay`) from BlueZ `MediaTransport1`/`Device1` over GDBus, switched through `ConnectProfile`/`DisconnectProfile`; also where the sound plays (`phone_audio_playing`) from `MediaTransport1.State` and the AMS playback state, debounced. |
| `gio_dbus.py` | `GioBus`: a two-method seam (typed asynchronous `call`, `subscribe`) over a `Gio.DBusConnection`, with dbus-python-compatible error names; used by `phone_audio_route.py` and `cover_art.py`. |
| `notification_apps_view.py`, `cli_notifications.py` | Toolkit-free rows, hints and index toggles for the muted-apps list (`Messages1.ListNotificationApps`); `blueferry notifications apps/mute/unmute`. |
| `phone_audio_view.py` | Toolkit-free wording of the PC/iPhone sound switch for every client. |
| `usb_charging_view.py` | Toolkit-free wording of the USB charging switch, its missing-tools note and the charging word (`models.charging_text`) for every client; the Qt controller (`usbCharging`) and the Quickshell bridge (`usb_charging_view`) hand it to QML. |
| `media_volume_view.py` | Toolkit-free iPhone volume up/down buttons and level label (from `GetNowPlaying`) for every client and `blueferry media volume`. |
| `features.py` | The `local.env` switches without a runtime setter of their own that clients may store in settings.json (`Messages1.GetFeatures/SetFeature`): notification content, mark read on dismiss, notification history, and the charging state over USB; a running switch whose program is missing is marked `prerequisite_missing`. |
| `doctor_report.py` | Runs `blueferry doctor` in an owned, cancellable child process for the settings UIs and returns a plain-text report; its state map and summary (`view()`) are shared by the Qt, GTK and terminal settings. |
| `mpris.py` | Optional MPRIS2 player (`org.mpris.MediaPlayer2.blueferry_iphone`) over `media.py`, exported on its own private session-bus connection so the MPRIS name never addresses the BlueFerry object. |

### Bluetooth transports and supervision

| Module | Responsibility |
| --- | --- |
| `obex/sessions.py` | Long-lived MAP and PBAP OBEX sessions, reopened only on observed failure. |
| `obex/worker.py` | Single worker serializing all blocking OBEX operations. |
| `obex/transfer.py` | Shared `Transfer1` completion handling. |
| `obex/map_events.py` | MAP MNS event subscription and asynchronous bMessage retrieval. |
| `obex/map_query.py` | Direct MAP folder listing and message fetch, including the time-bounded inbox listing for the missed-message backfill. |
| `obex/map_send.py` | Builds and pushes outgoing bMessages (direct and group). |
| `obex/map_read.py` | Best-effort MAP read-state write-back. |
| `obex/bmessage.py` | Minimal bMessage parser. |
| `contacts.py` | PBAP phonebook pull, vCard parsing, and address-to-name resolution. |
| `contact_sync.py` | Schedules PBAP pulls (MAP grace period, daily refresh, joined manual requests) and discards pulls that span a storage key or policy change. |
| `contact_repository.py` | Contact-cache SQLite schema, replacement transaction, encryption, legacy cleanup. |
| `contact_details.py` | Contact-card details from vCards (labelled numbers and email, postal addresses, organization, title), their sealed storage form, and the `ListContactCards`/`GetContact` documents. |
| `call_history.py` | Opt-in: pure parsing of PBAP call-history vCards (`ich`/`och`/`mch`) and their merge. |
| `call_history_repository.py` | Encrypted call-history mirror, retention, and the already-announced missed-call set. |
| `call_history_sync.py` | Schedules call-history pulls (ANCS-triggered, missed-calls-only fallback poll, one OBEX worker job per listing) and reports newly seen missed calls. |
| `call_history_settings.py` | The saved call-history opt-in (`settings.json`, seeded from `local.env`). |
| `vcard.py` | Linear, resource-bounded vCard block extraction; the photo-aware variant splits PHOTO out under its own budget. |
| `contact_photos.py` | Opt-in contact photos: bounded base64 PHOTO decoding and volatile owner-only copies for notification icons. |
| `contact_photo_settings.py` | The saved contact-photo opt-in (`settings.json`, seeded by `BLUEFERRY_CONTACT_PHOTOS`); the daemon passes it as a callable to the contact cache, sync and storage preparation. |
| `ancs/client.py` | ANCS GATT client: subscribes to characteristics, requests attributes, emits `AncsEvent`s, and sends opt-in `PerformNotificationAction` writes. |
| `ancs/parsers.py` | Pure ANCS wire-format parsers and command builders. |
| `ancs/constants.py` | ANCS spec constants. |
| `ancs/events.py` | `AncsEvent`, the normalized per-app notification. |
| `ancs/sequencer.py` | Bounded, duplicate-aware backlog of serialized ANCS requests. |
| `gatt.py` | BlueZ GATT call options for the Apple services (plain Write Request, never a reliable write). |
| `ams/client.py` | Opt-in Apple Media Service GATT client on the ANCS LE link; asynchronous, serialized, bounded. |
| `ams/parsers.py` | Pure AMS wire-format parsers and command/registration builders. |
| `ams/state.py` | `NowPlaying` projection of Player, Queue, and Track attributes. |
| `ams/constants.py` | AMS UUIDs, identifiers, and public command names. |
| `bearer_supervisor.py` | Connects BR/EDR first, then keeps LE connected alongside it; reports a suspected stale LE bond from persistent bursts of very short LE links; damps Classic reconnects to an absent phone. |
| `solicitation_supervisor.py` | Keeps the ANCS solicitation advertisement on air until ANCS is proven healthy. |
| `adapter_class_supervisor.py` | Detects Class-of-Device drift and repairs it through the constrained system helper. |
| `bluetooth_recovery.py` | Last-resort, rate-limited adapter power cycle for persistent ANCS outages. |
| `profile_reset.py` | Detects an HFP power-up (oFono Timedout) that bluetoothd keeps stuck and asks the bearer supervisor for one rate-limited Disconnect/Connect of the device. |
| `bluez_health.py` | Detects a bluetoothd that no longer answers D-Bus (unanswered `Peer.Ping`s, `/proc` state) and pauses BlueFerry's own Bluetooth work. |
| `bluez_setup.py` | Adapter preparation: Class-of-Device and the ANCS solicitation advertisement. |
| `bluetooth_capabilities.py` | Controller capability probing and packaged BlueZ activation. |
| `bluetooth_devices.py` | Typed BlueZ device projection for setup and clients. |
| `calls/settings.py` | Saved phone-calls opt-in (`settings.json`, seeded by `BLUEFERRY_CALLS_ENABLED`). |
| `calls/model.py` | Optional HFP calls: pure oFono property parsing, modem selection, dial/DTMF/call-id validation. |
| `calls/ofono.py` | Asynchronous oFono system-bus transport (hand-built calls with NO_AUTO_START, no synchronous owner lookup). |
| `calls/controller.py` | Optional HFP calls: oFono modem discovery, Powered→Online bring-up, call tracking and control, backoff; watches the phone's battery/signal interfaces while online. |
| `calls/quick_replies.py` | Saved texts for declining a call with a message (`settings.json`, translated defaults, at most 5 one-line texts). `quick_reply_view.py` is the shared, toolkit-free client logic for offering and editing them. |
| `phone_battery.py` | The phone's battery over LE (BlueZ `Battery1` or GATT Battery Level), asynchronous, no HFP; saved low-battery warning opt-in. |
| `usb_charging.py` | Opt-in feature switch `usb_charging_state`: whether the configured iPhone charges while it is on this computer's USB. A slow timer checks sysfs for Apple USB devices on its own worker and runs libimobiledevice's `idevice_id`/`ideviceinfo` (`commands.run_bounded`) only while one is present; a device counts only when its lockdown Bluetooth address matches the configured phone's. |
| `calls/phone_status.py` | Optional phone status: pure parsing of oFono's Handsfree/NetworkRegistration properties and the once-per-cycle low-battery decision. |
| `tether.py` | Opt-in Bluetooth PAN tethering: saved opt-in (`TetherSettings`), state machine, Network1 link watch, and BlueZ error tokens. |
| `tether_backends.py` | Tethering strategies: a per-user NetworkManager PAN profile, or plain `Network1.Connect("nap")`. |

### Sinks

| Module | Responsibility |
| --- | --- |
| `sinks/__init__.py` | Sink protocol: `handle(event)` plus optional `handle_ancs`, `handle_call`, and `handle_phone_battery_low` (optional HFP calls, desktop UI only). |
| `sinks/sqlite.py` | Persists events to the private history store. |
| `sinks/otp_clipboard.py` | Opt-in: copies one-time codes from new, unread MAP messages from non-contacts to the clipboard (five-minute freshness and current unread metadata, at most three eligibility checks per minute, group grace of up to five seconds, ended early by an unambiguous one-to-one Messages notification) and adds a line to the message popup or shows a transient confirmation. |
| `otp.py` | Pure one-time code detection: a number must be bound to a code noun or an entry instruction in an authentication sentence, with false-positive filters. |
| `otp_context.py` | Bounded, transient MAP/ANCS context for live group correlation and read-state changes; works without history storage. |
| `otp_clipboard.py` | Chooses wl-copy/xclip/xsel and owns one foreground clipboard helper; first copy waits for the worker capability probe; reaps through a GLib child watch. Cleanup only stops its own source, preserving selections owned by other programs. |
| `sinks/libnotify.py` | Desktop notifications via `org.freedesktop.Notifications`, including open and dismiss actions, optional incoming-call Answer/Decline, opt-in iPhone action buttons, and the optional phone low-battery warning. |
| `otp_settings.py` | The saved one-time code opt-in (`otp_autocopy` in `settings.json`, seeded by `BLUEFERRY_OTP_AUTOCOPY`). |

### Storage and privacy

| Module | Responsibility |
| --- | --- |
| `history.py` | Bounded, encrypted SQLite event history with a monotonic revision. |
| `storage_security.py` | Retention policy and Secret Service-backed AES-256-GCM encryption. |
| `storage_preparation.py` | Worker-side storage validation before the daemon commits it. |
| `sqlite_files.py` | Recognizes damaged SQLite files and deletes one with its journals for a storage reset. |
| `text_safety.py` | Escaping for remote text at terminal presentation boundaries. |
| `text_fold.py` | Search folding (case, accents, Unicode compatibility forms) with a mapping from folded matches back to the original text. |
| `message_links.py` | Escaped markup with safe clickable web URLs, shared by GTK and QML. |

### Pairing and setup

| Module | Responsibility |
| --- | --- |
| `pair_setup.py` | Low-level discovery, pairing, and first-run configuration. |
| `setup_client.py` | Typed setup API used by GTK, Qt, and the CLI wizard; runs the isolated pairing helper. |
| `pairing_policy.py` | Resolves controller capability and user overrides into one of two pairing recipes. |
| `pairing_agent.py` | Short-lived BlueZ pairing agent for interactive setup. |
| `pairing_types.py` | Typed state passed between pairing stages. |
| `pairing_cli.py` | Interactive terminal pairing wizard. |
| `pairing_diagnostics.py` | Bounded, privacy-preserving pairing diagnostics. |
| `quirks_report.py` | Scrubbed pairing/adapter reports for issue filing. |
| `setup_verification.py` | Non-sensitive evidence that iPhone setup capabilities work. |
| `onboarding.py` | Toolkit-neutral first-run stage derivation. |

### Shared client layer

| Module | Responsibility |
| --- | --- |
| `client.py` | Synchronous, toolkit-neutral daemon client. |
| `client_wire.py` | Validates and decodes `Messages1` JSON into models for every Python client. |
| `models.py` | Typed client-side models (`BackendStatus`, `Thread`, …); `Thread` derives unread counts, approval tokens, and roster-warning keys. |
| `conversation_state.py` | Toolkit-neutral conversation snapshot, contact search (with the plain rows of the dial and new-message suggestions), and reply planning. |
| `quick_reply_state.py` | Toolkit-neutral decisions of the GTK quick reply box: which messages it shows, whether a reply may go out (only what `conversation_state` would send; confirmations go to the window), and when it may close or switch conversation. |
| `gtk_layer_shell.py` | Loads gtk4-layer-shell before GTK starts (from `ui/__init__.py`) and pins a window to the top center with it; reports when the library or the compositor's support is missing. |
| `client_tasks.py` | Seams for the shared client models below: a `TaskRunner` (work on a worker thread, results on the UI thread) and a restartable single-shot `Timer` (`ScheduledTimer` builds one from `GLib.timeout_add`/`source_remove`). Qt adapts them in `qt/tasks.py`; the GTK client adapts them in `ui/tasks.py` (`WorkerRunner`, a private pool per model with `GLib.idle_add`) and `ui/util.glib_timer`; the terminal client in `tui_tasks.py`. |
| `backend_lifecycle.py` | Starts the daemon and restarts one that predates installed files. |
| `client_activation.py` | Picks and activates one desktop client (recency files, notification-open forwarding). |
| `glib_client_activation.py` | GLib adapter for client activation (GTK and the Quickshell bridge). |
| `notification_open.py` | Opens a click rule's URL or desktop entry through Gio in a helper process, via a transient systemd user unit when available. |
| `time_display.py` | Human-readable local timestamps for all clients. |
| `tether_status.py` | Client-side tether state model and error guidance shared by every client. |
| `i18n.py` | gettext helpers for Python presentation layers. |

### Clients and entry points

| Module | Responsibility |
| --- | --- |
| `cli.py`, `__main__.py` | Typer CLI (`run`, `doctor`, sync, setup, and hidden `pairing-*` JSON helpers). |
| `cli_messages.py` | CLI message listing, recipient selection, and send. |
| `cli_contacts.py` | `contact-photos enable`/`disable`/`status`, `contacts-photo` export of one cached contact photo, and `contacts list`/`show` for contact cards. |
| `global_search.py` | `Messages1.Search` matching over the in-memory conversation projection, contact cards and call history; no index on disk. |
| `search_view.py`, `cli_search.py` | Toolkit-free result sections, rows, highlights and jump targets for the global search; `blueferry search`. |
| `contacts_view.py` | Toolkit-free list rows, card sections, labels and hints for the contact view (`Messages1.ListContactCards`, `GetContact`). |
| `contacts_model.py`, `search_model.py` | Toolkit-neutral state of the contact list and the global search on the `client_tasks.py` seams, shared by the KDE, GTK and terminal clients: typing delay, paging without duplicates, only the newest answer shown, `contact_card_epoch` reloads, stale card ids (`NotFound`) and `NotReady` retries. Photos go as soon as `contact_photos` is off or unknown; `GlobalSearch.invalidate()` (on `HistoryChanged`, `CallHistoryChanged` and source changes in the status) drops the shown answer and searches again. Row photos of the visible rows load in batches (`GetContactCardPhotos`), in memory only, dropped with the rows and on epoch or photo-setting changes. |
| `cli_call_history.py` | Opt-in `call-history` listing, enable, and disable. |
| `cli_common.py` | Small CLI presentation helpers. |
| `cli_proximity.py` | `proximity-lock` status, dry run, enable, and disable. |
| `cli_reconnect.py` | `reconnect`: manual Classic reconnect that waits for the outcome. |
| `reconnect_view.py` | Toolkit-neutral texts for the manual reconnect and rate limits (Qt banner and settings, GTK settings, TUI key `b`, CLI); `ManualReconnect` keeps the notice after Reconnect until the status shows the outcome (Qt and GTK). |
| `cli_notifications.py` | `notifications open-map` rule editing, `notifications recent` and `pin`/`unpin`. |
| `notification_pin_view.py` | Toolkit-neutral pin labels, row flags and error texts for the notification list (all clients). |
| `cli_media.py` | `blueferry media` now-playing status, commands, and `enable`/`disable`. |
| `cli_audio.py` | `blueferry audio [status\|pc\|phone]`. |
| `cli_features.py` | `blueferry features [on\|off NAME]`. |
| `features_view.py` | Toolkit-neutral state of the `GetFeatures`/`SetFeature` switches in Settings, shared by Qt, GTK and the terminal Settings screen: loaded or fallback for older daemons, the restart/environment notice after a change, and (`view()`) each switch row's state and note and whether a restart is pending. |
| `plugin_api/` | Plugin contract: manifest parser and discovery, settings schema (`config.py`, with groups, a pre-check, `ShowIf` and the form's `[ConfigAction]` buttons), `TestConfig`/`ConfigLogin` replies (`config_flow.py`), surfaces (`card`, `share`, content-free `notify`) with checked `open_uri`, the standard log file, a validating `PluginClient`, `PluginService`/`PhotosService` bases (bounded worker pool, per-caller budget) and a test harness (`FakeHost`). Imports nothing else from `blueferry`. A symlink to `plugin-api/src/blueferry/plugin_api`, which `plugin-api/pyproject.toml` also builds as the distribution `blueferry-plugin-api` for plugins in their own repositories. |
| `plugin_manager.py` | Installs plugins from https Git URLs: pinned ref, clone, confirmation, own venv, manifest and D-Bus service file; update, remove, enable/disable under a `flock`; validates `installs.json` on every read. |
| `plugin_stopper.py` | After an update, removal or disabling, SIGTERMs the owner of the plugin's bus name if it runs as the user from the plugin's old venv (pidfd, never SIGKILL, never BlueFerry itself); blocking, worker thread or CLI only. |
| `plugin_index.py` | Plugin store: fetches (https on every redirect hop), validates and caches curated index files. |
| `plugin_prefs.py` | Reads which plugins are disabled without the plugin manager; `display_order` is the by-name order of every plugin list. |
| `plugin_card_watch.py` | dbus-python `CardChangeWatcher`: one `CardChanged` match per enabled card plugin's bus name (matched against its owner), for the Quickshell bridge and the terminal client; GTK has the GDBus twin. |
| `plugin_logs.py` | Finds a plugin's standard log file and reads its tail without following symlinks. |
| `plugin_settings_view.py` | Toolkit-free plugin rows, store cards and settings forms, used by `plugin_settings_model.py`, the GTK page (`ui/plugin_settings.py`) and the Qt views (`qt/qml/SettingsPlugins.qml`, `qt/qml/PluginConfigForm.qml`, `qt/qml/PluginStoreCard.qml`). |
| `plugin_settings_model.py`, `qt/plugin_settings.py`, `ui/plugin_settings.py` | Toolkit-neutral plugin management shared by Qt, GTK and the terminal client (`tui_plugin_settings.py`): install/update/remove with confirmation, the enable/disable kill switch, settings form load/save/test, browser sign-in polling, settings actions, store and indexes, one step at a time on a `TaskRunner`. Late answers never reach a closed or different form. `qt/plugin_settings.py` only adapts it to a `QThreadPool`, a `QTimer` and the `changed` signal; `ui/plugin_settings.py` draws it as the GTK Plugins page (see below). |
| `plugin_surfaces.py`, `cli_surfaces.py`, `qt/plugin_surfaces.py`, `qt/qml/PluginCardSection.qml` | Host side of the `card` and `share` surfaces: card rows, actions, "Send to…" targets, card actions that take files, the phone header's glance chips (`glance_rows`: at most two per plugin and four in all, in card order; `glance_summary` as one line for text-only clients); `blueferry cards`/`blueferry send` and the Qt "From Plugins" section (which hears `CardChanged` only from enabled card plugins). Plugin calls run on worker threads with timeouts. |
| `plugin_surfaces_model.py` | Toolkit-neutral state of "From Plugins" and "Send to…", shared by Qt, GTK and the terminal client (`tui_plugins.py`): coalesced card reloads, the glance chips (`glances`) from the same load, actions that re-resolve the plugin before opening a page, one send at a time (a `SendGate` the client shares with the window's drop zone), targets resolved on the worker; it names the bus names the client must watch for `CardChanged`. `qt/plugin_surfaces.py` adds the `QThreadPool`, `QTimer`, URL conversion and QtDBus watching; `ui/plugin_cards.py` and `ui/card_watch.py` are the GTK side. |
| `file_drop_view.py` | Presenter for the drop zones of the Qt main window (`qt/qml/FileDropLayer.qml`) and the GTK main window (`ui/file_drop.py`), toolkit-neutral: keeps local `file://` URIs only, skips folders and non-regular files (`stat` on the worker), enforces the share API's 1 to 64 files, then sends to the only "Send to…" target, offers a picker for several (the session's last pick preselected) or explains that a `share` plugin such as LocalSend is needed; it sends only while it holds the client's `SendGate`. All wording lives here; the clients draw the overlay, picker and notices. |
| `plugin_notify.py` | Daemon side of the `notify` capability: watches the content-free `Plugin1.NotifyChanged`, accepts it only from the owner of an enabled notify plugin's bus name running as the same user, fetches the popup with `GetPendingNotification` from that connection, rate-limits, and hands it to the libnotify sink; the popup button calls `InvokeAction` asynchronously. |
| `plugin_battery.py` | Daemon side of the `battery` capability (plugin API 1.7): follows the owner of the first enabled battery plugin's bus name (by `Id`), checks its Unix user, calls `GetPhoneBattery` on that unique connection when it appears and on each content-free `PhoneBatteryChanged` from it (coalesced, rate-limited, never activating or polling), validates the reply strictly and keeps the value for 180 s after the plugin read it; `Daemon._phone_status` uses it as source `plugin`. |
| `photos_view.py`, `photos_model.py`, `cli_photos.py`, `qt/qml/PhotosTab.qml` | Client side of the `photos` capability: plugin lookup, loads for worker threads, plain-text labels and the tab's state map; `read_thumbnail` reads a thumbnail's bytes without waiting on a FIFO, and the image loaders of both clients get those bytes, never the path; `photos_model.py` is the toolkit-neutral Photos tab shared by Qt and GTK (a private worker queue and local busy state, coalesced reloads, generation guards across tab/plugin changes, and originals fetched only from the current plugin); `blueferry photos`, the Qt Photos tab and the GTK one (`ui/photos.py`). |
| `cli_plugins.py` | `blueferry plugins …` and `blueferry plugins ALIAS …` (exec of the plugin's own CLI; refused for a disabled plugin). |
| `desktop_open.py` | Opens a checked URI with the desktop's default handler for the CLIs. |
| `companion_tools.py`, `cli_tools.py`, `qt/companion.py`, `qt/qml/CompanionToolsSection.qml` | Client-only launchers for UxPlay screen mirroring, LocalSend and the iPhone camera roll over USB (ifuse); `blueferry tools` and the Qt card's Tools section. Not part of the daemon or its D-Bus API. |
| `companion_model.py` | Toolkit-neutral state of the card's Tools section, shared by Qt and GTK: probe and actions on a `TaskRunner`, one action at a time, the last message and the "trust this computer" hint. `qt/companion.py` adapts it to a `QThreadPool` and the `changed`/`reported` signals; `ui/companion_tools.py` draws it in GTK. |
| `cli_notification_actions.py` | `notification-actions` status, enable, and disable for the opt-in iPhone action buttons. |
| `cli_calls.py` | Optional `blueferry calls` commands over `Calls1` and `blueferry phone-status` (battery, signal, network from `GetStatus`). |
| `cli_tether.py` | `blueferry tether [status\|enable\|disable\|on\|off]`. |
| `cli_otp.py` | `blueferry otp status`, `enable`, `disable` and `check` for one-time code auto-copy (`otp-status` and `otp-check` stay as aliases). |
| `tui.py` | Textual terminal client. |
| `tui_launcher.py` | Launches the TUI with the package-private Textual bundle when present. |
| `tui_calls.py` | Optional Textual calls panel (`c`): `call_card` wording, one action row (answer, hold/resume via `SwapCalls`, hang up/decline, Decline for a waiting call), keypad tones for the active call (0-9, `*`, `#` keys outside text fields and the tone field, in order through `phone_link_view.KeypadTones`), the call's speaker and microphone with a switch for this call only (`call_audio_view.call_view`) and Mute/Unmute (`m`, `call_audio_view.mute`), Decline with message for a single ringing call (`DeclineMessageScreen`, `quick_reply_view`), dial suggestions (`dial_suggestions`), confirmation before every call; work through `TextualTaskRunner`. |
| `tui_call_audio.py` | `DeviceSelect`: the speaker/microphone select shared by the calls panel and Options > Calls & Audio. |
| `tui_notifications.py` | Textual "iPhone Notifications" screen over the shared `NotificationHistory` (`notifications_view` wording); read only while open, forgotten on close, `NotificationsChanged` coalesced. |
| `tui_options.py` | Textual "Settings" screen (`o`, `OptionsScreen`): the Qt/GTK settings categories as tabs, saved preferences from `GetStatus`, `local.env` feature switches via `features_view` with "Restart Service", buttons for the per-key actions, the saved replies for declining a call (`quick_reply_view`). |
| `tui_doctor.py` | Textual diagnostics report: `blueferry doctor` on a worker, plain-text report with Copy. |
| `tui_tasks.py` | Textual `TaskRunner`/`Timer` adapters for `client_tasks` (thread workers, results via `call_from_thread`, `set_timer`). |
| `tui_notification_rules.py` | Textual editor for notification click rules. |
| `tui_phone.py` | Textual "iPhone Overview" (the phone card: name, connection, battery/signal/network, now playing, `feature_hints`), the opt-in now-playing line, and the recent-calls screen (`call_groups`, call back, message; a search hit's call id selects its row). |
| `tui_contacts.py` | Textual contacts screen (`C`) on the shared `contacts_model.ContactBook` (Textual runner and timer from `tui_tasks.py`): `ListContactCards` pages with a typing-delayed search, `GetContact` details (`contacts_view` sections; photo bytes ignored), call/message/copy on a detail row; a new `contact_card_epoch` reloads the list and rereads an open card, a `NotFound` card says so and reloads. |
| `tui_search.py` | Textual global search (`f`) on the shared `search_model.GlobalSearch`: `Search` after the typing delay (`search_view` sections, message match highlighted), superseded answers dropped, `NotReady` retried like the other clients, `HistoryChanged` and `CallHistoryChanged` search again (`invalidate`); Enter dismisses with the hit's target for the app to open (a call by the `ids` of its recent-calls row). |
| `tui_plugins.py` | Textual From Plugins and Send to on the shared `plugin_surfaces_model.py`: `PluginCardsPanel` in the iPhone overview (card items as headings, their actions selectable, loaded only while the overview is open; `GlancesChanged` hands the glance chips to the overview's status lines), `plugin_card_watch.CardChangeWatcher` (a dbus-python match per enabled card plugin's bus name, so only its owner triggers a reload; shared with the Quickshell bridge), `SendToScreen` (target list, path field with `PathSuggester` completion, `sendTo` card actions with their one target). |
| `tui_plugin_settings.py` | Textual Settings › Plugins on `plugin_settings_model.py` (one operation at a time through `tui_tasks.SerialTaskRunner`) and `plugin_settings_presenter.py`: installed plugins (Space, Enter, `u`, Delete, `g`), the store, own URL, plugin lists, the install confirmation, the plugin log read with `plugin_logs.tail` and shown as plain text, and the guided settings form (`PluginConfigScreen`; stored secrets stay empty, masked inputs). Loads when the tab is first shown. |
| `tui_photos.py` | Textual Photos (palette) on `photos_model.py`: a list without thumbnails, Enter downloads and opens the original, `c` copies its path, All/Photos/Videos; loaded only while open. |
| `phone_overview.py` | Toolkit-free now-playing and recent-call rules shared by the GTK, TUI and Quickshell clients (mirrors the Qt QML rules). |
| `ui/app.py` | GTK4/libadwaita application entry point; a message popup click opens the quick reply box when its preference is on, otherwise the window (an open one is reused). |
| `ui/window.py` | Main GTK window: the phone card above an `AdwViewStack` with the Messages, Contacts, Calls, Notifications and Photos tabs (switcher in the header, a bottom bar below 650 px), added with `add_tab`; only the visible tab of a shown window reads (`set_watched`), closing stops every read. **Plugins & Tools** on the card unfolds From Plugins and Tools below it (remembered in `ui_state.py`, unfolded by new card items); a changed set of enabled plugins (from the Plugins page) reloads the card and the photo plugin. Opens the settings dialog on a category and confirms every call (`dial_presenter.py`). Hands every `GetStatus` answer (the client's `status-read`) to the Contacts tab and the global search, and invalidates the search on `HistoryChanged` and `CallHistoryChanged`. |
| `ui/contacts.py` | GTK Contacts tab on `contacts_model.ContactBook`: the card list with its search field and paging, one open card with every labelled detail, **Call** (confirmed by the window) and **Message**; read only while shown. The photo comes as bytes from `GetContact` and is decoded on a worker; it goes as soon as the book drops it. |
| `ui/search.py` | GTK global search (`Ctrl+K`/`Ctrl+F`, an `AdwDialog`) on `search_model.GlobalSearch`: grouped hits with the escaped snippet and its match in bold; a hit opens the conversation at the message, the contact card or the call. Closing forgets the query and the results. |
| `ui/conversations.py` | GTK conversations page: history, group confirmation, replies. |
| `ui/quick_reply.py` | The quick reply box a message popup opens when the setting is on: the last four messages, a reply field and the send animation; pinned with `gtk_layer_shell.py`, a small window otherwise. Esc or a click elsewhere during a send hides it, and a later failure becomes a desktop notification. |
| `ui/status.py` | GTK settings (`SettingsDialog`, an `AdwPreferencesDialog`): one page per category of the Qt settings (Phone, Notifications, Calls & Audio, Network, Security, Plugins, About) with setup, health, preferences and maintenance. |
| `ui/plugin_settings.py`, `ui/plugin_settings_presenter.py` | GTK Settings › Plugins on `plugin_settings_model.py`: installed plugins (kill switch, Show Log, update, remove), the store, install from an https URL confirmed in an `AdwAlertDialog` with the model's summary, the plugin lists; a plugin's settings form as a dialog subpage (sections, ShowIf, help links, Test connection, sign-in, the plugin's own buttons) that closes the model's form when left. The presenter holds the Qt form's rules (Save, folded sections, notes) without a display and is shared with the terminal client (`tui_plugins.py`). Plugin text only reaches rows with `use_markup=False` and plain labels; the `…Plain` keys of `plugin_settings_view` carry the unescaped button texts. |
| `ui/tasks.py` | `WorkerRunner`: the GTK `client_tasks.TaskRunner`, a private thread pool whose results return through `GLib.idle_add` and are dropped once stopped; `DaemonClient.task_runner(name)` hands out one per model and stops them with the client. |
| `ui/settings_presenter.py` | Pure rules of the settings dialog: categories, Diagnostics rows, switch subtitles. |
| `ui/feature_switches.py` | GTK rows for the `GetFeatures`/`SetFeature` switches (`features_view.py`) and the restart notice with **Restart Service** on every settings page; cancels its pending reloads when the dialog closes. |
| `ui/notification_rules.py` | Settings > Notifications: the notification click rules editor (`GetNotificationOpenMap`/`SetNotificationOpenTarget`), reread only when the status revision changes. |
| `ui/notification_apps.py` | Settings > Notifications: muted apps (`notification_apps_view.py`) as one `Adw.SwitchRow` per app, shown only when the daemon reports `notification_muted_app_count`; read when the settings open and, while they are shown, on `NotificationAppsChanged` or a changed count. |
| `ui/doctor.py` | Settings > Phone > Diagnostics: runs `blueferry doctor` (`doctor_report.py`) on the client's local worker and shows the report as plain text with Copy. |
| `ui/status_presenter.py` | Pure presentation rules for the status page (including the optional phone battery/signal suffix). |
| `ui/plugin_cards.py`, `ui/card_watch.py` | GTK From Plugins on `plugin_surfaces_model.py`: card items with their buttons (the row runs the primary action), the glance chips (`PluginGlances`, placed by the window next to the battery with `PhoneCard.add_accessories`), dimmed lines for failed plugins, Send to… (targets asked for when its menu opens), `sendTo` actions through `GtkFileDialog` and local files dropped on an item (`GtkDropTarget`). `card_watch.CardChangeWatcher` keeps one GDBus `CardChanged` subscription per bus name the model names, so only the enabled card plugins' owners trigger a reload. |
| `ui/file_drop.py` | GTK drop zone of the main window over `file_drop_view.py`: a `Gtk.DropTarget` for `Gdk.FileList` on an overlay around the window content (card items with their own drop target keep it), a hint that never takes the drop, the picker and the "no target" explanation as `AdwAlertDialog`s, notices as toasts; the model runs on its own task runner and shares the window's one `SendGate` with From Plugins. |
| `ui/ui_state.py` | The GTK window's own preferences (whether Plugins & Tools is unfolded, and whether a message popup opens the quick reply box) in `gtk-ui.json` beside `settings.json`, via `SettingsStore` on a worker; never in the daemon's `settings.json`, which another process writes. |
| `ui/companion_tools.py` | GTK Tools section on `companion_model.py`: UxPlay, LocalSend, iPhone photos with Eject and the pairing hint; polls only while shown in an active window. |
| `ui/photos.py` | GTK Photos tab on `photos_model.py`: a `GtkFlowBox` of thumbnails read and decoded on a worker (files over 8 MiB or 40 megapixels are skipped), All/Photos/Videos, loaded only while shown; a click downloads the original (header spinner) and opens it with `GtkFileLauncher`; downloaded originals can be dragged out. |
| `ui/phone_card.py` | GTK phone card: name, connection, battery/signal/network or the hint naming the setting, opt-in now playing with its buttons and the iPhone volume steps (`media_volume_view.py`), the Quick Settings popover; reads the status once for all tabs and nothing while the window is hidden. |
| `ui/calls.py` | GTK Calls tab: running calls (`running_calls.py`), dial pad with contact suggestions and the opt-in recent calls (`phone_overview.call_groups`), read only while the tab is shown; a StatusChanged re-reads them only when the opt-in changes (CallHistoryChanged and Refresh from iPhone always do). |
| `ui/running_calls.py` | GTK running calls on the Calls tab (`phone_link_view.call_card`): answer, hold/resume, hang up and the sound switch; `ListCalls` on `CallsChanged`, on a calls status change and after each action, while the window is shown; the duration ticks only on the visible tab. |
| `ui/call_audio.py` | GTK speaker and microphone selectors shared by Settings and the running call, using `call_audio_view`. |
| `ui/quick_switches.py` | The phone card's Quick Settings (sound on this computer, lock when I walk away) as `Adw.SwitchRow` controllers that follow the daemon status. |
| `ui/notifications.py` | GTK Notifications tab on `notification_history.py`, with the empty/off page that opens the setting; Pin/Unpin per row (`notification_pin_view.py`), removed and muted-app rows dimmed. |
| `ui/phone_presenter.py` | Pure presentation rules for the phone card and the Calls tab (status chips, icons, now playing). |
| `ui/reads.py` | `CoalescedRead`: one outstanding daemon read per kind, bursts collapse into one more, replies after a reset are dropped. |
| `ui/saved_choice.py` | Keeps a settings switch on the user's choice while its save and the next status settle. |
| `ui/client.py` | Asynchronous GTK backend calls and D-Bus invalidations, plus `status-read` with every `GetStatus` answer (the empty status for a failed read); reads, mutations (including the service restart) and local work (`blueferry doctor`) each have their own worker. Also the `client_tasks.TaskRunner` of the notification list (on the read worker) and `task_runner(name)`, a private pool per plugin model. |
| `ui/avatars.py` | Bounded GTK photo cache and worker-side thumbnail decoding; late results from earlier contact generations are discarded. |
| `ui/setup_runner.py` | GTK-independent worker for blocking setup operations. |
| `ui/util.py` | Small UI helpers, including `glib_timer` (the GTK `client_tasks.TimerFactory`) and `launch_uri` (opens a checked https or file URI with `GtkUriLauncher`). |
| `qt/app.py` | PySide6/Kirigami entry point. |
| `qt/controller.py` | Asynchronous `BridgeController` exposed to QML. |
| `phone_overview.py`, `phone_link_view.py` | Toolkit-free rules behind the phone card and the Calls and Notifications tabs: opt-in hints that name the setting, day-grouped recent calls, notification rows, the dial field and pad, the connection line; shared by Qt and GTK. |
| `notification_history.py` | Toolkit-neutral state of the opt-in Notifications tab, shared by Qt and GTK: `sync_status` supplies backend/privacy/storage/profile state; `ListNotifications` runs only while access is allowed and the tab is shown, with coalesced reloads and late replies fenced off after access or tab changes. |
| `qt/tray.py`, `qt/tray_presenter.py` | `blueferry-tray`: standalone StatusNotifierItem (unread badge, battery/signal tooltip); asynchronous QtDBus calls with auto-start disabled, so it never starts the daemon; owns `io.weirdware.BlueFerry.Client.Tray`, which `qt/app.py` watches to hide its own icon; pure presenters. |
| `tray_autostart.py` | The tray's opt-in per-user XDG autostart entry. |
| `qt/tasks.py` | Qt worker primitive, and `QtTaskRunner`/`QtTimer`, the Qt side of `client_tasks.py`. |
| `qt/avatars.py` | Image provider that decodes opt-in contact photos with `QImageReader` after header and size checks. |
| `qt/thumbnails.py` | Image provider for the Photos tab: reads a thumbnail with `photos_view.read_thumbnail` and decodes the bytes with `QImageReader`, on QML's image thread. |
| `qt/activation.py` | Qt adapter for client activation. |
| `qt/qml/Main.qml` | Kirigami window: navigation and composition. |
| `qt/qml/ConversationLogic.qml` | Thread lookup, roster-warning dedup, the members editor's list (also used by Quickshell). |
| `qt/qml/SettingsPage.qml` | Settings with categories on the left (Phone, Notifications, Calls & Audio, Network, Security, About), a drill-down list in a narrow window, and the restart notice for feature switches. Keeps the Phone category alive to preserve pairing choices. |
| `qt/qml/Settings*.qml` | One page per category; every control of the former single iPhone settings page lives in one of them. `SettingsPhone` also runs `blueferry doctor` (`doctor_report.py`, child process on its own pool; the report's state map and summary are shared with GTK) and shows the report as plain text. |
| `qt/qml/SubtitleSwitch.qml`, `qt/qml/FeatureSwitch.qml` | A switch row with a wrapped explanation; `FeatureSwitch` binds one `GetFeatures`/`SetFeature` switch to its row in `features_view.view()`, which falls back to the `local.env` hint on older daemons. |
| `qt/qml/PhoneAudioSettings.qml` | The PC/iPhone sound switch in Calls & Audio; loaded only for daemons that report `phone_audio_route`. |
| `qt/qml/PhoneSettingsDialogs.qml` | Window-owned settings/pairing dialogs that outlive the page. |
| `qt/qml/NotificationOpenMapEditor.qml` | Loaded editor for notification click rules (shown with the "all" policy). |
| `qt/qml/OnboardingSummary.qml` | Renders the onboarding stage message. |
| `qt/qml/ProximityLockSettings.qml` | Away-lock toggle, grace period, and warning; loaded only for daemons that report it. |
| `qt/qml/TetherSection.qml` | "Enable Bluetooth tethering" checkbox, then the connect switch and automatic choice; loaded only when the daemon offers `Tether1`. |
| `qt/qml/GroupConfirmationDialog.qml` | Group recipient confirmation before sending. |
| `qt/qml/SenderConfirmationDialog.qml` | Asks before replying only to the sender of a message that may be from a group. |
| `qt/qml/GroupParticipantsDialog.qml` | Confirm a group's members, with contact suggestions. |
| `qt/qml/NewMessageDialog.qml` | New message composition. |
| `qt/qml/FileDropLayer.qml` | The window drop zone's overlay, target picker and "no target" explanation over `file_drop_view.py`; the `DropArea` itself sits in `Main.qml` below the pages, so card items that take files keep their own drop. `qt/plugin_surfaces.py` runs the shared `FileDrop` on its pool. |
| `qt/qml/PhoneCard.qml` | The phone card left of the tabs: name, connection, battery/signal, now playing and quick switches (sound, away lock); opt-ins that are off stay greyed out with a hint. Folds behind a header button in a narrow window. |
| `qt/qml/CallsTab.qml` | Calls tab: running calls as cards (answer, hold, hang up, decline with a message), their speaker and microphone with a switch and a mute button for this call only, dial pad, and the day-grouped recent calls (`RecentCallsPage.qml`). |
| `qt/qml/DeclineMessageDialog.qml` | Saved replies and an own-text field for declining a ringing call with a message (`quick_reply_view`); closes when the call stops ringing. |
| `qt/qml/NotificationsTab.qml` | Notifications tab: the opt-in recent-notification list, loaded only while shown. |
| `qt/qml/ui/` | Shared building blocks of the design: `SectionHeader`, `ListRow`, `CardFrame`, `FilterBar`, `EmptyState`, `Notice`. |
| `qt/qml/ContactPhotoSettings.qml` | Contact-photo checkbox; loaded only for daemons that report `contact_photos`. |
| `qt/qml/OtpAutocopySettings.qml` | One-time code auto-copy checkbox; loaded only for daemons that report `otp_autocopy`. |
| `qt/qml/PhoneCallsSettings.qml` | Phone-calls opt-in checkbox; loaded only for daemons that report `calls_enabled`. |
| `qt/qml/CallAudioSettings.qml` | Speaker and microphone for calls (`call_audio_view.settings_view`); loaded only for daemons that report `calls_audio_output`. |
| `qt/qml/QuickReplySettings.qml` | Saved replies for declining a call: list, add, edit, remove, checked with `quick_reply_view.reply_error`; loaded only for daemons that report `calls_quick_replies`. |
| `qt/qml/PhoneStatusIndicator.qml` | Optional iPhone battery/signal indicator (loaded only when values are known; plain-text tooltip). |
| `qt/qml/PluginGlanceChips.qml` | The plugins' glance chips (plugin API 1.7) under the battery on the phone card: icon and plain-text level per chip from `pluginSurfaces.glances`, escaped tooltip; no I/O. |
| `qt/qml/ExpandingMessageComposer.qml` | Growing message editor. |
| `qt/qml/MessageBubble.qml` | Message bubble. |
| `qt/qml/ContactAvatar.qml` | Conversation icon, replaced by the contact photo when the option is on. |
| `qt/qml/RecentCallsPage.qml` | Opt-in, day-grouped recent-calls list with All/Missed inside the Calls tab, created through a `Loader`. |
| `qt/qml/CallHistorySettings.qml` | Call-history opt-in checkboxes in the iPhone settings. |
| `qt/qml/NowPlayingBar.qml` | Opt-in iPhone now-playing bar with transport buttons. |
| `qt/qml/MediaControlSettings.qml` | Media-control opt-in checkbox and state; loaded only for daemons that report it. |
| `quickshell_bridge.py` | Persistent stdin/stdout JSON bridge from Quickshell to the session D-Bus API. Settings replies are built on the shared `features_view`, `phone_link_view.notifications_view`, `notification_pin_view`, `notification_apps_view`, `media_volume_view`, `reconnect_view`, `doctor_report` and `quick_reply_view` helpers (the bridge checks a saved decline reply with `quick_reply_view.reply_error` before it is sent), the contact search and global search on `contacts_view` and `search_view` (flat rows: the card's detail rows with call/message flags, search hits with the match split out and the caller's number on call hits), a busy (`NotReady`) search answered as `busy` so the panel retries it, and `dial` for the confirmed Call; row edits the panel sends by index (muted apps) reread the list under a lock right before writing. Lists (threads, contacts, feature switches, recent notifications) are plain JSON arrays; Qt 6.12 hands arrays in a `var` signal argument over as sequence wrappers that fail `Array.isArray` (#213), so `shell.qml` passes every reply and event through `plainValue()`, a JSON round trip; content-free D-Bus signals become events (`status-changed`, `now-playing-changed`, `notifications-changed`, `notification-apps-changed`, `calls-changed`, …). Running calls use `phone_link_view.call_card` and `call_audio_view.call_view`; the bridge keeps the last `ListCalls` so the once-a-second duration (`call_cards`) needs no D-Bus call. Plugin cards run on the shared `plugin_surfaces_model` with an inline runner on the request worker (one request at a time): `plugin_cards` and `plugin_action` (the model re-checks the plugin before it opens a page; both carry the glances as `glanceSummary`); `CardChanged` is heard only from the enabled card plugins through `plugin_card_watch.CardChangeWatcher` on the GLib thread and becomes `plugin-cards-changed`. |

### Quickshell client (`data/quickshell/`)

| File | Responsibility |
| --- | --- |
| `shell.qml` | Root: conversations, group recipients, and roster warnings. |
| `BackendBridge.qml` | Drives `blueferry-quickshell-bridge`; request IDs and latest-only delivery. |
| `ConversationLogic.qml` | Development wrapper importing the Qt file; packaging installs the Qt file directly. |
| `OnboardingState.qml` | QML re-implementation of first-run stage derivation (see known duplication). |
| `SetupController.qml` | Pure setup state; emits requests with monotonic IDs. |
| `SetupTransport.qml` | Creates one `SetupJob` per request and routes tagged output. |
| `SetupJob.qml` | One `pairing-*` helper process with a deadline. |
| `PhoneSettingsPage.qml` | Setup and preferences view, in the shared categories (Phone, Notifications, Calls & Audio, Security, About). |
| `FerryCategoryHeading.qml` | Category heading of the settings page. |
| `FerryFeatureSwitch.qml` | One restart-required `local.env` switch from the bridge's features view (`switches`); names the variable for older daemons. |
| `QuickshellCalls.qml` | Compact running-call card (caller, state or duration, Answer, Hang Up/Decline, speaker, microphone, mute and the call audio hint) from the bridge's `calls` reply; while a call is answered `shell.qml` asks for `call_cards` once a second, which the bridge formats from its cached `ListCalls` without a D-Bus call. |
| `QuickshellNotificationList.qml` | Compact, read-only recent iPhone notifications; `shell.qml` reads them only while shown and forgets them when hidden. |
| `Theme.qml` | Reads public Omarchy theme files. |
| `ThemePalette.qml` | Pure color/geometry tokens with a system-palette fallback. |
| `Ferry*.qml` | Styled controls (button, check box, combo box, label, text field, composer, section label, info row). |
| `QuickshellMessageBubble.qml`, `QuickshellThreadPreview.qml` | Message bubble and thread preview. |
| `AvatarCache.qml`, `ContactAvatar.qml` | Bounded asynchronous contact photos in the conversation list and header; the bridge delivers validated bytes as data URLs without writing avatar files. |
| `SavedChoice.qml` | The same for Quickshell checkboxes that save through the daemon. |
| `QuickshellPhoneStatus.qml` | Optional iPhone battery/signal caption in the header (hidden when unknown). |
| `QuickshellPluginGlances.qml` | The plugins' glances (plugin API 1.7) as one caption after the battery in the header, from the `plugin_cards` reply's `glanceSummary`; no icons. |
| `QuickshellSearch.qml` | The panel's contact search and global search: contact cards with paging, one card's numbers and addresses with Call and Message, grouped search hits that open conversations and cards; `shell.qml` reads them only while the search popup is open and confirms every call. |
| `QuickshellNowPlaying.qml` | Opt-in now-playing strip with transport buttons; renders the bridge's array-free `now_playing` view. |
| `QuickshellPluginCards.qml` | From Plugins under the now-playing strip: the bridge's `plugin_cards` reply (plain titles and labels, no button that sends files) with each item's buttons; `shell.qml` reads it while the conversations are shown, again (coalesced) on `plugin-cards-changed`, and forgets it when hidden. |

`data/blueferry-quickshell` is the launcher script, and
`data/io.weirdware.BlueFerry.xml` is the canonical D-Bus introspection
contract.

## Process boundaries

- `blueferry-backend` owns MAP, PBAP, ANCS, contact resolution, thread
  identity, history retention, notification policy, and the private D-Bus API.
  It runs unprivileged and has no sudo command path.
- GTK, Qt, TUI, Quickshell, and the CLI message commands are replaceable
  clients. They receive opaque thread keys and cannot construct different
  recipients for an existing thread.
- Within the backend, `dbus_service` is only a wire adapter over
  `backend_operations`; `daemon` orchestrates lifecycle, `event_dispatcher`
  owns fan-out, and `profile_supervisor` owns profile transitions. Its worker,
  session, and timer protocols make races testable without BlueZ.
- PBAP transport and parsing (`contacts`) stay separate from persistence
  (`contact_repository`). The opt-in call history follows the same split
  (`call_history`, `call_history_repository`, `call_history_sync`) and exists
  in the daemon only while the user has opted in (`CallHistory1.SetCallHistory`,
  seeded from `BLUEFERRY_CALL_HISTORY_ENABLED`).

## D-Bus calls inside the daemon

Everything in the daemon shares one GLib main loop, so a call that waits for
a reply stalls BlueZ signals, timers, and every client meanwhile.

- Calls from loop code are asynchronous: `reply_handler`/`error_handler` on
  dbus-python proxies. `dbus_call.call_async` does that and always passes the
  input signature. Never pass a bare `{}`/`[]` to a proxy fetched with
  `introspect=False`: dbus-python cannot type it and raises `ValueError`
  before sending.
- Blocking work (`time.sleep`, `subprocess.run`, OBEX transfers, slow SQLite
  opens) runs on the OBEX worker or in a helper process, never on the loop.
- `tools/lint_mainloop.py` enforces this for modules the daemon imports at
  import time (run in CI and by `tests/test_lint_mainloop.py`). Deliberate,
  safe exceptions (worker-thread, CLI and helper-process code) go in its
  `ALLOWLIST` with a reason. Existing calls that do block the loop are
  tracked in `KNOWN_DEBT` and leave it only with their fix; never add to it.
- The autouse `sync_dbus_guard` in `tests/conftest.py` catches blocking
  calls the AST cannot see. Those that predate it are in the lint's
  `RUNTIME_KNOWN_DEBT`.

Suggested order for paying off `KNOWN_DEBT`, one module per change:
`sinks/libnotify.py` (`Notify`, with the popup id recorded in the reply
handler), `bearer_supervisor.py` and `bluez_setup.current_cod`, then
`ancs/client.py` (its subscribe path needs an asynchronous state machine like
AMS), and last `dbus_security.CallerGuard` and `dbus_service`, where caller
credentials become an asynchronous lookup before dispatch. Signal watches
(`add_signal_receiver`) still make one blocking `AddMatch` each in
dbus-python; the guard tolerates that.

## D-Bus API and compatibility

- `Messages1` carries commands and unicast snapshots; `Events1` carries
  content-free live coordination. `Presence1` holds desktop-presence
  controls that are not messaging (the opt-in away lock), and `CallHistory1`
  the opt-in mirror of the iPhone's recent calls. Their state is reported
  through `Messages1.GetStatus`, and the compatibility check runs through
  `Messages1` on the same owner. The opt-in `Media1` interface returns the
  now-playing snapshot and sends validated media commands; its
  `NowPlayingChanged` invalidation on `Events1` has no arguments.
  Identifiers live in `protocol.py`.
- `Calls1` is the optional, default-off HFP call interface. It is always
  exported because it also carries the opt-in itself, `SetCallsEnabled`
  (saved in `settings.json`, `BLUEFERRY_CALLS_ENABLED` only seeds it); while
  calls are off its other methods fail with `CallsDisabled`, `GetStatus`
  reports only `calls_enabled=false`, and a missing oFono or modem yields
  `CallsUnavailable`.
  Its `CallsChanged` invalidation on `Events1` has no arguments; caller
  numbers and names are only returned by the rate-limited `ListCalls`.
  `ListCallAudioDevices`, `SetCallAudioDevice` and
  `SetCallAudioDeviceForCall` choose the call speaker and microphone;
  `SetCallMuted` mutes this computer for the running call.
  `DeclineWithMessage` declines a ringing call and then sends a text to the
  caller's number through the normal MAP send path (charged to the hang-up
  quota it shares with `Hangup` and to the send quota);
  `SetCallQuickReplies` saves its texts.
  Dialing has its own strict quota. Adding it did not change the API
  generation.

- `Tether1` is a separate, optional interface for Bluetooth PAN tethering:
  `Connect`, `Disconnect`, `GetState`, and `SetTethering` return a small
  JSON state (state, interface name, backend, error token, the `enabled` and
  `autoconnect` choices; never IP configuration), and its own content-free
  `TetherChanged` signal invalidates it. It is outside the messaging
  generation, so clients treat a missing interface as "not offered" rather
  than as an incompatible daemon. `Connect`/`Disconnect` have their own
  `tether` rate bucket; `SetTethering` uses the `settings` bucket like
  `SetProximityLock`, and `GetState` shares the status bucket.
- `data/io.weirdware.BlueFerry.xml` is canonical, installed under
  `dbus-1/interfaces`, and checked against the service's dbus-python
  decorators.
- `GetStatus.api_version` is the messaging compatibility generation
  (currently 2, roster-bound replies), independent of the package release.
  Additive compatible changes keep the generation; incompatible changes need a
  new interface suffix, never a silent contract change.
- Shared clients check the generation on the same owner-bound proxy they
  invoke. A verified daemon is remembered by its unique bus name, which a
  replacement never reuses, so it is checked once rather than per call. Missing, malformed, or
  different generations prompt the user to update before any read or
  mutation. Lifecycle recovery alone reads status unchecked so it can restart
  an outdated daemon first.
- Payloads cross the bus as JSON and are decoded immediately by `client_wire`
  into `models`, which retain unknown fields for forward compatibility.
- **What never crosses the bus:** `HistoryChanged` carries only a daemon-local
  revision, `StatusChanged` and `CallHistoryChanged` have no arguments, and
  `OpenMessageRequested` carries only a bounded opaque MAP handle. Call
  records are read only through the authenticated `ListCallHistory`. Message records, sender
  identities, ANCS fields, contacts, and connectivity details are never
  broadcast. Expected errors use stable, length-bounded names under
  `io.weirdware.BlueFerry.Error`; unexpected exceptions and OBEX details stay
  in the daemon log.
- Every public method checks the caller's UID against the backend's and
  applies per-connection plus daemon-wide quotas, with separate limits for
  sends, contact sync, storage unlock, destructive operations, reads,
  status, media reads, and media commands. Reconnecting does not reset daemon-wide limits. Snapshot sizes,
  query text, and replies are bounded.
- `ListThreads` fits an 8 MiB budget by keeping the newest contiguous tail of
  each thread, capped at 500 messages per thread, and includes retained
  starred threads outside the normal 2,000-event window. `messages_truncated`
  signals truncation. These limits never delete events or change reply
  recipients.

### Group replies and roster tokens

- The backend owns reply routing. Reply addresses always come from the
  backend projection.
- Group replies use `SendToThreadChecked`, which binds approval to the exact
  roster and roster-warning token the client displayed. The backend rejects
  stale tokens, even if another client already confirmed the new roster.
  Legacy `SendToThread` still works for direct threads only.
- Tokens are computed by `recipients.group_confirmation_token` over the exact
  displayed addresses, formatting included. Only transport destinations are
  normalized.
- `models.Thread` derives unread counts, approval tokens, and roster-warning
  keys from existing backend fields, so they need no new API generation. Qt
  and the Quickshell bridge serialize them for QML so JavaScript does not
  recompute them.
- Group sender labels are display-only and never affect identity or routing.
- A group with `participants_required` keeps its reply box open
  (`Thread.can_compose`). Sending to it plans as `NEEDS_PARTICIPANTS`: every
  client then opens its members editor, saves through `SetGroupParticipants`
  and, once the group is reply-ready, sends the draft through the normal path,
  first-send confirmation included. Without a saved roster the backend still
  refuses the send.
- A direct thread whose latest incoming message may belong to a group
  (`group_ambiguous`) is not reply-ready, but carries a `sender_reply_token`
  while the reply would otherwise be allowed (`Thread.can_compose`). Sending
  plans as `CONFIRM_SENDER`: every client asks whether to reply to the sender
  only, then calls `SendToThreadChecked` with `confirm_group` and that token.
  `recipients.sender_reply_token` hashes the reply address and every such
  message in the thread, so a confirmation cannot cover a newer one; the
  backend refuses a stale token and, without one, keeps the thread read-only.
  A queued reply checks its token again when its turn comes, so one that
  waited while a message arrived is refused, even if the doubt is gone.

## Client architecture

### Shared layer

- All Python transports decode through `client_wire`. Scheduling
  (synchronous, GLib, Qt, Textual) is toolkit-specific.
- `conversation_state` holds snapshot and reply logic for GTK, Qt, and TUI.
  Snapshots distinguish an untouched source, a failed read, and an empty
  history. A failed status read marks the backend unavailable but keeps the
  last history. Storage state is unknown until the first successful read.
- The reply planner validates the roster token held by the confirmation
  dialog. GTK and TUI keep the dialog's token across refreshes.
- `onboarding` derives the first-run stage from configuration, read-only
  controller capabilities (never vendor names), the selected bond, and backend
  status. Raw hardware capability is kept separate from the saved target's
  ANCS policy, so a compatibility pairing can reach `ready-without-ancs`.
- No presentation main loop blocks on the backend, BlueZ, or systemd.
- User-visible Python strings go through gettext, QML strings through `qsTr`.
  `po/POTFILES.in` is the translation inventory.

### Per-toolkit notes

- **GTK** (GTK4/libadwaita): snapshot reads are serialized on a private bus
  connection owned by a worker, and sends use dbus-python reply handlers.
  Asynchronous results feed `ConversationState`. Onboarding uses
  `onboarding.OnboardingState`.
- **Qt/Kirigami**: `BridgeController` serializes work in a QThreadPool,
  coalesces `Events1` invalidations, and keeps `ConversationState` across
  refreshes and sends. The pending group dialog is bound to its original
  conversation and draft. `Main.qml` handles only navigation. Settings
  dialogs belong to the window so pairing prompts survive closing the page.
- **TUI** (Textual): shares the snapshot loader with Qt. Blocking calls run in
  workers with thread-owned D-Bus connections. Signals trigger coalesced
  refreshes, with a bounded periodic fallback. Every native backend package
  includes it. DEB/RPM bundle Textual in a private vendor directory that only
  packaged entry points activate.
- **Quickshell**: QML has no generic D-Bus client, so one persistent
  `quickshell_bridge` process handles all messaging, contact, status, and
  preference requests over stdin. Private data never goes in process argv.
  It sends a `host` event at startup, and its `status` replies also carry
  `bluetooth_restart_command`: the host's BlueZ restart command (`""` when
  unknown), used in the ANCS repair hint even while the daemon is down.
  Setup uses the separate short-lived `pairing-*` helpers, because setup
  happens before the daemon is available. Quickshell sends the displayed
  roster token so the backend can reject stale routes. Superseded or
  cancelled setup results are ignored, and each helper has a deadline.

### Known duplication

The Quickshell client does not share all of its semantics with the Python
layer:

- `data/quickshell/OnboardingState.qml` re-implements stage derivation and
  pending iPhone setup tasks rather than using `onboarding.py`.
- `qt/qml/ConversationLogic.qml`, used by both Qt and Quickshell,
  re-implements thread lookup, roster-warning deduplication, and the members
  editor's list (written to match `conversation_state.ParticipantDraft`).
  Quickshell uses no `conversation_state` logic. Python/QML behavior tests
  cover parts of these contracts, such as serialized tokens and the members
  editor.

A change to these rules has to be made in both places.

## Pairing and setup

- **Layers:** `pair_setup` is the low-level boundary. `setup_client` exposes
  typed operations to GTK, Qt, and the CLI wizard, and Quickshell reaches the
  same operations through the `pairing-*` JSON helpers. Setup writes the
  selected MAC and ANCS policy to user configuration and asks systemd for
  privileged steps.
- **Two independent axes** (`pairing_policy`) replace a table of device
  quirks:
  - *Delivery mode*: `full` when ANCS is supported and selected. Otherwise
    compatibility mode persists `BLUEFERRY_ANCS_ENABLED=false`, MAP/PBAP is the
    success boundary, and the daemon never enables LE/ANCS for that target.
  - *Authentication*: normally `iphone-initiated-connect`, where a
    device-scoped agent is registered and `Device1.Connect()` lets the iPhone
    start authentication. `explicit-device-pair` (`Device1.Pair()`) is an
    override for controllers that cancel Connect-first.
- **Confirmation is mandatory.** `SetupClient.complete()` requires a
  confirmation callback. GTK and Qt run the agent in a helper isolated from
  GLib and D-Bus, and its stdout is reserved for the JSON interaction
  protocol. The Quickshell pairing and forget helpers require an explicit
  interactive flag and a positive approval over the line protocol. No caller
  can fall through to a desktop Bluetooth agent.
- The temporary agent stays registered until the daemon's first MAP/PBAP
  attempt. Success means MAP/PBAP works end to end, not only that a bond
  exists on the Linux side.
- ANCS solicitation is separate from ANCS connection policy. It is broadcast
  after the Classic bond settles, in compatibility mode too, because older iOS
  uses it to expose the MAP/PBAP permission toggles.
- Pairing reports record the resolved policy, controller capability, ordered
  timeline, build ID, and full source SHA, with addresses and home paths
  scrubbed.

## Bluetooth supervision and recovery

- **Worker model:** one dedicated worker with its own session-bus connection
  serializes every blocking MAP/PBAP operation. Its backlog is bounded, and
  results return through GLib before touching daemon state. Slow D-Bus
  methods use deferred replies, so status and BlueZ events stay dispatchable
  during transfers. Wallet operations use a separate worker (120 s
  cancellable deadline) and never occupy the Bluetooth worker.
- **Profiles:** connectivity moves through explicit states (initializing,
  connecting, ready, degraded, reconnecting, authorization-required,
  map-connection-refused, stopping). Retries happen every 5 s until the first
  success and every 15 s afterwards. MAP and PBAP recover independently, and
  full readiness requires both. `Connection refused (111)` is kept so clients
  can explain that another computer may hold the phone's single MAP
  connection.
- **Bearers:** `bearer_supervisor` keeps BR/EDR and LE connected, independent
  of desktop applets. In full mode a missing LE bearer holds back MAP/PBAP
  reconnects. Compatibility mode leaves LE disabled. LE transitions come
  from `Bearer.LE1.Disconnected` and `Bearer.LE1` `Connected` property
  changes as they happen, so ANCS, AMS and the battery client also see a
  drop that is back before the next five-second poll; polling stays as the
  fallback. Classic reconnects back off exponentially (up to 10 min without
  a live LE link). After three failed
  attempts with no sign of the phone (no LE link, no RSSI from a discovery in
  the last two minutes), or when BlueZ reports that the phone closed the
  Classic link itself (`Bearer.BREDR1.Disconnected` with `Reason.Remote`,
  e.g. Bluetooth switched off on the iPhone; immediately when LE is known to
  be down and solicitation can bring the phone back, otherwise after one
  failed attempt), the supervisor stops paging and probes only every 10 min
  until an inbound link, LE or a discovery sighting shows the phone again.
  On 2026-10-06 (kernel 7.2.8) a BR/EDR reconnect after Bluetooth was
  switched off on the iPhone coincided with bluetoothd stuck in D state in
  `l2cap_chan_connect` (via `rfcomm_dlc_open`, kernel hung-task trace), so
  fewer pages matter.
  `Messages1.ReconnectPhone()` (own `reconnect` rate bucket, 6/min) clears
  the backoff and pages once on the next main-loop iteration; it never starts
  a second attempt while one is running. GetStatus reports
  `phone_reconnect_state` (`connected`/`connecting`/`waiting`/`unreachable`),
  `phone_reconnect_paused` and `phone_reconnect_next_in_sec`;
  `reconnect_view.py` turns them into the same texts for every client.
- **Profile reset:** `profile_reset` counts a symptom seen on 2026-10-06:
  oFono's `Modem.Powered=true` failing with `org.ofono.Error.Timedout` twice
  in a row with BR/EDR up (bluetoothd's own hfp plugin held the RFCOMM
  channel; doctor recommends `-P hfp`). It then asks
  `BearerSupervisor.reset_profiles()` for `Device1.Disconnect`, 3 s pause,
  `Device1.Connect`; the supervisor's health tick and the manual reconnect
  stand aside meanwhile. Only with BR/EDR up, never while bluetoothd is
  unresponsive, during a call (oFono reports one) or during the adapter
  recovery; at most one automatic reset per 10 min, doubling up to 60 min
  until a profile works again. The symptom only exists with the opt-in
  calls, so nothing is reset without them. Opt-out at runtime through
  `Messages1.SetAutoProfileReset` (saved as `auto_profile_reset` in
  settings.json, which wins over `BLUEFERRY_AUTO_PROFILE_RESET=false`). While
  a profile stays stuck on a live link, `ReconnectPhone` performs the reset
  and answers `profile-reset`, or `call-active` during a call.
  GetStatus: `profile_reset_auto`, `profile_reset_suggested` (reason token),
  `profile_reset_last` (`hfp_powered_timeout`/`manual`),
  `profile_reset_last_at` (Unix time) and `profile_reset_last_auto`. With calls on,
  `blueferry doctor` warns when oFono runs next to a bluetoothd that loads
  its hfp plugin (`-E` without `-P hfp`, read from `/proc`) and shows the
  reset setting, a stuck profile and the last reset.
- **Stuck LE connect:** `le_connect_reset` handles a symptom seen on
  2026-12-16 (PROTOCOL.md): BR/EDR up for hours while every outbound
  `Bearer.LE1.Connect` ends in `le-connection-abort-by-local`, cured by one
  `Device1.Disconnect`. The bearer supervisor reports each failed outbound
  LE connect (BlueZ error or `InProgress` timeout) and calls `poll()` at the
  end of every health tick. With BR/EDR connected throughout, LE never
  connected in between, at least two failures and the first one at least
  10 min old, the controller asks `BearerSupervisor.reconnect_device_for_le()`
  for one whole-device reconnect: the `reset_profiles` guards and mechanics,
  charged to the rolling LE recovery budget like every host-initiated LE
  recovery: one `take()`, so one attempt that counts toward at most one
  filled window of the budget's escalation. A busy phone postpones it (logged
  once): startup, adapter discovery (pairing), bluetoothd unresponsive, the
  adapter recovery, a call (ringing, dialing, active or held), any queued or
  running OBEX operation (transfer, message send), a live Bluetooth tether
  (the adapter recovery's check: `probe_link()` re-reads the PAN link from
  BlueZ and `link_alive()` needs the interface to exist, so a stale
  "connected" does not hold it back), a held LE gate during a MAP/PBAP
  attempt, a dial, manual reconnect or another reset in flight, or a
  refusing LE budget, including its escalated rest (30 min, doubling to 2 h,
  after repeatedly filled windows). The next automatic reconnect waits
  30 min, then 60, capped at 2 h, and needs a fresh failed LE connect after
  the previous one, so a reconnect that did not bring LE back never loops.
  Only a reconnect that started sets this spacing; a postponed one is
  retried on the next health tick, so the two limits overlap rather than add
  up, and neither bypasses the other. Five minutes of a connected LE bearer
  with authorized ANCS end the escalation; the 30 min spacing after the last
  reconnect stays. The same `auto_profile_reset` opt-out applies, since it
  is the same reset. Log lines carry counts and durations only.
- **BlueZ health:** `bluez_health` marks bluetoothd unresponsive after two
  unanswered asynchronous `Peer.Ping`s 15 s apart (pinged every 30 s; a
  NoReply from a bearer read only triggers an early ping). While
  unresponsive the bearer supervisor and the power-cycle recovery stay idle,
  `ReconnectPhone` answers `bluez-unresponsive`/`bluez-kernel`, GetStatus
  carries `bluez_unresponsive` and `bluez_unresponsive_reason` (`kernel` when
  `/proc/<pid>/status` of the `org.bluez` owner shows state D), one WARNING is
  logged and dbus-python's "Introspect error … NoReply" lines are throttled
  to one per 10 min. A successful ping or a new `org.bluez` owner resumes
  normal operation.
- **Media (opt-in):** `ams/client` never dials. It follows the bearer
  supervisor's LE observations and BlueZ owner changes, subscribes after the
  link settles, and resets without `StopNotify` on loss. `media` owns the
  command policy; the optional `mpris` adapter owns its bus name only while a
  player is active. MPRIS broadcasts metadata session-wide by design, which
  is why it is a separate opt-in from `Media1`.
- **Stale LE bond (report only):** the same supervisor watches
  `Bearer.LE1.Disconnected` (polled transitions as a fallback). It sets
  `le_bond_suspect` only when Classic stays connected across the whole burst,
  at least five LE links of at most 5 s drop within any minute with reason
  Timeout, Remote or Authentication, and that rate persists for three
  minutes (nine when polling). Local, Unknown and Suspend drops never count.
  The flag changes no connection behaviour: LE dials, resets and the adapter
  power cycle run as before. An authorized ANCS round trip, a held link, a
  new bond, a new bluetoothd generation, Classic being gone for two
  minutes, or ten minutes without a counted drop clears it; the drop count
  decays after a quiet minute. Detection
  is off without ANCS and on controllers flagged as ANCS-limited. `GetStatus`
  carries the flag, the drop count, and a fixed reason token. `doctor`,
  pairing reports, Qt, GTK, Quickshell and the TUI explain the possible
  remedy.
- **Solicitation:** `solicitation_supervisor` keeps the advertisement on air
  until MAP/PBAP and an ANCS Control Point round trip are both healthy. It
  re-registers the advertisement if BlueZ releases it or changes owner.
- **Class-of-Device:** this setting is volatile. The daemon checks it at
  startup, on BlueZ owner change, and periodically. On drift it runs one fixed
  systemd helper that can only set the validated adapter to A/V Hands-Free, as
  permitted by a narrow Polkit rule. No general `btmgmt` or systemd access is
  exposed. Without systemd, the same helper runs through `sudo -n`; an
  administrator can authorize it with a narrow sudoers rule. BlueFerry never prompts for or stores
  credentials, skips sudo under `no_new_privs`, refuses a helper that anyone
  but root could replace, and backs off failed sudo repairs (from 15 minutes
  after a refusal up to six hours, other failures from one up to five
  minutes; a BlueZ restart resets it). On systemd a failed repair is retried
  every minute. When `btmgmt` reports the adapter busy (status 0x0a, common
  right after bluetoothd restarts), the repair is retried after 3 seconds,
  up to five times in a row, before it counts as a failure.
- **Bluetooth LE switched off:** when the controller supports LE but runs
  without it, setup detects it, stops full-mode pairing early (after two
  re-probes, since bluetoothd switches LE on asynchronously) and explains the
  fix. BlueFerry does not switch LE on itself: under `ControllerMode = bredr`
  bluetoothd creates no GATT database or LE advertising manager for the
  adapter, so `btmgmt le on` would not help until bluetoothd restarts in
  another mode. BlueFerry never edits `/etc/bluetooth/main.conf`; it only
  reads `ControllerMode` with GKeyFile, the parser bluetoothd itself uses.
- **Recovery:** `bluetooth_recovery` performs a last-resort power cycle of the
  selected controller only. It runs after a sustained ANCS outage on a setup
  that previously worked, tries an LE-only reset first, and allows one cycle
  per outage. Only sustained, verified ANCS health rearms it, and cycles are
  at least an hour apart. Limits and pending restoration survive restarts.
  It skips adapters in use by other devices, discovery, or transfers. User
  details are in `README.md`.
- **Proximity lock** (opt-in) reads only the bearer supervisor's cached
  BR/EDR and LE state. It arms after an observed connection, locks once after
  a continuous grace period, and is inhibited by suspend, adapter power-off,
  discovery, recovery, and a forgotten phone. It never unlocks: Bluetooth
  presence is not an authentication factor. Locking is asynchronous
  (`org.freedesktop.ScreenSaver.Lock`, then logind `Session.Lock`). It is
  configured through `Presence1.SetProximityLock`, and `GetStatus` reports
  only its state keys through the existing argument-free `StatusChanged`.
- **Tethering** (`tether`) is off until the user enables it
  (`Tether1.SetTethering`, saved in `settings.json` by `TetherSettings`;
  `BLUEFERRY_TETHER_ENABLED`/`_AUTOCONNECT` only seed the first value, as
  with the proximity lock). While it is off the controller installs no
  `Network1` watch, adopts nothing, never contributes to the recovery
  `busy` flag, never autoconnects, and `Connect` is refused with `NotReady`.
  Disabling at runtime stops a tether this daemon started, forgets an
  adopted one without stopping it, removes the watch, and cancels retries.
  Once enabled, tethering is an explicit user action layered on the Classic
  link the bearer supervisor owns. `Connect` is refused until that link is
  up, and the code never calls `Device1`/`Bearer` `Connect`/`Disconnect` or
  `ConnectProfile`, only `Network1` or NetworkManager, so it cannot fight the
  supervisor over the ACL link or reorder MAP-first startup (a fake bus and
  a source check enforce this). With NetworkManager the daemon reuses the
  phone's existing `bluetooth`/`panu` profile untouched (its own, else the
  most recently used) or creates a per-user, non-autoconnecting one, and
  NetworkManager runs DHCP; without it the daemon brings up the `bnep` link
  only and never spawns a DHCP client. A `Network1` property watch reports
  link loss and adopts links started elsewhere; stopping an adopted link
  finishes only once BlueZ confirms it is down. Only a tether whose network
  interface exists (with an unknown interface, for at most ten minutes)
  marks the adapter busy for recovery, and a BlueZ owner loss resets it.
  Automatic tethering is a second saved choice, effective only while
  tethering is enabled; it waits for MAP/PBAP, backs off after refusals, never chases links another
  tool started, and pauses after an explicit disconnect, including a
  NetworkManager deactivation with reason `USER_DISCONNECTED`.
- **Read receipts** go through `read_receipts`, which delays MAP write-back so
  ANCS can still fetch group metadata. Local reads take effect immediately.

## Optional phone calls

- Declining with a message checks everything it can first (ringing call,
  caller number, a valid recipient and body), then hangs up through oFono
  and only on success queues the text on the OBEX worker like `Send`, so it
  is recorded in the history. A send that fails afterwards is reported as
  `DeclinedNotSent`; the call stays declined. The ringing popup offers one
  extra action: `inline-reply` ("Reply…") on servers with that capability,
  otherwise the first saved text; both are honored only while the popup
  still shows the ringing phase.
- `calls.controller` only observes and drives oFono on the system bus; BlueZ
  and PipeWire/WirePlumber own the HFP profile and SCO audio. oFono is an
  optional runtime service: `ServiceUnknown` means "unavailable", retried
  every 60 s and immediately on an `org.ofono` owner change. Calls carry
  NO_AUTO_START, so BlueFerry never makes the bus activate oFono. oFono's
  shipped D-Bus policy only admits root and `at_console`; `AccessDenied` is
  also "unavailable" and logged once.
- `Dial` accepts plain numbers only (`+` and digits); `*`/`#` service codes
  are rejected so a caller cannot reconfigure the phone (for example call
  forwarding). Keypad symbols remain available as DTMF on an active call.
  `SendTones` requests go to oFono one at a time in arrival order (at most
  32 waiting), so fast keypad clicks keep their order; the log names only
  the number of tones, never the tones (they can be a PIN).
  Well-known emergency numbers are refused (they belong on the phone), and
  every client confirms a number before dialing. `Answer`/`HoldAndAnswer`
  have their own quota; hanging up is never blocked by it.
- The modem must end in the configured iPhone's `dev_…` path and be of type
  `hfp`; the configured adapter wins, then Online, then Powered. iOS needs
  `Powered=true`, a confirming `PropertyChanged`, then `Online=true`.
  `Powered` is only requested while the Classic bearer is connected, so an
  absent phone is not paged; bearer status changes poke the controller.
- Discovery and bring-up back off 1/2/4/8/15 s, then poll every 30 s; a
  30 s watchdog retries a modem that never confirms. Replies and signals
  carry a generation, so an oFono restart or modem removal drops stale
  state; control replies still reach their D-Bus caller.
- If a `Powered=true` bring-up times out or is rejected while bluetoothd's
  own experimental HFP plugin is active (`-E` without `-P hfp`, read from
  bluetoothd's argv by process name), the state becomes `bluez_conflict`
  and paging stops until the Classic link returns or oFono makes progress.
- `calls.audio_devices` picks the call speaker and microphone. With the oFono
  backend PipeWire shows a running call as two streams of the selected phone
  (`bluez_input.<MAC>` playing to a sink, `bluez_output.<MAC>` recording from
  a source), matched by `api.bluez5.address`/node name. While the controller
  reports a call, the router reads `pw-dump` on its own worker (every second
  for up to 20 s, re-armed on every call change, then every 5 s for
  hot-plugged devices) and writes or deletes only those streams'
  `target.object` in the `default` metadata with `pw-metadata`, after
  checking that the node ID still has the stream's `object.serial`; system
  defaults and other streams are never written. One failed read keeps the
  last report and retries after a second; a second one (or a missing
  `pw-dump`) reports `unavailable`. Switching calls off deletes the streams'
  targets once more.
  The saved choice (`calls_audio_output`/`_input`, a `node.name`) lives in
  `settings.json`; a per-call choice is kept in memory and dropped when no
  call is left. Results carry a generation, so a finished call's check is
  ignored. Clients share `call_audio_view.py` for the wording.
  The controller also passes whether a call is active and whether it was
  answered through BlueFerry. After an 8 s grace period, missing local
  streams trigger the `phone` hint. The remote route is unknown. The router
  warns if a call answered here never produced local streams and logs other
  missing streams at info level. BlueFerry cannot open the SCO link
  itself: oFono allows `HandsfreeAudioCard.Connect` only for its audio
  agent, PipeWire (PROTOCOL.md "Answering on the computer").
  Muting for the call sets `mute` in the `Props` of the phone's
  `bluez_output.<MAC>` stream with `pw-cli set-param`, after the same
  serial check. The request is in memory and ends when no call is left;
  `audio.muted` reports the stream's state from the last check (a failed
  write resets the request and announces it). Each new
  stream is checked once (so a stream that comes back gets the mute again,
  and a mute WirePlumber restored from an earlier call is lifted), and a
  muted call that ends, or switching calls off, unmutes the stream if it
  still exists.
- `stop()` (daemon exit or switching calls off) sends `Powered=false`,
  flushed and without awaiting a reply, for the modem BlueFerry powered
  itself; a modem another oFono client powered is left alone.
- While the phone reports any call, Bluetooth recovery treats the link as
  busy and does not power-cycle the adapter.
- Call events go to local desktop sinks only (`handle_call`); they are not
  persisted and nothing about them is broadcast except `CallsChanged`.
- Phone status: from `Powered=true` on (oFono creates these atoms in
  `hfp_pre_sim`, independent of `Online`), the controller watches `Handsfree`
  and `NetworkRegistration` (only when listed in the modem's `Interfaces`)
  and reads them with an asynchronous `GetProperties`. A failed read other
  than a vanished interface (typically `InProgress` while oFono queries
  `AT+CNUM`) is retried once after 30 s. Values are cleared on
  `Powered=false`, interface or modem removal, an oFono owner change, and
  stop.
- The battery does not need HFP: `phone_battery.py` follows it over LE,
  through BlueZ's `Battery1` when BlueZ's battery plugin publishes it
  (`Source` "GATT Battery Service", the characteristic is then left alone),
  otherwise from the GATT Battery Level characteristic with any other
  `Battery1` as the fallback (async
  `GetManagedObjects`, `ReadValue`, `StartNotify`; `PropertiesChanged`
  afterwards) and restarts with bluetoothd. The daemon merges both sources
  into additive `GetStatus` keys (`null` when unknown; LE wins, only while
  the phone is connected; signal and network only with calls on) and
  publishes them with the argument-free `StatusChanged` only when a shown
  value changed, at most every 10 s. Calls-state changes are coalesced per
  main-loop iteration. The opt-in charging state over USB (`usb_charging.py`)
  joins the same keys as `phone_usb_charging` (a state word) and the
  booleans `phone_battery_charging`/`phone_battery_full`, independent of the
  Bluetooth link. Its `BatteryCurrentCapacity` (0-100, read with each
  probe, dropped when the state leaves `matched` or after three minutes
  without a refresh) is the battery level with source `usb` when no LE
  level is known, ahead of HFP; the daemon decides this in
  `_phone_status`, so clients need no code of their own (any source but
  `hfp` is exact). The low-battery warning stays quiet while the phone
  charges on the cable, and the USB level does not mute the later HFP
  steps the way a seen LE level does. A plugin with the `battery`
  capability (`plugin_battery.py`) comes next, after USB and before HFP,
  as source `plugin` (exact); its "charging"/"fully charged" (only ever
  `true`) fills `phone_battery_charging`/`phone_battery_full` when USB
  leaves them `null`, and `phone_battery_plugin` names it. The warning
  treats it like the USB level. BlueFerry cannot verify that a plugin's
  value is the paired iPhone's. The unit's `RestrictAddressFamilies=AF_UNIX` rules out a
  netlink uevent socket, so a plug-in is noticed by a 5 s sysfs check on the
  feature's worker, which runs only while the feature is on. The opt-in low-battery warning (saved in
  `settings.json`, `Messages1.SetPhoneBatteryWarning`) goes to sinks through
  `handle_phone_battery_low` and fires once per discharge cycle (and again
  after a daemon restart).

## Storage and privacy

- **Remote input is untrusted.** Names, vCards, notification text,
  recipients, and timestamps from the iPhone are parsed and validated before
  use. Parsers, transfers, contacts, replies, and retained payloads all have
  explicit limits (`limits.py`).
- **Identity:** normalized phone or email addresses are identities, and
  contact names are display metadata only.
- **Group routing:** named-group ANCS notifications start as read-only
  threads, as do unnamed groups whose members don't each resolve to one
  address (a member with a number and an Apple ID, say). Both are marked
  `participants_required`. Only the backend retains a user-supplied route, and
  every observed sender must remain in it. A sender outside the route raises a roster-change
  warning and disables replies. The warning is saved with the route, so it
  stays after that sender's messages leave history, until the user saves the
  members again. Routes are local and never modify iPhone
  groups. They are preferences in `settings.json`, not history events, so
  retention and the bounded conversation window never discard a route that
  is still in use. Two named groups with the same name share a key because ANCS has no
  conversation ID. Versioned keys preserve spelling (NFC, trimmed), and editing
  a roster does not change the key. Legacy name-folded keys remain aliases
  only when history shows a single spelling, and reading history never
  rewrites the database. An unnamed group's route is saved under its
  `group:participants:v2:` key, a hash of the member names in the ANCS
  subtitle and title that keeps repeated names, and is applied before address
  resolution, so later messages stay in that thread. Renaming a member in
  Contacts or changing the group's membership changes the key and orphans the
  route; the group then needs its members again. A route or confirmation
  saved under the older unversioned key, which dropped repeated names, does
  not carry over: it never applies, storage preparation removes it from
  `settings.json`, and a conversation still under that key is read-only.
  Preparation once also stars the v2 key of a group starred under the old
  key, keeping the old star; a star never chooses recipients.
- **Encryption at rest:** history, the contact cache, and the opt-in call
  history live in `0700` directories as `0600` SQLite files. Sensitive records, including event kind,
  timestamp, and content, are encrypted with AES-256-GCM under one random key
  held by the Secret Service through libsecret. Clients never handle the key,
  and keyring lookup attributes are non-sensitive. Starred keys, saved group
  routes, and confirmed rosters in `settings.json` are encrypted per
  collection.
- **Fail closed:** passive startup only loads a key from an already unlocked
  collection and never prompts. If the key is missing or wrong, or plaintext
  is unframed, storage becomes unavailable without deleting records while live
  delivery continues. While `settings.json` exists but can't be read, the
  storage policy is unknown, so storage stays locked and nothing is retained;
  the retry tick reads it again. Policy changes and resets are refused with
  a `Configuration` error before anything is erased, because erasing for an
  assumed policy could lose data or keep plaintext the user believes is
  encrypted. Only an explicit client action may create or unlock the key.
  History writes are transactional, and a monotonic revision invalidates the
  projection. A storage reset deletes a database SQLite cannot read, with its
  journal files; every other path leaves a damaged file in place. When one
  stops storage preparation, the status offers that reset, but not while
  `settings.json` can't be read: changes, resets and preparation read it
  first, so the unreadable file is what the status asks the user to fix.
  The projection, its rebuild after saving group members, and the
  full-archive read behind `DeleteThreads` run on the projection worker.
  History is read in short pages and decoded between them, so a slow read
  never holds the lock a new message needs. A deletion erases rows only if no
  history or conversation change arrived during that read; otherwise it starts
  again. After two such restarts, counting refreshes, it asks the caller to try
  again.
- **Contact photos** are opt-in (`contact_photos` in `settings.json`, set
  through `Messages1.SetContactPhotos` and seeded by
  `BLUEFERRY_CONTACT_PHOTOS`; switching applies without a restart). The daemon keeps
  inline JPEG/PNG bytes within size limits. It checks the declared canvas by
  reading the header and never decodes pixels. It stores the raw bytes
  AES-GCM-sealed in a BLOB next to the contact records, in the same
  transaction, and erases them when the option is turned off (on the OBEX
  worker, after any queued pull) or at startup when it is off. While
  `settings.json` can't be read the choice is unknown: photos are neither
  erased, pulled nor shown, contact syncs wait, and the storage retry applies
  the saved choice once the file reads. `GetStatus` then reports
  `contact_photos_state: unknown` next to the boolean `contact_photos`
  (false), and clients show the option as unavailable. The photo
  table is created only when a sync stores a photo, and the off-path check is
  read-only, so a profile that never opted in keeps the upstream schema.
  A trigger created with the table deletes all photos whenever
  `secure_contacts` rows are deleted, so a release without this feature
  removes them with its own contact clear or next sync after a downgrade.
  Photo reads open the database read-only with a short lock timeout. While a
  sync holds the database, or a hot journal from a crash awaits rollback, they
  return `NotReady`, which clients retry. Clients get them through
  `GetContactPhoto(address) -> ay`. It has its own rate-limit bucket (with a
  higher daemon-wide window, so several clients can fill their lists) and
  returns a photo only for an unambiguous address. Clients drop cached photos
  when the content-free `contact_photo_revision` status key changes.
  Presentation processes decode the images with toolkit loaders. Notification
  icons are temporary `image-path` files in the runtime directory; a contact
  refresh retires them (no reuse, still readable for popups already shown,
  bounded to 64 files) and storage changes or daemon stop delete them. The
  pull logs one content-free summary per sync (size buckets, rejection
  reasons) so the caps can be checked against a real phone.
- **Missed messages:** MNS has no replay, so after each MAP or MNS
  (re)connect `message_backfill` lists `telecom/msg/INBOX` once on the OBEX
  worker (`MaxCount` ≤ 200, `PeriodBegin`, and a client-side time filter).
  It runs only while message history is kept and unlocked; that opt-in is
  the only switch. The window starts two hours before the newest stored
  received message that did not arrive live on this connection, bounded by retention and by an erase floor that history
  clears, storage-mode changes and conversation deletion raise in the
  history `meta` table (a time, no content; a damaged database deleted by a
  storage reset loses it). The write checks that floor in its transaction,
  so an erase while the listing is in flight keeps the listed messages out,
  and a deletion raises it in the transaction that erases the rows. Matching is one-to-one on sender identity and
  text, by MAP handle or nearest time within three hours. The decision runs
  on the main loop next to live MNS delivery: a live copy during or after a
  backfill is stored once and still notifies (`EventDispatcher.message(...,
  persist=False)`). Missed messages bypass the sinks (no popup, code copy or
  ANCS correlation), keep the phone's read flag, carry the phone's time as
  `seen_at`, and are marked `group_ambiguous` because no group evidence can
  exist for them: a reply to one needs the sender-only confirmation
  (`sender_reply_token`, see [Group replies and roster
  tokens](#group-replies-and-roster-tokens)) until the sender writes again.
  Clients see them through `HistoryChanged`.
- **ANCS content:** the app is identified before any content is requested.
  The default policy never fetches content from other apps. The opt-in `all`
  policy applies exact bundle-ID allow/block rules first and delivers content
  only to an ephemeral popup sink, never retained or broadcast. Apple Messages
  keeps only the fields needed for group correlation.
- **Logs** exclude message bodies, notification text, one-time codes, and
  recipient identities at every level. Markup and terminal output are escaped
  at their display boundaries.
- **One-time codes** (opt-in `BLUEFERRY_OTP_AUTOCOPY`) go from the daemon
  straight to a clipboard helper's stdin, never to argv, the BlueFerry API,
  logs, or storage. A confirmation popup includes the code only when
  notification content is enabled, and then the notification server sees
  it, as it sees the message popup. The daemon writes the clipboard
  itself: a background Wayland client needs a data-control helper such as
  `wl-copy`, and a GUI client would need the code over the bus.
- **Notification click rules** map an exact bundle ID to an `http(s)` URL or
  a desktop-entry ID. They are fixed user configuration: the popup's content
  is never interpolated into a target, and nothing is passed to a shell. The
  store, the D-Bus method, the daemon's spawn, the helper's command line, and
  the final Gio launch each revalidate the target. The daemon starts a
  helper process (never launching on its GLib loop or inside its sandbox);
  under systemd the helper asks the user manager for a transient
  `app-blueferry-open-*.service` so the app runs outside the backend's
  cgroup and restrictions, then launches through Gio with the notification
  server's activation token. Removing a rule takes effect even for popups
  that are already visible. Shells that run a stored argv instead of sending
  `ActionInvoked` (Omarchy's `omarchy-exec-argv` hint) get only a random
  per-popup click ID; the helper hands it back through `OpenNotificationClick`,
  so the current rule, the per-target throttle, and the one-shot tracker
  apply there too. Such a shell dismisses the popup before the helper's call
  arrives, so the ID stays valid for 10 s after a dismissal (not after an
  expiry or any other close). Neither the target nor the bundle ID is put in
  a hint.
- **ANCS actions** (off by default; saved in `settings.json`,
  `BLUEFERRY_ANCS_ACTIONS` is the initial value): action labels
  are app-defined content, so they are requested only while notification
  content is shown, only for non-Messages notifications that announce an
  action, shown only as popup buttons (markup characters removed), and never
  retained, logged, or broadcast. A phone action runs only after a click on its
  button, once per notification, and only with the content-free token of the
  event that offered it: any later event for the UID, a PreExisting replay, or
  a session reset retires the offer and closes its popup. Actions go through
  the serialized Control Point queue. Clients only toggle the preference
  (`SetAncsNotificationActions`); no D-Bus method performs an action, because
  clients never see ANCS notifications or UIDs.
- **Following removals on the iPhone** (off by default; `mirror_iphone_removals`
  in `settings.json`, `Messages1.SetMirrorNotificationRemovals`): when the
  iPhone reports an ANCS NotificationRemoved, the libnotify sink closes every
  popup it showed for that UID, with or without action buttons. The sink
  keeps a bounded desktop-id to UID map that is dropped whenever the UID
  session ends (subscription torn down or renewed, or a PreExisting replay
  after live events), because iOS may reuse the UIDs; those popups then just
  expire. Only UIDs and desktop ids are kept; nothing is broadcast.
- **Configuration** files are owner-only, size-bounded, opened without
  following final symlinks, and restricted to named settings. systemd never
  sources them as a process environment.
- **Trust boundary:** the Unix login session. Same-user processes can call
  the API and, while the wallet is unlocked, may be able to request its
  secrets. Encryption protects data at rest, not against a compromised
  session. Sandboxed clients need explicit access to the
  `io.weirdware.BlueFerry` name.

## Lifecycle and packaging

- The backend is a `Type=dbus` systemd user service that can be D-Bus
  activated. It is autostarted through a package-owned
  `default.target.wants` link and skipped by `ConditionPathExists` when no
  pairing configuration exists.
- Without systemd, `service_manager` treats the session bus as the service
  manager: start is D-Bus activation, and stop signals the same-user process
  the bus daemon reports as the name owner (SIGTERM, SIGKILL after 180
  seconds), then waits for the name to disappear. The caller's timeout bounds
  the whole request; when it ends first the request fails with SIGTERM still
  in effect, like a timed-out `systemctl stop`. A host booted with systemd
  but without `/usr/bin/systemctl` (NixOS) takes this path too. Only a running or enabled
  OpenRC user service (`packaging/openrc/blueferry`) on the desktop's own bus
  is driven through `rc-service --user`. Neither path has the unit's
  sandboxing.
- D-Bus is published before hardware work, and `GetStatus` reports
  `initializing` and degraded state explicitly.
- Packages install release and source-SHA markers. The daemon publishes them
  as `_build_id` and exits with status 75 when the markers change, so systemd
  (or OpenRC's supervisor) restarts it. Clients compare `_build_id` and fall
  back to a serialized restart. Package scripts never address other users'
  service managers.
- All external commands go through `commands.run_command`. Lifecycle tests
  replace marker reads and command runners, so they can never restart a real
  service.

## Tests

Parser, routing, retention, and lifecycle tests run without a live D-Bus, and
the harness rejects the real session and system buses. Presentation tests
inject fake clients. The Arch package check also runs one API round trip on a
private bus, validates desktop/AppStream metadata, lints the Kirigami and
Quickshell QML, and builds every split package. Architecture should depend
only on findings that stay reproducible in `PROTOCOL.md`.

## Growth rules

- Keep Bluetooth and storage ownership in the backend; do not duplicate that
  logic in toolkit clients.
- Keep cryptographic keys out of configuration, logs, D-Bus payloads, and
  presentation processes. Keyring lookup attributes are public metadata.
- Add protocol behavior behind the D-Bus boundary before adding UI controls.
- Change a versioned interface only compatibly and update the canonical XML and
  typed client models in the same patch; use a new suffix for incompatible
  changes. Keep `Events1` payloads content-free; private records remain behind
  unicast `Messages1` snapshot calls.
- Split `cli.py` or the Qt page module when a new feature would add another
  independent domain; avoid moving code solely to reduce line counts.
- Keep toolkit root files focused on navigation and composition. Put cohesive
  state derivation and presentation in loadable QML components with behavioral
  tests rather than growing root-level functions.
- Never block the daemon's main loop; see
  [D-Bus calls inside the daemon](#d-bus-calls-inside-the-daemon).
- Prefer narrowly tested helpers over broad exception handling. Best-effort
  cleanup may catch broadly, but command paths must return actionable errors.
