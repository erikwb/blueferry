# Akku, Empfang und Netz des iPhones

BlueFerry zeigt den Akkustand des iPhones, solange es verbunden ist. Der
Akkustand kommt über die Bluetooth-LE-Verbindung, die BlueFerry für
Mitteilungen ohnehin hält. Dafür braucht es weder das Freisprech-Profil noch
oFono. Sind die optionalen [Anrufe](calls.md) an, zeigt BlueFerry zusätzlich
Empfangsstärke und Netz (Betreiber), die nur die Freisprech-Verbindung liefert.

## Was es tut

```mermaid
flowchart LR
    P[iPhone] -- LE: Battery Service --> Z[BlueZ]
    P -- HFP-Indikatoren, Anrufe an --> O[oFono-Modem]
    Z -- Battery Level --> B[BlueFerry-Daemon]
    O -- Strength, Name --> B
    B -- StatusChanged, ohne Werte --> C[Clients]
    C -- GetStatus --> B
```

- **Akku**: aus dem Standard-GATT-Battery-Service des Telefons (Merkmal
  Battery Level). Verfolgt ihn BlueZ' Akku-Plugin bereits (BlueZ' `Battery1`
  mit der Quelle „GATT Battery Service“), übernimmt BlueFerry diesen Wert und
  überlässt das Merkmal BlueZ; sonst liest BlueFerry es einmal und verfolgt
  danach selbst die Benachrichtigungen. Auf 1 %
  genau. Sind
  Anrufe an und es gibt keinen LE-Wert, wird der Freisprech-Wert verwendet
  (20-%-Schritte, als „etwa“ angezeigt).
- **Empfang und Netz**: nur mit eingeschalteten Anrufen, von oFono.
- **Qt**: eine kleine Akku- (und Empfangs-)Anzeige neben „Conversations“;
  der Tooltip zeigt das Netz.
- **GTK**: Akku, Empfang und Netz auf der Telefon-Karte über den Reitern;
  der Tooltip zeigt alle Werte.
- **Terminal-Client, Quickshell-Kopfzeile**: Akku und Empfang stehen in der
  Verbindungszeile; die **iPhone Overview** des Terminal-Clients
  (Befehlspalette) zeigt auch das Netz.
- **CLI**:

  ```bash
  blueferry phone-status            # Battery: 87 % (+ Signal/Network mit Anrufen)
  blueferry phone-status --json
  blueferry phone-status --warn     # oder --no-warn: Warnung bei leerem Akku
  ```

- **Optionale Warnung bei niedrigem Akku** (standardmäßig aus): eine
  Desktop-Mitteilung pro Entladung, wenn der Akku die Schwelle erreicht.
  Einschalten mit **Warn when the iPhone's battery runs low** in den
  iPhone-Einstellungen des Qt-Clients oder `blueferry phone-status --warn`.

## Laden über USB (optional)

Über Bluetooth sagt das iPhone nicht, ob es lädt. Steckt es **mit einem
Datenkabel an diesem Computer**, schon: Mit **Show Charging over USB**
ergänzt jeder Client neben dem Akku „charging“ oder „fully charged“ (Qt, GTK
und das Tray mit einem Lade-Akku-Symbol; Terminal-Client,
Quickshell-Kopfzeile und `blueferry phone-status` als Wort).

- Standardmäßig aus. Einschalten unter **Settings › Calls & Audio** (in
  jedem Client) oder mit `blueferry features on usb_charging_state`, danach
  den Dienst neu starten.
- Es braucht `ideviceinfo` und `idevice_id` aus libimobiledevice (Arch:
  `libimobiledevice`; Debian, Ubuntu, Fedora: `libimobiledevice-utils`) und
  ein laufendes `usbmuxd`. Fehlen sie, sagen das der Hinweis unter dem
  Schalter und `blueferry doctor`, und die Funktion tut nichts.
- Das iPhone muss diesem Computer vertrauen: Beim ersten Einstecken einmal
  auf dem iPhone **Vertrauen** tippen.
