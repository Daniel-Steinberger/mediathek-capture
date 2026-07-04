# Plan: Player-Umbau, Livestream-Timeshift, Schnitt-Konsolidierung

> Status: umgesetzt am 2026-07-04 (alle Etappen). Abweichung vom Plan:
> kein `wait_for_backfill_anchor`/paralleler Backfill in Fall A, weil der
> LiveRecorder seine Segmentliste als Ganzes persistiert und parallel
> ergänzte Alt-Segmente überschreiben würde; der Backfill läuft wie bei
> den Timern sequenziell nach Aufnahmeende. Die Ende-zu-Ende-Verifikation
> auf dem Zielsystem (X11/XFCE, echte Sender) steht noch aus, siehe
> Abschnitt Verifikation.

## Kontext

Die Funktion "Vorne/Hinten erweitern" (CDN-Probing + Segment-Template) existiert
nur fuer bestehende Aufnahmen. Die Live-Vorschau spielt dagegen nur die
Master-URL direkt in mpv ab: seekbar ist nur der seit Start gepufferte Bereich,
es gibt keinen Bezug zur Ausstrahlungszeit, kein EPG, kein Vollbild, keine
Tastenkuerzel, keine Tonspurwahl. Ziel: der Player wird die zentrale Oberflaeche
fuer Livestream, Timeshift (Seeken in die Vergangenheit so weit das CDN
Segmente vorhaelt) und Aufnahme-Wiedergabe/Schnitt; der Schnitt-Tab entfaellt.

Entschieden mit dem Nutzer:
- **Timeshift ohne Download**: lokal generierte m3u8 mit absoluten CDN-Segment-
  URLs (Template) vom aeltesten verfuegbaren Segment bis zur Live-Kante; mpv
  streamt direkt, nichts landet auf Platte. Die "bereits heruntergeladen"-
  Faerbung in der Timeline zeigt vorhandene Aufnahme-Sessions des Senders.
- **Schnitt-Tab voll in den Player konsolidieren**.
- **Ein Plan, etappenweise Umsetzung** (jede Etappe einzeln committbar, gruen,
  100% Branch-Coverage, TDD).

Antwort auf die Cache-Frage des Nutzers (in docs/ dokumentieren): Die
Live-Vorschau laedt heute nichts herunter. Nur Aufnahmen liegen als Segmente
unter `<recordings>/sessions/<id>/segments/` und bleiben unbegrenzt, geloescht
wird nur manuell ueber den Aufnahmen-Tab. Timeshift aendert daran nichts, es
entstehen nur winzige Playlist-Textdateien unter `cache_dir()/timeshift/`, die
beim Stoppen/Neustart ueberschrieben werden.

## Architektur (Kurzfassung)

### Core (Qt-frei), neu

