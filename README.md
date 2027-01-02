# KellerLicht

![Oberfläche](docs/screenshot.png)

Lichtsteuerung für den Partyraum. Bedienung über eine Kommandozeile mit kurzen Befehlen,
Oberfläche im Browser (Layout-View + Commandbox), Fixtures als GDTF, Ausgabe per sACN,
USB-DMX-Interface (FTDI-Chip oder FX5) oder Hardware-DMX über die UART des Raspberry Pi.

> KellerLicht ist ein privates Hobbyprojekt und steht in keiner Verbindung zu MA Lighting. grandMA3 und MA Lighting sind
> Marken der MA Lighting Technology GmbH und werden nur genannt, um die Kompatibilität zu beschreiben.

## Architektur

```
Browser (Tablet/Handy/PC)          Raspberry Pi 4
┌───────────────────────┐   WS    ┌──────────────────────────────────────────────┐
│ Layout-View, Commandbox├────────►│ server.py   aiohttp: /ws, /api/cmd, /api/library│
│ Cue-Liste, Grand Master│◄────────┤   │                                          │
└───────────────────────┘  Status │ parser.py   Text → Command                      │
                                  │ engine.py   Patch, Programmer, Sequenzen/Cues,  │
                                  │             Phaser, Merge → DMX-Frames (44 Hz)  │
                                  │ fixtures.py Bibliothek: eingebaute Typen + GDTF │
                                  │ output/     sacn.py (E1.31)  uart_dmx.py (GPIO) │
                                  │             usb_dmx.py (FTDI)  fx5.py (HID)     │
                                  └──────────────────────────────────────────────┘
```

* **Python 3.11+, aiohttp und pyserial** (für USB- und GPIO-DMX): läuft auf dem Pi 4 problemlos.
* Die laufende Show wird nach jedem Befehl in `show.json` gesichert, benannte Shows liegen in `shows/`.
* Merge-Reihenfolge: Defaults → Sequenzen nach Priorität (bei gleicher gewinnt die zuletzt gestartete) → Programmer
  → Sequenzen mit Priorität Super → Group Master und Grand Master.
* Geräte ohne Dimmer-Kanal (z. B. RGB-Par) bekommen einen virtuellen Dimmer.

## Starten

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
python -m kellerlicht --config config.json
```

Dann im Browser `http://<pi-adresse>:8080` öffnen. Autostart: `kellerlicht.service` nach
`/etc/systemd/system/` kopieren, `sudo systemctl enable --now kellerlicht`.

**Vollbild:** Der Knopf mit den vier Ecken oben rechts blendet die Leisten des Browsers aus, auch auf der Bedienseite für Gäste.
Zurück geht es mit demselben Knopf oder Esc. Lädt die Seite neu, zum Beispiel nach einem Update, muss man ihn noch einmal drücken.
iPhones und iPads vor iOS 12 können Webseiten nicht im Vollbild zeigen, dort fehlt der Knopf.

Die normale Oberfläche ist auch für alte Tablets ausgelegt, mindestens iOS 10.3 oder Chrome 57. Was dort fehlt,
ergänzen `compat.js` und `compat.css`.

## Windows

