# Bluetooth protocol findings

This document records the device behavior that BlueFerry relies on. It replaces
the original one-off experiment scripts with conclusions that are useful to
maintainers. These are empirical observations, not promises made by Apple.

Unless stated otherwise, the behavior was observed with an iPhone 16 Pro Max
running iOS 26.5 and Linux controllers supporting both BR/EDR and LE. MAP/PBAP
behavior spans BlueZ 5.72 or newer; the dual-bearer ANCS flow described here
requires BlueZ 5.86 or newer with its bearer API exposed. The complete MAP, PBAP, and ANCS
combination has been exercised with a MediaTek MT7922. A later first-attempt
clean test also completed all three on a previously tested Intel controller
with an iPhone 17 Pro Max running an iOS 27 beta. Other iPhone, iOS, BlueZ, and
controller versions need independent verification.

## Pairing and iPhone permissions

iOS exposes accessory permissions according to the capabilities Linux presents
during pairing. The reliable setup has these properties:

- The adapter Class of Device is A/V Hands-Free: major class 4, minor class 8.
  `btmgmt class 4 8` produces a base class of `0x240408`; BlueZ may add service
  bits and report a value such as `0x7c0408`.
- No LE advertisement is active while Classic pairing is in flight. An
  unbonded ANCS solicitation advert lets iOS connect the LE peripheral as a
  separate accessory and keep two device records for one computer (observed
  on an Intel AX210 with BlueZ 5.87 and iOS 26.5). The connectable,
  temporarily discoverable advert soliciting ANCS UUID
  `7905f431-b5ce-4e99-a40f-4b1e122d00d0` is registered only after the bond
  exists and the Classic bearer is connected.
- The working advertisement also contains inert private/test manufacturer and
  service identifiers `0xffff` and `0x9999`, following the behavior established
  by ancs4linux. They do not claim an Apple or hardware-vendor identity.
  With tx-power they need 40 bytes, which fits only extended advertising. When
  BlueZ rejects that payload, the next registration omits the service
  identifier and tx-power and keeps the manufacturer identifier, which fits
  the 31 bytes of a legacy advertising packet. This fallback follows BlueZ's
  size accounting and has not been exercised on such a controller.
- Linux discovers the iPhone and initiates the connection to that selected
  device; the user does not start pairing by tapping the computer under iOS
  **Other Devices**. The pre-bond Linux identity does not need a globally
  discoverable LE advertisement. The post-bond solicitation advert carries its
  own bounded discoverability window.
- Which side initiates the *authentication* decides whether one pairing
  covers both transports: the authentication initiator derives the LE keys
  over SMP-on-BR/EDR after encryption, and only the link central can. The
  iPhone role-switches itself to central of the ACL in every observed
  connection. A Linux-initiated `Device1.Pair()` therefore produced a
  BR/EDR-only bond on an Intel AX210 — Linux initiated authentication but
  was no longer central, the iPhone was central but had not initiated, and a
  btmon capture shows neither side opening the SMP channel despite both
  advertising it and the link key being Secure Connections (`Type=8`). The
  same `Pair()` produced a dual bond on a MediaTek MT7922.
- The sequence that produced a dual bond on the tested Intel and MediaTek
  controllers, when the transaction completed, is to
  register the pairing agent and then call `Device1.Connect()` on the
  *unpaired* device: iOS refuses the profile connection without security,
  initiates the pairing itself over the existing ACL, and — as central and
  authentication initiator — runs cross-transport derivation. A btmon
  capture shows `BR/EDR SMP: Pairing Request/Response`, IRK exchange, and a
  new LTK immediately after encryption; `Bearer.LE1` appears with
  `LE.Paired/Bonded` about a second later and the iPhone keeps a single
  device record for the computer. The user confirms one numeric comparison
  on both screens; the adapter never needs to become discoverable.

Interactive BlueFerry clients now default to that Connect-first transaction.
They register their device-scoped `DisplayYesNo` agent as the default, call
`Device1.Connect()` on the unpaired device, and wait for iOS to initiate
authentication. BlueZ exposes neither its registered-agent list nor the
identity of its default agent, so automatic desktop-agent heuristics proved too
indirect to choose a reliable transaction.

An unpaired `Device1` discovery record can expire while BlueFerry prepares the
adapter, including while setup waits for interactive system authorization. If
the Connect-first call reports `UnknownObject`, BlueFerry scans the selected
adapter for that exact address and retries `Connect()` once. Other devices and
adapters are not eligible, and ordinary runtime connections continue to fail
on `UnknownObject`.

Some controllers instead cancel the Connect-first transaction before pairing
finishes. For those systems the independent **Use explicit Bluetooth pairing**
override registers the same device-scoped agent but calls `Device1.Pair()`
directly. Headless callers also use explicit Pair because they cannot present
BlueFerry's interactive confirmation UI. Explicit Pair may produce only a
Classic bond on controllers such as the tested Intel device, so it is a
controller workaround rather than the full-mode default. Delivery mode and
authentication strategy are independent: either full or compatibility mode
can use Connect-first or explicit Pair.

After pairing, the iPhone offers **Show Message Notifications** and
**Sync Contacts** in the computer's Bluetooth entry. These permissions are
independent, and three behaviors were observed on iOS 26.5:

- The toggles can take minutes to appear, and appeared only while the ANCS
  solicitation advert was actively broadcasting. MAP connection attempts
  alone (OBEX `Forbidden`/`0x43` responses) did not surface them.
- When iOS holds two records for the computer, the toggles can appear under
  either record. Users must check both entries.
- Closing and reopening the entry's detail page refreshes iOS's view.

An iOS 18 test did not follow the same post-pair behavior: an outbound LE
connection hung and ended in `le-connection-abort-by-local`, while MAP/PBAP
worked when attempted first. BlueZ still reported its LE bearer as paired and
bonded, so those properties cannot predict whether the phone will answer.

