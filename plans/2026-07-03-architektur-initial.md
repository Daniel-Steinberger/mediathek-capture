# mediathek-capture, Python-GUI zum Aufzeichnen & Herunterladen aus ÖR-Mediatheken/Livestreams

## Kontext

Der Nutzer hat mehrere Shell-/Python-Entwürfe (`~/Videos/Holenz/*.py`, `~/Videos/*.sh`), die einzeln bereits funktionieren: ffmpeg-Download von m3u8, Segment-Download per Namensschema-Template, Playlist-Parsing mit `EXT-X-PROGRAM-DATE-TIME`, CLI-Timer-Aufnahme mit Senderliste (~45 ÖR-Sender). Daraus soll ein integriertes Desktop-Programm werden: Senderwahl, EPG, Fuzzy-Suche über alle Programme, Live-Aufnahme, Timer mit NTP-Check und Sicherheitspuffer, und als Kernfeature das **Rückwärts-Probing**: Livestream-Segmente sind systematisch benannt, per binärer Suche wird ermittelt, wie weit zurück Segmente noch auf dem CDN liegen, so lassen sich Aufnahmen rückwirkend über das Playlist-Fenster (~2 h) hinaus verlängern und zu spät gestartete Aufnahmen vorne ergänzen. Vorschau, framegenaues Seeken und Zuschnitt gehören dazu.

**Entschieden mit dem Nutzer:** PySide6 + eingebettetes libmpv (python-mpv) · EPG für ARD-, ZDF-Familie **und** ORF/SRF · Trimmen: Keyframe-Cut (Standard) + framegenauer Smart-Cut (optional) · uv + pyproject.toml, Python ≥3.11, src-Layout · Zielplattform Linux.

**Zusatzanforderung:** Netzwerkunterbrechungen müssen schnell (kurze Timeouts) erkannt werden; laufende Aufnahmen gehen in einen Reconnect-Modus, prüfen periodisch die Verbindung und setzen automatisch fort. Verpasste Segmente werden nach Reconnect anhand der Segmentnummern lückenlos nachgeladen (gleicher Mechanismus wie Probing).

## Verifizierte externe Endpunkte (Recherche 2026-07-03)

| Quelle | Endpunkt | Auth |
|---|---|---|
| ARD-EPG | `https://programm-api.ard.de/program/api/program?day=YYYY-MM-DD&channelIds=<id>` | keine |
| ZDF-EPG | `https://zdf-prod-futura.zdf.de/mediathekV2/live-tv/YYYY-MM-DD` (`epgCluster[]`), **nicht** `api.zdf.de` (403) | keine |
| ORF-EPG | `https://api-tvthek.orf.at/api/v4.3/livestreams` + `.../schedule/YYYY-MM-DD` | HTTP Basic, öffentlicher App-Key `orf_on_v43:jFRsbNPFiPSxuwnLbYDfCLUN5YNZ28mt` |
| SRF-EPG | `https://il.srgssr.ch/integrationlayer/2.0/srf/programGuide/tv/byDate/YYYY-MM-DD.json` | keine |
| VOD-Suche | `POST https://mediathekviewweb.de/api/query` (Content-Type: `text/plain`, JSON-Body) | keine |

mpv-Einbettung: Container-`QWidget` mit `WA_DontCreateNativeAncestors`+`WA_NativeWindow`, `mpv.MPV(wid=..., vo="gpu", hwdec="auto-safe")`; vorher `locale.setlocale(LC_NUMERIC, "C")`; unter Wayland `QT_QPA_PLATFORM=xcb` erzwingen (wid-Embedding braucht X11/XWayland).

## Modulstruktur

