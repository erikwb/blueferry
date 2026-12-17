# Plugins and companion tools

BlueFerry stays a messaging bridge. Everything else runs as a **plugin**,
a separate process on your session bus, or is a **companion tool**, a
program BlueFerry only starts for you. None of it runs inside the
background service, and nothing is installed by default.

## Companion tools

The **Tools** section of the phone card (in the GTK client under
**Plugins & Tools**) and `blueferry tools`
start three programs BlueFerry does not ship. Each is greyed out, with what
to install, until its tool is there.

| Entry | Needs | What it does |
| --- | --- | --- |
| Mirror iPhone screen | [UxPlay](https://github.com/FDH2/UxPlay) | Starts an AirPlay receiver; on the iPhone open Control Center › Screen Mirroring and pick this computer. The same entry stops it. A `uxplay.desktop` entry with your own options is used when present. |
| Send a file (LocalSend) | LocalSend (Flathub or `localsend`) | Opens LocalSend. Hidden while the LocalSend plugin is enabled. |
| iPhone photos (USB) | `ifuse`, libimobiledevice, a USB cable | Mounts the camera roll in a private folder and opens it; **Eject** unmounts it. If the iPhone asks, confirm "Trust This Computer". |

If a plugin replaces UxPlay, you can still stop a receiver BlueFerry already
started. **Stop mirroring** stays visible until it exits; new starts are
blocked while the replacement is enabled.

```bash
blueferry tools            # which tools are ready
blueferry tools mirror
blueferry tools photos
blueferry tools eject
```

## Finding plugins

The store in **Settings › Plugins** and these two commands read a curated
list, the [plugin index](https://github.com/joshii-h/blueferry-plugins-index):

```bash
blueferry plugins available
blueferry plugins search photos
```

The index is a community repository, not part of BlueFerry. At the time of
writing it lists:

| Plugin | What it adds |
| --- | --- |
| [Immich photos](https://github.com/joshii-h/blueferry-plugin-immich) | Recent photos and videos from your own Immich server in the Photos tab |
| [iOS Shortcuts bridge](https://github.com/joshii-h/blueferry-plugin-shortcuts) | Clipboard, links and battery from the iPhone through iOS Shortcuts, set up with a QR code |
| [Calendar](https://github.com/joshii-h/blueferry-plugin-calendar) | Your CalDAV agenda or iCal links on the phone card |
| [WebDAV files](https://github.com/joshii-h/blueferry-plugin-webdav) | Send files to WebDAV or Nextcloud and list uploads |
| [LocalSend](https://github.com/joshii-h/blueferry-plugin-localsend) | Send and receive files and texts with LocalSend devices, without the LocalSend app |
| [AirPods](https://github.com/joshii-h/blueferry-plugin-airpods) | Battery of your AirPods and Beats (left, right, case), read passively from what they broadcast |
| [Apple Watch](https://github.com/joshii-h/blueferry-plugin-watch) | Battery of an Apple Watch paired with this computer (needs oFono) |

The index itself is the current list. To have your own plugin listed, open a
pull request there; plugins by other authors are welcome. You can also add
another index with `blueferry plugins index add URL`.

## Installing a plugin

Open **Settings › Plugins** in the GTK or KDE client. The store lists curated
plugins; **Install** shows the source, the version, the features it provides
(its capabilities) and the command it runs (the manifest's `Exec`), and
asks first. You can also paste any https Git URL. From a terminal:

```bash
blueferry plugins available
blueferry plugins install https://github.com/joshii-h/blueferry-plugin-immich
blueferry plugins list
```

Each plugin gets its own Python environment under
`~/.local/share/blueferry/plugins`; its dependencies come from the network.
Plugins, their dependencies, and their installation code run with your user
permissions. They are not sandboxed: capabilities describe features and do
not restrict access to your files, network, or session services. Only install
plugins and updates from sources you trust. Nothing asks for root.
**Update**, **Remove** and the switch next to a plugin (or
`blueferry plugins update`, `remove`, `disable`) stop a running plugin process
BlueFerry installed.
Disabling also stops BlueFerry from calling the plugin at once.

In the terminal client (`o`, tab **Plugins**) the keys act on the
highlighted installed plugin: Space turns it on or off, Enter opens its
settings, `u` checks for an update, Delete removes it after a question and
`g` shows its log right in the terminal. Enter on a plugin of the list
installs or updates it; the install question shows the same details as the
graphical clients.

## Setting a plugin up

**Settings** next to a plugin opens a form made from what the plugin asks
for: fields with examples and "More information" links (some plugins name
them, e.g. "Which port?"), **Test connection**, and for some services a
browser sign-in. Some plugins add their own buttons above the fields, such
as **Set up iPhone**; they use the saved settings, so save your changes
first. Save only becomes available once the required fields are valid.
Passwords and keys are never shown again, only typed anew. BlueFerry stores
no plugin secrets: they go into the plugin, which keeps them itself (the
published plugins use the desktop keyring).

```bash
blueferry plugins config immich --set url=https://photos.example.org --secret api_key --test
blueferry plugins config ID                  # settings and own buttons
blueferry plugins config ID --action ACTION  # press one of them
```

## What plugins add

- **From Plugins** on the phone card: for example the next calendar entry
  or a running transfer, with buttons. A plugin that fails shows a dimmed
  line. Plugins appear alphabetically by name, here and in every other
  plugin list.
- **Levels at a glance**: plugins for accessories such as AirPods or a
  watch can mark an item's level ("100 %"). Its icon and level then also
  sit next to the iPhone's battery in the phone card, so you see them
  while **Plugins & Tools** is folded (GTK) or without scrolling down (Qt);
  hover for the full line. At most two per plugin and four in all, in the
  order of the cards; they update when the plugin's card does and go away
  when you disable the plugin.
- **Send to…** at the end of that section: hands files to a plugin target
  such as "iPhone (LocalSend)"; some card items take files directly (drop
  them on the item).
- **In the terminal client** the iPhone overview (command palette: **iPhone
  Overview**) has the same **From Plugins** section: Enter runs the
  highlighted button. **Send to…** asks for a target and file paths
  (→ completes a path); a card button that takes files asks only for the
  paths. Files cannot be dropped on a terminal. The levels at a glance
  form one line under the iPhone's battery and signal there.
- **In the Quickshell panel** the same **From Plugins** section sits under
  the now-playing strip, with every button except those that send files;
  the levels at a glance follow the iPhone's battery in the header as one
  line ("AirPods Pro 100 % · Watch 100 %").
- **Card items and Send to** on the command line: `blueferry cards` and
  `blueferry send`.
- **Popups** that follow your notification settings.
- **The iPhone's battery** (capability `battery`): a plugin that reads your
  iPhone another way, for example over Wi-Fi, can report its battery level
  and whether it charges. BlueFerry shows that level, exact (without
  "about"), only when Bluetooth LE has no exact level and the iPhone is not
  on this computer's USB cable, instead of the hands-free 20 % steps; its
  "charging" or "fully charged" shows when USB says nothing. The
  low-battery warning uses it too. This means you trust the plugin with
  your battery display and warning: BlueFerry cannot check that the value
  really comes from your paired iPhone. `blueferry phone-status` and
  `blueferry doctor` name the plugin while its value is shown. Without such
  a plugin nothing changes; with several, the one whose ID sorts first is
  used. Disabling the plugin removes its value at once (at the latest after
  30 seconds), and a value is never older than three minutes.
- **Photos**: a plugin with photos, such as the Immich plugin, lists the
  newest ones and fills the **Photos** tab. Immich sends thumbnails as WebP.
  The GTK client decodes them with GdkPixbuf, which needs a WebP loader;
  without one the tab shows a banner naming it instead of thumbnails. The
  KDE client needs Qt's image format plugins instead. The native packages
  pull these in; on other systems install them yourself:

  | System | GTK client | KDE client |
  | --- | --- | --- |
  | Arch Linux | `webp-pixbuf-loader` | `qt6-imageformats` |
  | Debian, Ubuntu | `webp-pixbuf-loader` | `qt6-image-formats-plugins` |
  | Fedora | built in (gdk-pixbuf2 uses glycin) | `qt6-qtimageformats` |
  | Gentoo | `gui-libs/gdk-pixbuf-loader-webp` | `dev-qt/qtimageformats:6` |

  Restart the client after installing the loader.

  The terminal client shows no thumbnails: **Photos** in its command
  palette lists the newest items by date and type; Enter downloads the
  original and opens it in your image viewer, `c` copies its path.

```bash
blueferry cards
blueferry send photo.jpg --to localsend
blueferry photos recent
```

### Dropping files on the window

Drag files from the file manager anywhere onto the KDE or GTK main window:
**Drop to send to iPhone** appears, and when you let go BlueFerry hands the
files to a **Send to…** target:

- One target, for example "iPhone (LocalSend)": the files go there at once.
  A short notice says so, and the plugin's card shows the transfer.
- Several targets: BlueFerry asks which one. The target you picked last is
  preselected until you close BlueFerry.
- No target: BlueFerry explains that a plugin with **Send to** (the `share`
  capability, for example LocalSend) is needed, with a button that opens
  **Settings › Plugins**.

Only files on this computer are sent, 1 to 64 at a time. Folders, links from
a browser and files on other computers (for example `sftp://`) are skipped
with a note. A card item that takes files still gets the files dropped on it.

| | Qt | GTK | TUI | Quickshell | CLI |
|---|---|---|---|---|---|
| Drop files on the window | ✓ | ✓ | — a terminal gets no file drops | — the panel has no drop zone and does not manage plugins | `blueferry send FILE… [--to PLUGIN]` |

## Logs and privacy

Plugins write `~/.local/state/blueferry/plugins/<id>.log` (only you can read
it, secrets masked); **Show Log** (`g` in the terminal client) or
`blueferry plugins log ID` opens it.
BlueFerry shows plugin text as plain text and only lets a plugin open web
links or files in its own cache. A plugin's popups follow your notification
settings: none with **None**, only the plugin's name while notification
content is hidden. Their text never travels on a D-Bus signal other programs
could read: BlueFerry fetches it from the plugin it checked.

Writing a plugin: see [PLUGINS.md](https://github.com/erikwb/blueferry/blob/main/PLUGINS.md).