1. **`preview/timeshift.py`**
   - `TimeshiftUnavailable(Exception)`: kein URL-Schema oder kein PDT-Zeitanker.
   - `TimeshiftSource` (Dataclass): `channel, master: MasterInfo, video/audio:
     Rendition, video_template/audio_template: SegmentTemplate, oldest_n,
     edge_n, start_time, end_time, playlist_path, lookback_s`; Methoden
     `duration_s`, `time_at(pos_s) -> datetime`, `pos_for(t) -> float`
     (geklemmt). Mapping ist exakt linear, da die generierte Playlist uniforme
     `EXTINF = template.seg_duration` hat: `time_at(pos) = start_time + pos`.
   - `build_timeshift(client, monitor, cfg, channel, out_dir, quality,
     audio_language, on_progress)`: `load_master` -> Rendition-Wahl ->
     `load_media` -> `detect_template` (kein Schema/kein PDT ->
     `TimeshiftUnavailable`) -> `Prober.find_oldest(media_sequence,
     cfg.probe_max_lookback_s)` (TokenExpired: einmal Playlist neu laden,
     Query aktualisieren, erneut proben) -> Playlists schreiben.
   - Playlist-Format: VOD (`#EXT-X-PLAYLIST-TYPE:VOD`, `#EXT-X-ENDLIST`),
     absolute https-URLs inkl. Token-Query via `template.url_for(n)`,
     `#EXT-X-MAP` mit absoluter Init-URL bei fMP4. Bei getrenntem Audio
     zusaetzlich lokale `master.m3u8` mit `EXT-X-MEDIA:TYPE=AUDIO,...,
     URI="audio.m3u8"` + `EXT-X-STREAM-INF:...,AUDIO=...` (mpv/ffmpeg-hls
     kombiniert das selbst); bei `kind='muxed'` nur `video.m3u8`. Audio ohne
     Schema/PDT: Fallback auf muxed-Variante, sonst `TimeshiftUnavailable`
     (nie stumm). Live-Kante: Hold-back `cfg.timeshift_hold_back_segments = 3`
     (neues Config-Feld).
   - `refresh_timeshift(client, monitor, cfg, source) -> TimeshiftSource`:
     Playlist(s) neu laden, Token-Query aktualisieren (Muster
     `LiveRecorder._record_track`), neuen `edge_n`, Playlists atomar neu
     schreiben; `oldest_n`/`start_time` bleiben. Deckt Token-Rotation ab.
   - Pure Helfer `epg_blocks(entries: list[EpgEntry], source) ->
     list[tuple[float, float, str]]` (Wanduhr -> Playlist-Sekunden, geklemmt).
   - mpv braucht fuer lokale Playlists mit https-Segmenten
     `demuxer-lavf-o=protocol_whitelist=file,http,https,tcp,tls,crypto,data`
     (im MpvWidget setzen). `HLS_INPUT_OPTS` in `ffmpeg/concat.py` NICHT
     anfassen.

2. **`recorder/past.py`**, Aufnahme mit Startpunkt in der Vergangenheit:
   - `pick_renditions(master, quality, audio_language)` extrahieren
     (entdupliziert `services.py:91`, `timers.py:212`, `cli.py`).
   - `record_from_past(channel, store, client, monitor, cfg, *, start, end,
     quality, audio_language, title, epg_ref, make_recorder) ->
     RecordingSession`:
     - **Fall A (`end` offen oder in der Zukunft)**: Session mit
       `target_start=start`/`target_end=end`; `LiveRecorder.run()` parallel zu
       Backfill: `wait_for_backfill_anchor(...)` (pollt bis Template + erstes
       Segment da, Timeout -> `ExtendError`), dann
       `extend_back(to_time=start)`, wie die Spaetstart-Logik in
       `timers.py:239`, nur sofort. Backfill-Fehler loggen, Aufnahme nicht
       abbrechen. "Aufzeichnen bis" = `target_end`, von
       `LiveRecorder._stop_time` bereits honoriert.
     - **Fall B (`end <= now`, rein historisch)**: kein LiveRecorder; pro Spur
       `load_media` -> `detect_template` -> Bereich `tpl.n_for(start/end)`,
       per `Prober.find_oldest` klemmen, Download ueber `download_range`
       (dazu `extend.py::_download_range` publik umbenennen); fMP4-Init
       explizit laden (Helfer `fetch_init`, aus `live.py:132` extrahieren).
       Status `complete|partial`.
   - `AppServices.start_past_recording(...)`: duenner Wrapper mit
     `make_recorder`-Hook fuer Registry/Signale/Power (Task-Referenz halten,
     RUF006).

3. **`preview/coverage.py`**: `session_coverage(store, channel_id) ->
   list[CoverageRange(session_id, title, start, end, complete)]`. Done-Segmente
   pro Session nach `n` sortieren, zusammenhaengende Laeufe gruppieren,
   Wanduhr aus persistiertem `SegmentRef.wall_time` (gesetzt in `live.py:198`,
   `extend.py:55`), Fallback `template.time_for(n)`, sonst Session
   ueberspringen. Rein, kein Netz.