```
mediathek-capture/
├── pyproject.toml                  # uv, [project.scripts] mcap=mediathek_capture.cli:main
└── src/mediathek_capture/
    ├── cli.py                      # typer: record/probe/extend/export/epg/search/timer/gui
    ├── config.py                   # TOML via platformdirs; Puffer, Timeouts, max_lookback
    ├── models.py                   # pydantic: Rendition, SegmentTemplate, SegmentRef,
    │                               #   RecordingSession, EpgEntry, TimerJob
    ├── channels.py + data/channels.json   # Senderliste aus holenz_ffmpeg.py (SENDER-Dict)
    ├── net.py                      # zentraler httpx.AsyncClient: kurze Timeouts
    │                               #   (connect=5s, read=10s), Retry-Policy, ConnectivityMonitor
    ├── hls/playlist.py             # m3u8-Lib: Master→Renditions (Video-Qualitäten,
    │   │                           #   Audio-Spuren, muxed), PROGRAM-DATE-TIME↔Segment,
    │   │                           #   EXT-X-MAP (fMP4), Discontinuities
    │   └── downloader.py           # Segment-Downloads: Semaphore(6)/Host, Retry 0.5/2/8s,
    │                               #   Progress-Callbacks, pausiert bei Offline-Status
    ├── probing/schema.py           # URL-Namensschema-Erkennung → SegmentTemplate
    │   └── prober.py               # Rückwärts-Probing: Bracketing + binäre Suche
    │                               #   mit Verifikationsfenster (HEAD/Range-GET)
    ├── recorder/session.py         # Session-Ordner, session.json, lokale VOD-m3u8 je Spur
    │   ├── live.py                 # LiveRecorder: Playlist-Polling, Reconnect-Loop,
    │   │                           #   Lücken-Backfill nach Netzausfall
    │   └── extend.py               # vorne (Probing) / hinten Segmente nachladen
    ├── epg/base.py                 # EpgProvider(ABC) + Registry
    │   ├── ard.py zdf.py orf.py srf.py
    │   └── cache.py                # SQLite (~/.cache/...), TTL ~6h
    ├── search/ranking.py           # Stufen-Ranking + rapidfuzz
    │   └── mediathekview.py        # VOD-Suche
    ├── scheduler/timers.py         # TimerManager, Persistenz, Recovery nach Neustart
    │   └── ntp.py                  # ntplib, Offset-Cache, Warnschwelle 2s
    ├── ffmpeg/runner.py concat.py cut.py probe.py
    ├── storage/paths.py
    └── gui/app.py main_window.py workers.py
        ├── player/mpv_widget.py controls.py
        └── views/  channels · epg · search · recordings · timers · cut
```

Dependencies: `PySide6 python-mpv qasync httpx[http2] m3u8 rapidfuzz ntplib pydantic platformdirs typer`. Kernbibliothek (alles außer `gui/`) ist Qt-frei → per CLI test- und nutzbar.

## Schlüssel-Designs

### Datenmodell / Persistenz
- `SegmentTemplate`: URL-Template mit `{n}` (laufende Nummer, Zero-Padding), optional `{block}` (Blockordner, z. B. `(n//200)*200`), Query-String (Token!), `seg_duration` (Median EXTINF), Zeitanker `ref_n`/`ref_time` aus PROGRAM-DATE-TIME → lineare Abbildung Segmentnummer ↔ Uhrzeit.
- **Session** = Ordner `~/Videos/mediathek-capture/sessions/<datum_sender_titel>/` mit `session.json`, `segments_{video,audio}.json`, `segments/{video,audio}/*.ts`, generierte lokale `*.m3u8`, `preview.mkv`, `export/`. JSON atomar (tmp+rename) → crash-sicher & wiederaufnehmbar.
- `SegmentRef.state`: `pending|done|missing`, Grundlage für Backfill und Lücken-Anzeige.
- EPG-Cache: SQLite; Timer: `timers.json`; Config: `config.toml` (platformdirs).

### Probing (Kernfeature, `probing/`)
1. **Schema-Erkennung**: ≥5 Segment-URIs aus der Playlist; Ziffernläufe per Regex extrahieren; der Lauf mit konstantem +1-Inkrement = laufende Nummer; mitwandernde Blockzahl gegen Kandidaten `B∈{50,100,200,500,1000}` (floor/ceil-Varianten) fitten; Rest bleibt Literal. Template muss alle sichtbaren URIs exakt reproduzieren, sonst `SchemaNotRecognized` → Feature für den Sender sauber deaktiviert.
2. **Existenz-Check**: HEAD, bei 405 GET mit `Range: bytes=0-0`; 403 = Token abgelaufen → Playlist refetchen, Query erneuern, einmal retry; 5xx/Timeout ≤3 Retries → „unknown".
3. **Lücken-tolerante Suche**: `window_exists(n, k=3)` prüft n−k…n+k parallel (≥1 Treffer = verfügbar). Phase A: exponentielles Bracketing rückwärts vom ältesten Playlist-Segment bis Fehlschlag oder `max_lookback` (default 12 h). Phase B: binäre Suche auf dem Fenster. Phase C: lineare Feinabtastung an der Grenze. ~50-120 Requests, Semaphore(4) + 50 ms Mindestabstand.
4. Beim Rückwärts-Download einzelne 404 tolerieren (`missing`, weiterladen, Hinweis in UI). Grenze: Encoder-Restart (Zeitstempel-Ordner im Pfad), davor nicht erratbar, in UI kommunizieren.

