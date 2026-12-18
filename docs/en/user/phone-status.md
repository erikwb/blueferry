# Phone battery, signal, and network

BlueFerry shows the iPhone's battery level while the phone is connected. The
battery comes over the Bluetooth LE link BlueFerry already holds for
notifications, so it needs neither the hands-free profile nor oFono. With the
optional [phone calls](calls.md) on, BlueFerry also shows the signal strength
and the network (operator) name, which only the hands-free link reports.

## What it does

```mermaid
flowchart LR
    P[iPhone] -- LE: Battery Service --> Z[BlueZ]
    P -- HFP indicators, calls on --> O[oFono modem]
    Z -- Battery Level --> B[BlueFerry daemon]
    O -- Strength, Name --> B
    B -- StatusChanged, no values --> C[Clients]
    C -- GetStatus --> B
```

- **Battery**: from the phone's standard GATT Battery Service (Battery Level
  characteristic). Where BlueZ's battery plugin already follows it (BlueZ's
  `Battery1` with the source "GATT Battery Service"), BlueFerry uses that
  value and leaves the characteristic to BlueZ; otherwise BlueFerry reads it
  once and follows its notifications itself. This is
  exact to 1 %. Without an LE value, the level read over USB fills in while
  the iPhone is plugged into this computer (opt-in, see
  [Charging over USB](#charging-over-usb-optional); also exact). Only then,
  with calls on, the hands-free value (20 % steps, shown as "about") is used.
- **Signal and network**: only with calls on, from oFono.
- In **Qt**, click the phone button in the header to see battery and signal.
  Hover over the indicator for the network name.
- **GTK**: battery, signal and network on the phone card above the tabs;
  hover for all values.
- **Terminal client, Quickshell header**: battery and signal are added to
  the connection line; the terminal client's **iPhone Overview** (command
  palette) also shows the network.
- **CLI**:

  ```bash
  blueferry phone-status            # Battery: 87 % (+ Signal/Network with calls on)
  blueferry phone-status --json
  blueferry phone-status --warn     # or --no-warn: the low-battery warning
  ```

- **Optional low-battery warning** (off by default): one desktop
  notification per discharge when the battery reaches the threshold. Turn it
  on with **Warn when the iPhone's battery runs low** in the Qt iPhone
  settings or `blueferry phone-status --warn`.

## Charging over USB (optional)

Over Bluetooth the iPhone does not say whether it is charging. While it is
plugged into **this computer with a data cable**, it does: with **Show
Charging over USB** on, every client adds "charging", "fully charged" or
"plugged in, not charging" (the iPhone holds a charge limit) next to the
battery (Qt, GTK and the tray with a charging battery icon; the
terminal client, Quickshell header and `blueferry phone-status` as words).

- Off by default. Turn it on in **Settings › Calls & Audio** (every client)
  or with `blueferry features on usb_charging_state`, then restart the
  service.
- It needs libimobiledevice's `ideviceinfo` and `idevice_id` (Arch:
  `libimobiledevice`; Debian, Ubuntu, Fedora: `libimobiledevice-utils`) and
  a running `usbmuxd`. Without them the switch's note and `blueferry doctor`
  say so, and the feature does nothing.
- While the feature is on, any iPhone or iPad plugged into this computer
  that does not trust it yet may show **Trust This Computer?**. On your own
  iPhone, tap **Trust** once: that is the one-time setup. Whoever else plugs
  a device in decides for themselves.
- Accepting on another device does not make BlueFerry show it: only the
  paired iPhone, recognised by its Bluetooth address, counts. Another iPhone
  or an iPad on the cable is never shown as yours; when in doubt, nothing is
  shown.
- While the feature is on, BlueFerry looks for Apple USB devices every
  5 seconds (a few small files in `/sys`) and runs the tools only while one
  is plugged in, about once a minute. Unplugging clears the state within
  seconds.
- A device that is not your iPhone, or whose owner tapped **Don't Trust**,
  is asked at most twice per plug-in (on plugging in and about a minute
  later), not every minute. If you tap **Trust** later than about a minute
  after plugging in, unplug and plug in again.
- The feature never pairs on its own beyond what libimobiledevice's
  `ideviceinfo` does when it is asked for a value.