### GUI, Umbau

Neues zentrales Widget **`gui/player/panel.py::PlayerPanel`** ersetzt das lose
Paar MpvWidget+TransportBar im Dock und absorbiert den CutView:

- `PlayerMode`: `IDLE | RECORDING | LIVE | TIMESHIFT`.
- **`gui/player/marks.py::MarksController`** (QObject): In/Out-Logik +
  Keyframe-Snap 1:1 aus `cut_view.py:122-159` extrahiert.
- **`gui/player/timemap.py`**: `TimeMapper`-Protokoll (`wall_time_for(pos)`,
  `pos_for(t)`), Implementierungen `NoMapper` (Live-URL direkt),
  `FixedStartMapper` (Aufnahme, Startzeit = `wall_time` des ersten Segments),
  `TimeshiftMapper` (delegiert an `TimeshiftSource`).
- **`gui/player/cut_bar.py::CutBar`**: In/Out-Zeile (Buttons, Labels,
  Snap-Info) + modusabhaengige zweite Zeile:
  - RECORDING: Smart-Cut-Checkbox, Name, '✂ Schneiden && Exportieren'
    (Export-Logik aus CutView unveraendert uebernommen).
  - LIVE/TIMESHIFT: Qualitaets-Combo (aus ChannelsView verschoben),
    Tonspur-Combo (aus `MasterInfo.audios`, `Rendition.label`),
    'Aufzeichnen bis' (QDateTimeEdit + Schnellknoepfe '+30 min' /
    'Sendungsende' via EPG-Bloecke), '⏺ Aufnehmen'. In-Marke = Aufnahmestart
    (Default: jetzt); Aufnahme via `services.start_past_recording(start =
    mapper.wall_time_for(mark_in), end = 'Aufzeichnen bis')`.
- **`controls.py::TimelineWidget`-Ausbau**: `downloaded_ranges` (dunkelgruene
  Hinterlegung), `epg_blocks` (EPG-Streifen unter der Leiste, alternierende
  Bloecke, elidierter Titel), `mapper` fuer Hover-Tooltip
  (`setMouseTracking(True)`, purer Helfer `tooltip_text_at(x)`, z.B.
  'Di 20:31:07 (0:15:31)\nTagesschau'). TransportBar: Mute-/Vollbild-Button.
- **MpvWidget-Erweiterungen**: Observer `width/height/audio-params/eof-reached`
  -> Signale `video_info_changed/audio_info_changed`; `toggle_mute`,
  `add_volume`, `set_audio_language` (alang); `StrongFocus` +
  Klick-fokussiert; protocol_whitelist-Option. wid-Embedding NICHT antasten,
  kein Reparenting des MpvWidget.
- **Tastenkuerzel** (mpv-orientiert, `WidgetWithChildrenShortcut` auf dem
  Panel, feuern nur bei Fokus im Player, stehlen also nichts aus
  Suchfeldern): Space Pause, Links/Rechts +-5 s, Hoch/Runter +-60 s, `,`/`.`
  Frame-Step, F Vollbild, M Mute, 9/0 Lautstaerke, I/O Marken, Esc Vollbild
  verlassen. Guard: Einzelbuchstaben ignorieren, wenn ein QLineEdit im Panel
  fokussiert ist.
- **Vollbild** ueber das Dock (kein MpvWidget-Reparenting):
  `dock.setFloating(True); dock.showFullScreen()`, zurueck via
  `showNormal()` + vorherigen Floating-Zustand wiederherstellen. Fallback bei
  WM-Zicken: `setWindowFlag(Qt.WindowType.Window, True)` vor
  `showFullScreen()`. Einmal manuell auf dem XFCE/X11-Zielrechner pruefen.
- **Statuszeile im Panel**: '1280x720, aac 48 kHz stereo, Modus: Live/
  Timeshift/Aufnahme' aus den neuen mpv-Signalen + Rendition-Labels.
