# Troubleshooting

Start with the iPhone page in the client. It reports Messages, Contacts, and
iPhone Notifications separately. Messages and contacts can work even when the
optional notification connection doesn't.

For prerequisite checks and logs:

```bash
blueferry doctor
journalctl --user -u blueferry -f
```

## Messages work, but names are missing

Use **Sync Contacts** in the client or run `blueferry contacts-sync`. Make sure
**Sync Contacts** (German: **Kontakte synchronisieren**) is on in the iPhone's
Bluetooth settings for the computer.

If a local number such as Australian `0412345678` does not match a reply
from `+61412345678`, check the numbering region. BlueFerry uses the territory
in `LC_ALL`, then `LC_TELEPHONE`, then `LANG`. To override it, add
`BLUEFERRY_PHONE_REGION=AU` (a two-letter country code) to
`~/.config/blueferry/local.env`, then run `systemctl --user restart blueferry`.
With no recognized region, BlueFerry does not guess a country for local numbers.

If contact selections lost their `+` prefix in an earlier version, run
`blueferry contacts-sync` after upgrading. The cache needs a fresh copy from
the iPhone to recover the original international prefixes.

## The switches don't appear on the iPhone

The **Show Message Notifications** and **Sync Contacts** switches can take a
few minutes to appear. Reopen the computer's **ⓘ** page a few times, and check
both entries if the phone lists the computer twice. In testing they appeared
only while BlueFerry's Bluetooth LE advertisement was active, so the adapter
needs working LE (see [Bluetooth LE is switched off](#bluetooth-le-is-switched-off-on-the-adapter)).

## Messages show "connection refused"

The iPhone serves only one message (MAP) connection at a time. Another
computer paired with the same phone may hold it. Disconnect that computer, or
turn off its Bluetooth. A stale or incomplete pairing can look similar; in
that case [start over cleanly](pairing.md#start-over-cleanly).

## Sending works, but incoming messages never arrive

The iPhone needs a local **Message Notification Server (MNS)** service on the
computer to deliver incoming MAP messages. Sending and contact sync can work
even when that service is missing. With BlueFerry connected, run
`blueferry doctor`: it checks for MNS UUID
`00001133-0000-1000-8000-00805f9b34fb` on the configured adapter. A present UUID
confirms local registration. When BlueZ makes its local service database
available, the same command checks the MNS record and reports the RFCOMM
channel and MAP version. An unavailable database is normal on many systems.
You can leave the Bluetooth configuration alone. In BlueFerry's connection
health view, **Waiting for incoming messages** means the phone has yet to
open its return connection.

If MNS is missing while obexd is running, inspect its logs and launch options.
On systemd:

```bash
journalctl --user -u obex.service -b
systemctl --user cat obex.service
```

One confirmed cause is a BlueZ initialization bug in obexd builds that use
Evolution's address-book backend, reported on Debian 13 with BlueZ 5.82 in
[BlueFerry #280](https://github.com/erikwb/blueferry/issues/280) and described in
[BlueZ #2315](https://github.com/bluez/bluez/issues/2315). obexd can finish
starting without registering any of its server profiles. The logs may include
`Unable to acquire registry` and a missing `evolution-source-registry.service`.
Missing MNS alone does not establish this cause; disabled plugins or a service
still starting can also explain it.

For that initialization bug, the reporter confirmed this workaround:

1. Run `systemctl --user edit obex.service` and add the following override.
   Use the obexd executable path shown by `systemctl --user cat obex.service`,
   and preserve any existing arguments. This example uses Debian's path:

   ```ini
   [Service]
   ExecStart=
   ExecStart=/usr/libexec/bluetooth/obexd -P irmc,pbap
   ```

2. Run `systemctl --user daemon-reload`, then
   `systemctl --user restart obex.service`. This interrupts current OBEX
   transfers and message/contact sessions. Let BlueFerry reconnect and run
   `blueferry doctor` again, then check with an incoming test message.

`-P irmc,pbap` disables the computer's IrMC and phonebook **server** plugins;
BlueFerry's phonebook **client**, which reads contacts from the iPhone, remains
available. Other apps that serve the computer's address book over Bluetooth
may need those server plugins. If obexd already has `-P` or `--noplugin`, add
`irmc,pbap` to that existing list instead of adding a second option. On systems
without systemd, apply the same option to the session's existing obexd launcher.
To undo it, remove the override you added and reload/restart obex.service.

## Long messages fail to send

On BlueZ versions before 5.84 (including BlueZ 5.72 on Ubuntu 24.04 and Linux
Mint 22), `obexd` swaps the L2CAP input and output MTUs when setting up a
client session (fixed upstream in BlueZ 5.84, commit `99abc8a9e1`). Against an
iPhone's 672-byte L2CAP output MTU, `obexd` tries to send larger outgoing
messages in a single unfragmented packet instead of splitting them. Once the
bMessage and OBEX headers exceed 672 bytes (around 290 UTF-8 bytes of message
text, depending on recipient length), the transfer fails with `Message too
long`.

In older BlueZ `gobex` builds, a failed write also leaves a dangling pending
request inside `obexd`, which blocks subsequent sends on that session and can
crash `obexd` (`g_obex_unref`) when the session closes. BlueFerry releases the
failed MAP session owner and reconnects automatically so shorter messages keep
working, but sending messages past the 672-byte packet limit requires upgrading
BlueZ to **5.84 or newer**. Run `blueferry doctor` to check whether the
installed BlueZ version is affected.

## Messages and contacts work, but iPhone notifications never connect

Keep the iPhone unlocked in **Settings → Bluetooth** and tap **Allow**
when prompted. If you declined, tap **ⓘ** next to the computer and enable
**Share System Notifications**. BlueFerry retries automatically. If there
are two entries for the computer, check both.

On BlueZ before 5.84 (such as Debian 13's BlueZ 5.82 or Ubuntu 24.04's BlueZ
5.72), BlueZ has no per-bearer LE interface, so BlueFerry cannot dial or
reset LE itself and waits for the iPhone to connect to its advertisement.
Turning Bluetooth off and on in the iPhone's Control Center can bring ANCS
back after the phone leaves range. Some BlueZ 5.72 setups have not opened LE
through this path; BlueZ 5.86 or newer is needed for full LE supervision.

If the Bluetooth LE link repeatedly drops, run `blueferry doctor`. The LE
pairing for notifications can become stale while Bluetooth Classic still
works, especially if you removed the pairing only on the computer. Look for
these signs before resetting the pairing.

- Messages and contacts work normally.
- iPhone Notifications never become connected.
- The LE link connects and drops every few seconds. `btmon` shows LE
  encryption failing with the stored key, followed by a disconnect.

Neither BlueZ nor BlueFerry can repair the key. Reset both sides and pair
again:

1. On the iPhone: **Settings → Bluetooth → ⓘ** next to the computer →
   **Forget This Device** (German: **Dieses Gerät ignorieren**). Remove every
   entry with the computer's name.
2. On Linux: `bluetoothctl remove <iPhone address>`.
3. [Pair again](pairing.md).

## Bluetooth LE is switched off on the adapter

Some systems run a dual-mode adapter with LE switched off. Pairing then
completes over Bluetooth Classic, but the LE advertisement can't start, so the
iPhone switches don't appear and notifications can't connect.

Compare what the adapter supports with what is currently enabled:

```bash
sudo btmgmt info
```

If `le` appears under **supported settings** but not under
**current settings**, LE is off. The usual cause is this line in
`/etc/bluetooth/main.conf`:

```ini
[General]
ControllerMode = bredr
```

Set `ControllerMode = dual` (or remove the line) and restart Bluetooth:

```bash
sudo systemctl restart bluetooth   # OpenRC: sudo rc-service bluetooth restart
```

`sudo btmgmt le on` alone doesn't help here. With `ControllerMode = bredr`,
BlueZ doesn't offer LE advertising for the adapter until it restarts in dual
mode. If `ControllerMode` isn't `bredr`, restarting Bluetooth switches LE back
on by itself.

Then pair again. The pairing wizard and the KDE client can check again
without starting over.

## bluetoothd hangs and can't be restarted

Rarely, `bluetoothd` gets stuck inside the kernel. Bluetooth stops responding,
`bluetoothctl` hangs, and restarting the Bluetooth service doesn't finish.
Check the process state:

```bash
ps -o pid,stat,cmd -C bluetoothd
```

A `D` in the `STAT` column means the process is waiting uninterruptibly in the
kernel. It can't be killed, so **only a reboot helps**. This is a kernel bug,
not a BlueFerry or BlueZ problem. Please report it to the
[linux-bluetooth mailing list](https://subspace.kernel.org/vger.kernel.org.html)
(`linux-bluetooth@vger.kernel.org`) with your kernel version, adapter model,
and the output of `dmesg` and `sudo cat /proc/<pid>/stack` captured before you
reboot.

BlueFerry notices such a hang by itself, pauses its own Bluetooth work and
says so in every client; see [Reconnect and self-healing](reconnect.md).

## Notifications stopped after working before

If iPhone notifications previously worked with the same phone and adapter but
stay unavailable for five minutes, BlueFerry may power-cycle the adapter once.
It first tries an LE-only reset. It skips this while another Bluetooth device
is paired or connected to the adapter, during discovery, or during a transfer,
and it waits at least an hour between attempts. The decisions are logged in
the backend journal. Details are in the
[README](https://github.com/erikwb/blueferry#troubleshooting).

## Notifications and the exact battery level are gone, but calls and messages work

Notifications and the exact battery level need the Bluetooth LE link; calls,
messages and contacts use the classic link. Sometimes bluetoothd keeps
aborting the LE connection (the backend log shows `could not connect iPhone LE
bearer: org.bluez.Error.Failed: le-connection-abort-by-local`) while the
classic link stays up, and restarting BlueFerry does not help.

Disconnecting the iPhone once clears it:

```sh
bluetoothctl disconnect <iPhone address>
```

Switching Bluetooth off and on again on the iPhone works too. BlueFerry
reconnects the phone and the LE link follows within seconds.

BlueFerry now does the disconnect by itself: once an LE connection has failed
at least twice over ten minutes while the classic link stayed up, it
reconnects the phone once, but never during a call, a transfer, while a
message is being sent or while Bluetooth tethering carries your internet
connection. If that does not help, it waits 30 minutes before the
next try, then an hour, then at most every two hours. Turning off
**Reset a Stuck iPhone Connection Automatically** in the settings, or
`blueferry reconnect --no-auto-reset`, turns this off as well.

## Saved history can't be opened after a restart

Encrypted history needs the BlueFerry storage key from the desktop wallet.
If the client says the key "is no longer in the desktop keyring", "a
different BlueFerry key" is there, or that local history "could not be
authenticated", BlueFerry keeps the saved data untouched and stops using it.
Live messages still arrive.

1. Open the wallet that holds the key (KDE Wallet Manager or GNOME Passwords
   and Keys) and look for **BlueFerry local storage key**. If it is in a
   wallet other than the default one, open that wallet, then run
   `blueferry storage-unlock` (or choose **Unlock Local Data** in the Qt
   client).
2. If the key is gone, the saved data can't be recovered. Choose **Reset
   Local Storage** in the client's local data settings, or run:

   ```bash
   blueferry storage-reset
   ```

   This erases local history, cached contacts, call history, and saved
   conversation preferences, replaces the key, and starts over. Contacts are
   fetched from the iPhone again. Nothing on the iPhone is deleted.

To keep this from happening again, make sure the default wallet is a
persistent one that opens when you log in.

## Group messages look like direct messages

BlueFerry files a message under its group only when it also receives the
iPhone's notification for it. Turn on **Share System Notifications** (German:
**Systemmitteilungen teilen**) on the iPhone and check that iPhone
Notifications show as connected.

## Report a problem

When pairing fails, BlueFerry saves a scrubbed report. It contains the package
build, pairing mode, controller details, and a setup timeline. Bluetooth
addresses and home-directory paths are removed, but check it before posting.

```bash
blueferry pairing-issue            # opens a prefilled GitHub issue
blueferry pairing-issue --no-open  # prints the URL instead
```

Please add your iPhone model and iOS version to the
[issue](https://github.com/erikwb/blueferry/issues).
