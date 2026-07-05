# Technische Erkenntnisse

Findings aus Entwicklung, Recherche und Live-Tests (Stand 2026-07-03).
Diese Datei wird fortgeschrieben, wenn neue Erkenntnisse dazukommen.

## Segment-Namensschemata der Livestreams

**Die Dateinamen-Zähler sind nicht monoton.** Beim SWR (und baugleichen
Akamai-Setups) läuft der Zähler im Dateinamen alle 2000 Segmente um und der
Blockordner zählt weiter:

```
.../20260624T140946/master-1080p-5000/00100/master-1080p-5000_01999.ts
.../20260624T140946/master-1080p-5000/00100/master-1080p-5000_02000.ts
.../20260624T140946/master-1080p-5000/00101/master-1080p-5000_00001.ts   ← Umlauf
```

Verlässlich monoton ist die HLS **`EXT-X-MEDIA-SEQUENCE`** (Pflichtfeld,
zählt pro Segment +1). Daraus ergibt sich das Modell in
`probing/schema.py`: jede variable Zahlengruppe der URL ist eine Funktion
der Sequenznummer n -

| Typ | Formel | Beispiel |
|---|---|---|
| affine | `v = n + b` | einfacher Durchzähler |
| ring | `v = ((n + a) % M) + b` | SWR-Dateiname: `((n-1) % 2000) + 1` |
| div | `v = ((n + a) // D) + b` | SWR-Blockordner: `(n-1) // 2000` |

Der konstante Zeitstempel-Ordner (`20260624T140946`) ist der
**Encoder-Start**: davor existiert ein anderer, nicht erratbarer Ordnername -
dort endet die Rückwärts-Reichweite prinzipiell.

Zero-Padding ist nur erkennbar, wenn im Playlist-Fenster eine führende Null
vorkommt; sonst wird unpadded formatiert (Heuristik in `_column_width`).

## Wie weit reichen die CDNs zurück?

Live-Playlists zeigen nur ein Fenster (SWR: ~2 h / 1800 Segmente, für eine
Live-Playlist ungewöhnlich groß). Die Segmentdateien bleiben aber deutlich
länger abrufbar: Beim SWR waren im Test **mehr als 8 Stunden** rückwirkend
ladbar (Probing-Limit erreicht, tatsächliche Grenze lag noch weiter zurück).
Das Rückwärts-Probing findet die Grenze mit ~50-120 HEAD-Requests
(exponentielles Bracketing + binäre Suche + Feinabtastung, Lücken-tolerant
über ein n±3-Fenster).

`EXT-X-PROGRAM-DATE-TIME` liefert die Zuordnung Segmentnummer ↔ Uhrzeit;
die `m3u8`-Bibliothek schreibt sie als `current_program_date_time` pro
Segment fort.

## ffmpeg-Fallstricke

**Matroska-Seek mit Stream-Copy:** `ffmpeg -ss X -to Y -i datei.mkv -c copy`
(Input-Seeking) landet auf dem Cue-Punkt *vor* X. Ergebnis im Test: jedes
Stück 2 s zu lang und A/V versetzt (Video-PTS begann bei 2.0, Audio bei 0).
Lösung:

- **Copy-Schnitt**: Output-Seeking, `-i datei -ss X -to Y -c copy`.
  Die Datei wird bis X nur demuxt (kein Decoding, schnell) und paketgenau
  geschnitten.
- **Re-Encode-Randstücke (Smart-Cut)**: schneller Input-Seek auf einen
  Keyframe *vor* dem Ziel (eine Cue-Position Sicherheitsabstand), dann
  akkurater Output-Trim (`-ss <rest> -t <dauer>`); Audio an den Rändern
  mit-encodieren (AAC), weil Audio-Copy beim Seeken versetzt.

**Großes Playlist-Fenster ≠ Aufnahmestart:** Ein Live-Recorder darf beim
ersten Abruf nur Segmente ab „jetzt" (bzw. `target_start`) übernehmen und
muss ab dann die kleinste bekannte Nummer als Untergrenze halten, sonst
saugt er bei jedem Poll das komplette 2-h-Fenster ein.

**Zusammenbau getrennter Spuren:** Pro Spur eine lokale VOD-m3u8 erzeugen
(EXTINF je Segment, `EXT-X-ENDLIST`, ggf. `EXT-X-MAP`) und mit
`-allowed_extensions ALL -protocol_whitelist file,crypto,data` als zwei
Inputs remuxen, behandelt MPEG-TS und fMP4 einheitlich, A/V-Alignment über
das gemeinsame Zeitfenster.