### Netzwerk-Resilienz (`net.py` + `recorder/live.py`)
- Zentraler `httpx.AsyncClient` mit kurzen Timeouts (connect 5 s, read 10 s) → Ausfall wird binnen Sekunden bemerkt, kein Hängen.
- `ConnectivityMonitor`: nach N aufeinanderfolgenden Fehlern → Status `offline` (Signal an GUI/Statusbar); dann periodischer Probe-Request (leichtgewichtig, z. B. Playlist-HEAD, Intervall 5 s → Backoff bis 30 s); bei Erfolg Status `online` + Resume-Event.
- `LiveRecorder` im Offline-Fall: Downloads pausieren statt abbrechen, Session bleibt `recording`; nach Reconnect Playlist neu laden und **Lücke per Segmentnummern-Backfill schließen** (dieselbe Template-Logik wie Probing, Segmente, die während des Ausfalls aus dem Playlist-Fenster gerutscht sind, werden direkt per Nummer geladen). Nur real nicht mehr abrufbare Segmente werden `missing`.

### Aufnahme & Zusammenbau
- LiveRecorder pollt die Media-Playlist(s) (targetduration/2), lädt Video- und Audio-Segmente getrennt in den Session-Cache.
- Zusammenbau über generierte lokale VOD-m3u8 je Spur (EXTINF, ggf. EXT-X-MAP, ENDLIST): `ffmpeg -allowed_extensions ALL -i local_video.m3u8 -i local_audio.m3u8 -map 0:v -map 1:a -c copy preview.mkv`, behandelt TS und fMP4 einheitlich; A/V-Alignment über PROGRAM-DATE-TIME.
- **Keyframe-Cut**: `-ss IN -to OUT -i preview.mkv -c copy -avoid_negative_ts make_zero`; UI zeigt den tatsächlichen Snap-Punkt (ffprobe-Keyframeliste).
- **Smart-Cut**: Keyframes KF1≥IN, KF2≤OUT per ffprobe; Kopf/Schwanz re-encodieren (libx264 crf 18, Parameter ans Original angeglichen, Audio copy), Mittelteil copy, concat-Demuxer. Nur h264/hevc; nicht über Discontinuities hinweg.