Both delivery modes require a controller with BR/EDR, secure pairing, and
Bluetooth LE advertising (Bluetooth 4.0 or newer). MAP/PBAP carry data over
Classic, but their iPhone permissions depend on LE solicitation. A successful
capability probe that confirms missing features marks the adapter incompatible;
a failed probe remains advisory because working adapters can time out
([#28](https://github.com/erikwb/blueferry/issues/28)).

The closed-issue review for #143 found no successful MAP report on a
Bluetooth 3-only controller. The Broadcom MAP/PBAP success in
[#113](https://github.com/erikwb/blueferry/issues/113) reports HCI version 6
(Bluetooth 4.0), LE, and advertising. The Realtek success in
[#17](https://github.com/erikwb/blueferry/issues/17) also supports LE advertising.
ANCS connection failures on those adapters do not imply missing LE hardware.

`btmgmt info` lists supported and current settings separately. A controller
can support `le` while running with it switched off, typically because
`/etc/bluetooth/main.conf` sets `ControllerMode = bredr`. The ANCS
advertisement then never activates. In
[#192](https://github.com/erikwb/blueferry/issues/192) a Broadcom BCM2045A0
(`0a5c:6412`, HCI version 7) listed `le` and `advertising` as supported but
`br/edr powered secure-conn ssp` as current, bonded over Classic, and failed at
`advert_unavailable` two milliseconds after registering the advertisement.
The capability probe therefore reports `le_disabled` (with the configured
`ControllerMode` as a hint); full-mode pairing probes twice more and then stops
before any pairing transaction with outcome reason `le_disabled`, and
compatibility mode skips the advertisement. Switching LE on with
`btmgmt le on` is not a fix under `ControllerMode = bredr`: BlueZ's
`adapter_register()` skips the GATT database and `LEAdvertisingManager1` in
that mode, so no advertisement can register until bluetoothd restarts in dual
or LE mode. In dual mode bluetoothd re-enables LE itself when it starts. This is distinct from controllers whose advertisement
BlueZ rejects for its size. `le_disabled` was verified with recorded settings
only, not on that controller.

BlueFerry therefore resolves two delivery modes. Full mode additionally
requires a BlueZ on which ANCS can be supervised. On BlueZ 5.86 or newer its
bearer API must already be active or be activatable through the package's
systemd drop-in before pairing proceeds. BlueZ before 5.84 has no bearer API
and needs no activation (see "ANCS without bearer state"). Compatibility mode is selected
automatically when ANCS is unavailable or explicitly for iOS 18 and earlier.
It still broadcasts ANCS solicitation when the controller can advertise,
because that signal exposes the MAP/PBAP permissions, but persists
`BLUEFERRY_ANCS_ENABLED=false` and never enables an outbound LE/ANCS
connection. MAP and PBAP are its successful end state; absence of Notification
Access is expected and group messages may consequently lack ANCS-derived group
metadata.

The RTL8761BU (`0bda:8771`, and `2357:0604` on the TP-Link UB500), AzureWave
RTL8852CE (`13d3:3586`), and Realtek `0bda:8922` default to explicit pairing.
RTL8761BU can abort its initial `Connect`
before authentication (#144); explicit pairing restored ANCS on the RTL8852CE
(#58) and was used for a successful MAP/PBAP connection on `0bda:8922` (#68).
Clients apply these defaults from the shared adapter probe and retain manual
checkbox choices per adapter for the current session. The CLI wizard uses the
same defaults;
`--no-explicit-pairing` selects Connect-first instead. This does not change the
ANCS compatibility mode or require explicit pairing on other Realtek adapters.

Both modes activate obexd before pairing (`obex_activated`). BlueFerry then
waits up to three seconds for the local Message Notification Server UUID
(0x1133) in Adapter1.UUIDs. The report records `obex_mns_ready`,
`obex_mns_missing` or `obex_mns_unknown`. This check is advisory. Only the
phone's return connection to obexd establishes `mns_connected`. Setup checks
that connection alongside MAP and PBAP without waiting for a message or a
contact download. In compatibility mode the pairing report allows up to
two seconds for the return connection after MAP and PBAP open. This
observation window is independent of the daemon's recovery timers.

When BlueZ exposes its local SDP socket, pairing and `blueferry doctor` also
issue a read-only ServiceSearchAttribute request for MNS (0x1133) over
`/var/run/sdp`. The pairing report's `mns_sdp` field records the result.
The check follows the [BlueZ MNS record](https://github.com/bluez/bluez/blob/master/src/profile.c).
A verified record contains the MNS class, L2CAP → RFCOMM → OBEX descriptors,
a usable RFCOMM channel and a MAP (0x1134) profile version. The report
includes the GOEP L2CAP PSM and supported feature mask when present.
This database is host-wide. Only the adapter UUID check is specific to
the selected controller. Neither check establishes what the phone saw.

The SDP read has a 500 ms deadline and a 2 KiB response limit.
[BlueZ's SDP server](https://github.com/bluez/bluez/blob/master/src/sdpd-server.c)
may omit the compatibility socket or restrict access. Those cases leave the
record unverified and do not block pairing. BlueFerry never changes the
Bluetooth service configuration to enable this check.

The pairing helper reads a bounded startup trace from the restarted daemon
through GetStatus. It records MAP and PBAP opens and results, profile
retries, MNS connections and losses, ANCS characteristic discovery,
subscription attempts, and authorization probe writes, responses, failures
and retries. The worker and GLib loop timestamp events at their source.
The helper merges overlapping snapshots by monotonic timestamp and saves
elapsed seconds in the pairing timeline. An ANCS write acknowledgement is
separate from a matching response. A refusal alone cannot distinguish an
open iOS prompt from a declined one.

The daemon exposes up to 128 entries for the first two minutes after
startup and marks overflow with `pairing_trace_truncated`. Entries use
fixed event names only. The saved timeline ends when the helper stops
observing the daemon. Older daemons retain the poll-based milestones.

BlueFerry no longer restricts the adapter's audio roles: removing the A2DP
sink made `Device1.Connect()` fail before authentication with
`br-connection-unknown` on BlueZ 5.87. Old BlueFerry WirePlumber fragments
are removed before pairing and on daemon startup, including without a bond.
Before creating a new bond, Connect-first setup waits for an audio role in
the adapter's UUIDs, including when cleanup raced daemon startup. A restarted
WirePlumber process alone does not prove that its endpoints have registered.

A controlled MediaTek test on 2026-10-24 confirmed the regression: connecting
only AVRCP could pair Classic and open MAP/PBAP, but created no LE bond or
ANCS service. Restoring the original `Device1.Connect()` path with normal
audio roles produced BR/EDR SMP Pairing Request/Response and identity exchange,
both Classic and LE bonds, and authorized ANCS alongside MAP/PBAP. The normal
phone-audio restriction was reapplied after that test's bond; ANCS still
completed. The fix removes the restriction rather than changing the pairing
profile. Automatic audio routing restrictions are deferred to separate work.

After authentication, setup trusts the bond, selects BR/EDR as the preferred
bearer, lets the existing Classic ACL settle, and only then registers the
short-lived solicitation advertisement. The daemon starts while that advert
and BlueFerry's temporary pairing agent are still present, and its first
profile operation is MAP/PBAP. Full mode enables LE after a MAP/PBAP attempt
made while Classic is observable, or immediately after a successful profile
open that itself proves Classic reachability. Later whole-device reconnects
reapply the same gate; compatibility mode leaves LE disabled. Before later
connection requests the daemon selects the corresponding BlueZ
`PreferredBearer` when that property is available.

Because `btmgmt class` is reset by controller and bluetoothd lifecycles, the
daemon also reconciles the A/V Hands-Free Class-of-Device at startup, after a
BlueZ owner change, and once per minute. Repair goes through the packaged fixed
systemd helper rather than granting the daemon raw Bluetooth capabilities.

On a clean iOS 26 test this ordering opened MAP/PBAP first; the pending LE
request completed three seconds later, resolved all three ANCS characteristics,
and presented the system-notification consent prompt. The first Control Point
request returned `NotPermitted`; the retry five seconds later succeeded after
the prompt was approved. MAP, PBAP, and authorized ANCS then shared one
iPhone-side record. Failed or partial pairing attempts can still leave two
same-named records on the phone, so both must be removed before another clean
test.

Starting notifications on the ANCS Notification Source and Data Source proves
only that the GATT subscriptions exist. It does not prove that iOS authorized
notification contents. During setup BlueFerry therefore sends a minimal
Control Point request for the Messages app's display name and reports ANCS
ready only after the corresponding Data Source response arrives. This probe
contains no notification identifier or notification content. While the
prompt is open, iOS can return the same error as when access is denied.
Keep the phone unlocked in Settings and allow system notifications, or
check Share System Notifications if access was declined. A rejected or
interrupted probe is retried while MAP/PBAP remains available. The same
applies after access was granted: an explicit `NotAuthorized`/`NotPermitted`
rejection, as when notification sharing is turned off on the iPhone, ends
ANCS readiness and resumes the probe retry without resetting LE.
When access was verified before, a lost LE link shows notification
reconnection progress. If the subscription returns and authorization is
still missing, the client points to Share System Notifications.

Without the relevant permission, MAP or PBAP can be visible at the SDP level
but reject an OBEX connection with `Forbidden`/`0x43`; that state resolves
once the toggle is enabled and is not a reason to re-pair. A MAP `Connection
refused (111)` at the transport level is different: another computer may own
the iPhone's single MAP session, although stale or incomplete bonds can look
similar. BlueFerry exposes that state distinctly and keeps polling rather than
misreporting a permissions failure. A completed bond is therefore only the
beginning of setup; clients verify the live profiles before reporting success.

## MAP receive behavior

iOS exposes SMS and iMessage through the Bluetooth Message Access Profile. On
the tested phone they are indistinguishable on the wire:

- Both arrive as `Type: sms-gsm`.
- MAP Message Notification Service events appear within a few seconds and
  expose a BlueZ `org.bluez.obex.Message1` object.
- A full `Get()` produces a standard bMessage. Its originator vCard may carry a
  telephone number in `TEL` or an Apple-ID address in `EMAIL`.
- `ListMessages` puts the message text in the `Subject` property. It also
  supplies sender, timestamp, folder, type, and read state without requiring a
  full bMessage download.
- BlueZ's `ListMessages` filter keys are `MaxCount` (uint16, default 1024),
  `Offset`, `SubjectLength`, `Fields`, `Types`, `PeriodBegin`, `PeriodEnd`,
  `Read`, `Recipient`, `Sender` and `Priority` (BlueZ 5.87,
  `doc/org.bluez.obex.MessageAccess.rst` and `parse_message_filters` in
  `obexd/client/map.c`). obexd silently ignores unknown keys, so the MAP
  specification's `MaxListCount` leaves the default of 1024 entries in
  effect; a `MaxCount` of another D-Bus type is rejected. The one-time-code
  lookup lists up to 1024 inbox entries because the order in which iOS
  returns entries when `MaxCount` truncates the listing is unverified.
- Changing `Message1.Read` is reflected on the phone. Conversely, opening a
  message on the phone produces a read-property update that can close the
  corresponding desktop popup.

MAP does not say whether a message used SMS or iMessage, and BlueFerry must not
infer the transport from `sms-gsm`. It also does not provide reactions, typing
state, iMessage read receipts, useful attachment payloads, or a stable Messages
conversation identifier in the observed format.

The iPhone's MAP sent folder was empty in testing, and sending did not produce
a useful outgoing MNS event. BlueFerry records successful local sends itself;
it cannot reconstruct a complete sent history from the phone, nor catch up on
messages sent from the iPhone while the computer was disconnected.

iOS does not replay MNS events for messages that arrived while MAP was
disconnected, but its inbox listing includes them. Observed on 2026-11-02
with an iPhone on iOS 27, BlueZ 5.87 and an Intel AX200 on Gentoo (phone model
and exact iOS build not recorded): with Bluetooth off on the computer, a message received
on the iPhone produced no MNS event after Bluetooth came back and MAP and MNS
reconnected, and it was missing from local history. `ListMessages` on
`telecom/msg/INBOX` afterwards listed it with its sender, text, timestamp and
read flag, together with older inbox messages BlueFerry had also never seen.
BlueFerry therefore lists the inbox once after each MAP or MNS reconnect and
stores what history lacks. Observed on hardware (#481): iOS truncates
`ListMessages` `Subject` at 127 UTF-8 bytes mid-word without an ellipsis
(leaving room for a NUL byte in a 128-byte buffer), so after deduplicating
against history, the backfill downloads each missing message's full bMessage
via `Message1.Get` (`GetMessage`) — one OBEX worker job per message within a
time budget, falling back to the listing `Subject` on error or expiry. Still
unverified on hardware: whether iOS honours the `PeriodBegin` filter, the
order in which it returns entries when `MaxCount` truncates the listing, and
whether MAP handles stay stable across sessions.
The backfill filters by time itself and does not rely on stable handles.

Later observations on 2026-12-21 (BlueZ capture of the MAP responses) show
that this is not dependable. In several runs, with the daemon stopped or
Bluetooth off while a reply arrived, the iPhone returned an empty inbox
listing after MAP reconnected. A message delivered during a MAP session was
listed, still `read="no"`, on that session and absent from the next one. In
another run the same day the listing returned ten messages, including one
from the gap; what decides this is unknown. Absence from a listing is
therefore no proof that a message was read.

After the same Bluetooth gap, ANCS re-announced the Notification Center
with the PreExisting flag, including Social notifications. BlueFerry reads
those that belong to Messages (sender title, text and date) and stores the
ones history lacks.

The backfill passes BlueZ's `MaxCount` and `PeriodBegin` filter keys (listed
above); `PeriodBegin` is a string in BlueZ's `YYYYMMDDTHHMMSS` format, which
obexd forwards unchanged.

## MAP send behavior

`org.bluez.obex.MessageAccess1.PushMessage` accepts a MAP 1.4 bMessage in
`telecom/msg/outbox`. The successful shape is:

1. An empty originator vCard outside `BENV`.
2. One or more recipient vCards inside `BENV`.
3. A UTF-8 `BBODY`/`MSG` payload.
4. `TYPE:SMS_GSM`, even for Apple-ID recipients and iMessage delivery.

Telephone recipients use the vCard `TEL` property. Apple-ID email recipients
use `EMAIL`. When the target is registered for iMessage, iOS chooses iMessage
and the sent bubble is blue; otherwise the phone chooses its available route.
Linux cannot force or verify that choice before sending.

A bMessage containing repeated recipient vCards was observed to enter an
existing iMessage group when its recipient set matched that group. It did not
fan out into separate one-to-one conversations. Because a wrong address set
could target the wrong people, BlueFerry permits this only for a backend-owned,
unambiguously resolved roster and asks for confirmation before its first reply.

Recipient text is structural input to the bMessage format. It must be
validated before interpolation so CR/LF or vCard delimiters cannot inject an
additional recipient. Message lines beginning with bMessage structural tokens
also require MAP byte-stuffing.

Declining a call with a message (`Calls1.DeclineWithMessage`) is HFP
`Hangup` (oFono `VoiceCall.Hangup`, which declines a ringing call) followed by
this same one-recipient `PushMessage` to the caller's `LineIdentification`.
The two are not atomic: the phone has no "decline with message" command over
HFP or MAP, so a failed send leaves the call declined. Callers without a
number (withheld, unknown) cannot be texted and are refused before declining.
Not tested on hardware yet.

## Group metadata side channel

MAP delivers an incoming group message with only one sender and no participant
list or conversation ID. On the tested iOS release, the corresponding Apple
Messages ANCS notification supplies the missing display information:

- ANCS app ID is `com.apple.MobileSMS`.
- The notification body matches the MAP message body. BlueFerry asks for at
  most 1024 bytes of message text (titles and subtitles: 128 bytes); iOS cuts
  longer text to that many UTF-8 bytes, so a longer MAP body can match that
  prefix. Releases before 1024 asked for 256 bytes, and rows they stored are
  still matched against a 256-byte prefix. A cut can land up to three bytes
  short of the cap on a character boundary, or inside a character, which the
  parser decodes as U+FFFD; correlation allows for both.
- For the observed unnamed group, the title is the sender and the subtitle is
  shaped like `To you & participant` (with further names separated by commas
  or ampersands). iOS writes it in the iPhone's language from
  `UserNotifications.framework` strings (`COMMUNICATION_CONTEXT_CONTACT_SUMMARY_*`):
  in French it reads `À vous et participant` (fr) or
  `Pour vous, participant et participant` (fr_CA). Other languages are not
  recognised yet and are read as a group name. iOS also has strings for a
  trailing count (`2 others`, `many others`; `2 autres`, `beaucoup d’autres`).
  If a subtitle ends with one, BlueFerry keeps it as an unresolved member, so
  replies stay disabled until the user confirms the roster.
- For the observed named group, the title is the sender and the subtitle is the
  group name. This is display metadata, not a unique conversation identifier,
  and contains no member roster.

BlueFerry correlates these records only within a bounded time window, refuses
ambiguous repeated-body matches, and requires every name to resolve to exactly
one address before enabling an unnamed-group reply. Named groups remain
read-only until the user supplies a recipient roster. The route is invalidated
when a previously unseen sender appears, but iOS provides no event when a
silent member is added or removed, so the user must maintain that roster. This
local roster affects only BlueFerry's reply routing and never modifies the
Messages group itself. Because iOS supplies a group name but no conversation
identifier, distinct named groups with exactly the same name cannot be
distinguished and are projected as one local thread. Local keys preserve case,
internal whitespace, and compatibility characters: `Family` and `FAMILY` are
separate conversations. Only canonical Unicode equivalence (NFC) and surrounding
whitespace are normalized. This is an observation-based heuristic, not a general
iMessage group protocol; alternative iOS notification formats remain
uncharacterized.

## PBAP behavior

The iPhone phonebook is available through BlueZ's
`org.bluez.obex.PhonebookAccess1` after **Sync Contacts** is enabled.

- Select the main phonebook with `Select("int", "pb")`; this is not MAP's
  `SetFolder` API.
- Pull it with `PullAll(path, {"MaxCount": ..., "Format": "vcard30", "Offset": 1})`.
  `MaxListCount` is the MAP specification's parameter name, not a BlueZ filter
  key, and causes a PBAP transfer to fail or yield a zero-byte file.
- PBAP reserves `telecom/pb/0.vcf` for the owner card and returns the bulk
  phonebook in ascending index order (PBAP 1.2.3, sections 3.1.5.2 and 4.2).
  `Offset=1` excludes this entry before parsing or photo budgeting. This
  prevents iOS's synthetic "My Number" entry from making the real self
  contact ambiguous, without depending on its localized name. A confirmed
  empty download after skipping the owner is a valid empty contact list;
  disappearance of an empty transfer alone does not clear the cache.
- Subscribe to transfer completion before `PullAll`. BlueZ can emit the
  terminal signal and remove `Transfer1` before polling observes completion;
  retain that signal as evidence for valid empty contacts and call histories.
- vCards contain `FN`, multiple `TEL` values, and `EMAIL` values. Retaining
  emails is necessary for contacts that exist only as Apple-ID destinations.
- For the contact view, the same pull also yields each `TEL`, `EMAIL` and
  `ADR` with its `TYPE` parameters, plus `ORG` and `TITLE`. iOS writes custom
  and some built-in labels as a grouped `itemN.X-ABLabel` (`_$!<Mobile>!$_`
  for built-in ones, free text for the user's own); the label applies to the
  property with the same group prefix and overrides its `TYPE`. Values are
  vCard 3.0 text with `\;`, `\,`, `\n` escapes; `ADR` has seven `;`-separated
  components. These details are kept only inside the sealed contact payload,
  never in the plaintext tables. This layout follows RFC 2426 and Apple's
  vCard export; it has not yet been compared against a real iPhone's PBAP
  output.
- BlueFerry sends no `Fields` filter, and BlueZ then omits the PBAP Filter
  application parameter. The PBAP specification treats a missing filter as
  "all attributes", so inline `PHOTO` values are already part of this single
  bulk pull whether or not BlueFerry keeps them. gutbash/blue reports iOS
  including photos without a filter. The opt-in contact-photo feature
  therefore reuses the same pull rather than adding a second photo-only pull
  or per-entry `Pull` calls. On one iPhone (iOS 27) the unfiltered pull
  of 3730 contacts was 726487 bytes and carried 42 inline photos that passed
  the JPEG/PNG check, all small thumbnails (about 2 to 19 KiB). The exact
  PHOTO spelling iOS uses (vCard 3.0 `ENCODING=b` with folded base64 is
  expected) was not recorded.
- Small or fast BlueZ transfers can disappear from D-Bus with status `gone`
  just before the output file becomes visible. Preserve the initial transfer
  properties and allow a short, bounded file-visibility grace period.

Contact names are display data, not identities. Phone numbers and email
addresses are normalized and stored separately; a name that resolves to more
than one address must remain ambiguous.

### Call history (partly verified on hardware)

BlueFerry's opt-in call history relies on the PBAP call-history phonebooks,
selected with `Select("int", "ich" | "och" | "mch")` and pulled with the same
`PullAll` format/count filters as the main phonebook. They keep the default
zero offset: call-history folders have no owner card to skip.

Observed with an iPhone on iOS 27 and BlueZ 5.87 (2026-10-07/08, daemon log
only, no call content recorded):

- iOS fills all three lists. Each listing returned exactly 100 entries
  although BlueFerry asks for up to 1000, so iOS appears to cap every list at
  100 calls. One listing of 100 entries is 15–17 KB and took 0.7–0.9 s from
  `PullAll` to the parsed list; a full three-list sync took about 2.5 s.
- Every entry carried a timestamp BlueFerry could parse; after merging and
  the retention window, 199 calls were kept (100 outgoing, 80 incoming,
  19 missed).
- A call missed while the desktop was off was announced exactly once on the
  first sync after start; the following syncs did not announce it again.

Still expectations from the PBAP specification and third-party reports, not
captured observations:

- Entries carry `X-IRMC-CALL-DATETIME;MISSED|RECEIVED|DIALED:<timestamp>`
  plus `TEL` and, for known callers, `N`/`FN`. Timestamps without `Z` or an
  offset are treated as local time. Whether iOS sends them floating or in
  UTC has not been captured: BlueFerry neither logs nor exposes the raw text.
- The combined `cch` listing is reported to be unreliable, so BlueFerry pulls
  the three lists and merges them. A call present in both `ich` and `mch` is
  treated as missed.
- An empty listing is a valid answer (for example, no missed calls).
- PBAP offers no change notification. BlueFerry pulls when the ANCS
  Notification Source reports a new `MissedCall` notification (only `mch`) or
  the removal of an `IncomingCall` one (all three lists), and otherwise polls
  only `mch`. That iOS removes the `IncomingCall` notification when a call is
  answered, declined or missed, and writes its call log within the
  five-second coalescing delay, is assumed, not observed.
- Under "All iPhone notifications" a PBAP missed call is not announced again
  when an ANCS `MissedCall` popup covers it. BlueFerry assumes that popup's
  title names the caller as iOS shows it, a contact name or the number; the
  subtitle only counts if it is a number, because it is often a label such
  as "Missed Call" that any caller could share. It pairs one popup with one call, first by caller (name, or the
  last nine digits of the number) within -2/+30 minutes of the call time,
  or within 26 hours when the PBAP time had no zone, and only then by time
  alone within -2/+30 minutes. Caller keys are kept in memory as
  per-process keyed digests only.
- Automatic pulls share the single OBEX worker, so they follow the
  contact-sync MAP gating (defer while MAP reconnects, three-minute grace when
  MAP never connected). Each listing is a separate worker job bounded to
  45 seconds of transfer, so a queued MAP send never waits behind a whole
  sync. No error from these optional pulls (`NoReply`, a transfer
  timeout, `UnknownObject`) is reported to the session manager, which would
  drop MAP and PBAP; a session that really vanished is already noticed through
  `InterfacesRemoved`/`NameOwnerChanged`.
- When the phone's own time zone or DST changes, iOS is expected to re-render
  offset-free timestamps of existing calls, all of them at once. Only when no
  previously retained call of the pulled lists is still listed with the same
  text is a listing treated as re-rendered; then a missed call whose text
  differs from an announced one for the same number by the listing's common
  shift (whole quarter hours, at most 26 h, the shift that explains the most
  calls), while the earlier text is gone from the list, is not announced
  again.
- BlueFerry requests `vcard30`. vCard 3.0 text escapes (`\;`, `\,`, `\\`,
  `\n`) are resolved; vCard 2.1 `QUOTED-PRINTABLE`/`CHARSET` encodings are
  **not** decoded, on the assumption that iOS honors the requested format.
- Numbers are compared digits-only with the `00` international prefix folded
  into the `+` form, so `+41…` and `0041…` are one caller.
- Offset-free timestamps are interpreted in the desktop's time zone, so the
  "announce only calls younger than 12 hours" rule is measured there too.

Not yet observed: whether the ANCS removal of an incoming call arrives with
its category, and how a phone time-zone change renders existing calls.

## OBEX lifecycle

iOS and obexd behave poorly when MAP/PBAP sessions or operations are repeatedly
created, destroyed, or overlapped:

An iPhone permits only one computer to hold its MAP session at a time. If MAP
is already in use by another computer, iOS rejects `CreateSession(MAP)` with
`Connection refused (111)`. This is not a pairing or authorization failure:
keep the daemon available, expose the refusal to clients, and continue polling
so Blueferry connects when the competing session is released.

The saved target MAC is also the MAP trust boundary. Discovery alone must never
put a phone into BlueFerry's configuration. Setup persists only the device it
just authenticated, trusted, and settled over Classic, together with the
resolved ANCS policy, then starts the daemon so MAP/PBAP can be verified.
Compatibility mode intentionally persists a Classic-only target. Full mode may
also persist before ANCS authorization finishes: the daemon continues the
bounded LE connection, GATT discovery, and authorization probe while MAP/PBAP
remain available. Removing the bond invalidates the saved runtime target and
stops the daemon's connection attempts.

- Keep one MAP and one PBAP session open for the daemon lifetime.
- Open and retry MAP and PBAP independently. A successful sibling session must
  remain available when iOS rejects the other profile; in particular, a MAP
  refusal must not prevent PBAP contacts access.
- Serialize blocking MAP/PBAP operations on one worker.
- Give initial MAP retries up to three minutes before an automatic contact
  download occupies the worker. Download sooner when MAP connects, and allow
  PBAP-only automatic sync after the grace period even if MAP never connects.
  Do not restart the grace period on retries or daily refreshes. Explicit
  contact sync remains immediately available and satisfies a deferred pull.
  Manual and automatic sync share one pending transfer, including when a manual
  download spans the grace deadline; all waiting callers receive its result.
  A successful sync with zero usable destinations still completes initial sync;
  profile retries must not download it again. Manual and daily refreshes remain
  available, and preparing replacement storage resets initial sync completion.
- Give MAP and PBAP separate private D-Bus owners. Before retrying a missing
  profile, close only its old connection so BlueZ discards that owner's stale
  or unfinished session. Route session, message, and transfer calls through
  the corresponding owner. Do not infer ownership from `Session1.Target`
  (which is a UUID), restart obexd, or use its crash-prone `RemoveSession` path.
- Try each missing profile once per cycle. Even after a MAP `Forbidden`,
  give PBAP its first attempt before retrying MAP with a fresh owner on
  the next cycle. The pairing report records the first observed failure
  per profile and category, such as `map_open_forbidden` or `pbap_open_failed`.
- Treat disappearance of a session object or the `org.bluez.obex` bus owner as
  connection loss. Also release the private MAP owner and trigger reconnect
  after an explicit transfer error (`TransferFailed`) or transfer timeout:
  BlueZ `gobex` builds before commit `71d4724db3` leave `obex->pending_req`
  dangling after a failed write (such as `EMSGSIZE` on BlueZ < 5.84, where
  `obexd/client/session.c` passed `tx_mtu` and `rx_mtu` swapped to
  `g_obex_new()`, fixed in BlueZ 5.84 commit `99abc8a9e1`), which permanently
  wedges subsequent requests on that session until its owner disconnects. Poll
  MAP/PBAP every 5 seconds until the first successful connection, then every 15
  seconds for later reconnects. Preserve an iPhone `Connection refused (111)`
  response as a distinct MAP refusal state because another computer may
  currently own the phone's single MAP connection.
- A transfer object can disappear after successful completion, but disappearance
  alone does not prove that completion occurred. Sends require an observed
  `complete` status, captured by a signal listener registered before
  `PushMessage` or by the returned properties and polling. Disappearance with
  no terminal evidence produces `SendOutcomeUnknown`, and clients
  tell the user to check Messages on the phone before retrying. Downloads may
  accept disappearance only after independently checking their output file.
  Explicit `error`, a timeout, or a missing output file is not success.

This replaced the early experimental workaround of restarting the user's
entire `obex.service` before each operation, which disrupted the daemon's MAP
listener and could stop incoming messages.

## ANCS and the dual bearer

ANCS is GATT over LE, while MAP and PBAP use BR/EDR. An early experiment paired
with the ANCS solicitation advertisement active but saw only the BR/EDR
profiles, leading to the provisional conclusion that one adapter could not
carry both. That conclusion was incomplete.

With BlueZ's experimental API enabled, the same bond can carry both transports.
Pairing only creates the bond; it does not guarantee a live connection. The
reliable sequence is to connect the Classic bearer first, wait until it is
connected across a short settling interval, and only then connect
`org.bluez.Bearer.LE1`. `Bearer.BREDR1` can be marker-only (no `Connect`
method or `Connected` property) depending on the packaged BlueZ build, so the
Classic bearer is driven and observed through `org.bluez.Device1` instead.
During first-time setup, `Device1.PreferredBearer=le` followed by
`Bearer.LE1.Connect` established (or confirmed) the LE connection on BlueZ
5.87. `PreferredBearer` is treated as an instruction for the next outbound
connection, not a durable preference: the supervisor selects `bredr` or `le`
immediately before requesting that bearer and does not leave LE preferred while
idle. BlueFerry supervises both connections for the daemon lifetime and backs
off exponentially when a bearer keeps refusing to connect: a rejected
`Connect` repeated every five seconds against the iPhone was observed to keep
the bond in a half-connected flapping state. Classic remains actively
supervised. LE receives one speculative outbound dial, then yields to the
solicitation advertisement instead of repeatedly calling `Connect`. A genuine
connected-to-disconnected LE transition grants one fresh outbound bootstrap.
If that attempt is spent while the phone remains absent, an observed Classic
return grants one more for the new presence generation. A returning inbound LE
link clears Classic backoff accumulated while the phone was absent, and limits
later Classic backoff to 30 seconds while LE remains healthy. A deliberate
stale-GATT reset and a new BlueZ generation also receive a new outbound
bootstrap. If BlueZ cannot keep the solicitation registered, bounded outbound
LE retries remain enabled rather than treating an unavailable inbound path as
primed.

### ANCS without bearer state

BlueZ before 5.84 has no `org.bluez.Bearer` interfaces. `Device1.Connected` is
true while either bearer is up, there is no LE-only `Connect` or `Disconnect`,
and `Device1.PreferredBearer` does not exist. This section follows BlueZ's
`src/device.c` and `src/gatt-client.c`. Hardware results on this path are
mixed: on Debian 13 (BlueZ 5.82) ANCS worked on both an Intel 8265
(`8087:0a2b`, [#449](https://github.com/erikwb/blueferry/issues/449), using the
compact advertisement fallback from
[#431](https://github.com/erikwb/blueferry/issues/431)) and a TP-Link UB500 /
RTL8761BU (`2357:0604`, iOS 27.0.1,
[#272](https://github.com/erikwb/blueferry/pull/272), where LE did not return
overnight after leaving range until Bluetooth was toggled on the iPhone). On
Pop!_OS 24.04 (BlueZ 5.72) with an Intel Wireless-AC 9560 (`8087:0aaa`,
iPhone 16, iOS 26, [#432](https://github.com/erikwb/blueferry/issues/432)),
the iPhone never opened LE despite cross-transport-derived LE keys and an
active compact advertisement; that case awaits a `btmon` capture to isolate
the cause.

The supervisor distinguishes a missing bearer interface (`InvalidArgs`, "No
such interface") from a failed read. An aggregate `Connected=false` rules LE
out. An aggregate `true` leaves LE unknown and only permits a GATT probe. No
outbound LE dial and no LE reset is attempted; the solicitation advertisement
is the only way the LE link arrives. The supervisor does not dial Classic
there either, since an untyped `Device1.Connect` may select LE on such a
BlueZ; the OBEX profiles open Classic, as they do in compatibility mode.

The GATT side needs no bearer state. `StartNotify` on a retained
characteristic with no ATT link succeeds, and bluetoothd completes the
registration itself when LE connects and repeats it on every reconnect; a
second `StartNotify` in the meantime returns `InProgress`. A Control Point
write with no ATT link fails locally as "Not connected". BlueFerry therefore
registers once, then uses the content-free authorization request as the
liveness test: a local failure is retried with backoff up to one minute, and a
Data Source reply proves the transport. A proven transport is rechecked every
minute. `Device1.ServicesResolved` is cleared whenever either bearer drops and
set again once one resolves, so a change in it triggers a probe at once.
Registrations are never stopped from a failure path. Guarded Bluetooth power
cycling stays disabled here because it requires an observed LE state.

Solicitation remains registered until both MAP/PBAP and end-to-end ANCS are
healthy, subject to a three-minute minimum permission window. It is restored
when LE or either protocol becomes unhealthy, when BlueZ releases it, and when
bluetoothd changes D-Bus owner. This both preserves the iOS permission signal
and avoids occupying an advertising instance indefinitely after recovery.
Registration runs asynchronously so BlueZ can call the exported advertisement's
`GetAll` method before replying. Only a successful registration reply establishes
readiness: `ActiveInstances` includes pending requests. Failed or timed-out
registrations are retired and retried with a new object path; a late reply or
`Release` for an old object cannot change the current registration. Pairing waits
for that reply while dispatching D-Bus, and the daemon keeps its main loop free.

After LE connects, BlueFerry waits for BlueZ to enumerate the ANCS service and
its Notification Source, Data Source, and Control Point characteristics. A
`StartNotify` call can race GATT readiness even after the characteristics have
appeared, so subscription failures are retried without requiring rediscovery.
After a physical reconnect, BlueFerry rebinds D-Bus receivers and leaves a CCC
registration in place only when BlueZ still reports `Notifying=true`.
`StopNotify` followed by `StartNotify` on that flap SIGSEGVs bluetoothd 5.87 in
`register_notify_cb` when ATT teardown completes a freed CCC enable; WirePlumber
then dies on the vanished `org.bluez` name. A Control Point write still has to
succeed before ANCS is reported connected, so a rebuilt ATT session that cannot
write keeps solicitation on. A previously authorized Control Point failure or
timeout escalates to one serialized `Bearer.LE1.Disconnect`; MAP/PBAP stay
available and LE rebuilds behind the profile-ordering gate.

BlueZ rewrites a retained CCC by itself after LE returns, and the iPhone then
replays its notifications whether BlueFerry is ready or not. Measured on
2026-12-21 (BlueZ 5.88, iOS 27): the replay began 2.2 to 2.7 s after LE
returned, and the two-second settle delay ended after 1.8 to 2.7 s. BlueFerry
therefore keeps watching the Notification Source after an LE drop, holds what
the new link delivers, and handles it once subscribed. Values that arrive while
LE is down are dropped.

`Notifying=true` does not prove that iOS has the CCC on the current link.
Observed with btmon on 2026-10-15 (Intel AX200, BlueZ 5.87, iOS 27, LE drop
forced with `Bearer.LE1.Disconnect`): while LE was down, bluetoothd restored
the Notification Source CCC over a BR/EDR ATT channel (PSM 31) that iOS closed
about 90 ms later, and on the new LE link it wrote neither the Notification
Source nor the Data Source CCC. iOS acknowledged the authorization probe on the
Control Point, but no Data Source response followed. Before escalating, a
silent probe of a previously authorized transport on a settled LE link
therefore re-enables both CCCs once per LE link (`StopNotify`, then
`StartNotify`, asynchronously; a `StopNotify` refused because no session exists
goes on to `StartNotify`) and repeats the probe. Only when that probe stays
silent too, or the re-enable fails, does the LE reset above follow. The toggle
runs only after a completed Control Point write on a settled link, never on a
dropped or flapping one, and never sends `StartNotify` once the link was
reset meanwhile.
Bearer signals are session boundaries, even when an LE disconnect and return
both occur between the five-second health polls. They are delivered immediately
to the notification clients; polling remains a fallback. An unavailable cached
read is not proof of a disconnect, and cannot by itself unblock a failed ANCS
transport. A confirmed disconnect does unblock it, even if an unavailable read
intervenes before reconnection. Successful cached reads are refreshed ahead of
the poll interval so ordinary reply latency and timer jitter do not produce
false unknown states. Expired or failed reads still provide no health evidence.
Subscription replies and notification receivers are tied to their ANCS session;
callbacks from a retired session cannot authorize or enqueue work in its successor.

A stale LE bond looks different from an absent phone. Observed with
btmon on an Intel AX200, BlueZ 5.87, Linux 7.2.8 and iOS 27: after the bond
had been removed on only one side, the iPhone still connected over LE about
every two seconds and offered ANCS during GATT discovery. Every `LE Start
Encryption` with the stored LTK then failed (`Encryption Change`, status
0x08), followed by `Disconnect Complete` with reason 0x08 (supervision
timeout). BlueZ reports that as `org.bluez.Reason.Timeout` in
`Bearer.LE1.Disconnected(name, message)` (the signal exists since BlueZ
5.84). Its own auto-connect backoff applies only to
`org.bluez.Reason.Authentication`, so the loop never stops. `Paired` and
`Bonded` do not change. On that setup, re-pairing on both sides (Forget
This Device on the iPhone, `bluetoothctl remove`, pairing again) cured it:
encryption then completed and ANCS was authorized. The status is still
surprising: 0x08 is a connection timeout, while a peer that has lost the
key would normally answer with 0x06 (PIN or key missing) and BlueZ would
report `Reason.Authentication`. One cured case does not prove that every
such loop is a stale bond, so BlueFerry treats it as a suspicion.

BlueFerry therefore only reports the pattern and never changes its
connection behaviour because of it. It counts an LE drop only while Classic
stays connected across the burst, only for links of at most 5 s, and only
for `Timeout`, `Remote` or `Authentication`; `Local` (this host: BlueFerry,
rfkill, adapter power), `Unknown` and `Suspend` never count. At least five
such drops within any 60 s must persist for 180 s (540 s and a 180 s window
when only polling sees them). The report clears on an authorized ANCS round
trip, a link that holds for 15 s, a new bond, a new bluetoothd generation,
after Classic has been gone for 120 s, or after 600 s without a counted
drop, also when LE simply stays down. Detection is off without ANCS and
on controllers flagged as ANCS-limited. The detection is tested only
against fakes and a fake `org.bluez` on a private bus.

`GetStatus` carries three additive keys for it: `le_bond_suspect`
(boolean), `le_flap_count` (non-negative integer, short drops in the current
burst, decays to 0 after a quiet window) and `last_le_disconnect_reason`
(one of `""`, `unknown`, `timeout`, `local`, `remote`, `authentication`,
`suspend`). No signal carries them; clients refetch on `StatusChanged()`.

This works on the MediaTek MT7922 and the Intel AX210 while MAP and PBAP stay
connected over BR/EDR; on the AX210 the LE half of the bond exists only when
the iPhone initiated the authentication (see "Pairing and iPhone
permissions").
BlueFerry's Arch and RPM packages enable the necessary bluetoothd experimental
API and require BlueZ 5.86 or newer. DEB packages target several distributions
with older or divergent BlueZ releases and deliberately do not modify the
system Bluetooth unit; full ANCS is offered there when the installed daemon
already exposes the 5.86+ bearer API, or predates the bearer interfaces
(before 5.84) and is supervised without them. Otherwise pairing falls back to
MAP/PBAP compatibility mode instead of blocking. The requirement is based on
observed capabilities and the live API, not a controller-vendor check.

ANCS responses have no outer total-length field and may arrive fragmented.
Control Point requests must be serialized and reassembled according to the
requested attribute sequence. BlueFerry writes each request asynchronously and
sends the next one only after the previous response completed, failed, or
timed out *and* BlueZ answered the previous write, so a slow ATT write never
stalls the daemon's main loop and two writes never overlap (BlueZ rejects an
overlapping write with `org.bluez.Error.InProgress`; a rejection caused by
another D-Bus client is retried a few times). The iPhone
replays existing notifications after a reconnect, flagged PreExisting;
BlueFerry skips those. Within a session, an event whose UID, app, and text
were already delivered is dropped, while a genuine modification still goes
through. That record is cleared when the UID session ends, because a reused
UID with the same text is then a new notification. Recovery can also
re-deliver the Notification Center without the PreExisting flag, under new
UIDs (observed after an LE reconnect on 2026-12-02). During the five minutes
after a UID session ends, BlueFerry treats an event as a replay if its app,
text and iPhone time (the Date attribute) were already delivered. Matching app
and text alone count if delivered more than five minutes before reset; a
genuine repeat can match that too. The in-memory record holds at most 10,000
fingerprints for up to seven days. Restarting the daemon clears it.

Apple Messages also appears through ANCS. BlueFerry retains that copy for group
correlation but suppresses its desktop popup because MAP already provides the
message and read-state synchronization. Other ANCS application notifications
are transient display-only events; ANCS provides no general reply mechanism.
BlueFerry first requests only the owning app identifier. Unless live mirroring
of all notifications is enabled, it does not request unrelated notification
content at all. When mirroring is enabled, the optional local allow/block rules
are evaluated against that exact identifier before title, subtitle, message,
or app display-name attributes are requested. Even when mirroring is enabled,
included non-Messages content is never written to history or placed on
BlueFerry's D-Bus event feed.

The daemon remembers which non-Messages apps sent such a notification during
the running session (bundle ID, the display name from `GetAppAttributes`, and
when it last saw one; in memory only, at most 64 apps). The display name is
normally known before the event is emitted; when the app-name request cannot
be queued the event carries the bundle ID instead, and a later event fills the
name in. A client can mute an app from that list: its desktop popup is then
skipped, checked for each notification, while ANCS processing stays exactly
as before (the same attributes are requested, a `MissedCall` still marks the
call for the call-history path). Muted apps are saved with their display name
under the storage policy. The allow/block rules above stay a hard filter in
front of this: an app they exclude is never fetched, listed or muted. Messages
cannot be muted. This is verified only against simulated ANCS events.

With the opt-in notification actions (a saved setting; `BLUEFERRY_ANCS_ACTIONS`
is its initial value), BlueFerry reads the Notification
Source `PositiveAction`/`NegativeAction` event flags. For an included
non-Messages notification it appends `PositiveActionLabel` (6) and/or
`NegativeActionLabel` (7) to the attribute request; unlike title, subtitle and
message, these take no maximum-length parameter. A clicked popup button is
sent as `PerformNotificationAction` (command 2, the 32-bit notification UID,
action 0 for positive or 1 for negative). That command produces no Data
Source response; it goes through the same serialized Control Point queue as
attribute requests (at its head) and completes with the write reply, so it
never overlaps another write and BlueZ never answers it with
`org.bluez.Error.InProgress`. iOS reports failure
as an ATT error on the write, which BlueZ surfaces as
`org.bluez.Error.Failed: Operation failed with ATT error: 0xNN`: `0xA2`
(invalid parameter) means the UID no longer exists, typically because the
notification was handled on the phone first; `0xA3` means the action failed;
`0xA0`/`0xA1` mean the command was not understood. UIDs are valid only within
one ANCS session and iOS reuses them, so every offer carries a content-free
token that the click must present. Any Added, Modified, or Removed event for
the UID retires the offer, and a PreExisting replay or a subscription reset
discards every offer and queued action and closes the desktop popups still
wired to them. Labels are app-defined
strings and are requested only while notification content is shown. This path
is verified only against simulated responses, not a physical iPhone.

### Notification list and pins (opt-in)

With `BLUEFERRY_NOTIFICATION_HISTORY` the daemon keeps the last 200 included
non-Messages ANCS notifications in memory for `Messages1.ListNotifications`
(content-gated like popups). Each record gets a random opaque `key`; clients
pin with `Messages1.SetNotificationPinned(key, pinned)` and never address a
record by UID, because UIDs are valid only within one ANCS session. A
Modified event replaces the record only when UID and app ID match a record
of the current session that the iPhone has not removed. A Removed event marks
every such record `removed` (independent of the popup-sync opt-in). A
PreExisting replay or a subscription reset, which end the UID session,
detach all earlier records for good: they are reported with `actionable`
false and are never matched to a UID again. Only pinned records are written,
to the encrypted `pinned_notifications` entry of `settings.json` under the
storage policy (never with `none`, unreadable while locked, at most 20 and
64 KiB); records loaded at startup are detached. While `settings.json`
can't be read the saved pins are not loaded, pinning and unpinning fail with
`Configuration`, and they load on the next list, pin or storage change after
it reads again. With the list off, the entry is deleted at daemon start, or
by the storage retry once the file reads. This path is verified only against
simulated events, not a physical iPhone.

Conversation reads update local history immediately. The daemon delays the
corresponding MAP read acknowledgements by at least five seconds, including
those caused by dismissing desktop message notifications. This gives ANCS time
to fetch group metadata before iOS removes the notification. The delay does not
block the OBEX worker or require ANCS to arrive; pending acknowledgements are
discarded if their MAP session is replaced or the daemon stops.

### Adapter recovery after a rejected power change

Observed on 2026-10-30 with BlueZ 5.87, Linux 7.2.11, a MediaTek controller,
and an existing iPhone bond (phone model and iOS version were not recorded):
a recovery power-off request failed with `Busy (0x0a)`. BlueZ subsequently
reported `Powered=true` and `PowerState=off`; `btmgmt info` independently
reported the controller powered on. The durable restoration journal remained
in its `off` phase, keeping BlueFerry's profiles paused for over eight hours.

The observed mismatch is consistent with BlueZ 5.87's
[`property_set_mode_complete` error path](https://github.com/bluez/bluez/blob/5.87/src/adapter.c#L2885-L2913):
it calls `reset_power_state_target`, which sets the terminal `PowerState` to
the attempted target even when the controller's `Powered` setting did not
change. Restoration therefore waits while `PowerState` is transitional or
unknown, but uses `Powered` to decide whether a terminal state needs a
power-on request. A failed power-on can produce the opposite mismatch and
must retain the power-on obligation. Controller identity and rfkill guards
still apply; no additional power-off is issued.

Starting the patched backend with the original stuck journal cleared that
journal and reopened MAP/PBAP in about two seconds. The ANCS authorization
probe succeeded about four seconds after startup, followed by AMS
registration. Both bearers were connected and the recovery pause was cleared,
while BlueZ still reported the contradictory power properties. This verified
recovery of protocol sessions without re-pairing or another radio power cycle.
The user then confirmed sending and receiving a test message, followed by a
second successful exchange after switching Bluetooth off and on in the
iPhone's Settings app. BlueFerry reconnected without another backend restart.

### Outbound LE connect stuck while Classic stays up

Observed on 2026-12-16 with an iPhone 15 on iOS 27.3 and BlueZ on Gentoo
(BlueFerry main plus local branches): the last ANCS event arrived at 11:17,
from 11:23 the LE bearer flapped and the ANCS transport reset ran several
times, and from about 11:55 until 14:54 every outbound `Bearer.LE1.Connect`
ended after about 40 s with `org.bluez.Error.Failed:
le-connection-abort-by-local`. The iPhone did not come back over the
solicitation advertisement either. The Classic link stayed connected the whole
time; calls, MAP and PBAP worked. Because the supervisor spends one outbound
LE dial and then leaves LE to solicitation (a deliberate LE reset or a Classic
return grants one more), only one or two failures were logged per backend
run, with hours of silence in between. Three backend restarts did not help.
`bluetoothctl disconnect <address>` cleared it at once: BlueFerry reconnected
Classic, LE came back within seconds and ANCS was authorized again.

BlueFerry now does the same by itself (`le_connect_reset`): with BR/EDR
connected throughout, LE never connected in between and at least two failed
outbound LE connects (a BlueZ error or an `InProgress` timeout), the first at
least 10 min old, it asks for one whole-device reconnect (`Device1.Disconnect`,
3 s, `Device1.Connect`). The reconnect drops LE like any host-initiated LE
recovery, so it is one attempt from the LE recovery budget and waits out the
budget's escalated rest when a phone keeps filling it. Hardware observations
of the automatic path on the same iPhone 15 / iOS 27.3 setup are limited to
two episodes: on 2026-12-18 it postponed once for the LE recovery budget,
then reconnected and restored LE and ANCS without manual intervention; on
2026-12-16 it triggered after two failures in 10 min (the iPhone reconnected
BR/EDR by itself before BlueFerry dialed), did not bring LE back, and did
not loop. The Bluetooth tethering deferral guard is still tested against
fakes only.

The same log showed `iPhone BR/EDR connected; allowing 3s to settle before LE`
every five seconds in long runs. The settle timer was not starving the dial:
each poll re-armed it while an LE dial was in flight or while the dial backoff
or the LE recovery budget would refuse the attempt anyway, so it fired, did
nothing and was armed again. It is now armed only when a dial can follow.

## Apple Media Service (mostly unverified on hardware)

Optional media control follows Apple's published AMS reference. One part has
been observed with a real iPhone (iOS 27, Intel AX200, BlueZ 5.87): AMS
appears beside ANCS on the same LE bond, and now-playing information (track,
artist, playback state) arrives through Entity Update. Everything else below is a
specification-based expectation, not a captured result.

- AMS (`89D3502B-0F36-433A-8EF4-C502AD55F8DC`) is expected in the iPhone's
  GATT database beside ANCS on the same LE bond. BlueFerry does not add AMS to
  the solicitation advertisement and never dials LE for it; it only uses the
  link the ANCS bearer supervision already maintains.
- Remote Command (`9B3C81D8-…`) notifies the list of currently available
  command IDs and accepts a one-byte command write; it is not readable.
  Observed on hardware (iOS 27, Intel 8087:0033, BlueZ 5.87): iOS sends the
  list only after a CCC write that enables notifications, so switching media
  control off and on needs a `StopNotify` first. After an ordinary LE
  reconnect, with BlueZ re-creating the GATT objects, Entity Updates flowed
  but no list arrived. BlueFerry therefore treats the list as unknown (not
  empty) until it arrives, and once per LE link, after an Entity Update with
  no list within 3 seconds, toggles the Remote Command CCC (`StopNotify`,
  then `StartNotify`) in the serialized GATT queue on the steady link. While
  the list is unknown, commands are sent as asked; with a known list,
  commands outside it are not sent. Whether the toggle brings the list back
  after a reconnect still needs a hardware run.
- Entity Update (`2F7CABCE-…`) is registered with one write per entity
  (Player, Queue, Track). Registrations are expected to be forgotten on
  disconnect, so they are rewritten after every LE reconnect. Notifications
  carry entity, attribute, a truncation flag, and a UTF-8 value. The
  specification states that the Media Source answers a registration with the
  current values; BlueFerry resubscribes (without resetting LE) if no update
  arrives within 10 seconds of a registration. Observed on hardware
  (2026-10-08, iOS 27, an audiobook playing, LE reconnecting every 1.5 to 2
  minutes): after re-registration iOS sent a changed track title but neither
  the player name nor PlaybackInfo, so the cleared state read "nothing
  playing". Three seconds after each registration BlueFerry therefore reads
  the Player and Track attributes that did not arrive through Entity
  Update (read back via Entity Attribute); an absent one (AMS 0xA2) is just
  logged.
- Short LE drops can go unseen: the bearer state is polled every 5 seconds,
  and a btmon capture (2026-10-08) showed a 0.5-second drop (Connection
  Timeout) between two polls. BlueZ restored the CCCs of the bonded iPhone
  itself (ANCS Data Source, AMS Remote Command and Entity Update; not the
  ANCS Notification Source in that capture), iOS answered with its command
  list, but the Entity Update registrations iOS had dropped with the link
  were never rewritten, so AMS stayed silent through track changes.
  BlueFerry therefore registers the entities again (without changing
  availability) one second after any Remote Command notification on a
  registered link, then reads the values that did not follow. iOS also
  resends the list when the playing app changes; registering again then is
  harmless.
- A truncated value is completed by writing the entity/attribute selector to
  Entity Attribute (`C6B2F38C-…`) and reading it back; the two steps stay
  adjacent in the serialized GATT queue.
- Every write to the ANCS Control Point and to the AMS characteristics
  passes `{"type": "request"}`. iOS marks them with the "reliable-write"
  extended property, and without a `type` BlueZ 5.87 then sends a reliable
  write (Prepare Write plus Execute Write). Observed with btmon
  (2026-10-08): iOS answered the Execute of an AMS registration with ATT
  error 0xA0 (InvalidState), and every registration failed from then on.
- The ANCS BlueZ 5.87 constraint applies here too: no `StopNotify` on a
  dropped or flapping link; surviving `Notifying=true` registrations are kept.
  The deliberate `StopNotify` paths (runtime opt-out, command-list toggle,
  InvalidState toggle) run only on a steady, subscribed link, and a toggle
  whose link drops after the `StopNotify` never re-enables late.
- After an LE drop, iOS can forget the Entity Update subscription while
  BlueZ keeps its notify session and `Notifying=true` (hardware, 2026-10-15,
  drop forced with `Bearer.LE1.Disconnect`): every registration is refused
  with 0xA0 (InvalidState), and a repeated `StartNotify` writes no CCC. On
  that answer BlueFerry toggles the Remote Command and Entity Update CCCs
  (`StopNotify`, then `StartNotify`) before registering again, at most twice
  per LE link; after that the ordinary subscription backoff applies.
- AMS offers relative volume steps and fixed skips only, so an MPRIS volume
  write becomes one step, MPRIS `CanSeek` is false and `Seek`/`SetPosition`
  have no effect, and MPRIS `Stop` pauses. A track whose PlaybackInfo is not
  known yet reports `Paused`, not `Stopped` (desktops answer Stopped with
  Play). Explicit `Play`, `Pause` and `Stop` retain their direction while
  playback is unknown; a toggle-only command list cannot safely satisfy
  them. With a known state, a toggle can supply the requested transition,
  or the call has no effect if the phone is already in that state. Only
  `PlayPause` always requests a toggle. The skips remain available through
  `Media1`. MPRIS `Rate` follows the PlaybackInfo rate (the last positive one
  while paused, since MPRIS forbids 0), `Volume` is omitted (from `Get`,
  `GetAll` and introspection alike) until the phone reports it, the transport
  `Can*` properties are true while the command list is unknown (a list the
  phone did send is followed exactly, even when empty), and `mpris:trackid`
  stays the same when a truncated title is completed.
- Volume: AMS has Remote Commands VolumeUp (5) and VolumeDown (6) and the
  read-only Player attribute Volume (2, a float string 0.0 to 1.0), but no
  way to set a level. BlueFerry therefore exposes volume only as the
  existing `SendMediaCommand("volume-up"/"volume-down")` (no extra method:
  same capability check against the advertised command list, same
  rate-limit bucket) and the level as `player.volume`; a value outside 0 to
  1 is dropped. `blueferry media volume up|down` and the client buttons
  (`media_volume_view`) send one step each. MPRIS `Volume` stays readable
  because the phone reports it, and a write keeps mapping to one step toward
  the target (none within 0.01 of the reported level, none while the level
  is unknown, and no effect for a player without volume commands, as MPRIS
  wants for unsupported actions). Whether one AMS step equals one press of
  the iPhone's volume button is not verified on hardware.
- AMS ATT application errors 0xA0 (InvalidState), 0xA1 (InvalidCommand) and
  0xA2 (AbsentAttribute) appear only in BlueZ's error message text; BlueFerry
  logs them by name.
- BlueFerry does not act as an AVRCP controller itself: that could make iOS
  route audio to this computer. It only reads what BlueZ's own AVRCP
  connection already publishes (see "AVRCP cover art" below).

Open questions for further hardware tests: whether iOS 26 also exposes AMS
without soliciting it; that current values always follow a registration
immediately (the specification guarantees it); remote commands, truncation
reads and reconnect behavior; and whether AMS traffic affects ANCS
reliability on other controllers.

## AVRCP cover art

Tested on a real iPhone (iOS 27, Intel AX200, BlueZ 5.87, obexd) on
2026-10-30 with Apple Music, YouTube Music and Pocket FM.

- The iPhone's SDP record (AVRCP target 1.6) has SupportedFeatures `0x01d1`:
  bit 8 (cover art) and bit 6 (browsing) are set, and an additional protocol
  descriptor lists L2CAP plus OBEX. BlueZ publishes that PSM as
  `org.bluez.MediaPlayer1.ObexPort` (4105 in the tests).
- Without a connected Basic Imaging Profile (BIP) session the phone sends no
  image handle at all. With `org.bluez.obex.Client1.CreateSession(mac,
  {Target: "bip-avrcp", PSM: ObexPort})` every track change brings
  `Track.ImgHandle`, and `Image1.GetThumbnail(file, handle)` writes a
  200x200 JPEG (Apple Music 6/6 titles, YouTube Music, Pocket FM episodes).
- **obexd closes the session as soon as the D-Bus client that created it
  leaves the bus.** One-shot `busctl` tests therefore seem to fail (the PC
  sends an L2CAP disconnect about 70 ms after connecting). The daemon holds
  the session on a private session-bus connection and ends it by closing
  that connection, never with `RemoveSession` (see "OBEX lifecycle").
- The phone accepts one BIP session at a time; a second `CreateSession`
  fails with "Connection refused (111)". BlueFerry keeps one session per
  phone (not per player), reopens it after a player with another port, an
  AVRCP disconnect or an obexd restart, and backs off after failures
  (2, 5, 10, 30, then 60 s). iOS removes and recreates its player on an app
  change (and sometimes on pause/play); while AVRCP stays connected the
  session waits 5 s for a player to return instead of closing and
  reopening.
- In every test the track already playing when the session opened had no
  `ImgHandle`; the next track change brought one. The phone apparently adds
  the handle only to attributes requested after the OBEX connect. BlueZ
  5.87 offers no call that repeats GetElementAttributes, but when the player
  is browsable, `MediaFolder1.ChangeFolder(Playlist)` is a local scope change
  in bluetoothd and `ListItems` sends GetFolderItems with the image-handle
  attribute. BlueFerry does that once per session and takes the handle of
  the item named in `Track.Item`. `ListItems` is not side-effect free:
  bluetoothd first makes that player the browsed (and possibly addressed)
  player, sending SetBrowsedPlayer/SetAddressedPlayer (`set_ct_player` in
  `avrcp.c`). BlueFerry therefore only lists the player BlueZ already
  addresses (`MediaControl1.Player`), never a fallback. Without browsing the
  cover appears from the next track on. Playback is never interrupted.
- Observed with the daemon (2026-10-30, iOS 27, BlueZ 5.87): right after
  "iPhone cover art session open (PSM 4105)" the cover of the Pocket FM
  episode that was already playing arrived without a track change, and
  `mpris:artUrl` (`file://…/cover-…-1000039.jpg`) showed in the DMS media
  widget. Whether the handle came through the Now Playing list or the phone
  re-sent the track attributes was not distinguished.
- Handles are untrusted input: only seven ASCII digits (BIP) are accepted,
  and they are only valid within one BIP session, so the cache is cleared
  whenever the session ends. A downloaded file must be a complete JPEG
  (start/end markers, a frame header with at most 1024x1024 pixels) of at
  most 1 MiB; anything else is deleted and that handle is not requested
  again in the session.

Privacy: the images stay on this computer, in `$XDG_CACHE_HOME/blueferry/cover`
(directory 0700, files 0600, at most 20 files or 8 MiB, emptied when the
session ends and at start). Nothing is sent anywhere. Cover art carries no
more than the track details media control already shows, so it follows the
media-control opt-in without a switch of its own: while media control is
off, BlueFerry neither watches the players nor opens a BIP session. MPRIS
clients see the file as `mpris:artUrl` only with the separate MPRIS opt-in.

## Bluetooth PAN tethering (not yet observed)

No real-device result is recorded yet. The implementation relies on these
expectations, which need verification with a phone, iOS version, BlueZ
version, and controller noted as the maintenance rule below requires:

- The iPhone exposes Personal Hotspot as a PAN NAP service, so BlueZ
  publishes `org.bluez.Network1` on the bonded device and
  `Network1.Connect("nap")` returns a `bnep` interface. Whether iOS lists the
  NAP record while Personal Hotspot is off, and whether the A/V Hands-Free
  Class of Device used for pairing affects that, is unknown.
- With Personal Hotspot off, iOS is expected to refuse the BNEP connection;
  BlueZ then reports `org.bluez.Error.Failed`, which BlueFerry maps to
  `hotspot-refused`. A missing `Network1` interface (no NAP record, or no
  BlueZ network plugin / `BT_BNEP`) maps to `not-supported`.
- PAN shares the Classic ACL link with MAP and PBAP. It is not known whether
  iOS keeps MAP/PBAP/ANCS undisturbed while BNEP is up.
- BlueZ 5 does not tie a `Network1` connection to the D-Bus caller that
  created it: `profiles/network/connection.c` (checked in 5.87) keeps no
  owner watch, and only `Network1.Disconnect`, the device's ACL disconnect,
  or removing the service ends it. So the link-only fallback, like a
  NetworkManager-owned link, survives a daemon stop or restart; an earlier
  note here said otherwise. Surviving links are re-adopted through the
  `Network1` watch, but only while the user has tethering enabled; with it
  off BlueFerry does not watch `Network1` at all. Not yet observed with a
  real iPhone.
- udev can rename the `bnep` interface right after BlueZ brought it up
  (observed: `bluetooth hci0:256 enp0s20f0u14: renamed from bnep0 (while
  UP)`), while `Network1.Interface` keeps the old name. The recovery hold
  therefore follows the kernel ifindex, or the only interface with
  `DEVTYPE=bluetooth`, instead of trusting the reported name.


## A2DP audio route

`Media1.SetPhoneAudioRoute("pc")` calls `Device1.ConnectProfile` with the
phone's A2DP Source UUID `0000110a-…`. In BlueZ 5.87 that reaches
`source_connect()` (`profiles/audio/source.c`): the computer, as A2DP sink,
discovers and configures one of the phone's stream endpoints and opens the
AVDTP stream; it returns `AlreadyConnected` when the stream is already open.
bluetoothd then exports `org.bluez.MediaTransport1` with the local sink UUID
`0000110b-…`. Starting the stream is the phone's job (AVDTP START on
playback). `"phone"` calls `DisconnectProfile`, which closes the stream
(`avdtp_close`). The route is reported as `pc` while that transport exists.
The desktop audio configuration must provide `a2dp_sink`. BlueFerry no longer
removes that role; the retired `BLUEFERRY_KEEP_PHONE_AUDIO_ON_PHONE` setting
has no effect.

Where the sound plays is reported separately as `phone_audio_playing`: `pc`
while `MediaTransport1.State` is `active`, otherwise the AMS playback state
(`phone` while playing, `none` while paused, `unknown` without media
control). Observed with a real iPhone (iOS 27, Intel AX200, BlueZ 5.87,
2026-10-15): picking the iPhone in the AirPlay menu keeps the transport but
moves its `State` from `active` to `idle` while AMS still reports playback;
GetStatus then reports route `pc` with `phone_audio_playing` `phone`, and
picking this computer again returns to `pc`.

A/V sync: when the phone and BlueZ negotiate AVDTP Delay Reporting,
bluetoothd exports `MediaTransport1.Delay` (unit 1/10 ms) and sends the
audio server's latency to the phone, which shifts video by it. GetStatus
reports it as `phone_audio_delay_ms` with `phone_audio_delay_reporting`
`true`; a transport without `Delay` reports `false`, no transport `null`.
Updates follow `PropertiesChanged` (`State` and `Delay`). The delay is only
reported while the transport's `State` is `active`; an idle or pending
transport reports `phone_audio_delay_ms` as `null`, because its last value
would be stale, and `phone_audio_delay_reporting` still says whether `Delay`
exists. BlueZ invalidates `Delay` only once it no longer exists, so an
invalidated `Delay` reads like a transport without it. Observed 2026-10-30
(iPhone, AAC, Intel AX200, BlueZ 5.87, PipeWire 1.6.9): `Delay` went 0 → 316 → 1098 (later up to
1298) as PipeWire reported latency.
A follow-up test on 2026-11-02 (iPhone, video playing through the PC,
transport `active`, BlueZ 5.87, PipeWire 1.6.9) showed that the
`bluez_input` node has no `latencyOffsetNsec`, only channel and resample
properties plus a writable `ProcessLatency`. Setting `ProcessLatency` to
50 ms left `Delay` at 1098 for 20 s; after pause and play PipeWire rebuilt
the node, the override was gone, and `Delay` read 1298, the same +20 ms
already seen on 2026-10-31 without any intervention, which comes from
PipeWire's own buffering. PipeWire therefore reports only its own buffer at
stream start; a user offset is not included and does not survive a stream
restart, so BlueFerry offers no fine-tuning control for the delay.

Hardware validation on 2026-10-25 UTC (MediaTek, BlueZ 5.87, PipeWire 1.6.9,
WirePlumber 0.5.18): with normal adapter roles and a rule matching only the
selected phone's `api.bluez5.address` with `bluez5.auto-connect = [ ]`, an
explicit PC route opened an active A2DP transport and AVRCP. Returning to
the phone removed that transport and disconnected AVRCP. Both bearers,
MAP/PBAP and authorized/subscribed ANCS stayed up. Apple Media Service
remained available: pause and play changed the observed playback state,
and the operator confirmed sound on the phone. The operator also reported
sound staying on the phone after reconnecting; polling did not capture the
disconnect itself, so that part is not an independently verified reconnect
trace. Fresh pairing with the rule, call audio, and delivery of a new ANCS
notification were not tested in that experiment.

### Remembered media route

The default is `auto`: BlueFerry leaves routing alone until an explicit
PC/phone choice. `SetPhoneAudioRoute` now persists a successful choice for
the selected phone in `settings.json`; `auto` clears it. A different phone
does not inherit the choice. GetStatus separately reports the actual route,
`phone_audio_preference`, and `phone_audio_autoconnect_policy`.

While remembering either destination, an owned
`zz-blueferry-phone-audio.conf` fragment disables automatic profile dials
for that phone. It never changes `bluez5.roles`. Installing/removing the rule
reloads WirePlumber on a worker; subsequent PC/phone choices reuse the same
rule. Before a PC request, the controller observes the adapter's sink UUID
after the reload. Unsupported WirePlumber leaves manual routing available,
but cannot suppress the audio server's own dials.

Pairing and forgetting hold an interprocess advisory lock for their whole
operation. Audio policy reloads and profile requests acquire that same lock
without blocking the daemon main loop. The audio lock lasts until the D-Bus
operation replies, including if transport properties change first. A dead
helper releases the lock through normal descriptor cleanup.

Automatic restoration additionally waits for messaging and, when enabled,
working ANCS. It makes one attempt per Classic connection, so an incoming
stream cannot trigger an endless disconnect/reconnect loop. Unknown bearer
observations do not replenish that budget. Explicit PC/phone requests always
remain possible, and the existing playback-session guards govern resuming
audio that was playing before a handback. Phone calls retain their separate
opt-in and HFP roles. Automatic restoration is covered by hermetic tests;
the hardware result above exercised the manual profile operations and rule.

Remaining hardware questions:

- The iPhone can open the A2DP stream itself, so a route set to `phone` may
  return to `pc` without any BlueFerry request. The remembered preference
  corrects the first unwanted stream after reconnecting, but deliberately
  does not enforce it continuously.
- How quickly iOS suspends the stream between tracks has not been measured;
  the two-second debounce is a guess.

## Historical HFP result

HFP calling is not part of BlueFerry, but the experiment produced one useful
independent result: an iPhone exposed call control through oFono's
`VoiceCallManager`, with caller ID, answer/hangup, mSBC SCO audio, and three of
three successful outgoing dials. The working Linux arrangement used oFono for
HFP control and PipeWire for audio with
`bluez5.hfphsp-backend = "ofono"`.

oFono and PipeWire's native HFP backend race to register the same BlueZ
profile, making startup ordering and distribution integration fragile. That
complexity, dependency burden, and the project's messaging focus are why the
feature was removed despite protocol feasibility.

A later opt-in integration (default off, switched on in the settings or with
`blueferry calls enable`; see README "Phone calls") relies on the user's own
oFono/WirePlumber setup and only suggests oFono as an optional package. It works around one part of the fragility: with iOS the
oFono HFP modem stays unpowered until `Modem.Powered=true` is set, and oFono
rejects `Online=true` until it has reported `Powered=true`. This sequence was
taken from tincan's oFono controller and has since worked with one iPhone
(iOS 27, oFono 2.18, BlueZ 5.87); it has not been re-verified against the
device list above. BlueZ 5.87's own HFP hands-free plugin adds a second
contender for the RFCOMM channel; `bluetoothd -P hfp` avoids it, and
BlueFerry reports the conflict from bluetoothd's version and arguments when
power-up fails three times in a row (state `bluez_conflict`), and then retries
every five minutes. The profile
registration race itself is unchanged.

oFono 2.18 creates the HFP modem's `VoiceCallManager`, `NetworkRegistration`,
`Handsfree`, and `CallVolume` atoms, among others (device info and Siri),
together in `hfp_pre_sim`, i.e. once the modem is powered; they survive
`Online` dropping. A listed
`VoiceCallManager` alone therefore does not mean call control works; the
controller requires `Online` as well. The phone-status atoms expose the
phone's standard HFP `+CIND` indicators (`doc/handsfree-api.txt`,
`doc/network-api.txt`, `drivers/hfpmodem/`):
`Handsfree.BatteryChargeLevel` is the raw `battchg` value 0-5,
`NetworkRegistration.Strength` is the `signal` indicator 0-5 multiplied by 20,
`Status` follows the `service`/`roam` indicators, and `Name` comes from
`AT+COPS?` (HFP limits it to 16 characters; it is empty while unregistered).
oFono drops the strength silently (no `PropertyChanged`) when registration is
lost. The first `Handsfree.GetProperties` makes oFono query the phone's own
number with `AT+CNUM` (returned as `SubscriberNumbers`, cached afterwards);
until the phone answers, concurrent callers get `org.ofono.Error.InProgress`.
iOS additionally reports a 0-9 battery level through `AT+IPHONEACCEV`, which
oFono does not decode, so the HFP battery is limited to 20 % steps. The
battery does not need HFP, though: iOS exposes the standard GATT Battery
Service (0x180F, Battery Level 0x2A19, read and notify) to its LE peer.
BlueZ's battery plugin reads and subscribes to that characteristic itself and
publishes the level as `Battery1.Percentage` with `Source` "GATT Battery
Service". With that `Battery1` present (BlueZ 5.87), BlueFerry's own
`ReadValue` was seen to fail with `org.bluez.Error.Failed` and `StartNotify`
with `org.bluez.Error.InProgress`, and its reading could stay at the first
value; that the plugin's own session causes the read failures is an inference.
So when that `Battery1` is present, BlueFerry follows only its
`PropertiesChanged` and neither reads nor subscribes to 0x2A19 (an own
notification session is stopped when it appears). Without it (no battery
plugin, or a `Battery1` from another source such as hands-free) BlueFerry
reads the characteristic once and follows its notifications, with any other
`Battery1` as the fallback. A `Battery1` without `Source` was seen on one
BlueZ 5.82 laptop (#280): BlueZ omits `Source` for a battery provider that
names none, such as PipeWire's hands-free battery, and its battery plugin then
fails to register at the same path (`path exists`) and drops its session
(read from the BlueZ and PipeWire sources). bluetoothd 5.87 was seen to keep
an old level in `Battery1` after an LE reconnect (`error registering battery:
path exists`); BlueZ normally removes its `Battery1` with the LE link, so one that survives
the disconnect is not trusted afterwards: BlueFerry reads the characteristic
itself until that `Battery1` is replaced or its level changes. A switch
between the two sources never shows a cached value: the characteristic path
starts with a fresh read. BlueZ answers `StartNotify` with `InProgress` when
the same D-Bus client already has a session that is not yet registered (after
a reconnect, BlueFerry's session from before); it is kept, or stopped if
`Battery1` took over meanwhile.

## Charging state over USB

Verified on hardware (iPhone 15, iOS 27.3, libimobiledevice 1.3.0, usbmuxd
1.1.1):

- Over Bluetooth the iPhone exposes no charging flag. The LE Battery Service
  carries only Battery Level (0x2A19), HFP only `battchg` 0-5.
- Plugged into the computer with a data cable, the iPhone enumerates as USB
  `05ac:12a8` (Apple's vendor ID `05ac`). Other Apple USB devices do not
  answer lockdown: an Apple Watch charging cable is `05ac:0503`, a HID
  device. BlueFerry looks only at products `1290`-`12af`.
- `idevice_id -l` lists the USB devices, one UDID per line.
- With an existing trust pairing ("Trust This Computer"), `ideviceinfo -k
  BluetoothAddress` prints the phone's Bluetooth address, lower case and
  colon separated, identical to the address BlueFerry is paired with.
  Without trust (`ideviceinfo -s -k BluetoothAddress`) it prints nothing.
- `ideviceinfo -q com.apple.mobile.battery` prints `Key: value` lines such
  as `BatteryCurrentCapacity: 81`, `BatteryIsCharging: true`,
  `ExternalChargeCapable: true`, `ExternalConnected: true`,
  `FullyCharged: false`, `HasBattery: true`.

The opt-in `usb_charging` follows from that: a device counts only when its
lockdown `BluetoothAddress`, normalized, equals the configured phone's and
exactly one device matches; `BatteryIsCharging` and `FullyCharged` become
`phone_battery_charging` and `phone_battery_full`, and
`BatteryCurrentCapacity` (only 0-100) becomes the battery level with source
`usb` whenever no LE level is known. On the iPhone 15 it read 82 while the
LE link failed repeatedly (`ReadValue` failed, the LE bearer did not
connect) and the HFP indicator gave only the step "about 100 %". Not verified on
hardware: the daemon running these tools inside the shipped systemd unit
(`ProtectSystem=strict`, `PrivateDevices=true`, `RestrictAddressFamilies=AF_UNIX`;
usbmuxd's socket under `/run` and sysfs should stay reachable), the
`(USB)`/`(Network)` suffixes some `idevice_id` versions print, how a
phone that holds its charge at 80 % (optimized charging) reports the two
and how a device behaves that has no pair record yet: `ideviceinfo`
without `-s` runs libimobiledevice's lockdown handshake, which attempts to
pair, so such a device is expected to show "Trust This Computer?". That is
intended: on the user's own iPhone it is the one-time setup, and anyone
else who plugs a device in decides for themselves; accepting there never
makes BlueFerry report that device, because only the configured phone's
Bluetooth address matches. A set of devices that never matched is asked at
most twice per plug-in (on plugging in and after about a minute), so a
foreign device or a "Don't Trust" is not asked every minute; a Trust given
later needs a new plug-in. BlueFerry never pairs beyond what `ideviceinfo`
does when asked for a value. The matching and parsing are tested against
fakes only.

## Battery from a plugin

Not verified on hardware; the daemon side is tested against a fake bus
only. A plugin with the capability `battery` (plugin API 1.7, PLUGINS.md)
may know the iPhone's battery through a channel BlueFerry does not use
itself, for example lockdown over Wi-Fi (the same `com.apple.mobile.battery`
domain as over USB, reached through usbmuxd's network discovery). That is
the case this exists for: when the LE link fails as described above and
only the HFP step "about 100 %" is left, a plugin that reads the phone over
Wi-Fi has the exact level and the charging flag. BlueFerry reads only the
plugin's answer (`percent`, `charging`, `full`, `age_seconds`) and cannot
tell which device the plugin asked: unlike the USB path, there is no
Bluetooth address to compare, and the plugin API does not expose the
phone's address. The plugin is responsible for reading only the paired
iPhone.

## Call audio devices

With `bluez5.hfphsp-backend = "ofono"`, PipeWire does not show a running call
as a device but as two streams. Observed during a real call (iPhone,
PipeWire 1.6.9, WirePlumber 0.5.18, 2026-10-27), card
`bluez_card.78_A7_C7_A7_CD_02` in profile `audio-gateway`:

- `bluez_input.78_A7_C7_A7_CD_02.0`, media class `Stream/Output/Audio`,
  `api.bluez5.profile` `headset-audio-gateway`: the caller's voice.
  WirePlumber linked it to the default sink (the onboard speakers).
- `bluez_output.78_A7_C7_A7_CD_02.1`, media class `Stream/Input/Audio`:
  this computer's voice, linked from the default source (a USB headset
  microphone).
- The node IDs changed from one call to the next (95 → 103); the
  `node.name` (the MAC with `_`) stayed. Both streams exist only while the
  SCO link is up, a few seconds after answering or dialing.

Because they are streams, a call is moved like any application stream: write
`target.object` (the target's `object.serial`) for the stream's node ID into
the `default` metadata (`pw-metadata -n default <id> target.object <serial>
Spa:Id`), which WirePlumber's `linking/find-defined-target.lua` honours, and
delete the key for "same as system". The system defaults stay untouched.
WirePlumber's `node/state-stream.lua` (`node.stream.restore-target`, on by
default) remembers such a metadata target under a key built from the
stream's own properties and restores it on that phone's next call stream;
BlueFerry therefore checks the key on every call and deletes a restored
target when the choice is the system's, which also clears what WirePlumber
saved. Other streams use other keys and are not affected. The saved
target lands in `~/.local/state/wireplumber/stream-properties` under a key
such as `Output/Audio:node.name:bluez_input.<MAC>.0`; it can be removed by
hand while WirePlumber is stopped. When calls are switched off, BlueFerry
deletes the streams' targets once more if the streams still exist.

BlueFerry owns the call streams' target while a call runs: with "same as
system" it deletes any `target.object`, also one set by hand in a mixer
(pavucontrol, Helvum). Before each write it reads the stream's node again
(`pw-dump <id>`) and writes only if `object.serial` and `node.name` still
match, because PipeWire reuses node IDs.

The streams are matched by `api.bluez5.address` (or the MAC in the node
name) of the selected phone, not by profile name alone. The device lists
leave out only that phone's nodes; other Bluetooth headsets can be chosen. The device actually
used is the stream's link peer in `pw-dump`. Moving the streams with
BlueFerry's router has not been tested on hardware yet.

Muting this computer for a call writes `mute` into the `Props` of the
`bluez_output.<MAC>` stream (`pw-cli set-param <id> Props '{ mute: true }'`,
after the same `pw-dump <id>` check), so the microphone device and other
recording applications are not affected. `pw-dump` shows the state in the
stream's `info.params.Props` entry that has `mute`. WirePlumber's
`node.stream.restore-props` (on by default) saves a stream's mute like its
target, under the same kind of key, so a call that ended muted would start
muted; BlueFerry therefore unmutes the stream when a muted call ends (if it
still exists) and checks every new call stream once. Muting has not been
tested on hardware yet.

## Answering on the computer

Issue #230 asks that a call answered in BlueFerry plays on the computer,
while a call answered on the iPhone stays on the iPhone, as with any
Bluetooth headset. What is known, from sources and from the code path, and
what is not:

Established from the sources (oFono 2.18, PipeWire 1.6.9):

- BlueFerry's **Answer** (desktop popup, any client, `blueferry calls
  answer`) calls oFono's `VoiceCall.Answer`; oFono's HFP modem driver sends
  `ATA` (`drivers/hfpmodem/voicecall.c`, `hfp_answer`). Answering a waiting
  call uses `VoiceCallManager.HoldAndAnswer`, i.e. `AT+CHLD=2`. Both are the
  hands-free side accepting the call, the same as a headset button.
- BlueFerry cannot open the call audio link itself.
  `HandsfreeAudioCard.Connect` and `Acquire` answer
  `org.ofono.Error.NotAllowed` to every caller except the registered
  `HandsfreeAudioAgent` (`src/handsfree-audio.c`, `card_connect`). With
  `bluez5.hfphsp-backend = "ofono"` that agent is PipeWire. The codec
  connection request `AT+BCC` is only sent from that path
  (`plugins/hfp_hf_bluez5.c`, `hfp16_card_connect`), and oFono owns the
  RFCOMM channel, so no other AT command can be sent either.
- For the phone, PipeWire's oFono backend takes the SCO socket in
  `NewConnection`, i.e. after the phone opened the link
  (`spa/plugins/bluez5/backend-ofono.c`, `ofono_new_audio_connection`); the
  call streams then appear (see "Call audio devices"). Whether PipeWire
  would ever call `Acquire` on its own for this profile was not traced
  further; the streams were only observed while the SCO link was up.

From the specification, not verified with an iPhone: after the hands-free
side accepts an incoming call with `ATA`, HFP has the audio gateway set up
the audio connection if it is not already up (HFP 1.8, section 4.13,
"Answer an Incoming Call from the HF"). The report in #230 describes the
iOS side the same way: a call answered from the accessory plays there, one
answered on the iPhone stays on the iPhone. If iOS uses in-band ringing,
the SCO link already exists while the call rings, and answering on the
iPhone closes it.

BlueFerry keeps using `ATA` or `AT+CHLD=2` when answering here. The call
controller records whether BlueFerry requested the answer. After the first
8 seconds of an active call, a successful PipeWire check that finds no call
streams yields `audio.state` `phone`. This includes streams that disappear
later in the same call. It does not identify the current playback device.

Clients suggest choosing this computer under **Audio** on the iPhone.
The router continues checking and reports `ready` when streams appear.
It logs a warning if a call answered here never produced local streams,
and an informational message otherwise.

## Pairing diagnostics

Each pairing attempt records the resolved delivery mode, authentication
strategy, controller capability, phone/bearer observations, daemon transport
state, and an ordered monotonic timeline. Reports redact device addresses,
object paths, and user directories before they are retained or embedded in a
GitHub issue URL. The first `bluez_trace` entry contains a complete device
snapshot; later entries contain only recursive `changes` from the previous
entry, with JSON `null` removing a field. Unchanged snapshots are represented
by the ordered timeline instead of taking another trace entry. GitHub issue
prefill also omits the redundant root/child interface inventories and limits
the adapter UUID inventory to messaging/phonebook services, while the local
report retains them; if necessary, it drops the timeline only as a final
size-reduction step.

Native packages also bake a SHA-256 of their deterministic source snapshot.
The report's `blueferry_build` uses the same package-release plus short-SHA
format as the daemon's private `_build_id` status field, while
`blueferry_sha` retains the complete digest. Source checkouts fall back to the
Git commit SHA. These fields distinguish same-version local rebuilds without
changing the public D-Bus interface version.

## Maintenance rule

When behavior changes, record the phone model, iOS version, BlueZ version, and
controller, and distinguish a captured observation from an inference. Never
turn a real-device experiment into an automated test: the test suite must not
connect to a paired phone, read private device data, change pairing state, or
send a message.