## EPG-Quellen (verifiziert 2026-07-03)

| Familie | Endpunkt | Hinweise |
|---|---|---|
| ARD | `https://programm-api.ard.de/program/api/program?day=YYYY-MM-DD&channelIds=<id>` | ohne Auth; channelIds: daserste, br, hr, mdr, ndr, radiobremen, rbb, sr, swr, wdr, one, arte, kika, 3sat, alpha, tagesschau24, phoenix. `timeSlots` ist eine Liste von Tagesabschnitts-Listen; Zeiten in `beginNet`/`broadcastEnd` |
| ZDF | `https://zdf-prod-futura.zdf.de/mediathekV2/live-tv/YYYY-MM-DD` | ohne Auth; `epgCluster[]` mit Kanälen ZDF, ZDFinfo, ZDFneo, 3sat, KI.KA, PHOENIX, arte; Zeiten deutsch formatiert (`"03.07.2026 07:05"`, Europe/Berlin). **`api.zdf.de` (alter Weg mit API-Key) liefert 403** |
| ORF | `https://api-tvthek.orf.at/api/v4.3/schedule/YYYY-MM-DD` und `/livestreams` | HTTP Basic mit öffentlichem App-Key (`orf_on_v43:jFRs…`, kann mit App-Versionen rotieren). `/livestreams` liefert das Kanal-Mapping (orf1=1180, …) und Nah-Zukunft; Zukunftstage darüber hinaus liefert die API nicht. Streams teils `right: austria` (Geoblocking), EPG frei |
| SRF | `https://il.srgssr.ch/integrationlayer/2.0/srf/programGuide/tv/byDate/YYYY-MM-DD.json` | ohne Auth (der offizielle Weg über developer.srgssr.ch mit Key ist unnötig) |
| VOD-Suche | `POST https://mediathekviewweb.de/api/query` | JSON-Body mit **Content-Type `text/plain`** |

## GUI / Systemumgebung

- python-mpv (wid-Embedding): Container-Widget braucht
  `WA_DontCreateNativeAncestors` + `WA_NativeWindow`; vor mpv-Init zwingend
  `locale.setlocale(LC_NUMERIC, "C")`; unter Wayland `QT_QPA_PLATFORM=xcb`
  erzwingen (XWayland). mpv-Property-Observer laufen im mpv-Thread →
  nur Qt-Signale emittieren (threadsafe), keine Widgets anfassen.
- Qt ≥6.5 braucht `libxcb-cursor0` für das xcb-Plugin.
- Ohne Root lassen sich fehlende Bibliotheken (libmpv2, libxcb-cursor0) per
  `apt-get download` + `dpkg-deb -x` entpacken und vor Qt/mpv-Import mit
  `ctypes.CDLL(..., RTLD_GLOBAL)` vorladen, dlopen findet sie dann über den
  SONAME. (LD_LIBRARY_PATH zur Laufzeit zu setzen funktioniert NICHT, glibc
  liest es nur beim Prozessstart.)
- qasync: ein einziger asyncio-Loop im Qt-Loop; `asyncio.create_task` erst
  aufrufen, wenn der Loop läuft (im Konstruktor via `QTimer.singleShot(0, …)`
  aufschieben).

## Timeshift und Player-Umbau (2026-07-04)

- **Timeshift ohne Download über eine generierte VOD-Playlist**: Aus dem
  erkannten SegmentTemplate und dem Probing-Ergebnis wird eine lokale m3u8
  erzeugt, die alle CDN-Segmente vom ältesten verfügbaren bis zur
  Live-Kante mit absoluten https-URLs referenziert. mpv spielt daraus
  direkt und kann über den ganzen Zeitraum seeken. Bewusst VOD +
  explizites Neuschreiben (`refresh_timeshift`) statt einer
  EVENT-Playlist: mpv lädt lokale Datei-Playlists nicht selbst nach, und
  ein Hintergrund-Appender bräuchte Lifecycle-Management. Der Refresh
  übernimmt zugleich rotierte Token-Queries.
- Der ffmpeg-hls-Demuxer in mpv verweigert lokale Playlists mit
  http(s)-Segmenten ohne
  `demuxer-lavf-o=protocol_whitelist="file,http,https,tcp,tls,crypto,data"`.
  Achtung: `demuxer-lavf-o` ist eine Key-Value-Liste, der Wert muss wegen
  der Kommas **gequotet** werden, sonst lehnt libmpv die Option beim Init
  mit `Invalid value` (Fehlercode -7) ab und `mpv.MPV(...)` wirft.
