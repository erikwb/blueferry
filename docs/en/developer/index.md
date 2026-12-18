# Developer guide

BlueFerry is written in Python. One unprivileged per-user backend owns every
Bluetooth connection to the iPhone and all stored state. The GTK, Qt/Kirigami,
Quickshell, and terminal clients, as well as the CLI, are thin clients of a
private session D-Bus API.

```mermaid
flowchart LR
    subgraph clients["Clients"]
        gtk["GTK"]
        qt["Qt/Kirigami"]
        tui["Terminal (TUI)"]
        cli["CLI"]
        bridge["quickshell_bridge"]
    end
    qs["Quickshell"] -- "stdin" --> bridge
    daemon["Backend daemon<br>blueferry-backend"]
    bluez["BlueZ<br>(system D-Bus)"]
    obex["BlueZ OBEX<br>(session D-Bus)"]
    state["Private state<br>and notifications"]
    iphone(["iPhone"])
    clients -- "session D-Bus" --> daemon
    daemon --> bluez
    daemon --> obex
    daemon --> state
    bluez -- "ANCS over LE" --> iphone
    obex -- "MAP and PBAP over Classic" --> iphone
```

## Where to read next

| Page | Source of truth |
| --- | --- |
| [Architecture](architecture.md) | [ARCHITECTURE.md](https://github.com/erikwb/blueferry/blob/main/ARCHITECTURE.md): module map, process boundaries, privacy rules |
| [D-Bus API](dbus-api.md) | [`data/io.weirdware.BlueFerry.xml`](https://github.com/erikwb/blueferry/blob/main/data/io.weirdware.BlueFerry.xml) and `src/blueferry/protocol.py` |
| [Testing](testing.md) | [TESTING.md](https://github.com/erikwb/blueferry/blob/main/TESTING.md) |
| [Writing plugins](plugins.md) | [PLUGINS.md](https://github.com/erikwb/blueferry/blob/main/PLUGINS.md): the out-of-process plugin contract |
| Bluetooth behavior | [PROTOCOL.md](https://github.com/erikwb/blueferry/blob/main/PROTOCOL.md): empirical iPhone and BlueZ findings |
| Plugins | [PLUGINS.md](https://github.com/erikwb/blueferry/blob/main/PLUGINS.md): manifest, bus contract and capabilities (`ApiVersion`). A plugin with `battery` (1.7) feeds BlueFerry's own battery display and low-battery warning; BlueFerry cannot verify that its value is the paired iPhone's |

The documents in the repository root are authoritative. These pages give an
entry point and link to them rather than copying them.

## Related projects

Maintained by others, outside this repository.

- [bluedinghy](https://github.com/vbonduro/bluedinghy) by vbonduro: a Rust
  library that sends and receives messages through a running BlueFerry over
  its [D-Bus API](dbus-api.md), for building services and bots.

The [plugin API](plugins.md) provides no messaging methods. Plugins run
with your user permissions and can access session services separately,
including BlueFerry’s D-Bus API.

## Repository layout

| Path | Content |
| --- | --- |
| `src/blueferry/` | Backend, shared client layer, CLI, TUI, GTK (`ui/`), Qt (`qt/`) |
| `data/` | D-Bus interface XML, desktop files, AppStream metadata, Quickshell client |
| `systemd/` | User service and the Class-of-Device helper unit with its Polkit rule |
| `packaging/` | Arch, DEB, and RPM recipes |
| `tests/` | Hermetic test suite |
| `po/` | Translation inventory |
| `website/public/` | Static project website |
| `docs/` | These pages |