- **ChannelsView**: '▶ Vorschau' wird `live_btn` '▶ Livestream' mit
  `set_live_running(bool)` -> '⏹ Livestream stoppen'; MainWindow toggelt
  start/stop. Qualitaets-Combo und '⏺ Aufnehmen' entfallen dort (wandern in
  die CutBar).
- **MainWindow**: CutView-Tab entfaellt; Float-Button-Tooltip
  'Playerfenster loesen' via `dock.findChild(QAbstractButton,
  'qt_dockwidget_floatbutton')` mit None-Guard; Wiring
  `cut_requested -> panel.load_session`, `play_requested -> panel.play_file`,
  `fullscreen_requested -> _set_fullscreen`,
  `recording_started -> recordings_view.refresh + timers_view.refresh`.
- **Timeshift-Anbindung im Panel**: `play_timeshift(source)`; Timeline-Dauer =
  `max(mpv_duration, source.duration_s)`; periodischer QTimer + Nutzeraktion
  'ans Live-Ende' rufen `refresh_timeshift` via `run_bg` und laden neu;
  `downloaded_ranges` aus `session_coverage` + `pos_for`, `epg_blocks` aus
  `EpgCache.get_day` (Tage im Fenster) + Helfer. `TimeshiftUnavailable` ->
  Fallback auf `channel.master_url` mit Statusmeldung.

## Etappen (je einzeln committbar, TDD, CHANGELOG-Eintrag)

1. **Plandokument**: dieses Dokument nach
   `plans/2026-07-04-player-livestream-timeshift.md` (erster Commit).
2. **GUI-Skelett**: `PlayerPanel` (wrappt vorhandenes MpvWidget/TransportBar),
   MainWindow nutzt es, Float-Button-Tooltip. Rein mechanisch.
   Tests: `tests/test_gui_panel.py`, `test_gui_main.py`-Fixture anpassen.
3. **MarksController-Extraktion**: CutView delegiert (Tab bleibt vorerst).
   Mark-/Snap-Tests werden Controller-Unit-Tests.
4. **Schnitt-Konsolidierung**: `cut_bar.py`, `load_session/_prepare/_export`
   ins Panel, CutView + Tab loeschen, Tests mechanisch migrieren
   (`segment_files`/`make_media_session`-Fixtures, `sync_run_bg` neu auf
   `gui.player.panel` patchen).
5. **Shortcuts + Vollbild + Statuszeile**: MpvWidget-Erweiterungen (FakeMpv
   bekommt `volume`, `mute`, `alang` und die neuen Observer), Panel-Shortcuts,
   Vollbild via Dock. Tests: `qtbot.keyClick` nach `panel.setFocus()`,
   Negativtest Suchfeld, Fensterzustands-Asserts offscreen.
6. **Core Timeshift**: Config-Feld, `preview/timeshift.py` (erst pure
   Playlist-Writer, dann build/refresh gegen FakeCdn). FakeCdn-Erweiterungen:
   `rotate_token()`, optional `fmp4`-Modus mit EXT-X-MAP (Segment-Parser in
   `conftest.py:137` vorher auf `init.` verzweigen). Optional CLI
   `mcap timeshift <sender>` zur Handverifikation.
   Tests: `tests/test_timeshift.py` (Playlist-Text exakt, Zeit-Mapping,
   Probe-Grenzen, kein PDT, kein Schema, Token-Retry, muxed vs. getrennt).
7. **Core Aufnahme aus der Vergangenheit**: `download_range` publik,
   `recorder/past.py` (Fall B zuerst, dann Anchor-Wait, dann Fall A),
   `pick_renditions`-Dedup, `AppServices.start_past_recording`. Optional CLI
   `mcap record-past`. Tests: `tests/test_past_record.py`,
   `test_gui_services.py`-Erweiterung (`gui_services`-Fixture, fast_sleep).