### Timer & NTP
- TimerManager als asyncio-Task; Jobs persistent, Recovery nach App-Neustart (laufende/verpasste Timer erkennen, bei „verpasst, aber Sendung läuft noch/gerade vorbei" automatisch Aufnahme + Rückwärts-Extend starten).
- NTP-Check (ntplib, pool.ntp.org, kurzer Timeout): Offset cachen, in Startzeit-Berechnung einrechnen, Statusbar-Warnung bei >2 s; UDP-blockiert → Warnung, Timer läuft trotzdem.
- Sicherheitspuffer pre/post (default z. B. 2/10 min) in Config persistent, pro Timer überschreibbar.

### Suche
- EPG-Ranking in Python (Datenmenge klein): Tier 1 exakter Titel > Präfix > Wort-/Substring > rapidfuzz `token_set_ratio`; Sortierung (Tier, Score, Startzeit).
- MediathekViewWeb-Client für VOD-Downloads (debounced, moderat).

### GUI
- MainWindow: Splitter, links Senderliste mit Filter; Mitte QTabWidget: **EPG** (Tag-Auswahl + Tabelle, Kontextmenü „Jetzt aufnehmen/Timer"), **Suche** (Live-EPG ↔ VOD-Umschalter), **Aufnahmen** (Fortschritt, Buttons „⏪ vorne erweitern", „⏩ hinten erweitern", „Schneiden", „Export"), **Timer**. Statusbar: NTP-Offset + Online/Offline-Indikator.
- Player-Dock: MpvWidget + Transportleiste + eigene Timeline (paintEvent) mit In/Out-Markern; Tasten I/O, Frame-Step via mpv `frame-step`, `hr-seek=yes`. Quellen: Live = master.m3u8 direkt; Aufnahme = preview.mkv-Remux (exaktes Seeking).
- Nebenläufigkeit: **qasync** (ein asyncio-Loop im Qt-Loop), Kern-Klassen mit Callback-Hooks, `gui/workers.py` übersetzt in Qt-Signale (threadsafe, auch für mpv-Observer).

## Implementierungsphasen (jeweils testbar)

1. **Kern als CLI-Bibliothek**: Projekt-Setup (uv), models, storage, net, hls, downloader, probing, recorder (inkl. Reconnect/Backfill), ffmpeg/concat. CLI: `mcap record <sender> --duration 30m --quality 1080p`, `mcap probe <sender>`, `mcap extend <session> --back 60m`, `mcap export <session>`. Unit-Tests der Schema-Erkennung mit aufgezeichneten Playlist-Fixtures (SWR/ARD/ZDF/ORF).
2. **EPG + Suche**: 4 Provider, SQLite-Cache, Ranking, MediathekViewWeb. CLI: `mcap epg <sender>`, `mcap search <text>`.
3. **Timer + NTP**: TimerManager, Persistenz/Recovery, Puffer, Spätstart→Auto-Rückwärts-Extend. CLI: `mcap timer add/list/rm`.
4. **GUI-Grundgerüst**: qasync-App, Senderliste, mpv-Livevorschau, Aufnahme start/stopp mit Fortschritt, Aufnahmenliste, Offline-Indikator.
5. **GUI EPG/Suche/Timer** + Erweitern-Buttons + VOD-Download.
6. **Schnitt & Export**: Cut-View (In/Out, Frame-Step), Keyframe-/Smart-Cut, Settings-Dialog, Feinschliff (Discontinuities, Speicherplatz-Check).

## Risiken

- Token-Query (Akamai `hdnts`) mit Ablauf → bei 403 Playlist refetchen; segmentgebundene Tokens → Probing für den Sender per Feature-Detection deaktivieren.
- ZDF-Futura- und ORF-Endpunkt inoffiziell → Provider-Abstraktion hält Endpunkt-Tausch lokal; ORF-Basic-Key kann rotieren (Testfall meldet 401 klar).
- ORF-Streams teils geoblockt (EPG frei) → klare Fehlermeldung.
- EVENT/LIVE-Playlists, `EXT-X-DISCONTINUITY` (Regionalfenster der Dritten) → in SegmentRefs vermerken; Smart-Cut darüber verweigern.
- mpv/Wayland → `QT_QPA_PLATFORM=xcb`; `LC_NUMERIC=C` vor mpv-Init.
- Gemuxte Renditions (Audio im TS) → `Rendition.kind="muxed"` von Anfang an abbilden.

## Verifikation

- **Phase 1**: `mcap record "SWR RP" --duration 2m` → Segmente im Session-Ordner, `mcap export` → abspielbares MKV (mpv). `mcap probe "SWR RP"` → meldet ältestes verfügbares Segment mit Uhrzeit; `mcap extend --back 10m` → Export beginnt 10 min früher. Netzwerk-Test: während `record` WLAN kurz trennen → Statuswechsel offline→online im Log, Aufnahme lückenlos (Segmentnummern prüfen).
- **Phase 2**: `mcap epg ZDF --day heute` gegen zdf.de-Programmseite stichprobenartig; `mcap search "tagesschau"` → exakte Treffer vor Fuzzy-Treffern.
- **Phase 3**: Timer 3 min in der Zukunft, App neu starten → Timer überlebt, Aufnahme startet pünktlich inkl. Vorlaufpuffer.
- **Phasen 4-6**: GUI starten (`mcap gui`), Live-Vorschau eines Senders, Aufnahme aus EPG-Kontextmenü, Schnitt einer Testaufnahme mit Keyframe- und Smart-Cut, Ergebnis in mpv prüfen (A/V-Sync, Schnittpunkte).
- Unit-Tests: Schema-Erkennung (Fixtures mehrerer Sender), Prober gegen gemockten HTTP-Server (mit künstlichen Lücken), Ranking-Reihenfolge.