- It says nothing while the iPhone charges anywhere else (a wall charger,
  MagSafe, another computer), nor over a charge-only cable.
- **Exact battery level over the cable**: the same answer carries the
  battery level in percent. When Bluetooth has no exact level (the LE link
  failed, or only the hands-free steps are there), every client shows this
  one instead, exact and without "about" (`phone_battery_source` `usb`). An
  exact LE level always wins. It disappears with the cable (on the next
  check, within seconds) and is read again about once a minute; a value
  that is not refreshed for three minutes is dropped.
- While the iPhone charges (or is full) on this computer's cable, the
  low-battery warning stays quiet.

## Battery from a plugin

A [plugin](plugins.md) with the capability `battery` may report the
iPhone's battery level and whether it charges, for example one that reads
your iPhone over Wi-Fi. Without such a plugin nothing changes.

- **Order**: an exact Bluetooth LE level comes first, then the level over
  USB, then the plugin's level, and only then the hands-free 20 % steps.
  The plugin's level is shown as exact, without "about"
  (`phone_battery_source` `plugin`). Its "charging" or "fully charged"
  shows when USB says nothing; a plugin can only add these words, never
  "plugged in, not charging".
- **Trust**: BlueFerry cannot check that the plugin reads your paired
  iPhone and not another device; that is up to the plugin. A plugin with
  this capability can change what the battery display and the low-battery
  warning say. `blueferry phone-status` names the plugin
  (`phone_battery_plugin` in `--json`) and `blueferry doctor` lists it.
- **Freshness**: a value counts for three minutes after the plugin read it,
  like the level over USB. It goes at once when the plugin stops or you
  disable it, and within 30 seconds when it is removed. With several such
  plugins, the enabled one whose ID sorts first is used.
- **Warning**: the plugin's level warns like an exact level, once per
  discharge cycle; not while the plugin says the iPhone charges or is full.

## Settings

The warning choice is saved in `settings.json`. In
`~/.config/blueferry/local.env` you can seed it and set the threshold:

```bash
BLUEFERRY_PHONE_BATTERY_NOTIFY=true         # initial value; a saved choice wins
BLUEFERRY_PHONE_BATTERY_LOW_PERCENT=20      # 0-80, default 20
```

## Limits

- Verified so far: an iPhone on iOS 27 exposes the Battery Service over LE
  (BlueZ 5.87 cached a Battery Level of 91 %). BlueFerry's reading path is
  tested against fakes only; please report if your phone shows nothing.
- The battery is shown only while the iPhone is connected (or, with
  Charging over USB, plugged into this computer).
- Over the hands-free link the battery moves in 20 % steps and the signal
  too. Bluetooth carries no charging state at all; BlueFerry can only show
  it while the iPhone is plugged into this computer (see
  [Charging over USB](#charging-over-usb-optional)).
- The operator name is what the phone reports over HFP (up to 16
  characters) and is empty while the phone has no network.
- The warning fires again only after the phone has charged at least 20 %
  above the threshold, and once more after a restart of BlueFerry if the
  phone is still low.
- Once the exact LE level was seen, the 20 % hands-free steps no longer
  trigger the warning while the phone stays connected, so a battery at 23 %
  never warns as "20 %" when the LE level briefly drops out. The level read
  over USB does not count here: after unplugging, the hands-free steps warn
  as before (once per discharge, so plugging in and out does not repeat it).
- Changes reach the clients at most every 10 seconds.

## Privacy

- The values are only returned by the authenticated `GetStatus` method.
  Clients are told about changes with the argument-free `StatusChanged`
  signal; no value is ever broadcast.
- With calls on, oFono asks the phone for its own number when the battery is
  first read. BlueFerry discards that number and never stores, logs, or
  returns it.
- Logs never contain the levels or the operator name.
- Charging over USB: the clients get only the state and two yes/no values
  (`phone_usb_charging`, `phone_battery_charging`, `phone_battery_full`),
  plus the level as `phone_battery_level` while it is the fallback.
- Battery from a plugin: the status carries the plugin's level, its
  charging words and the plugin's name (`phone_battery_plugin`), nothing
  else.
  The iPhone's serial (UDID), addresses and name, which the tools print, are
  never stored, logged or passed on.
