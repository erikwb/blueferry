# Entwicklung

BlueFerry ist in Python geschrieben. Ein unprivilegiertes Backend pro
Benutzer besitzt jede Bluetooth-Verbindung zum iPhone und alle gespeicherten
Daten. Die Clients für GTK, Qt/Kirigami, Quickshell und das Terminal sowie die
CLI sind schlanke Clients einer privaten D-Bus-API auf dem Session-Bus.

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
    daemon["Backend-Daemon<br>blueferry-backend"]
    bluez["BlueZ<br>(System-D-Bus)"]
    obex["BlueZ OBEX<br>(Session-D-Bus)"]
    state["Private Daten<br>und Mitteilungen"]
    iphone(["iPhone"])
    clients -- "Session-D-Bus" --> daemon
    daemon --> bluez
    daemon --> obex
    daemon --> state
    bluez -- "ANCS über LE" --> iphone
    obex -- "MAP und PBAP über Classic" --> iphone
```

## Weiterlesen

Die Entwicklerdokumentation ist auf Englisch. Auf Deutsch gibt es diesen
Überblick und eine Zusammenfassung der [Architektur](architecture.md).

| Seite | Maßgebliche Quelle |
| --- | --- |
| [Architektur](architecture.md) | [ARCHITECTURE.md](https://github.com/erikwb/blueferry/blob/main/ARCHITECTURE.md): Modulübersicht, Prozessgrenzen, Datenschutzregeln |
| [D-Bus API](../../en/developer/dbus-api.md) (Englisch) | [`data/io.weirdware.BlueFerry.xml`](https://github.com/erikwb/blueferry/blob/main/data/io.weirdware.BlueFerry.xml) und `src/blueferry/protocol.py` |
| [Testing](../../en/developer/testing.md) (Englisch) | [TESTING.md](https://github.com/erikwb/blueferry/blob/main/TESTING.md) |
| [Plugins schreiben](../../en/developer/plugins.md) (Englisch) | [PLUGINS.md](https://github.com/erikwb/blueferry/blob/main/PLUGINS.md): der Plugin-Vertrag (eigene Prozesse) |
| Bluetooth-Verhalten | [PROTOCOL.md](https://github.com/erikwb/blueferry/blob/main/PROTOCOL.md): beobachtetes Verhalten von iPhone und BlueZ |
| Plugins | [PLUGINS.md](https://github.com/erikwb/blueferry/blob/main/PLUGINS.md) (Englisch): Manifest, Bus-Vertrag und Fähigkeiten (`ApiVersion`). Ein Plugin mit `battery` (1.7) speist BlueFerrys eigene Akkuanzeige und die Warnung bei niedrigem Akku; BlueFerry kann nicht prüfen, ob sein Wert vom gekoppelten iPhone stammt |

Die Dokumente im Wurzelverzeichnis des Repositorys sind maßgeblich. Diese
Seiten bieten einen Einstieg und verlinken darauf, statt sie zu kopieren.
Issues, Pull Requests und Commit-Nachrichten bitte auf Englisch.

## Verwandte Projekte

Von anderen gepflegt, außerhalb dieses Repositorys.

- [bluedinghy](https://github.com/vbonduro/bluedinghy) von vbonduro: eine
  Rust-Bibliothek, die über die D-Bus-API eines laufenden BlueFerry
  Nachrichten sendet und empfängt, für eigene Dienste und Bots.

Die Plugin-API bietet keine Methoden für Nachrichten. Plugins laufen mit
deinen Benutzerrechten und können unabhängig davon auf Sitzungsdienste
zugreifen, darunter die D-Bus-API von BlueFerry.

## Aufbau des Repositorys

| Pfad | Inhalt |
| --- | --- |
| `src/blueferry/` | Backend, gemeinsame Client-Schicht, CLI, TUI, GTK (`ui/`), Qt (`qt/`) |
| `data/` | D-Bus-Schnittstellen-XML, Desktop-Dateien, AppStream-Metadaten, Quickshell-Client |
| `systemd/` | User-Service und die Hilfs-Unit für die Class of Device mit ihrer Polkit-Regel |
| `packaging/` | Rezepte für Arch, DEB und RPM |
| `tests/` | Hermetische Testsuite |
| `po/` | Übersetzungsinventar |
| `website/public/` | Statische Projekt-Website |
| `docs/` | Diese Seiten |
