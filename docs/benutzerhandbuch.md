# Benutzerhandbuch mediathek-capture

Dieses Handbuch beschreibt die Bedienung der grafischen Oberfläche und der
Kommandozeile. Einen Kurzüberblick gibt die [README](../README.md); technische
Hintergründe stehen in den [Erkenntnissen](erkenntnisse.md).

## Inhalt

1. [Installation & Start](#installation--start)
2. [Die Oberfläche](#die-oberfläche)
3. [Livestream, Timeshift und Aufnahme](#livestream-timeshift-und-aufnahme)
4. [Programm (EPG) und Timer](#programm-epg-und-timer)
5. [Suche: Programm und Mediatheken](#suche-programm-und-mediatheken)
6. [Aufnahmen verwalten und erweitern](#aufnahmen-verwalten-und-erweitern)
7. [Schneiden und Exportieren](#schneiden-und-exportieren)
8. [Verhalten bei Netzwerkproblemen](#verhalten-bei-netzwerkproblemen)
9. [Energieverwaltung](#energieverwaltung)
10. [Kommandozeile (mcap)](#kommandozeile-mcap)
11. [Konfiguration](#konfiguration)
12. [Fehlerbehebung](#fehlerbehebung)

## Installation & Start

Am einfachsten per **AppImage** von der
[Release-Seite](https://github.com/Daniel-Steinberger/mediathek-capture/releases):
herunterladen, ausführbar machen (`chmod +x`), starten. Alles Nötige
(Python, Qt, libmpv, ffmpeg) ist enthalten; ohne Argumente öffnet sich die
GUI, mit Argumenten verhält es sich wie das `mcap`-Kommando.

Alternativ aus dem Quelltext:

```bash
sudo apt install ffmpeg libmpv2 libxcb-cursor0   # Systemvoraussetzungen
uv sync                                          # Python-Abhängigkeiten
uv run mcap gui                                  # GUI starten
```

Ohne Root-Rechte: die Bibliotheken aus den Paketen `libmpv2` und
`libxcb-cursor0` können per `apt-get download <paket>` + `dpkg-deb -x`
entpackt und nach `~/.local/share/mediathek-capture/libmpv/` gelegt werden;
die GUI lädt sie beim Start automatisch.

## Die Oberfläche

- **Links**: Senderliste mit Filterfeld (fokussieren per Klick oder
  `Strg+F`, `Esc` gibt die Tastatur an den Player zurück), gruppiert nach
  ARD/ZDF/Dritte/WDR Lokalzeit/ORF/SRF. Darunter der Knopf „▶ Livestream"
  (wechselt bei laufender Wiedergabe zu „⏹ Livestream stoppen").
- **Mitte**: Tabs *Programm (EPG)*, *Suche*, *Aufnahmen*, *Timer*.
- **Unten**: Player-Dock, die zentrale Steuerfläche: Zeitleiste mit
  In-/Out-Markern, Keyframe-Ticks, grüner Hinterlegung bereits
  heruntergeladener Zeiträume und EPG-Streifen; Transportleiste
  (Play/Pause, ±5 s, Frame vor/zurück, Stummschalten, Maximieren, Vollbild);
  darunter je nach Modus die Schnitt- bzw. Aufnahme-Zeile. Der Knopf
  rechts oben im Dock löst den Player als eigenes Fenster.
- **Statusleiste**: links die laufende Aktivität (Timeshift-Probing,
  EPG-Laden, Vorschau-Bau, Aufnahme-Meldungen); rechts Auflösung und
  Tonspur der Wiedergabe, Energie-Status („⏻ wachgehalten (2 Gründe)" bzw.
  Aufwach-Status, siehe [Energieverwaltung](#energieverwaltung)), NTP-Status
  (weicht die Systemuhr >2 s ab, erscheint eine rote Warnung) und
  Online-Indikator (rot = Netzausfall, Aufnahmen pausieren und setzen
  automatisch fort).

## Livestream, Timeshift und Aufnahme

Sender in der Liste doppelklicken (oder „▶ Livestream"), der Stream läuft
im eingebetteten Player. Im Hintergrund prüft das Programm per
Rückwärts-Probing, wie weit die Segmente auf dem CDN zurückreichen; sobald
**Timeshift bereit** ist, umfasst die Zeitleiste den ganzen verfügbaren
Zeitraum (oft viele Stunden, siehe
[Erkenntnisse](erkenntnisse.md#wie-weit-reichen-die-cdns-zurück)). Der
Livestream läuft dabei ununterbrochen weiter; erst ein Klick in die
Zeitleiste spult in die Vergangenheit. Dabei wird nichts heruntergeladen,
mpv spielt direkt vom CDN. Orientierung:

- Der **Hover-Tooltip** auf der Zeitleiste zeigt die tatsächliche
  Ausstrahlungszeit (und die laufende Sendung) unter dem Mauszeiger.
- Der **EPG-Streifen** unter der Leiste zeigt die Sendungen im Zeitraum;
  ein Klick auf eine Sendung springt an ihren Anfang (Klicks auf die
  Leiste darüber seeken normal zur Position). Abgeschnittene Sendungen
  tragen Pfeile (⇠/⇢); ein Klick auf den Pfeil richtet den Zoom exakt auf
  die Sendungsgrenze aus (der Pfeil wird zu ⇤/⇥).
- **Grün hinterlegte** Bereiche liegen bereits lokal vor: als Aufnahme
  oder (bei aktivem Cache-Modus) im Timeshift-Cache.
- „⇥ Live" (oder ein Klick ans Ende der Zeitleiste) wechselt zurück zum
  echten Livestream.

**Zoom-Ausschnitt** (Häkchen „Zoom" in der Player-Steuerung, persistent):
Bei vielen Stunden Rückschau ist die volle Zeitleiste grob. Der Zoom
blendet eine zweite, feiner skalierte Zeitleiste ein (mit EPG-Streifen,
Färbung, Marken und Tooltip wie die Hauptleiste). Ein Trichter zwischen
beiden Leisten zeigt, welchen Ausschnitt der vollen Leiste die Zoom-Leiste
abbildet; seine Grenzen lassen sich per Drag&Drop verschieben. Steht die
rechte Grenze ganz rechts, klebt sie an der Live-Kante und wandert mit;
nach links gezogen wird sie ein fester Zeitpunkt (ganz nach rechts ziehen
macht sie wieder dynamisch). Standard-Ausschnitt: die letzte Stunde.
Richtet man das Ende auf eine noch laufende Sendung aus, reicht die
Zoom-Leiste bis zu deren (zukünftigem) Ende; der noch nicht gesendete
Teil ist farblich markiert und schrumpft, bis das Sendungsende erreicht
ist.

**Cache-Modus** (Häkchen „Cache" in der Player-Steuerung, persistent):
Beim Schauen werden die gerade laufenden bzw. angesehenen Segmente lokal
gespeichert (`~/.cache/mediathek-capture/timeshift-cache/`, ein Cache pro
Sender). Spult man später zurück, um z.B. den Anfang einer Sendung zu
finden, und startet dort eine Aufnahme, werden die bereits gecachten
Segmente in die Aufnahme kopiert statt erneut geladen. Ohne Häkchen wird
weiterhin nichts heruntergeladen.

**Aufnehmen aus dem Player**: Qualität und Tonspur wählen, optional
„Aufzeichnen bis" setzen („+30 min" oder „Sendungsende" aus dem EPG),
dann „⏺ Aufnehmen". Liegt die In-Marke (`I`) in der Vergangenheit, beginnt
die Aufnahme rückwirkend dort: der bereits gesendete Teil wird über das
Namensschema nachgeladen. Ohne „Aufzeichnen bis" läuft die Aufnahme, bis
sie im Tab *Aufnahmen* mit „⏹ Stoppen" beendet wird.

Sender ohne erkennbares Namensschema oder ohne Zeitstempel in der Playlist
spielen normal live, nur ohne Rückspulen (Statusmeldung „Timeshift nicht
verfügbar").

### Tastenkürzel im Player

Die Kürzel orientieren sich an mpv. Die Tastatur liegt standardmäßig
beim Player (beim Start, nach Wiedergabe-Aktionen und nach Klick ins
Video oder auf die Zeitleiste); das Senderfilter-Feld nimmt den Fokus
nur per Klick oder `Strg+F` und gibt ihn mit `Esc` zurück:

| Taste | Wirkung |
|---|---|
| `Leertaste` | Pause/Weiter |
| `←` / `→` | 5 s zurück/vor |
| `↑` / `↓` | 60 s vor/zurück |
| `,` / `.` | Frame zurück/vor |
| `I` / `O` | In-/Out-Punkt setzen |
| `M` | Stummschalten |
| `9` / `0` | Lautstärke leiser/lauter |
| `F` / Doppelklick | Vollbild ein/aus (nur Bild, ohne Bedienelemente) |
| `Esc` | Vollbild/Maximierung verlassen |
| `Strg+F` | Senderfilter fokussieren (`Esc` gibt zurück) |
| `Strg+Q` | Anwendung beenden |

Zwei bildschirmfüllende Ansichten: **🗖 Maximieren** zeigt den Player als
rahmenloses Fenster mit allen Bedienelementen; **⛶ Vollbild** (auch `F`
oder Doppelklick ins Video) zeigt nur das Bild. `Esc` führt aus beiden
zurück ins Dock.

## Programm (EPG) und Timer

Im Tab *Programm (EPG)* zeigt die Tabelle das Tagesprogramm des links
gewählten Senders (Tag oben rechts umschaltbar, bis 7 Tage voraus; die
laufende Sendung ist fett). Eine Sendung auswählen und
„⏺ Aufnehmen / Timer anlegen" klicken:

- Sendung liegt in der **Zukunft** → es wird ein Timer angelegt.
- Sendung **läuft bereits** → die Aufnahme startet sofort, und der bereits
  gesendete Teil wird automatisch per Rückwärts-Probing nachgeladen.

Timer sind im Tab *Timer* sichtbar (Status: 🕐 geplant, ⏺ läuft, ✔ fertig,
✘ fehlgeschlagen, ⚠ verpasst). „＋ Timer anlegen" öffnet einen Dialog für
manuelle Zeiten inklusive **Sicherheitspuffer** (Vorlauf/Nachlauf, Standard
2/10 min, in der Konfiguration änderbar), so bleibt Material zum
nachträglichen Zuschneiden.

Timer laufen, solange die GUI offen ist, oder headless über `mcap daemon`.
Sie überleben Neustarts: ein beim Beenden laufender Timer setzt beim
nächsten Start fort (die Aufnahme wird in derselben Session weitergeführt,
die Lücke per Backfill geschlossen, sofern das CDN sie noch vorhält).

Vor jeder Timer-Ausführung wird die **Systemzeit per NTP geprüft** und ein
gemessener Versatz in die Startzeit eingerechnet.

## Suche: Programm und Mediatheken

Tab *Suche*, Freitext eingeben (ab 2 Zeichen, sucht automatisch):

- **Programm (EPG)**: durchsucht das Programm *aller* Sender der nächsten
  3 Tage. Die Treffer sind nach Güte sortiert, exakter Titel vor
  Titel-Präfix vor Wort-Treffer vor unscharfem Treffer (Tippfehler wie
  „biatlon" finden trotzdem Biathlon). „Timer anlegen" übernimmt Sendung,
  Sender und Zeiten direkt.
- **Mediatheken (VOD)**: durchsucht über MediathekViewWeb die Mediatheken
  aller ÖR-Sender. „Herunterladen" speichert das Video (Standard:
  `~/Videos/mediathek-capture/downloads/`); der Fortschritt erscheint als
  Balken neben dem Knopf und in der Statusleiste.

Sport- und Musiksendungen fehlen oft nachträglich in den Mediatheken -
dafür gibt es die Live-Aufnahme mit Rückwärts-Probing.

## Aufnahmen verwalten und erweitern

Tab *Aufnahmen* listet alle Sessions mit Status und Segment-Fortschritt
(Video/Audio, fehlende Segmente). Aktionen:

| Aktion | Wirkung |
|---|---|
| ▶ Abspielen | baut `preview.mkv` (verlustfreies Remux) und spielt sie im Player |
| ⏹ Stoppen | beendet eine laufende Aufnahme sauber |
| ⏪ Vorne erweitern | lädt N Minuten Vergangenheit nach, probt zuerst per binärer Suche, wie weit das CDN zurückreicht |
| ⏩ Hinten erweitern | hängt bereits gesendetes Material hinten an |
| ✂ Schneiden | öffnet die Aufnahme im Schnitt-Tab |
| 💾 Exportieren | baut die fertige MKV in `export/` |
| 🗑 Löschen | entfernt die Session samt Segment-Cache |

Nach dem Erweitern Vorschau/Export neu bauen (passiert bei „Abspielen"/
„Exportieren" automatisch). Einzelne nicht mehr abrufbare Segmente werden
übersprungen und als „fehlend" gezählt (kleiner Sprung im Bild).

Jede Aufnahme liegt unter `~/Videos/mediathek-capture/sessions/<id>/`:
`session.json` (Metadaten inkl. erkanntem URL-Schema), `segments_*.json`,
`segments/video|audio/` (der Cache), `local_*.m3u8`, `preview.mkv`, `export/`.

**Speicherverbrauch**: Heruntergeladen wird nur, was aufgenommen wird; die
Live-/Timeshift-Wiedergabe streamt direkt vom CDN (im Cache-Verzeichnis
entstehen dafür lediglich winzige Playlist-Textdateien unter
`~/.cache/mediathek-capture/timeshift/`). Aufnahmen bleiben unbegrenzt
liegen, bis sie mit „🗑 Löschen" entfernt werden; einen automatischen
Ablauf gibt es bewusst nicht.

## Schneiden und Exportieren

Der Schnitt findet direkt im Player statt (✂ bei einer Aufnahme lädt sie
dorthin):

1. Die Vorschau wird gebaut und im Player geöffnet; die Zeitleiste zeigt
   alle Keyframes als Ticks.
2. Zur gewünschten Stelle seeken, Zeitleiste anklicken/ziehen, `±5 s`,
   framegenau mit `,` (zurück) und `.` (vor), Pause mit `Leertaste`.
3. **`I`** setzt den In-Punkt, **`O`** den Out-Punkt (auch per Button);
   der markierte Bereich erscheint blau.
4. Schnittmodus wählen:
   - **Keyframe-Cut** (Standard): verlustfrei und schnell; der Anfang
     snappt auf den Keyframe *vor* dem In-Punkt (der tatsächliche
     Snap-Punkt wird angezeigt; bei den ÖR-Streams liegen Keyframes meist
     alle 2-4 s).
   - **Framegenau (Smart-Cut)**: exakter Schnitt; nur die Randstücke bis
     zum nächsten Keyframe werden re-encodiert, der Rest wird kopiert
     (nur h264/hevc).
5. Dateiname eintragen und „✂ Schneiden & Exportieren", Ergebnis liegt im
   `export/`-Ordner der Session.

## Verhalten bei Netzwerkproblemen

Kurze Timeouts (5 s Verbindungsaufbau, 10 s Lesen) sorgen dafür, dass ein
Ausfall binnen Sekunden bemerkt wird. Dann:

1. Statusleiste wird rot („offline, Aufnahmen pausiert, Reconnect läuft").
2. Laufende Downloads pausieren (kein Abbruch), die Verbindung wird alle
   5-30 s geprobt (Backoff).
3. Nach der Wiederverbindung setzen die Aufnahmen automatisch fort.
   Segmente, die währenddessen aus dem Playlist-Fenster gerutscht sind,
   werden anhand des URL-Schemas **direkt per Nummer nachgeladen**, die
   Aufnahme bleibt lückenlos, solange das CDN die Segmente noch vorhält.

## Energieverwaltung

Solange Timer anstehen oder eine Aufnahme läuft, darf das System nicht
einschlafen. Dafür gibt es drei Modi (`power_mode` in der Konfiguration):

- **`inhibit` (Default)**: Suspend wird per logind-Inhibitor blockiert
  (Fallback: `systemd-inhibit`-Subprozess), solange Timer geplant sind oder
  aufgenommen wird. Bildschirmschoner und Sperrbildschirm bleiben erlaubt.
- **`sleep_wake`**: Das System darf schlafen; beim Suspend wird per
  RTC-Alarm (`rtcwake`) ein Aufwachzeitpunkt gesetzt: nächster
  Aufnahmebeginn (inkl. Vorlaufpuffer) minus `power_wake_lead_s` (Default
  3 min). Nach dem Aufwachen werden die Timer sofort neu ausgewertet und
  die Systemuhr per NTP geprüft. Eine laufende Aufnahme hält das System
  auch in diesem Modus wach.
- **`off`**: keine Eingriffe.

**Aufwachen einrichten** (nur für `sleep_wake` nötig): `rtcwake` braucht
Root; `mcap power setup` gibt den passenden sudoers-Eintrag aus und prüft
anschließend, ob es funktioniert. `mcap power status` zeigt den aktuellen
Stand; die GUI zeigt ihn in der Statusleiste.

**Grenzen und Besonderheiten:**

- **XFCE**: xfpm (bis 4.18) prüft logind-Inhibitoren nicht und suspendiert
  als derselbe Benutzer; bis systemd 256 greift der Block-Inhibitor dann
  nicht. Deshalb wird auf XFCE automatisch zusätzlich das
  Session-PowerManagement-Inhibit gesetzt (`power_xfce_compat = "auto"`,
  abschaltbar mit `"off"`). Nebenwirkung: xfpm unterdrückt dabei u.U. auch
  Bildschirmsperre/DPMS.
- **Deckel zu**: Der Suspend-Inhibitor schützt nicht vor dem Zuklappen des
  Notebooks (logind ignoriert Inhibitoren beim Lid-Switch). Optional kann
  `power_inhibit_lid = true` einen eigenen `handle-lid-switch`-Inhibitor
  setzen; ob das greift, hängt von der Desktop-Umgebung ab (viele DEs
  behandeln den Deckel selbst).
- **Ein RTC-Alarm pro Uhr**: `rtcwake` kollidiert ggf. mit
  `suspend-then-hibernate` oder anderen Programmen, die denselben Alarm
  nutzen.

## Kommandozeile (mcap)

Alle Funktionen gibt es auch ohne GUI (`uv run mcap <befehl> --help`):

```bash
mcap channels                     # Sender auflisten
mcap info <sender>                # Qualitäten/Tonspuren zeigen
mcap record <sender> -d 30m -q 720p [--audio-lang deu] [--until 21:45]
mcap record-past <sender> --from 20:15 --to 21:45   # rückwirkend aufzeichnen
mcap timeshift <sender>           # Timeshift-Playlist für mpv erzeugen
mcap probe <sender> [--lookback 12h]     # CDN-Rückschau ermitteln
mcap extend <session> --back 60m | --to 20:15 | --forward 10m
mcap export <session> [-o datei.mkv]
mcap cut <session> --start 12.5 --end 300 [--smart]
mcap sessions                     # Aufnahmen auflisten
mcap epg <sender> [--day morgen|YYYY-MM-DD]
mcap search <text> [--vod] [--days 3]
mcap download <url> [-o datei]
mcap timer add <sender> --start "2026-07-05 20:15" --end "..." [--pre 2m --post 10m]
mcap timer add-epg <text>         # Timer aus bestem EPG-Treffer
mcap timer list | rm <id>
mcap daemon                       # Timer headless ausführen
mcap power status | setup         # Energieverwaltung prüfen/einrichten
mcap ntp                          # Systemzeit prüfen
```

Sender lassen sich per ID (`swr-rp`) oder Name (`"SWR RP"`) angeben,
Sessions per ID-Fragment (`Kurztest`).

## Konfiguration

`~/.config/mediathek-capture/config.toml` (entsteht mit Defaults):

| Schlüssel | Default | Bedeutung |
|---|---|---|
| `recordings_dir` | `~/Videos/mediathek-capture` | Ablageort |
| `pre_pad_s` / `post_pad_s` | 120 / 600 | Timer-Sicherheitspuffer (s) |
| `connect_timeout_s` / `read_timeout_s` | 5 / 10 | Netz-Timeouts |
| `downloads_per_host` | 6 | parallele Segment-Downloads |
| `probe_max_lookback_s` | 43200 | max. Rückschau beim Probing (12 h) |
| `probe_window_k` | 3 | Lücken-Toleranzfenster (n±k) |
| `timeshift_hold_back_segments` | 3 | Timeshift: Abstand zur Live-Kante (Segmente) |
| `timeshift_cache` | false | Beim Schauen Segmente lokal cachen (siehe Cache-Modus) |
| `timeshift_zoom` | false | Zoom-Ausschnitt (zweite Zeitleiste) im Player |
| `epg_ttl_s` | 21600 | EPG-Cache-Gültigkeit (6 h) |
| `ntp_server` / `ntp_warn_offset_s` | pool.ntp.org / 2.0 | NTP-Prüfung |
| `power_mode` | `inhibit` | `inhibit` / `sleep_wake` / `off` (siehe [Energieverwaltung](#energieverwaltung)) |
| `power_wake_lead_s` | 180 | Aufwach-Vorlauf vor dem Aufnahmebeginn (s) |
| `power_inhibit_lid` | false | zusätzlich Deckel-zu-Suspend blockieren (Opt-in) |
| `power_xfce_compat` | `auto` | Session-PM-Inhibit für XFCE (`auto`/`on`/`off`) |
| `power_wake_command` | `sudo -n /usr/sbin/rtcwake -m no -t {epoch}` | Kommando für den RTC-Alarm |

## Fehlerbehebung

Die GUI schreibt keine Meldungen auf die Konsole; alles (inklusive
Qt-Warnungen und mpv-/ffmpeg-Ausgaben) landet in der rotierenden Logdatei
`~/.local/state/mediathek-capture/log/gui.log` (Pfad wird beim Start
ausgegeben). Bei Problemen zuerst dort nachsehen; `mcap --verbose gui`
erhöht den Detailgrad.

- **„libmpv nicht gefunden" im Player** → `sudo apt install libmpv2` oder
  Fallback-Verzeichnis einrichten (siehe Installation).
- **GUI startet nicht (xcb-Plugin)** → `sudo apt install libxcb-cursor0`.
- **„Kein Namensschema erkannt"** → dieser Stream hat keine berechenbaren
  Segment-URLs; Aufnahme funktioniert, aber Erweitern/Probing nicht.
- **Erweitern endet früher als gewünscht** → das CDN hält ältere Segmente
  nicht mehr vor oder der Encoder wurde neu gestartet (Zeitstempel-Ordner im
  Schema); die Meldung nennt das früheste verfügbare Segment.
- **ORF-Stream spielt nicht** → Geoblocking (nur aus Österreich abrufbar);
  das EPG funktioniert trotzdem.
- **NTP nicht erreichbar** → UDP-Port 123 gefiltert; Timer laufen mit
  Systemzeit weiter (Warnung in der Statusleiste).
- **System schläft trotz Timer ein** → `mcap power status` prüfen; auf XFCE
  muss `power_xfce_compat` aktiv sein (Default `auto`), und bis systemd 256
  kann manuell ausgelöster Suspend Block-Inhibitoren umgehen (siehe
  [Erkenntnisse](erkenntnisse.md)).
- **„Aufwachen: nicht eingerichtet"** → sudoers-Eintrag fehlt;
  `mcap power setup` zeigt die nötigen Schritte.
