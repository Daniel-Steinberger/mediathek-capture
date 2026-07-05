# Changelog

Alle nennenswerten Änderungen an diesem Projekt werden hier dokumentiert.
Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/),
Versionierung nach [SemVer](https://semver.org/lang/de/).

## [1.0.0] - 2026-07-05

### Added
- AppImage-Build (`packaging/appimage/build.sh`): eigenständige Datei mit
  gebündeltem Python, PySide6-Essentials, libmpv (samt ldd-Closure) und
  statischem ffmpeg/ffprobe; ohne Argumente startet die GUI, mit Argumenten
  verhält sie sich wie `mcap`. Die Umgebungsvariable
  `MEDIATHEK_CAPTURE_LIBMPV` übersteuert das libmpv-Verzeichnis
- GUI: Mediathek-Downloads (VOD) zeigen einen Fortschrittsbalken mit
  Prozentanzeige, sowohl in der Suche als auch gespiegelt in der
  Statusleiste; ohne bekannte Videodauer läuft ein unbestimmter Balken
- GUI: Anwendungs-Icon (stilisierter Rekorder mit Timer-Uhr, Play-Dreieck
  und Aufnahmepunkt) für Fenster und Taskleiste; SVG-Quelle liegt unter
  `data/icon.svg`
- GUI: Strg+Q beendet die Anwendung (mit sauberem Shutdown), Strg+F
  fokussiert das Senderfilter-Feld
- GUI: Alle Bedienelemente (Knöpfe, Checkboxen, Auswahl- und
  Eingabefelder, Tabs) haben jetzt erklärende Tooltips; ein Test erzwingt
  die Vollständigkeit
- GUI: Abgeschnittene Sendungen im EPG-Streifen tragen Pfeile (⇠/⇢); ein
  Klick auf den Pfeil richtet den Zoom exakt auf die Sendungsgrenze aus.
  Beim Ausrichten auf das Ende einer laufenden Sendung reicht die
  Zoom-Leiste in die Zukunft; der noch nicht verfügbare Teil ist farblich
  markiert und schrumpft mit wachsender Verfügbarkeit
- GUI: Der Zoom-Trichter zeichnet S-förmige Verbindungslinien statt
  gerader Kanten
- GUI: Optionaler Zoom-Ausschnitt (Häkchen "Zoom", Option
  `timeshift_zoom`): eine zweite, feiner skalierte Zeitleiste zeigt einen
  wählbaren Ausschnitt der vollen Leiste (inkl. EPG, Färbung, Marken);
  die Grenzen werden am Trichter zwischen den Leisten gezogen, die rechte
  Grenze klebt auf Wunsch an der Live-Kante und wandert mit
- GUI: Klick auf eine Sendung im EPG-Streifen der Timeline springt an den
  Sendungsanfang (der Tooltip weist darauf hin); Klicks auf die Leiste
  darüber seeken weiterhin zur Position
- GUI: Optionaler Timeshift-Cache (Häkchen "Cache" in der Player-Steuerung,
  Option `timeshift_cache`): beim Schauen werden die Segmente lokal
  gespeichert und in der Timeline grün hinterlegt; eine spätere Aufnahme
  über denselben Zeitraum übernimmt sie per Kopie statt sie erneut zu
  laden. Bei Qualitätswechsel wird der Cache des Senders verworfen
- GUI: Die Konsole bleibt bei `mcap gui` leer. Python-Logging,
  Qt-Meldungen (z.B. DBus-/Theme-Warnungen) und stderr-Ausgaben von
  C-Bibliotheken (libmpv/ffmpeg, z.B. "Cannot load libcuda.so.1") landen
  in einer rotierenden Logdatei
  (`~/.local/state/mediathek-capture/log/gui.log`); der Pfad wird beim
  Start ausgegeben
- GUI: Timeshift im Player. Beim Start eines Livestreams wird im
  Hintergrund per CDN-Probing ermittelt, wie weit Segmente in die
  Vergangenheit reichen; danach lässt sich über die Timeline beliebig
  zurückspulen ("⇥ Live" springt zurück an die Live-Kante). Die In-Marke
  in der Vergangenheit wird beim Aufnehmen als Startzeitpunkt verwendet
  (rückwirkender Download); "Sendungsende" setzt das Aufnahme-Ende aus
  dem EPG. Ist kein Namensschema/Zeitanker erkennbar, läuft die normale
  Live-Wiedergabe ohne Rückspulen weiter
- GUI: Die Player-Timeline zeigt einen Hover-Tooltip mit der tatsächlichen
  Ausstrahlungszeit, hinterlegt bereits heruntergeladene Zeiträume grün und
  blendet unter der Leiste einen EPG-Streifen mit den Sendungen ein
- GUI: Aufnahme direkt aus dem Player. Der Aufnahmeknopf sitzt jetzt in der
  Player-Steuerung (mit Qualitäts- UND Tonspurwahl) statt in der
  Senderliste; "Aufzeichnen bis" beendet eine Live-Aufnahme zum gewählten
  Zeitpunkt (Schnellknopf "+30 min")
- GUI: Der Vorschau-Knopf heißt jetzt "Livestream" und wechselt bei
  laufender Wiedergabe zu "⏹ Livestream stoppen"
- Aufnahme mit Startpunkt in der Vergangenheit: `mcap record-past <sender>
  --from ... --to ...` lädt bereits gesendetes Material rückwirkend über
  das Namensschema (per Probing auf das älteste verfügbare Segment
  geklemmt); liegt das Ende in der Zukunft, läuft ab sofort die
  Live-Aufnahme und der Anfang wird nach Aufnahmeende ergänzt
- Timeshift-Vorschau ohne Download: `mcap timeshift <sender>` erzeugt eine
  lokale VOD-Playlist, die per CDN-Probing alle noch verfügbaren Segmente
  vom ältesten bis zur Live-Kante referenziert; mpv kann damit über den
  gesamten Zeitraum in die Vergangenheit seeken. Neue Option
  `timeshift_hold_back_segments` (Abstand zur Live-Kante, Default 3)
- GUI: Zwei bildschirmfüllende Player-Ansichten: 🗖 Maximieren (rahmenloses
  Fenster mit Bedienelementen, Taskleiste bleibt sichtbar) und ⛶ Vollbild
  (echtes randloses Vollbild wie bei mpv, nur das Bild, verdeckt auch die
  Taskleiste; Taste F oder Doppelklick ins Video, Esc beendet beide)
- GUI: Tastenkürzel im Player nach mpv-Vorbild (Space Pause, Pfeil
  links/rechts 5 s, hoch/runter 60 s, ,/. Frame-Schritte, M stumm,
  9/0 Lautstärke, I/O Marken); sie greifen, sobald der Player den Fokus
  hat (Klick ins Video)
- GUI: Statuszeile im Player mit Auflösung und Tonspur-Info,
  Stummschalt-Knopf in der Transportleiste
- GUI: Der Knopf zum Lösen des Playerfensters (Dock) hat jetzt einen
  Tooltip ("Playerfenster lösen")

### Changed
- GUI: Die Tastatur liegt standardmäßig beim Player; das
  Senderfilter-Feld nimmt den Fokus nur noch per Klick oder Strg+F und
  gibt ihn mit Esc an den Player zurück
- GUI: Die Statusmeldungen des Players (Timeshift-/EPG-/Export-Fortschritt)
  und die Auflösungs-/Tonspur-Info stehen jetzt in der unteren
  Statusleiste (links Aktivität, rechts A/V-Info neben Energie/NTP/online)
  statt in eigenen Zeilen im Player
- GUI: Der Schnitt-Tab ist in den Player gewandert. In-/Out-Punkte,
  Keyframe-Snap-Hinweis, Smart-Cut und Export befinden sich jetzt direkt
  unter der Player-Timeline; "✂ Schneiden" im Aufnahmen-Tab lädt die
  Aufnahme in den Player
- **Energieverwaltung**: Suspend wird blockiert, solange Timer anstehen oder
  eine Aufnahme läuft (logind-Inhibitor über dbus-fast, Fallback
  `systemd-inhibit`; Bildschirmschoner/Lockscreen bleiben erlaubt). Auf XFCE
  wird automatisch zusätzlich das Session-PowerManagement-Inhibit gesetzt
  (Same-UID-Lücke bis systemd 256). Alternativ `power_mode = "sleep_wake"`:
  das System darf schlafen und wacht per RTC-Alarm (`rtcwake`) rechtzeitig
  vor dem nächsten Timer auf; nach dem Resume werden Timer sofort neu
  ausgewertet und die Uhr per NTP geprüft. Neue Befehle `mcap power status`
  und `mcap power setup` (sudoers-Anleitung), Energie-Status in der
  GUI-Statusleiste, Optionen `power_mode`, `power_wake_lead_s`,
  `power_inhibit_lid`, `power_xfce_compat`, `power_wake_command`
- Vollständige Testsuite (336 Tests) mit **100% Branch-Coverage** als
  erzwungener Pflicht (pytest-cov, `fail_under = 100`, Pre-Commit-Gate);
  Test-Infrastruktur: Fake-HLS-CDN über httpx.MockTransport, echte
  ffmpeg-Mini-Clips, pytest-qt offscreen mit Fake-mpv

### Fixed
- GUI: Der Sprung in die Vergangenheit öffnete spürbar langsam (mpv/ffmpeg
  proben am Anfang der 12-h-Playlist). Beim Wechsel wird jetzt ein
  Playlist-Fenster ab kurz vor der Zielposition geschrieben, das sofort
  öffnet; die Statusleiste meldet den Quellwechsel ("Öffne Timeshift bei
  HH:MM:SS ..."), bis das erste Bild da ist
- GUI: Die Tastatur-Seeks (Pfeiltasten) und die ±5s-Knöpfe konnten im
  Timeshift nicht vor den Startzeitpunkt des Livestreams zurückspulen
  (mpv kennt nur den eigenen Puffer). Rücksprünge über den Puffer hinaus
  wechseln jetzt automatisch auf die Timeshift-Playlist
- GUI: Nach dem Verlassen von Vollbild/Maximierung lag der Tastaturfokus
  nicht mehr beim Player und ließ sich per Klick ins Video nicht
  zurückholen (das native mpv-Fenster schluckt Mausklicks, bevor Qt sie
  sieht). Der Fokus wird jetzt beim Betreten/Verlassen explizit gesetzt,
  und Klicks/Doppelklicks auf die Videofläche kommen über mpvs
  Input-System zurück (Klick fokussiert, Doppelklick toggelt Vollbild)
- GUI: Der Livestream fror kurz ein, sobald der Timeshift bereit war
  (automatischer Wechsel auf die große Timeshift-Playlist). Die Wiedergabe
  bleibt jetzt ununterbrochen auf dem Livestream; erst ein Seek in die
  Vergangenheit wechselt auf die Timeshift-Playlist, "⇥ Live" wechselt
  zurück zum echten Livestream
- GUI: Der Vollbildmodus des Players zeigte das Bild nicht bildschirmfüllend
  (xfwm4 verweigert Vollbild für schwebende Dock-Fenster). Das Player-Panel
  wandert jetzt fürs Vollbild in ein eigenes rahmenloses Fenster in
  Bildschirmgröße und danach zurück ins Dock
- GUI: Der Tooltip des Dock-Knopfs zeigt jetzt zustandsabhängig
  "Playerfenster lösen" bzw. "Playerfenster andocken"
- GUI stürzte beim Start mit `mcap gui` reproduzierbar mit SIGSEGV ab
  (im mpv-Player-Widget), sobald das System-Locale ein anderes
  Dezimaltrennzeichen als `C` nutzt (z.B. `en_US.UTF-8`, `de_DE.UTF-8`).
  Ursache: Qt setzt bei der `QApplication`-Erzeugung `LC_ALL` neu und
  überschreibt damit das zuvor gesetzte `LC_NUMERIC=C`; libmpv segfaultet
  dann beim locale-abhängigen Parsen seiner Options-Strings. `LC_NUMERIC=C`
  wird jetzt unmittelbar vor der `mpv.MPV()`-Konstruktion erneut erzwungen
- Smart-Cut scheiterte bei Streams mit Profil "Constrained Baseline" oder
  "High 4:2:2" (ungültiger libx264-Profilname); Profile werden jetzt
  normalisiert und unbekannte übersprungen
- GUI: Aufnahme-Task wurde nicht referenziert und konnte vom Garbage
  Collector abgeräumt werden

### Changed
- Konsequente Typisierung eingeführt: ty (Astral) als blockierender
  Typcheck über src und tests im Pre-Commit-Hook; ruff-ANN-Regeln erzwingen
  vollständige Annotationen in src. Dabei behoben: Qt6-Enums auf scoped
  Form modernisiert, None-Guards für `QTableWidget.item()`,
  `TimerManager.list()` zu `list_jobs()` umbenannt (builtin-Beschattung),
  QDateTime-Konstruktion im Timer-Dialog stub-konform
- Lint-Regelgruppen B, PLE, LOG, G, DTZ und RUF aktiviert (TC bewusst nicht);
  Funde behoben: `zip(strict=True)` in der Schema-Erkennung, explizite
  Zeitzonen statt naiver `datetime.now()`/`date.today()`, asyncio-Task-
  Referenzen in der GUI, Exception-Chaining
- Gedankenstriche repo-weit durch Komma bzw. ASCII-Bindestrich ersetzt
  (auch rückwirkend in der Git-History)
- Codebasis auf ruff umgestellt: Single-Quote-Stil, sortierte Imports
  (alle top-of-file bis auf dokumentierte Ausnahmen), line-length 100
- Formatierung wird automatisch erzwungen: Git-Pre-Commit-Hook
  (`.githooks/pre-commit`, Aktivierung: `git config core.hooksPath .githooks`)

## [0.1.0] - 2026-07-03

Erste funktionsfähige Version.

### Added
- Senderliste mit ~45 ÖR-Livestreams (ARD, ZDF, Dritte, WDR Lokalzeit, ORF,
  Arte, 3sat, KiKA, DW), mitgeliefert als `data/channels.json`
- Segmentbasierte Live-Aufnahme mit Session-Cache (wiederaufnehmbar),
  Qualitäts- und Tonspurwahl aus der Master-Playlist
- Namensschema-Erkennung der Segment-URLs auf Basis der monotonen
  `MEDIA-SEQUENCE` (affine Zähler, umlaufende Ringzähler, Blockordner)
- Rückwärts-Probing: binäre Suche mit Lücken-Toleranz nach dem ältesten noch
  auf dem CDN liegenden Segment; Aufnahmen lassen sich damit vorne über das
  Playlist-Fenster hinaus verlängern (`mcap extend --back`), hinten via
  `--forward`
- EPG für ARD-Familie, ZDF (Futura-Endpunkt), ORF (tvthek-API) und SRF
  (SRG Integration Layer) mit SQLite-Cache
- Freitext-Suche über das Programm aller Sender mit Stufen-Ranking
  (exakt > Präfix > Substring > fuzzy via rapidfuzz); VOD-Suche über
  MediathekViewWeb inkl. Download
- Timer-Aufnahmen mit NTP-Prüfung der Systemzeit, konfigurierbarem Vor-/
  Nachlaufpuffer, Neustart-Recovery und automatischem Nachladen des
  verpassten Anfangs per Probing
- Netzausfall-Toleranz: kurze Timeouts, Offline-Erkennung, automatischer
  Reconnect mit Backoff, lückenloser Segment-Backfill nach Wiederverbindung
- Export des Segment-Caches zu MKV (verlustfreies Remux); Zuschnitt als
  Keyframe-Cut (verlustfrei) oder Smart-Cut (framegenau, nur Ränder
  re-encodiert)
- GUI (PySide6 + qasync): Senderliste, EPG, Suche, Aufnahmen-, Timer- und
  Schnitt-Tab, eingebetteter mpv-Player mit Timeline, In-/Out-Markern und
  Frame-Steps; Statusleiste mit NTP- und Online-Anzeige
- CLI `mcap` mit record/probe/extend/export/cut/epg/search/download/
  timer/daemon/ntp/gui
- Fallback-Loader für lokal (ohne Root) entpackte libmpv/libxcb-cursor
- Testsuite (22 Tests): Schema-Erkennung, Prober, Ranking, Netz-Resilienz