8. **Core Coverage + EPG-Bloecke**: `preview/coverage.py` + `epg_blocks`-
   Helfer. Tests ohne Netz (SessionStore-Muster aus `test_session_store.py`).
9. **Livestream-Toggle + Aufnahme im Player**: ChannelsView-Umbau, CutBar-
   Livezeile (Qualitaet/Tonspur/'Aufzeichnen bis'/⏺), Verdrahtung auf
   `start_past_recording`, Validierung ('Endzeit muss nach dem In-Punkt
   liegen.'). FakeCdn liefert bereits eine Audio-Rendition 'Deutsch/de'
   (conftest.py:80) fuer End-to-End-Tests.
10. **Timeline-Ausbau**: `timemap.py` (pure Unit-Tests), TimelineWidget
    Tooltip/EPG-Streifen/Faerbung (Tests direkt gegen `tooltip_text_at`,
    Paint-Smoke via `grab()` wie bestehend).
11. **Timeshift-Anbindung GUI**: `play_timeshift`, Refresh-Timer, Fallback,
    In-Marke in der Vergangenheit -> Aufnahme mit Backfill, 'Sendungsende'-
    Knopf. `FakeTimeshiftSource` in tests.
12. **Doku**: Handbuch-Kapitel Player (inkl. Tastenkuerzel, Speicherorte/
    Aufraeumen), `docs/erkenntnisse.md` (wid ueberlebt Dock-Floating,
    Vollbild-Ansatz, VOD-Playlist statt EVENT, protocol_whitelist),
    CHANGELOG-Eintraege laufend je Etappe.

## Wiederzuverwendende Bausteine (verifiziert)

- `hls/playlist.py::load_master/load_media`, `MasterInfo.video_by_quality/
  audio_by_language`, `Rendition.label`
- `probing`: `detect_template`, `SegmentTemplate.url_for/n_for/time_for`,
  `Prober.find_oldest`, `TokenExpired`
- `recorder/extend.py::extend_back` (Spaetstart-Backfill wie `timers.py:239`),
  `_download_range` (wird publik)
- `recorder/session.py::SessionStore` (Segment-Persistenz inkl. `wall_time`)
- `epg/cache.py::EpgCache.get_day`
- GUI: FakeMpv/Observer-Muster, `sync_run_bg`, `gui_services`-Fixture,
  bestehende CutView-Logik (wird verschoben, nicht neu geschrieben)

## Risiken

- Vollbild auf floatendem Dock ist WM-abhaengig; offscreen nicht beweisbar,
  einmal manuell pruefen, Fallback via Window-Flag dokumentiert.
- mpv cached evtl. die Dauer der wachsenden lokalen Playlist; Timeline nutzt
  daher `source.duration_s` als Autoritaet, Reload-Nudge beim Refresh.
- Keine EXT-X-DISCONTINUITY-Tags fuer synthetisierte Alt-Segmente in der
  Timeshift-Playlist (Info unbekannt); mpv toleriert Timestamp-Spruenge i.d.R.
- Sender ohne PDT oder ohne erkennbares URL-Schema: sauberer Fallback auf
  bisheriges Live-Playback, kein Timeshift.

## Verifikation

- Pro Etappe: `uv run pytest -q --cov` (100% Branch-Coverage, Pre-Commit-Hook),
  `uv run ruff check && uv run ty check src tests`.
- Hand-Verifikation Timeshift: `mcap timeshift ard` (Etappe 6) druckt
  Playlist-Pfad + mpv-Kommandozeile; mpv damit starten, in die Vergangenheit
  seeken.
- Hand-Verifikation GUI auf dem Zielrechner (X11/XFCE): Livestream-Toggle,
  Vollbild rein/raus, Tastenkuerzel, Tooltip/EPG-Streifen, Aufnahme mit
  Startpunkt in der Vergangenheit (erscheint im Aufnahmen-Tab, Backfill
  laeuft), 'Aufzeichnen bis' beendet die Aufnahme.