- BlueFerry zeigt den Zustand eines Geräts nur, wenn dessen
  Bluetooth-Adresse der des gekoppelten iPhones entspricht. Ein anderes
  iPhone oder ein iPad am Kabel erscheint nie als deins; im Zweifel wird
  nichts angezeigt.
- Solange die Funktion an ist, sucht BlueFerry alle 5 Sekunden nach
  Apple-USB-Geräten (ein paar kleine Dateien in `/sys`) und startet die
  Werkzeuge nur, während eines angesteckt ist, etwa einmal pro Minute.
  Nach dem Abstecken verschwindet der Zustand innerhalb von Sekunden.
- Die Frage nach der Bluetooth-Adresse kann auf einem Gerät, das diesem
  Computer noch nicht vertraut, **Diesem Computer vertrauen?** anzeigen.
  BlueFerry fragt ein Gerät, das nicht dein iPhone ist, höchstens zweimal pro
  Einstecken; auf einem fremden Telefon **Nicht vertrauen** tippen. Hast du
  auf deinem erst später **Vertrauen** getippt, steck es neu ein.
- Lädt das iPhone woanders (Netzteil, MagSafe, anderer Computer) oder an
  einem reinen Ladekabel, sagt die Funktion nichts.

## Einstellungen

Die Wahl wird in `settings.json` gespeichert. In
`~/.config/blueferry/local.env` lassen sich Anfangswert und Schwelle setzen:

```bash
BLUEFERRY_PHONE_BATTERY_NOTIFY=true         # Anfangswert; gespeicherte Wahl gewinnt
BLUEFERRY_PHONE_BATTERY_LOW_PERCENT=20      # 0-80, Standard 20
```

## Grenzen

- Bisher geprüft: Ein iPhone mit iOS 27 bietet den Battery Service über LE an
  (BlueZ 5.87 hatte einen Battery Level von 91 % zwischengespeichert).
  BlueFerrys Lesepfad ist nur gegen Attrappen getestet; melde dich bitte,
  wenn dein Telefon nichts anzeigt.
- Der Akkustand erscheint nur, solange das iPhone verbunden ist.
- Über die Freisprech-Verbindung bewegen sich Akku und Empfang in
  20-%-Schritten. Bluetooth überträgt keinen Ladezustand; BlueFerry kann ihn
  nur zeigen, solange das iPhone an diesem Computer steckt (siehe
  [Laden über USB](#laden-uber-usb-optional)).
- Der Netzname ist das, was das Telefon über HFP meldet (bis zu 16 Zeichen),
  und leer, solange es kein Netz hat.
- Die Warnung kommt erst wieder, wenn das Telefon mindestens 20 % über die
  Schwelle geladen wurde, und nach einem Neustart von BlueFerry einmal mehr,
  falls der Akku noch niedrig ist.
- Sobald der genaue LE-Wert bekannt ist, lösen die 20-%-Stufen der
  Freisprechverbindung die Warnung nicht mehr aus, solange das Telefon
  verbunden bleibt. Ein Akku mit 23 % warnt also nie als „20 %“, wenn der
  LE-Wert kurz wegfällt.
- Änderungen erreichen die Clients höchstens alle 10 Sekunden.

## Datenschutz

- Die Werte liefert nur die authentifizierte Methode `GetStatus`. Clients
  erfahren von Änderungen über das argumentlose Signal `StatusChanged`; kein
  Wert wird verteilt.
- Mit eingeschalteten Anrufen fragt oFono beim ersten Lesen des Akkus die
  eigene Nummer des Telefons ab. BlueFerry verwirft sie und speichert, loggt
  oder liefert sie nie.
- Logs enthalten nie die Werte oder den Netznamen.
- Laden über USB: Die Clients bekommen nur den Zustand und zwei Ja/Nein-Werte
  (`phone_usb_charging`, `phone_battery_charging`, `phone_battery_full`).
  Seriennummer (UDID), Adressen und Name des iPhones, die die Werkzeuge
  ausgeben, werden nie gespeichert, geloggt oder weitergegeben.
