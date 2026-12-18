# Plugins und Begleitprogramme

BlueFerry bleibt eine Brücke für Nachrichten. Alles andere läuft als
**Plugin**, ein eigener Prozess auf deinem Sitzungsbus, oder ist ein
**Begleitprogramm**, das BlueFerry nur für dich startet. Nichts davon
läuft im Hintergrunddienst, und nichts ist ab Werk installiert.

## Begleitprogramme

Der Abschnitt **Tools** der Telefonkarte (im GTK-Client unter
**Plugins & Tools**) und `blueferry tools`
starten drei Programme, die BlueFerry nicht mitbringt. Jeder Eintrag bleibt
ausgegraut, mit dem Hinweis, was zu installieren ist, bis das Programm da
ist.

| Eintrag | Braucht | Was er tut |
| --- | --- | --- |
| Mirror iPhone screen | [UxPlay](https://github.com/FDH2/UxPlay) | Startet einen AirPlay-Empfänger; am iPhone Kontrollzentrum › Bildschirmsynchronisierung öffnen und diesen Computer wählen. Derselbe Eintrag beendet ihn. Ein `uxplay.desktop`-Eintrag mit eigenen Optionen wird bevorzugt. |
| Send a file (LocalSend) | LocalSend (Flathub oder `localsend`) | Öffnet LocalSend. Ausgeblendet, solange das LocalSend-Plugin aktiv ist. |
| iPhone photos (USB) | `ifuse`, libimobiledevice, ein USB-Kabel | Bindet die Aufnahmen in einem privaten Ordner ein und öffnet ihn; **Eject** hängt sie wieder aus. Fragt das iPhone, „Diesem Computer vertrauen“ bestätigen. |

Ersetzt ein Plugin UxPlay, kannst du einen von BlueFerry bereits gestarteten
Empfänger weiterhin beenden. **Stop mirroring** bleibt sichtbar, bis er
beendet ist; solange das Plugin aktiviert ist, sind neue Starts gesperrt.

```bash
blueferry tools            # welche Programme bereit sind
blueferry tools mirror
blueferry tools photos
blueferry tools eject
```

## Plugins finden

Der Store unter **Settings › Plugins** und diese beiden Befehle lesen eine
gepflegte Liste, den [Plugin-Index](https://github.com/joshii-h/blueferry-plugins-index):

```bash
blueferry plugins available
blueferry plugins search photos
```

Der Index ist ein Community-Repository und kein Teil von BlueFerry. Zum
Zeitpunkt des Schreibens führt er:

| Plugin | Was es hinzufügt |
| --- | --- |
| [Immich photos](https://github.com/joshii-h/blueferry-plugin-immich) | Neue Fotos und Videos vom eigenen Immich-Server im Reiter Photos |
| [iOS Shortcuts bridge](https://github.com/joshii-h/blueferry-plugin-shortcuts) | Zwischenablage, Links und Akku vom iPhone über iOS-Kurzbefehle, Einrichtung per QR-Code |
| [Calendar](https://github.com/joshii-h/blueferry-plugin-calendar) | CalDAV-Termine oder iCal-Links auf der Telefonkarte |
| [WebDAV files](https://github.com/joshii-h/blueferry-plugin-webdav) | Dateien an WebDAV oder Nextcloud senden und Uploads auflisten |
| [LocalSend](https://github.com/joshii-h/blueferry-plugin-localsend) | Dateien und Texte mit LocalSend-Geräten austauschen, ohne die LocalSend-App |
| [AirPods](https://github.com/joshii-h/blueferry-plugin-airpods) | Akku der eigenen AirPods und Beats (links, rechts, Case), passiv aus deren Funksignalen gelesen |
| [Apple Watch](https://github.com/joshii-h/blueferry-plugin-watch) | Akku einer mit diesem Computer gekoppelten Apple Watch (braucht oFono) |

Die aktuelle Liste ist der Index selbst. Wer ein eigenes Plugin aufnehmen
lassen möchte, öffnet dort einen Pull Request; Plugins anderer Autoren sind
willkommen. Ein weiterer Index lässt sich mit
`blueferry plugins index add URL` hinzufügen.

## Ein Plugin installieren

Im GTK- oder KDE-Client **Settings › Plugins** öffnen. Der Store listet ausgewählte
Plugins; **Install** zeigt Quelle, Version, welche Funktionen das Plugin anbietet
(seine Fähigkeiten), und den Befehl, den es ausführt (`Exec` aus seinem Manifest),
und fragt vorher nach. Man kann auch jede https-Git-URL einfügen. Im
Terminal:

```bash
blueferry plugins available
blueferry plugins install https://github.com/joshii-h/blueferry-plugin-immich
blueferry plugins list
```

Jedes Plugin bekommt eine eigene Python-Umgebung unter
`~/.local/share/blueferry/plugins`; seine Abhängigkeiten kommen aus dem
Netz. Plugins, ihre Abhängigkeiten und ihr Installationscode laufen mit
deinen Benutzerrechten. Sie sind nicht in einer Sandbox: Fähigkeiten
beschreiben Funktionen und beschränken den Zugriff auf deine Dateien, das
Netzwerk oder Sitzungsdienste nicht. Installiere Plugins und Updates nur
aus Quellen, denen du vertraust. Nichts fragt nach root.
**Update**, **Remove** und der Schalter neben einem Plugin (oder
`blueferry plugins update`, `remove`, `disable`) beenden einen laufenden
Plugin-Prozess, den BlueFerry
installiert hat. Deaktivieren sorgt außerdem dafür, dass BlueFerry das
Plugin sofort nicht mehr aufruft.

Im Terminal-Client (`o`, Reiter **Plugins**) wirken die Tasten auf das
markierte installierte Plugin: Leertaste schaltet es ein oder aus, Enter
öffnet seine Einstellungen, `u` sucht ein Update, Entf entfernt es nach
einer Rückfrage und `g` zeigt sein Protokoll direkt im Terminal. Enter auf
einem Plugin der Liste installiert oder aktualisiert es; die Rückfrage
zeigt dieselben Angaben wie in den grafischen Clients.

## Ein Plugin einrichten

**Settings** neben einem Plugin öffnet ein Formular aus dem, was das Plugin
braucht: Felder mit Beispielen und „More information“-Links (manche Plugins
benennen sie selbst, etwa „Which port?“), **Test connection** und bei
manchen Diensten eine Anmeldung im Browser. Manche Plugins setzen eigene
Knöpfe über die Felder, etwa **Set up iPhone**; sie arbeiten mit den
gespeicherten Einstellungen, also Änderungen vorher speichern. Speichern
geht erst, wenn die Pflichtfelder gültig sind. Passwörter und Schlüssel
werden nie wieder angezeigt, nur neu eingegeben. BlueFerry speichert keine
Geheimnisse von Plugins: sie gehen ins Plugin, das sie selbst aufbewahrt
(die veröffentlichten Plugins nutzen den Schlüsselbund des Desktops).

```bash
blueferry plugins config immich --set url=https://photos.example.org --secret api_key --test
blueferry plugins config ID                  # Einstellungen, eigene Knöpfe
blueferry plugins config ID --action ACTION  # einen davon drücken
```

## Was Plugins hinzufügen

- **From Plugins** auf der Telefonkarte: zum Beispiel der nächste
  Kalendereintrag oder eine laufende Übertragung, mit Knöpfen. Ein Plugin,
  das versagt, erscheint als ausgegraute Zeile. Plugins stehen hier und in
  jeder anderen Plugin-Liste alphabetisch nach Namen.
- **Stände auf einen Blick**: Plugins für Zubehör wie AirPods oder eine
  Uhr können den Stand eines Eintrags markieren („100 %“). Dessen Symbol
  und Stand stehen dann auch neben dem Akku des iPhones auf der
  Telefonkarte, so dass du sie siehst, während **Plugins & Tools**
  zugeklappt ist (GTK) oder ohne nach unten zu scrollen (Qt); mit der Maus
  darüber erscheint die ganze Zeile. Höchstens zwei pro Plugin und vier
  insgesamt, in der Reihenfolge der Karten; sie ändern sich mit der Karte
  des Plugins und verschwinden, wenn du das Plugin ausschaltest.
- **Send to…** am Ende dieses Abschnitts: gibt Dateien an ein Plugin-Ziel
  wie „iPhone (LocalSend)“; manche Einträge der Karte nehmen Dateien direkt
  an (darauf ziehen).
- **Im Terminal-Client** hat die iPhone-Übersicht (Befehlspalette:
  **iPhone Overview**) denselben Abschnitt **From Plugins**: Enter führt den
  markierten Knopf aus. **Send to…** fragt nach einem Ziel und den
  Dateipfaden (→ ergänzt einen Pfad); ein Kartenknopf, der Dateien annimmt,
  fragt nur nach den Pfaden. Auf ein Terminal lassen sich keine Dateien
  ziehen. Die Stände auf einen Blick stehen dort als eine Zeile unter Akku
  und Empfang des iPhones.
- **Im Quickshell-Panel** sitzt derselbe Abschnitt **From Plugins** unter
  dem Wiedergabestreifen, mit allen Knöpfen außer denen, die Dateien senden;
  die Stände auf einen Blick folgen in der Kopfzeile als eine Zeile auf den
  Akku des iPhones („AirPods Pro 100 % · Watch 100 %“).
- **Karteneinträge und Send to** auf der Kommandozeile: `blueferry cards`
  und `blueferry send`.
- **Popups**, die deinen Mitteilungseinstellungen folgen.
- **Den Akku des iPhones** (Fähigkeit `battery`): Ein Plugin, das dein
  iPhone auf anderem Weg liest, etwa über WLAN, kann seinen Akkustand
  melden und ob es lädt. BlueFerry zeigt diesen Stand genau (ohne „etwa“),
  aber nur, wenn Bluetooth LE keinen genauen Stand hat und das iPhone nicht
  am USB-Kabel dieses Computers hängt, anstelle der 20-%-Stufen der
  Freisprechverbindung; sein „charging“ oder „fully charged“ erscheint, wenn
  USB nichts sagt. Auch die Warnung bei niedrigem Akku richtet sich danach. Du
  vertraust dem Plugin damit deine Akkuanzeige und die Warnung an:
  BlueFerry kann nicht prüfen, ob der Wert wirklich von deinem gekoppelten
  iPhone stammt. `blueferry phone-status` und `blueferry doctor` nennen das
  Plugin, solange sein Wert angezeigt wird. Ohne ein solches Plugin ändert
  sich nichts; bei mehreren gilt das mit der alphabetisch ersten ID.
  Schaltest du das Plugin aus, verschwindet sein Wert sofort (spätestens
  nach 30 Sekunden), und kein Wert ist älter als drei Minuten.
- **Photos**: ein Plugin mit Fotos, etwa das Immich-Plugin, listet die
  neuesten und füllt den Reiter **Photos**. Immich liefert Vorschaubilder
  als WebP. Der GTK-Client dekodiert sie mit GdkPixbuf, das dafür einen
  WebP-Loader braucht; fehlt er, zeigt der Reiter statt der Vorschaubilder
  ein Banner, das ihn nennt. Der KDE-Client braucht stattdessen Qts
  Bildformat-Plugins. Die nativen Pakete ziehen sie mit; auf anderen
  Systemen installierst du sie selbst:

  | System | GTK-Client | KDE-Client |
  | --- | --- | --- |
  | Arch Linux | `webp-pixbuf-loader` | `qt6-imageformats` |
  | Debian, Ubuntu | `webp-pixbuf-loader` | `qt6-image-formats-plugins` |
  | Fedora | eingebaut (gdk-pixbuf2 nutzt glycin) | `qt6-qtimageformats` |
  | Gentoo | `gui-libs/gdk-pixbuf-loader-webp` | `dev-qt/qtimageformats:6` |

  Nach der Installation den Client neu starten.

  Der Terminal-Client zeigt keine Vorschaubilder: **Photos** in seiner
  Befehlspalette listet die neuesten Einträge nach Datum und Art; Enter
  lädt das Original und öffnet es im Bildbetrachter, `c` kopiert seinen
  Pfad.

```bash
blueferry cards
blueferry send photo.jpg --to localsend
blueferry photos recent
```

### Dateien aufs Fenster ziehen

Zieh Dateien aus der Dateiverwaltung irgendwo aufs Hauptfenster des KDE-
oder GTK-Clients: **Drop to send to iPhone** erscheint, und beim Loslassen
gibt BlueFerry die Dateien an ein Ziel von **Send to…**:

- Ein Ziel, etwa „iPhone (LocalSend)“: die Dateien gehen sofort dorthin. Ein
  kurzer Hinweis sagt das, und die Karte des Plugins zeigt die Übertragung.
- Mehrere Ziele: BlueFerry fragt nach dem Ziel. Das zuletzt gewählte ist
  vorausgewählt, bis du BlueFerry schließt.
- Kein Ziel: BlueFerry erklärt, dass ein Plugin mit **Send to** (die
  Fähigkeit `share`, etwa LocalSend) nötig ist, mit einem Knopf, der
  **Settings › Plugins** öffnet.

Gesendet werden nur Dateien auf diesem Computer, 1 bis 64 auf einmal.
Ordner, Links aus dem Browser und Dateien auf anderen Computern (etwa
`sftp://`) werden mit einem Hinweis übersprungen. Ein Karteneintrag, der
Dateien annimmt, bekommt die darauf gezogenen Dateien weiterhin selbst.

| | Qt | GTK | TUI | Quickshell | CLI |
|---|---|---|---|---|---|
| Dateien aufs Fenster ziehen | ✓ | ✓ | — ein Terminal bekommt keine abgelegten Dateien | — das Panel hat keine Ablagefläche und verwaltet keine Plugins | `blueferry send DATEI… [--to PLUGIN]` |

## Protokolle und Datenschutz

Plugins schreiben `~/.local/state/blueferry/plugins/<id>.log` (nur für dich
lesbar, Geheimnisse maskiert); **Show Log** (`g` im Terminal-Client) oder
`blueferry plugins log ID` öffnet es.
BlueFerry zeigt Plugin-Text als reinen Text und lässt ein Plugin nur
Weblinks oder Dateien aus seinem eigenen Cache öffnen. Popups eines Plugins
folgen deinen Mitteilungseinstellungen: keine bei **None**, nur der Name
des Plugins, solange Mitteilungsinhalte verborgen sind. Ihr Text läuft nie
über ein D-Bus-Signal, das andere Programme lesen könnten: BlueFerry holt
ihn beim geprüften Plugin ab.

Ein Plugin schreiben: siehe [PLUGINS.md](https://github.com/erikwb/blueferry/blob/main/PLUGINS.md).