- Bei getrennter Tonspur genügt eine lokale **Master-Playlist** mit
  `EXT-X-MEDIA`-Audio-Gruppe und `EXT-X-STREAM-INF`; mpv kombiniert
  Video- und Audio-Playlist selbst (kein Muxing nötig).
- Da die generierte Playlist uniforme `EXTINF`-Dauern hat, ist die
  Zuordnung Playlist-Position ↔ Wanduhr eine exakte Lineartransformation
  (`time_at(pos) = start_time + pos`), Grundlage für Timeline-Tooltip,
  EPG-Streifen und Aufnahme ab In-Marke.
- **Einstiegsposition**: ein `seek()` direkt nach `play()` geht verloren,
  solange mpv noch lädt; stattdessen die mpv-Option `start` vor dem
  Abspielen setzen.
- **mpv-Dauer hinkt der Live-Kante hinterher**: die Timeline nutzt die von
  der TimeshiftSource gemeldete Dauer als Untergrenze
  (`TransportBar.min_duration`).
- **Mausklicks auf der wid-eingebetteten Videofläche erreichen Qt nicht**:
  X11 liefert sie an das tiefste Kindfenster (mpvs), sie propagieren nicht
  zum Qt-Widget hoch. `mousePressEvent`/`mouseDoubleClickEvent` auf dem
  MpvWidget feuern also nur, wenn kein Video läuft. Lösung: Klicks über
  mpvs Input-System zurückholen (`register_key_binding('MBTN_LEFT', ...)`
  bzw. `MBTN_LEFT_DBL`); die Callbacks laufen im mpv-Thread, dort nur
  Qt-Signale emittieren.
- **wid-Embedding und Vollbild** (auf XFCE/X11 verifiziert): Das native
  mpv-Fenster übersteht Reparenting zwischen Top-Levels (Floating des
  Docks ebenso wie das Umhängen des Panels), die wid bleibt gültig.
  Vollbild über das Dock funktioniert dagegen NICHT: xfwm4 verweigert
  `_NET_WM_STATE_FULLSCREEN` für schwebende Dock-Fenster (der
  Qt-windowState meldet Vollbild, die Geometrie bleibt klein), und
  QDockWidget verwaltet seine Window-Flags intern, direkte
  `setWindowFlag`-Manipulation am Dock ist unzuverlässig (Flags
  "wandern" bei setFloating). Funktionierender Ansatz: das PlayerPanel
  in ein eigenes Top-Level-Fenster umhängen und danach per
  `dock.setWidget(panel)` zurückholen (per Screenshot-Pixeltest bestätigt,
  mpv rendert dabei weiter). Dabei gelernt:
  - Ein rahmenloses Fenster mit `setGeometry(screen)` liegt UNTER dem
    Desktop-Panel (Strut/always-on-top der Taskleiste). Echtes Vollbild
    über allem braucht `showFullScreen()` auf einem normalen
    `Qt.Window`-Fenster, das honoriert xfwm auch.
  - Beim Verlassen des Vollbilds stellt xfwm asynchron die gemerkte
    Normalgröße wieder her; ein sofortiges `setGeometry` wird
    überschrieben (per `QTimer.singleShot` nachziehen).
  - Für randloses Video die Layout-Margins des Panels im Vollbild auf 0
    setzen (verifiziert: 100 % der Bildschirm-Randpixel sind Videoinhalt).
- **Kein paralleler Backfill während einer laufenden Aufnahme**: der
  LiveRecorder persistiert seine Segmentliste periodisch als Ganzes und
  würde parallel ergänzte Alt-Segmente überschreiben; Backfill daher
  sequenziell nach `recorder.run()` (wie bei den Timern).

## Energieverwaltung (validiert 2026-07-04)

- **Wachhalten**: logind `Inhibit(what, who, why, mode)` auf dem System-Bus
  liefert einen Unix-FD; der Lock lebt, solange der FD offen ist
  (crash-sicher). `what=sleep, mode=block` blockiert Suspend inkl.
  Idle-Suspend der DEs, lässt Screensaver/Lockscreen aber unangetastet
  (das täte nur `what=idle`, das wir bewusst nicht nehmen).