[`KellerLicht.exe`](https://github.com/citaro1000/kellerlicht/releases/latest/download/KellerLicht.exe) aus dem
neuesten Release herunterladen und doppelklicken, eine Python-Installation ist nicht nötig. Es öffnen sich
ein Statusfenster und die Oberfläche im Browser. Zum Beenden das Statusfenster schließen.

- **Erster Start:** Die EXE ist nicht signiert, deshalb warnt Windows SmartScreen („Weitere Informationen“ →
  „Trotzdem ausführen“). Bei der Firewall-Frage den Zugriff für *private Netzwerke* erlauben, sonst erreicht
  kein Tablet die Oberfläche.
- **Daten:** Show, Bibliothek und `config.json` liegen in `%LOCALAPPDATA%\KellerLicht`. Eine neue Version ersetzt nur
  die EXE. Liegt eine `config.json` neben der EXE, wird dieser Ordner benutzt (portabel, z. B. USB-Stick).
- **DMX:** Ausgabe per sACN über das Netzwerk oder über ein USB-DMX-Interface: FTDI-Chip oder FX5 (siehe unten).
  Hardware-DMX über GPIO gibt es nur auf dem Raspberry Pi.
  Hat der PC mehrere Netzwerke (LAN und WLAN), unter **⚙ Einstellungen** bei sACN das
  Netzwerk mit den Nodes wählen, sonst wählt Windows den Weg selbst.
- **Shows austauschen:** siehe [Shows speichern und teilen](#shows-speichern-und-teilen).
- **Läuft noch eine andere Version**, fragt die EXE beim Start, ob sie diese beenden und übernehmen soll.
  Mit `--replace` geht das ohne Rückfrage.
- **Optionen:** `KellerLicht.exe --port 9000 --no-browser --config D:\Shows\keller\config.json`

GitHub Actions baut und prüft die EXE bei jedem Pull Request und jedem Stand auf `main` (Workflow *Windows*, Artefakt
`KellerLicht-Windows-…`). Ein Release übernimmt die fertige EXE desselben Stands, das dauert etwa eine halbe Minute. Nur
wenn es keine gibt, wird sie neu gebaut. Selbst bauen, auf einem Windows-PC mit Python:

```bat
pip install -r requirements.txt -r packaging/windows/requirements.txt
pyinstaller packaging/windows/KellerLicht.spec
```

## Einstellungen

![Einstellungsseite](docs/settings-screenshot.png)

**⚙ Einstellungen** oben rechts öffnet die Seite für alle DMX-Ausgänge (USB-DMX, FX5, sACN, GPIO), Bildrate und Port.
Neben jedem Ausgang steht, ob er sendet oder warum nicht. Hat ein eingeschalteter Ausgang ein Problem, wird der Knopf
in der Kopfzeile rot. **Speichern** schreibt `config.json` und stellt die Ausgänge sofort um, ohne Neustart.
Nur ein neuer Port gilt erst ab dem nächsten Start.

Die Abschnitte unten beschreiben dieselben Einstellungen in `config.json`. Wer die Datei von Hand ändert,
muss KellerLicht neu starten.

## Fernzugriff übers Internet

![Fernzugriff](docs/remote-screenshot.png)

Unter **⚙ Einstellungen → Fernzugriff** lässt sich die komplette Oberfläche von unterwegs bedienen: Passwort eintragen,
Zugang wählen, **Übernehmen**. Am Router muss nichts geändert werden, es wird kein Port geöffnet.

- **Link über Cloudflare:** ohne Konto. KellerLicht lädt dafür einmalig das Programm `cloudflared` von GitHub (rund 40 bis
  55 MB) und zeigt danach einen Link `https://….trycloudflare.com`. Der Link **ändert sich bei jedem Start** von
  KellerLicht, auch nach einem Update aus der Ferne. Cloudflare gibt für diese Links keine Garantie auf Verfügbarkeit.
- **Eigener Tunnel mit fester Adresse:** für den Dauerbetrieb. Mit [Tailscale](https://tailscale.com/download) (kostenloses
  Konto) auf dem KellerLicht-Rechner einmal `tailscale funnel --bg 8081` ausführen, der Befehl zeigt die Adresse an und
  gilt auch nach einem Neustart. Auf dem Handy ist nichts zu installieren. Ein eigener Cloudflare-Tunnel geht genauso,
  Ziel ist `http://127.0.0.1:8081`.

Zur Sicherheit:

- Von außen kommt man nur mit dem Passwort hinein, auch auf alle Dateien und Schnittstellen. Nach fünf Fehlversuchen ist
  der Absender 15 Minuten gesperrt. Ein Gerät bleibt 30 Tage angemeldet, ein neues Passwort meldet alle ab.
- Im Heimnetz bleibt die Oberfläche ohne Passwort. Der normale Port (8080) lehnt Anfragen aus dem Internet ab, auch wenn
  er am Router freigegeben ist oder ein Tunnel darauf zeigt.
- Die Bedienseite `/bedienung` braucht von außen dasselbe Passwort. Wer es kennt, kommt auch in die volle Oberfläche.
- Der Fernzugriff selbst lässt sich nur im Heimnetz ändern. In `config.json` steht das Passwort nicht im Klartext.
  Passwort vergessen: im Heimnetz ein neues eintragen.
- Den Port 8081 ändert `"remote": {"port": …}` in `config.json`.

## Updates

![Update-Dialog](docs/update-screenshot.png)

Links oben in der Oberfläche steht die installierte Version. KellerLicht prüft beim Start und alle sechs Stunden, ob es
auf GitHub ein neueres Release gibt. Dann wird der Knopf grün („⬆ Update v0.4“), und **Jetzt installieren** lädt die neue
Version, prüft sie und startet KellerLicht neu. Ohne Klick wird nie etwas installiert.

- **Neustart:** Das Licht geht für einige Sekunden aus, laufende Sequenzen und der Programmer sind danach leer.
  Show, Bibliothek und `config.json` bleiben erhalten.
- **Fehler:** Klappt Download, Prüfsumme oder Probestart nicht, läuft die bisherige Version ohne Unterbrechung weiter.
- **Direkt nach dem Veröffentlichen:** Der Knopf geht sofort. Ist die neue Version auf GitHub noch nicht fertig geprüft,
  wartet KellerLicht und installiert sie danach von selbst. Besteht sie die Tests nicht, bleibt die bisherige Version.
- **Windows:** Die vorige Version bleibt als `KellerLicht.old.exe` neben der EXE liegen. Startet man sie, ist man zurück.
- **Raspberry Pi:** KellerLicht muss mit `git clone https://github.com/citaro1000/kellerlicht.git` installiert sein.
  Zurück zu einer Version: `git checkout v0.3`, danach den Dienst neu starten.
- **Zum Testen ohne Warten:** Unter **⚙ Einstellungen → Testversion** startet **Update ohne GitHub-Prüfung** sofort den
  neuesten Stand von `main`, ganz ohne Release. Vorher prüft KellerLicht nur kurz, ob er überhaupt startet. Die
  installierte Version bleibt erhalten: **Zurück zu v…** oder ein normaler Neustart genügt. Braucht der neue Stand
  zusätzliche Pakete, geht nur das normale Update.
- **Abschalten:** `"updates": {"check": false}` in `config.json` beendet die automatische Suche, der Knopf bleibt.

Angeboten werden nur veröffentlichte Releases mit einer Nummer wie `v0.4`, keine Entwürfe und Vorabversionen.

## Befehle

Schlüsselwörter dürfen abgekürzt werden (`f 1 t 4 at full`).

| Befehl | Wirkung |
|---|---|
| `Patch Fixture 1 Thru 4 Type "RGB Par" Address 1.1` | patcht 4 Geräte fortlaufend ab Universe 1, Adresse 1 |
| `Unpatch Fixture 3` | entfernt Fixture 3 |
| `Fixture 1 Thru 4 + 7 - 2` | Auswahl |
| `Fixture 1 Thru 4 At 50` / `At Full` / `At 0` | Dimmer setzen |
| `Fixture 2 Attribute "ColorAdd_R" At 100` | einzelnes Attribut setzen |
| `Clear` | 1. Mal Auswahl, 2. Mal Programmer leeren |
| `Store Cue 1 Fade 2 Label "Intro"` | Programmer in Sequenz-Cue speichern |
| `Store Sequence 2 Cue 1` | in andere Sequenz speichern |
| `Go`, `GoBack`, `Goto Cue 3`, `Off Sequence 1` | Wiedergabe |
| `Goto Cue "Rot" Sequence "Farbe"`, `Go Macro "Intro"` | Cues, Sequenzen und Makros über den Namen |
| `Copy Preset 4.1 At Preset 4.20` | Preset kopieren (`/Merge` ergänzt); aus grandMA3 übernommene Cues mit Preset 4.20 ändern sich mit |
| `Off Sequence "Farbe*" - Sequence "Farbe Rot"` | Alle passenden Sequenzen aus, bis auf eine (`*` = beliebiger Text) |
| `Delete Cue 2`, `Delete Sequence 2` | löschen |
| `Phaser Sinus Speed 60 Low 0 High 100 Width 100` | Phaser auf Auswahl (auch `Ramp`, `Square`, `Attribute "Pan"`) |
| `Phaser Steps 100 0 50 Speed 120 Trans 0 Width 50` | Step-Phaser: Werte laufen zyklisch durch die Steps (Trans = weicher Übergang in %, Width = Leuchtanteil beim Dimmer) |
| `Phaser … Phase 0 Thru 360` | Phasenverteilung über die Auswahl |
| `Phaser Off` | Phaser im Programmer löschen |
| `MAtricksBlock 2`, `MAtricksGroup 3`, `MAtricksWings 2`, `MAtricksShuffle`, `MAtricksReset` | Verteilung im Programmer: wie sich die Phasen neuer Phaser auf die Auswahl verteilen (Blöcke, Gruppen, Flügel, Zufall). `ClearAll` setzt sie ebenfalls zurück |
| `Phase 0 Thru 180` | Phasenbereich der Verteilung |
| `MAtricks 5` | gespeicherte Verteilung laden (z. B. aus einer übernommenen Show), ergänzt die aktuelle |
| `Store MAtricks 5` | aktuelle Verteilung speichern (`/Merge` ergänzt nur). Aus grandMA3 übernommene Cues, die sie benutzen, ändern sich mit |
| `Copy MAtricks 5 At "Pars *"` | Verteilung in andere kopieren, auch in alle mit passendem Namen (`/Merge` ergänzt) |
| `Set MAtricks 5 Property "XWings" "2"` | eine einzelne Eigenschaft einer Verteilung ändern, mit den Namen aus grandMA3 |
| `Store Group 1 Label "Links"` / `Group 1 At 50` / `Delete Group 1` | Gruppen |
| `Store Preset 4.1 Label "Rot"` | Preset aus dem Programmer (nur Werte des Typs, z. B. 4 = Color) |
| `Preset 4.1` / `Fixture 1 Thru 4 At Preset 4.1` | Preset auf Auswahl anwenden |
| `Sequence 2 At 60` | Master (Fader) einer Sequenz, skaliert deren Dimmer |
| `Set Sequence 3 Priority "Swap"` | Priorität, die stärkste zuerst: Super, Swap, HTP, Highest, High, LTP (Standard), Low, Lowest. Swap und HTP gelten nur für den Dimmer |
| `SpeedMaster 1 At 120`, `SpeedMaster "BPM" Tap` | Tempo eines Speed Masters in BPM setzen oder im Takt eintippen (zweimal oder öfter) |
| `Set Sequence 3 SpeedMaster 1`, `Set Sequence 3 SpeedScale 0.5` | Phaser der Sequenz folgen dem Speed Master, hier halb so schnell. `SpeedMaster 0` löst die Zuordnung, `SpeedScale` (bis 256) wirkt auch ohne |
| `Label SpeedMaster 1 "BPM"` | Speed Master benennen |
| `Assign Sequence 3 Executor 201` / `Executor 2.205` | Sequenz auf Executor legen (Seite.Nummer) |
| `Go Executor 201`, `Off Executor 201`, `Executor 201 At 50` | Executor bedienen |
| `Page 2`, `Page +`, `Page -`, `Delete Executor 201` | Seiten wechseln, Executor freigeben |
| `Toggle Executor 201`, `Top Executor 201` (auch `Sequence 2`) | Sequenz umschalten bzw. von Cue 1 neu starten |
| `Store Macro 1 "Group 4; Phaser Sinus Speed 30" Label "Sinus"` | Makro aus Befehlen (getrennt mit `;`) |
| `Macro 1`, `Delete Macro 1` | Makro ausführen, löschen |
| `SaveShow`, `SaveShow "Party"` | Show speichern, unter dem bisherigen oder einem neuen Namen |
| `LoadShow "Party"`, `NewShow "Silvester"` | Show laden, neue leere Show anfangen |

Neue Sequenzen (per `Store` oder Import) landen automatisch auf dem ersten freien Executor
201–215 der aktuellen Seite. Die Executor-Leiste unten in der Oberfläche zeigt die aktuelle Seite.

## Oberfläche: Views, Layouts, Executor-Tasten

![Layout-View](docs/layout-screenshot.png)

- **Views-Leiste:** schaltet zwischen gespeicherten Bildschirmen um (Fixtures, Makro-Pool, Layouts). `+ View` legt einen neuen an.
- **Layout-Views:** Raster mit frei platzierten Buttons für Gruppen, Presets, Makros, Sequenzen, Executor-Tasten,
  eigene Befehle und Überschriften. Mit **✎ Bearbeiten** ein leeres Feld anklicken, um ein Element hinzuzufügen,
  Elemente ziehen zum Verschieben, an der Ecke ziehen für die Größe, anklicken zum Ändern (Farbe, Beschriftung, Löschen).
- **Sequenzen:** Der Knopf oben öffnet alle Sequenzen der Show mit Suche nach Name oder Nummer. Antippen zeigt rechts Name,
  Priorität, Speed Master, Multiplikator, Executor und die Cues mit Name, Überblendzeit und Befehl. Änderungen gelten sofort,
  *↺ vorher* nimmt sie zurück. Direkt erreichbar unter `http://pi:8080/?view=sequences`. Im Bearbeiten-Modus führt auch ein
  Klick auf eine Sequenz in den Pools dorthin.

  ![Sequenzen](docs/sequences-screenshot.png)
- **Appearance:** Im Fenster *Sequenzen* bekommt jede Sequenz und jede Cue eine Farbe, aus der Palette oder frei gewählt. Die Sequenz
  erscheint überall in der Farbe der laufenden Cue, sonst in ihrer eigenen. Ein Streifen zeigt alle Farben ihrer Cues, so ist eine
  Farbauswahl auch zu erkennen, wenn sie aus ist. Auf das Licht wirkt die Appearance nicht. Farben aus grandMA3 kommen beim
  Import mit, Bilder nicht.
- **Speed Master Multiplikator:** Er macht alle Phaser einer Sequenz schneller oder langsamer, zum Beispiel einen Strobe mit 4 viermal
  so schnell. Darunter steht, mit wie viel BPM die Phaser damit laufen. Er wirkt auch, wenn die Sequenz keinem Speed Master folgt.
- **Prioritäten:** Die Priorität steht im Fenster *Sequenzen* und hinter ⚙ am Executor. Für einen Strobe, der alles überdeckt: Priorität Swap und Tastenfunktion Temp.
- **Tempo (BPM):** Unten neben dem Grand Master einen der 16 Speed Master wählen, dann den Regler ziehen (0 bis 225 BPM wie in
  grandMA3), BPM eingeben (bis 600) oder **TAP** im Takt antippen. Das Tempo
  wirkt auf alle Phaser der Sequenzen mit diesem Speed Master: 60 BPM ist das gespeicherte Tempo, 120 doppelt so schnell.
  Welche Sequenz welchem folgt, steht im Fenster *Sequenzen*. TAP gibt es auch als Button in Layouts, auf der
  Bedienseite und als MIDI-Taste (*Tempo eintippen (Tap)*), den Regler als Fader auf der Bedienseite und an den Midicraft-Pulten. Beim Import aus grandMA3 kommen Nummern, Namen und Zuordnung mit, das
  Tempo nicht: einmal einstellen, danach bleibt es bei jeder neuen Übertragung erhalten.
- **Executor-Tasten:** Im Bearbeiten-Modus öffnet ⚙ an jedem Executor die Tastenbelegung.
  Funktionen: Go+, Go−, Off, Toggle, Temp (an solange gedrückt), Flash (voll solange gedrückt),
  Swap (nur dieser, alle anderen dunkel), Top (zurück auf Cue 1).
- **Fenster:** Neben Layouts gibt es fertige Fenster, die jede Show mitbringt (bei älteren Shows einmalig ergänzt):
  - *Pools:* Gruppen, Presets je Typ (Color mit Farbvorschau, Dimmer mit Wert), Sequenzen und Makros als nummerierte Kacheln
  - *Playbacks:* alle Executor der Seite mit großen Fadern und beiden Tasten
  - *Fixture Sheet:* Tabelle aller Fixtures mit den aktuellen Werten je Attribut, nach Merkmal gruppiert (rot = im Programmer)
  - *Selection Grid:* Reihenfolge der Auswahl nach der Verteilung (Block, Group, Wings, Shuffle direkt einstellbar)
- **Laufende Cues:** Rechts oben in der Seitenleiste stehen immer alle Sequenzen, die gerade laufen, egal auf welcher Seite
  sie liegen. **Groß** öffnet die Übersicht im Hauptfenster mit nächster Cue, Laufzeit, Überblendung, Master und
  Go−, Go+, Off je Sequenz. Direkt erreichbar unter `http://pi:8080/?view=running`, z. B. für einen zweiten Bildschirm.

  ![Laufende Cues](docs/running-screenshot.png)
- **Encoder-Leiste:** Tabs für Dimmer, Position, Gobo, Color … zeigen die Attribute der Auswahl. Encoder ziehen
  (hoch/rechts = mehr), Mausrad (mit Shift in 10er-Schritten) oder Doppelklick für einen festen Wert. Rechts der Grand Master.
- Alles wird in `show.json` gespeichert. Ein View lässt sich per URL direkt öffnen: `http://pi:8080/?view=3`.

Preset-Typen: 1 Dimmer, 2 Position, 3 Gobo, 4 Color, 5 Beam, 6 Focus, 7 Control, 8 Shapers, 9 Video.

## Bedienseite für Gäste

![Bedienseite](docs/panel-screenshot.png)

`http://<pi-adresse>:8080/bedienung` ist eine eigene Webseite für alle, die nur das Licht bedienen sollen: große Tasten,
Fader und Texte, keine Einstellungen. **Hilfe** oben rechts blendet eine kurze Erklärung ein. Fehlt das DMX-Interface,
ist ein Ausgang gestört oder die Verbindung weg, steht oben eine Warnung mit einem Tipp.

![Designer](docs/designer-screenshot.png)

Gestaltet wird sie in der normalen Oberfläche unter **Bedienseite**. Elemente hinzufügen, frei ziehen, an der gelben Ecke
die Größe ändern, rechts belegen. Jede Änderung ist sofort gespeichert und auf offenen Bedienseiten zu sehen.

- **Button:** Sequenz (Toggle, Go+, Flash, Temp …), Makro, eigener Befehl, *Alle Sequenzen aus* oder *Tempo eintippen (BPM)*, das im Takt
  blinkt (über 180 BPM nur bei jedem zweiten oder vierten Schlag). Eine Taste leuchtet, solange
  ihre Sequenz läuft. Auf Wunsch schaltet sie die Sequenzen der anderen Buttons aus und blendet über.
  **Farbe:** Ohne eigene Farbe nehmen Buttons, Fader und Dropdowns die Appearance ihrer Sequenz oder Cue.
  **Rückmeldung:** Die Taste kann auch mit einer anderen Sequenz oder nur bei einer bestimmten Cue leuchten, zum Beispiel
  eine Makro-Taste. Das gilt auch, wenn die Sequenz von woanders gestartet wurde.
  **Startet Cue:** Hat die Sequenz mehrere Cues, kann ein Button mit Toggle oder Go+ genau eine davon starten.
  *Goto Cue* springt bei jedem Tippen zu der gewählten Cue.
  **Schaltet zusätzlich:** Der Button kann beim Drücken weitere Sequenzen aus- oder einschalten, weiterschalten (Go+) oder
  umschalten (Toggle) oder auf eine bestimmte Cue setzen (Goto Cue). Bei einer Toggle-Taste passiert das nur beim Einschalten.
  **Preset überschreiben:** Der Button schreibt den Inhalt eines Presets in ein anderes desselben Typs, zum Beispiel *Rot* in
  *Farbe 1*. Cues, die *Farbe 1* folgen, ändern sich sofort mit. Die Werte laufen nicht durch den Programmer, Auswahl und
  Programmer sind davor und danach leer (`ClearAll`). Das Ziel behält seinen Namen. Die Taste zeigt die Farbe, die sie schreibt,
  und leuchtet, solange beide Presets gleich sind. Das geht auch zusätzlich zu einer anderen Funktion.
  Auf die Karte geschrieben wird das erst mit der nächsten Änderung an der Show.
- **Fader:** Helligkeit einer Sequenz, Groupmaster einer Gruppe, Gesamthelligkeit (Grand Master) oder Tempo (Speed Master). Bei Sequenzen startet
  Hochziehen die Sequenz, ganz unten schaltet sie aus (abschaltbar). Ein Groupmaster begrenzt die Helligkeit aller Geräte der
  Gruppe, egal welche Sequenz läuft. In der Kommandozeile: `FaderMaster Group 1 At 50`.
  **Tempo:** Der Fader geht von 0 bis 225 BPM, bei 0 bleiben die Effekte stehen. Ein kleinerer Bereich, zum Beispiel 90 bis 180,
  lässt sich genauer treffen und hält Gäste von extremen Werten fern.
- **Farbfeld:** Antippen oder Ziehen speichert die Farbe in ein Color-Preset (4.x). Geräte mit Farbrad bekommen die
  nächstliegende Farbe, die in den übrigen Color-Presets für sie gespeichert ist. Alle Cues, die diesem Preset folgen,
  ändern sich sofort mit. Cues folgen einem Preset, wenn sie damit gespeichert wurden (`Fixture 1 Thru 4 At Preset 4.1`, dann
  `Store`). Ältere Cues mit genau denselben Farben verknüpft der Designer auf Knopfdruck. Oben rechts zeigt das Feld die Farbe,
  die gerade im Preset steht, auch wenn sie von woanders kam, zum Beispiel durch `Copy Preset`. Bunte Presets und Farbphaser
  erscheinen als Streifen. Mit **Nur anzeigen** füllt die Farbe das ganze Feld, und Gäste können sie nicht ändern.
- **Linie** und **Rechteck:** gliedern die Seite, zum Beispiel ein Rahmen um zusammengehörige Tasten. Strichstärke und Farbe sind
  wählbar, das Rechteck gibt es auch als gefüllte Fläche. Beide liegen hinter den anderen Elementen.
- **Dropdown:** Auswahlliste mit den Cues einer Sequenz, zum Beispiel Farben. Antippen springt zu der Cue, *Aus* schaltet
  die Sequenz aus. Das Feld zeigt die laufende Cue, auch wenn sie von woanders gestartet wurde, und leuchtet in ihrer Farbe.
  Die geöffnete Liste zeichnet das Gerät selbst, auf Handys und Tablets deshalb ohne Farben.
- **Text:** Überschriften und Hinweise.
- **Schriftgröße:** je Element mit A− und A+ oder als Zahl, auf Wunsch für alle Elemente derselben Art.
- **Mehrere Seiten:** Mit **+ Seite** weitere Seiten anlegen und benennen. Die Reihenfolge änderst du, indem du
  die Reiter im Designer ziehst, oder mit **Nach links** und **Nach rechts**. Ab zwei Seiten stehen sie auf der
  Bedienseite oben im Balken, ein Tipp wechselt. Passen nicht alle hinein, lässt sich der Balken seitlich wischen.
- **Zoomen** mit zwei Fingern oder Doppeltipp ist auf der Bedienseite gesperrt.
- **Einstellungen der Bedienseite** (nichts ausgewählt): Titel, Hilfetext, Quer- oder Hochformat und die Adresse für Handy und Tablet.
- **Ansicht auf User Tablet:** zeigt einen QR-Code mit der Adresse der Bedienseite. Gäste scannen ihn mit ihrem eigenen Gerät,
  das dafür im selben WLAN sein muss. Hat der Rechner mehrere Adressen, stehen sie daneben zur Auswahl. Der Code entsteht ohne
  Internet und enthält nur die Adresse, nie das Passwort des Fernzugriffs.
- **Tastatur:** Pfeile verschieben, Entf löscht, Strg+D dupliziert, Strg+Z macht rückgängig.

Die Bedienseite gehört zur Show. Sie kann nur auslösen, was auf ihr liegt. Die normale Oberfläche bleibt im selben Netzwerk
ohne Passwort erreichbar.

Gäste öffnen die Bedienseite auf ihren eigenen Geräten, auch auf alten: iPhone und iPad ab etwa iOS 8, Android mit Chrome
ab Version 49. Die Tasten kommen direkt mit der Seite. Lässt ein Gerät oder Netz keinen WebSocket zu, läuft die Bedienung
über normale Webanfragen. Kann die Seite etwas nicht anzeigen, steht oben der Grund mit Version und Browser, dieselben Angaben
stehen auch unter **Hilfe**. Die Schrift ist Barlow (SIL Open Font License, `kellerlicht/web/static/fonts`). Der Designer braucht einen neueren Browser.

## MIDI-Keyboard (AKAI LPK25)

![MIDI-Fenster](docs/midi-screenshot.png)

**MIDI** oben rechts zeigt ein Bild des LPK25. Taste im Bild anklicken oder am Keyboard drücken, Funktion wählen, **Zuweisen**.

- **Funktionen:** Executor oder Sequenz (jeweils Go+, Goto Cue, Flash, Temp, Toggle …), Makro, Gruppe, Preset, Tempo eintippen (Tap),
  *Preset überschreiben* (wie beim Button der Bedienseite) oder ein eigener Befehl.
  Flash, Swap und Temp wirken, solange die Taste gedrückt ist. Executor gelten immer für die aktuelle Seite.
- **Mehrere Funktionen:** *+ Weitere Funktion* hängt bis zu 20 Funktionen an dieselbe Taste, sie laufen der Reihe nach
  (z. B. Gruppe, dann Preset). Auch ein Fader oder Poti kann so mehreres zugleich regeln. Die Farbe richtet sich nach der ersten.
- **Kopieren:** *Kopieren* merkt sich alle Funktionen samt Beschriftung, *Einfügen* legt sie auf beliebig viele andere Tasten,
  auch auf ein anderes Gerät (am Rechner Strg+C und Strg+V). Tasten gehen nur auf Tasten, Regler nur auf Regler.
- **Oktaven:** Belegt wird die Note. Mit OCTAVE −/+ am Keyboard erreicht man deshalb weitere, eigene Belegungen.
  Das Bild folgt der zuletzt gedrückten Taste.
- **Knöpfe:** SUSTAIN lässt sich belegen (Controller 64). ARP, TAP TEMPO, PROGRAM und OCTAVE steuern nur das Keyboard
  selbst. Den Arpeggiator ausschalten, sonst löst eine gehaltene Taste mehrfach aus.
- **Speicherort:** Die Belegung gehört zur Show, die Geräteauswahl steht in `config.json`
  (`"midi": {"enabled": true, "device": "auto"}`).
- **Anschluss:** Das Keyboard steckt an dem Rechner, auf dem KellerLicht läuft (Windows oder Raspberry Pi), und wird auch
  nach dem Umstecken von selbst erkannt. Unter Windows darf kein anderes Programm es gleichzeitig benutzen, auf dem Pi muss der
  Benutzer in der Gruppe `audio` sein. Andere MIDI-Keyboards lassen sich oben im Fenster auswählen.

## Midicraft-Pulte (PUSH, FADE, TURN, MIX, ENC, SPOT)

![Midicraft FADE im MIDI-Fenster](docs/midicraft-screenshot.png)

Das MIDI-Fenster hat für jedes Pult einen eigenen Reiter mit gezeichnetem Bild. Noch nicht mit echten Pulten getestet,
Aufbau und Notennummern stammen aus dem Handbuch des Herstellers.

1. Pult per USB anschließen, seinen Reiter öffnen und **Angeschlossen** einschalten.
2. **Einrichten** klicken und am Pult die hervorgehobene Taste drücken. KellerLicht erkennt daran Kanal und Notenbereich.
   Für **ENC** und **SPOT** nennt das Handbuch keine Werksbelegung: dort einmal **Alle anlernen**.
3. Taste oder Regler im Bild anklicken (oder am Pult benutzen), Funktion wählen, **Zuweisen**.

- **Tasten** können dasselbe wie die Tasten des LPK25, auch Temp und Flash.
- **Fader, Potis und Encoder** regeln die Helligkeit eines Executors, einer Sequenz oder einer Gruppe, den Grandmaster oder das Tempo eines
  Speed Masters. Der Bereich ist wählbar (ab Werk 0 bis 225 BPM). Bis 127 BPM Breite trifft der Regler jedes ganze Tempo.
  *Helligkeit mit Start* schaltet die Sequenz beim Aufziehen ein und bei 0 wieder aus. Noten und Controller werden
  beide verstanden. Encoder müssen am Pult auf absolute Werte stehen.
- **LEDs:** Belegte Tasten leuchten in der Farbe ihrer Funktion, hell sobald sie aktiv ist. Ohne fest eingestellten Kanal
  beginnt das erst, wenn das Pult einmal etwas gesendet hat.
- **Mehrere Pulte** brauchen verschiedene MIDI-Kanäle (am Pult im Menü *Channel*), egal ob jedes am USB hängt oder alle
  über ein Kabel laufen.
- **Speicherort:** Die Belegung gehört zur Show, Anschluss, Kanal und angelernte Signale stehen in `config.json` unter `midi.pulte`.

## Shows speichern und teilen

![Show-Fenster](docs/shows-screenshot.png)

Oben links öffnet **Show** das Fenster zum Speichern, Laden und Teilen.

- **Speichern:** Jede Show bekommt einen Namen. Sie liegt als eine Datei `shows/<Name>.klshow` auf dem Rechner und enthält
  Patch, Sequenzen, Presets, Layouts, Makros und die GDTF-Dateien der benutzten Geräte. Rechner-Einstellungen
  (`config.json`, z. B. das DMX-Interface) gehören nicht dazu.
- **Zwischen zwei Rechnern:** KellerLicht muss auf beiden im selben Netzwerk laufen. Sie finden sich von selbst.
  *Holen* kopiert eine Show vom anderen Rechner hierher, *Senden* kopiert sie dorthin. Eine empfangene Show wird nur
  abgelegt, das Licht ändert sich erst mit *Laden*. Die gerade laufende Show wird mit ihrem aktuellen Stand übertragen.
  Fehlt ein Rechner in der Liste, seine Adresse eintragen (z. B. `192.168.1.20`).
- **Ohne Netzwerk:** *Als Datei* lädt die `.klshow` herunter, *Showdatei importieren* nimmt sie am anderen Rechner auf.
  Auch eine alte `show.json` lässt sich so importieren.
- **Sicherungen:** Überschriebene und gelöschte Shows sowie nicht gespeicherte Änderungen beim Laden landen in
  `shows/Sicherungen`, die letzten fünf Stände je Show. Sie lassen sich im selben Fenster wieder laden.

Es ist ein Kopieren, kein gemeinsames Arbeiten: Änderungen auf einem Rechner erscheinen nicht automatisch auf dem anderen.
Wie die übrige Oberfläche hat der Austausch kein Passwort, jeder im Netzwerk kann Shows holen und senden.
In `config.json` legt `"network": {"name": "Kellerpi"}` den angezeigten Namen fest, `"discovery": false` schaltet
die automatische Suche ab. Die Suche benutzt UDP-Port 45680.

## GDTF

`.gdtf`-Dateien in den Ordner `library/` legen oder in der Oberfläche hochladen
(z. B. von gdtf-share.com). Eingebaute Typen: `Dimmer`, `RGB Par`, `RGBW Par`, `Moving Head 16bit`.

## Eigene Shows aus grandMA3 importieren (und aus anderen Pulten)

### Ganze Show mit dem Plugin übertragen (experimentell)

Der Import übernimmt Showdaten, die du selbst in grandMA3 angelegt hast. Er nutzt dafür die Exportfunktionen von grandMA3
(MVR und XML). KellerLicht arbeitet danach mit dieser Kopie. Es gibt kein DMX aus grandMA3 aus und schaltet dort nichts frei.
Übernimm nur Shows, deren Inhalte dir gehören oder die du benutzen darfst.

1. In KellerLicht **Show → Aus grandMA3 übernehmen → Plugin herunterladen**. Die Datei `KellerLicht.xml` in
   grandMA3 in den Ordner `gma3_library/datapools/plugins` legen und auf einem leeren Platz im Plugin-Pool importieren.
2. Plugin antippen und die Adresse von KellerLicht bestätigen. Es exportiert Patch und aktuellen Data Pool und
   schickt beides über das Netzwerk. Die Show in grandMA3 wird dabei nicht verändert.
3. Die Show steht jetzt im Show-Fenster. Das Licht ändert sich erst mit *Laden*.

Ohne Plugin: Patch als MVR und Data Pool als XML in grandMA3 exportieren und beide Dateien im Show-Fenster unter
*Exporte auswählen* zusammen öffnen.

* **Übernommen** werden Patch mit GDTF-Dateien, Gruppen, Presets, Sequenzen, Verteilungen (MAtricks), Layouts, die Belegung der
  Executor 201 bis 215 und Makros, deren Befehle KellerLicht alle kennt. Pan/Tilt in Grad wird mit den Gerätedaten umgerechnet.
  Ist im Patch `DMX Invert Pan` oder `DMX Invert Tilt` eingeschaltet, gibt KellerLicht den Kanal ebenfalls umgekehrt aus.
* Befehle in Cues laufen mit, soweit KellerLicht sie kennt, zum Beispiel `Goto Cue "Rot" Sequence "Farbe"`.
* Tasten, die Gruppen zusammensetzen (Variablen setzen, dann `SelectFixtures Group $Wahl` und `Store Group`), arbeiten
  auch in KellerLicht. Ihre Stellung steht nicht im Export, KellerLicht liest sie aus dem Inhalt der Gruppen ab. Die Taste
  leuchtet, solange ihre Variablen gelten und die Cue nicht „Off“ oder „Aus“ heißt.
* Liegt im Dimmerkanal über dem Dimmer noch etwas anderes, z. B. Strobe, zeigt KellerLicht 0 bis 100 % des
  Dimmers, nicht den Wert des ganzen Kanals. Den Strobe darüber erreichen nur übernommene Werte, kein Regler.
* Bewegungen wie Kreis oder Acht laufen mit ihrer Kurve, sofern deren Griffe in grandMA3 auf `Free` stehen. Andere
  Kurven laufen weich oder gerade. Spiegeln (`Mirror` mit `Invert` in Flügeln, Blöcken oder Gruppen) dreht Pan oder Tilt
  auch dann um, wenn KellerLicht ein Rezept selbst berechnet, z. B. nachdem eine Taste die Gruppe neu gespeichert hat.
* Tasten, die eine Verteilung umspeichern (`MAtricks 3`, dann `Store MAtricks 5 /Merge`, oder `Set MAtricks …`), ändern
  die Cues sofort mit, deren Rezepte sie benutzen. Kacheln von Verteilungen kommen mit ins Layout und wählen sie aus.
  Wie in grandMA3 ergänzt `/Merge` nur: Ein Schalter wie `XinvW` geht erst mit `Set MAtricks 5 Property "XinvW" "No"` aus.
* **Nicht übernommen** werden Lua-Plugins, Befehle wie `Assign MAtricks` und eigene Zeiten einzelner Werte.
  Rezepte kommen mit den Werten vom Zeitpunkt des Exports und ändern sich nur, wenn ein Befehl der Show ihr Preset mit
  `Copy Preset` ersetzt oder ihre Gruppe oder Verteilung neu speichert. Zufallsverteilungen (Shuffle) fallen dann anders
  aus als in grandMA3.
  Nach dem Übertragen steht im Show-Fenster, was fehlt.
* **Laden:** Die Übertragung legt die Show nur ab. In der Oberfläche erscheint dann oben *Jetzt laden*.
* **Erneut übertragen:** Gleicher Showname ersetzt Patch, Gruppen, Presets, Sequenzen und Verteilungen durch den Stand aus
  grandMA3. Eigene Layouts, Makros, MIDI- und Executor-Belegung aus KellerLicht bleiben erhalten. Ebenso, was an Sequenzen von Hand
  geändert wurde: Name (außer bei Sequenzen, die die Show selbst umbenennt), Priorität, Speed Master, Multiplikator, Appearance und je Cue Name, Überblendzeit, Befehl und Appearance. Lichtwerte kommen immer aus
  grandMA3, in KellerLicht neu gespeicherte Sequenzen und Cues fallen weg, gelöschte kommen wieder. Lässt sich eine Änderung keiner
  Sequenz mehr zuordnen, steht das in den Hinweisen. Der vorherige gespeicherte Stand liegt in den Sicherungen.

### Einzelne Dateien

* **Patch:** in grandMA3 (auch onPC) den Patch als **MVR** exportieren und in der Oberfläche unter
  „Patch aus MVR“ hochladen. Die enthaltenen GDTF-Dateien landen automatisch in der Bibliothek,
  Fixture-IDs, Modi, Adressen und umgekehrtes Pan oder Tilt werden übernommen. Der bisherige Patch wird ersetzt.
  Fixtures ohne Adresse (z. B. Dummies für Plugins) bleiben erhalten, geben aber kein DMX aus.
  Generische Gerätetypen wie „LED - RGBA“, die ohne Attributnamen exportiert werden, bekommen ihre
  Farbkanäle aus dem Namen (R, G, B, A …).
* **Sequenzen:** in grandMA3 `Export Sequence 1 "name"` und die XML-Datei unter „Sequenz aus grandMA3“
  hochladen. Übernommen werden Cues (Nummer, Name, Fade), gespeicherte Werte, Rezepte
  (Gruppe × Preset) sowie die mitexportierten Gruppen und Presets, sofern ihr Pool-Platz frei ist.
  Universal-Presets wirken auf alle passenden Fixtures, Global-Presets auf alle vom gleichen Typ. Werte, die grandMA3 darin
  nur für ein Gerät gespeichert hat, gelten nur dort. `ColorRGB_*` wird auf `ColorAdd_*` abgebildet.
  Mehrstufige Phaser werden zu Step-Phasern, verteilt nach den MAtricks des Rezepts; diese
  lassen sich danach auch mit `MAtricks 5` laden. Werte in Grad (Pan/Tilt) brauchen den vorher importierten Patch.
  Noch nicht übernommen: Befehle, die KellerLicht nicht kennt. Der Import meldet, was er weggelassen hat.
* Die `.show`-Datei von grandMA3 ist ein undokumentiertes Binärformat und wird nicht direkt gelesen.

## USB-DMX-Interface mit FTDI-Chip (experimentell)

Interface einstecken und unter **⚙ Einstellungen** einschalten. In `config.json` entspricht das:

```json
"usb_dmx": {"enabled": true, "device": "auto", "type": "auto", "universe": 1}
```

Oben in der Oberfläche steht dann z. B. „USB-DMX: Open DMX an /dev/ttyUSB0“, bei Problemen die Ursache in Rot.
Nach dem Abziehen und Wiedereinstecken läuft die Ausgabe von selbst weiter.

* `universe`: Universum, das am Interface ausgegeben wird. sACN läuft parallel weiter.
* `device`: `auto` nimmt das erste FTDI-Gerät. Stecken mehrere, hier den Anschluss eintragen:
  `/dev/ttyUSB0` auf dem Pi, `COM3` unter Windows.
* `type`: `auto` fragt das Interface ab. Fest einstellbar sind:
  * `open`: Enttec Open DMX USB, Nachbauten und FTDI-RS485-Kabel. Das Timing macht der Rechner, 30 Bilder/s.
  * `pro`: Enttec DMX USB Pro und kompatible mit eigenem Prozessor, 40 Bilder/s.

**Raspberry Pi:** Der Treiber ist im System enthalten. Bei „Permission denied“:
`sudo usermod -aG dialout $USER`, dann neu anmelden.
**Windows:** Das Interface muss im Geräte-Manager als COM-Anschluss erscheinen, sonst den
[VCP-Treiber von FTDI](https://ftdichip.com/drivers/vcp-drivers/) installieren.

**Das Interface sendet, aber die Lampen reagieren nicht:**

* Steht neben dem Zustand „ist nichts gepatcht“, passt das Universum nicht zu den Geräten in der Show.
* Bei selbst verdrahteten RS485-Kabeln A und B tauschen: A/D+ gehört an XLR 3, B/D− an XLR 2, GND an XLR 1.
  Die Signal-LED eines Splitters leuchtet oft auch bei vertauschten Adern.
* Ans Ende der DMX-Leitung gehört ein Abschlusswiderstand (120 Ω).
* Die Bauart einmal fest auf „Open DMX“ oder „DMX USB Pro“ stellen.

## FX5 USB-DMX-Interface (experimentell)

Einstecken und unter **⚙ Einstellungen** bei „FX5-Interface“ einschalten. Dort steht auch, ob es gefunden wurde.
In `config.json`: `"fx5": {"enabled": true, "universe": 1}`. Es läuft auch gleichzeitig mit einem FTDI-Interface,
zum Beispiel jedes mit einem eigenen Universum.

Nach demselben Protokoll werden Interfaces von Digital Enlightenment und das Nodle U1 angesprochen. Stecken mehrere,
gilt das erste in der Reihenfolge FX5, Digital Enlightenment, Nodle U1. Der DMX-Eingang wird nicht benutzt.

**Windows:** Kein Treiber nötig. Andere Lichtprogramme wie DMXControl vorher schließen.
**Raspberry Pi:** Einmalig den Zugriff ohne root erlauben, danach das Interface neu einstecken:

```bash
sudo cp packaging/linux/50-kellerlicht-fx5.rules /etc/udev/rules.d/
sudo udevadm control --reload
```

Das Protokoll stammt aus dem [Treiber des Herstellers](https://github.com/fx5/usbdmx), der Code hier ist eigenständig.

## Hardware-DMX über GPIO (experimentell)

GPIO14/TXD → MAX485 (DI), DE/RE auf 3,3 V, A/B an XLR 3/2, GND an XLR 1.
In `/boot/firmware/config.txt`: `enable_uart=1` und `dtoverlay=disable-bt`, serielle Konsole
in `raspi-config` abschalten, dann unter **⚙ Einstellungen** GPIO-DMX einschalten
(`config.json`: `"uart": {"enabled": true}`).

## Tests

```bash
pip install pytest && python -m pytest
```

## Lizenz

KellerLicht steht unter der [MIT-Lizenz mit Commons Clause](LICENSE), Copyright 2026-2027 Citaro1000. Du darfst es kostenlos
nutzen, ändern und weitergeben, auch beruflich. Verkaufen darfst du es nicht, und auch keine Produkte oder Dienste, deren
Wert ganz oder im Wesentlichen aus KellerLicht stammt, zum Beispiel bezahltes Hosting oder bezahlten Support dafür. Wer es
weitergibt, muss den Lizenztext mitgeben. Verbindlich ist der englische Text in `LICENSE`.

Ausgenommen ist die Schrift Barlow, für sie gilt die [SIL Open Font License](kellerlicht/web/static/fonts/Barlow-OFL.txt).
Die `KellerLicht.exe` enthält außerdem Python und die Pakete aus `requirements.txt` unter deren eigenen Lizenzen.