- **Same-UID-Lücke**: Bis systemd 256 umgeht logind Block-Inhibitoren, wenn
  der Suspend per D-Bus vom selben User kommt (Fix in systemd 257,
  PR #30307). XFCE xfpm 4.18 (Ubuntu 24.04) prüft Inhibitoren selbst nicht
  und suspendiert als selber User → auf XFCE zusätzlich
  `org.freedesktop.PowerManagement.Inhibit` auf dem Session-Bus setzen
  (von xfpm respektiert; unterdrückt dort u.U. auch Lock/DPMS).
- **Lid-Switch**: `block:sleep` schützt NICHT vor Deckel-zu
  (`LidSwitchIgnoreInhibited=yes` ist logind-Default); dafür braucht es
  einen separaten `handle-lid-switch`-Inhibitor, und DEs übernehmen das
  Lid-Handling teils selbst → nur als Opt-in anbieten.
- **Aufwachen**: Es gibt keine unprivilegierte Wake-API (kein
  CAP_WAKE_ALARM für User-Prozesse, `WakeSystem=true` nur in System-Units,
  keine logind-Wake-API bis mindestens systemd 258). Etablierter Weg
  (MythTV-Praxis): `sudo -n rtcwake -m no -t <epoch>` mit
  sudoers-NOPASSWD-Eintrag. Muster: dauerhafter `delay:sleep`-Inhibitor +
  `PrepareForSleep`-Signal; bei `true` Alarm setzen und den Delay-Lock
  freigeben (Budget: `InhibitDelayMaxSec`, 5 s), bei `false` Lock neu
  nehmen. Achtung: pro RTC nur EIN Alarm (Kollision z.B. mit
  suspend-then-hibernate); die RTC-Zeitbasis (UTC/lokal) regelt rtcwake
  über /etc/adjtime selbst.
- **CLOCK_MONOTONIC steht im Suspend still**: `asyncio.sleep(<lange Zeit>)`
  verschläft dadurch Deadlines (CPython-Wontfix #106940). Kurze
  Poll-Intervalle (unsere 2-s-Schleife im TimerManager) sind suspend-sicher;
  nach dem Resume werden Timer sofort neu evaluiert und die NTP-Prüfung
  erzwungen (checked_at-Reset).
- **dbus-fast** ist die richtige D-Bus-Bibliothek für den headless Daemon:
  asyncio-nativ, FD-Passing über `negotiate_unix_fd=True`
  (`reply.unix_fds[reply.body[0]]`). jeepney kann unter asyncio keine FDs,
  QtDBus würde den Daemon an Qt koppeln. Fallback ohne D-Bus:
  `systemd-inhibit ... sleep infinity` als Kindprozess halten.

## Erkenntnisse aus dem Testausbau (100% Coverage, 2026-07-04)

Beim Vertesten der gesamten Codebasis (22 auf 336 Tests) gefundene echte
Fehler und Lehren:

- **libx264-Profilnamen**: ffprobe meldet Profile wie "Constrained
  Baseline" oder "High 4:2:2"; naives lower/strip ergibt ungültige
  libx264-Namen (`constrainedbaseline`), der Smart-Cut bricht ab. Lösung:
  Normalisierung gegen eine Whitelist (`baseline, main, high, high10,
  high422, high444`), "Constrained"-Präfix entfernen, Unbekanntes
  weglassen (ffmpeg/cut.py::_x264_profile). Betrifft reale Streams.
- **set-Iteration ist nichtdeterministisch**: Die Ring-Erkennung probierte
  Basiswert-Kandidaten aus einem `set`, je nach Hash-Seed andere
  Reihenfolge. Beim sichtbaren Umlauf ist der Basiswert beweisbar
  `min(vals)`; der Kandidaten-Loop wurde durch diese Herleitung ersetzt.
- **Tote Zweige lieber löschen als vertesten**: `except CONNECTIVITY_ERRORS`
  im Prober war unerreichbar (monitor.guarded schluckt Netzfehler intern);
  der `n in segs`-Check im Backfill ebenso (Range beginnt oberhalb von
  `max(segs)`). Branch-Coverage deckt solche Leichen zuverlässig auf.
- **Leere HTTP-200-Antworten**: Der Segment-Downloader wertet 200 ohne
  Body korrekt als Fehlschlag, Mocks müssen Inhalte liefern, sonst testet
  man den falschen Pfad.
- **Matroska + `-ss` (Input-Seek) landet auf Cue-Punkten**, bereits oben
  dokumentiert, durch die ffmpeg-Integrationstests jetzt dauerhaft
  abgesichert (exakte Dauer-Assertions auf echte Mini-Clips).
- **Qt/asyncio testbar machen**: `asyncio.create_task` in QObject-Konstruktoren
  vermeiden (kein laufender Loop); Fire-and-forget-Coroutinen hinter einer
  kleinen Indirektion (`run_bg`) halten, die Tests synchron ersetzen können;
  mpv über eine Fake-Klasse mit identischer API testen statt libmpv zu laden.
- **Qt setzt das Locale zurück und bringt libmpv zum Absturz**: `mcap gui`
  segfaultete beim Start (Backtrace: `mpv_set_option_string` -> `mpv_set_option`
  aus `mpv.MPV.__init__`), begleitet von der mpv-Meldung "Non-C locale
  detected". `LC_NUMERIC=C` wurde zwar beim Modulimport und in
  `_prepare_environment()` gesetzt, aber die `QApplication`-Erzeugung ruft
  intern `setlocale(LC_ALL, "")` auf und stellt das Umgebungs-Locale
  (`en_US.UTF-8`) wieder her. libmpv 2.2 parst seine Options-Strings mit
  locale-abhängigem `strtod` und segfaultet bei nicht-`C`-Locale. Lösung:
  `locale.setlocale(locale.LC_NUMERIC, 'C')` unmittelbar vor `mpv.MPV()` in
  `MpvWidget.__init__` (der einzige Punkt garantiert nach Qts Locale-Reset).
  Diagnose per `gdb -batch -ex run -ex bt --args python .venv/bin/mcap gui`.

## Verifikations-Ergebnisse (0.1.0)

- 30-s-/24-s-Testaufnahmen SWR: A/V-Spuren segmentgenau synchron
  (identische Nummernbereiche), Export exakt passend (20.000 s für
  5 Segmente à 4 s).
- `extend --back 2m`: +30 Segmente je Spur, Export nahtlos 140 s.
- Timer-Test: NTP-Offset −0.01 s, Start pünktlich mit 30 s Vorlauf,
  Export exakt 100 s (Sendung + Puffer), Status `done`.
- Keyframe-Cut 10→70 s: 60.015 s; Smart-Cut 11→69.5 s: 58.586 s,
  Decode-Check fehlerfrei.
- Suche „tagesschau": exakte Titel über alle Sender vor Fuzzy-Treffern;
  VOD-Suche lieferte direkte MP4-Links (Rockpalast/WDR).

## AppImage-Packaging (2026-07-05)

- **python-mpv findet gebündeltes libmpv nicht über LD_LIBRARY_PATH**:
  `ctypes.util.find_library('mpv')` fragt den ldconfig-Cache des Systems ab
  (die gcc/ld-Fallbacks fehlen auf Zielsystemen). Lösung: der bestehende
  Preload-Mechanismus in `mpv_widget._preload_local_libmpv` (CDLL mit
  RTLD_GLOBAL + find_library-Monkeypatch) wird per Umgebungsvariable
  `MEDIATHEK_CAPTURE_LIBMPV` auf das Bundle-Verzeichnis gelenkt; das
  AppRun-Skript setzt sie auf `usr/lib`.
- **Bibliotheks-Closure statt Handauswahl**: libmpv zieht >200 Bibliotheken
  nach sich; `ldd` liefert den kompletten aufgelösten Baum in einem Aufruf.
  Gebündelt wird alles außer der offiziellen pkg2appimage-Excludelist
  (glibc, GL-Stack, X11-Basis bleiben Sache des Zielsystems). libxcb-cursor
  muss trotz `libxcb*`-Nähe mit hinein (fehlt auf vielen Systemen, Qt-xcb-
  Plugin lädt es per dlopen, das respektiert LD_LIBRARY_PATH).
- **PySide6-Essentials statt pyside6**: die GUI nutzt nur QtCore/QtGui/
  QtWidgets; `uv export --frozen` liefert die gelockten Versionen, gefiltert
  um `pyside6==`/`pyside6-addons==`, das spart mehrere hundert MB.
  Installation in die kopierte uv-Standalone-CPython per
  `uv pip install --python ... --break-system-packages --no-deps`.
- **Statisches ffmpeg** (johnvansickle.com) statt System-ffmpeg plus
  Closure: ein Binary ohne Abhängigkeiten, ffprobe liegt im selben Tarball.
- Verifiziert: CLI (`--help`), GUI-Start mit frischem HOME auf DISPLAY=:0.0,
  Livestream-Decode (H.264, 720p) über das gebündelte libmpv mit vo=null.
