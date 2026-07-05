# mediathek-capture

Aufzeichnen und Herunterladen aus den Mediatheken und Livestreams der
öffentlich-rechtlichen Sender (DE/AT/CH), mit GUI, EPG, Fuzzy-Suche,
Timer-Aufnahmen und der Besonderheit, Livestreams **rückwirkend** über das
Playlist-Fenster hinaus zu laden.

📖 [Benutzerhandbuch](docs/benutzerhandbuch.md) ·
🔍 [Technische Erkenntnisse](docs/erkenntnisse.md) ·
📋 [Changelog](CHANGELOG.md) ·
🗂 [Plandokumente](plans/)

## Features

- **~45 Sender** (ARD, ZDF, Dritte, WDR Lokalzeit, ORF, Arte, 3sat, KiKA, DW …)
- **EPG** für ARD-, ZDF-Familie, ORF und SRF (SQLite-Cache)
- **Freitext-Suche** über das Programm aller Sender, fuzzy, aber je konkreter
  der Treffer, desto weiter oben (exakt > Präfix > Substring > fuzzy);
  zusätzlich VOD-Suche über MediathekViewWeb mit Direkt-Download
- **Segmentbasierte Live-Aufnahme**: AV-Segmente werden einzeln in einen
  Session-Cache geladen (wiederaufnehmbar, nachträglich erweiterbar)
- **Rückwärts-Probing**: Aus den systematischen Segmentnamen wird ein
  URL-Template abgeleitet (inkl. umlaufender Zähler und Blockordner, z.B.
  SWR); per binärer Suche mit Lücken-Toleranz wird ermittelt, wie weit das
  CDN zurückreicht, beim SWR z.B. 8+ Stunden statt 2 Stunden Playlist-Fenster.
  Zu spät gestartete Aufnahmen lassen sich so **vorne** verlängern, zu früh
  beendete **hinten**.
- **Timer** mit NTP-Prüfung der Systemzeit und konfigurierbarem
  Sicherheitspuffer (früher starten / länger aufnehmen); verpasster Anfang
  wird automatisch per Probing nachgeladen. Timer überleben Neustarts.
- **Netzausfall-tolerant**: kurze Timeouts, automatischer Reconnect mit
  Backoff; während des Ausfalls verpasste Segmente werden anhand der
  Segmentnummern lückenlos nachgeladen.
- **Vorschau & Schnitt**: eingebetteter mpv-Player (Live und Aufnahme),
  framegenaues Seeken, In-/Out-Punkte, verlustfreier **Keyframe-Cut** oder
  framegenauer **Smart-Cut** (nur Ränder werden re-encodiert).

## Installation

**AppImage** (empfohlen, keine Systemvoraussetzungen außer Linux x86_64):
das `mediathek-capture-<version>-x86_64.AppImage` von der
[Release-Seite](https://github.com/Daniel-Steinberger/mediathek-capture/releases)
laden, ausführbar machen und starten. Python, Qt, libmpv und ffmpeg sind
gebündelt; ohne Argumente startet die GUI, mit Argumenten verhält es sich
wie `mcap` (z.B. `./mediathek-capture-*.AppImage channels`). Bauen:
`packaging/appimage/build.sh` (Ergebnis in `dist/`).

**Aus dem Quelltext**: Voraussetzungen sind Linux, `ffmpeg`/`ffprobe`,
[uv](https://docs.astral.sh/uv/), für die GUI außerdem libmpv und das
Qt-xcb-Plugin:

```bash
sudo apt install ffmpeg libmpv2 libxcb-cursor0
uv sync
```

Ohne Root-Rechte funktioniert auch der eingebaute Fallback: die Bibliotheken
aus `libmpv2`/`libxcb-cursor0` (via `apt-get download` + `dpkg-deb -x`) nach
`~/.local/share/mediathek-capture/libmpv/` legen, sie werden beim GUI-Start
automatisch vorgeladen. (Auf diesem Rechner ist das bereits eingerichtet.)

## Benutzung

```bash
uv run mcap gui                  # grafische Oberfläche

# CLI-Äquivalente:
uv run mcap channels                       # Senderliste
uv run mcap info "SWR RP"                  # Qualitäten/Tonspuren
uv run mcap record "SWR RP" -d 30m -q 720p # sofort aufnehmen
uv run mcap probe zdf                      # wie weit reicht das CDN zurück?
uv run mcap extend <session> --back 60m    # Aufnahme vorne verlängern
uv run mcap extend <session> --forward 10m # ... hinten verlängern
uv run mcap export <session>               # Segment-Cache -> MKV
uv run mcap cut <session> --start 12 --end 300 [--smart]
uv run mcap epg orf2 --day morgen          # Tagesprogramm
uv run mcap search "biathlon"              # Fuzzy-Suche über alle Sender
uv run mcap search "rockpalast" --vod      # Mediatheken durchsuchen
uv run mcap download <url>                 # VOD-Download
uv run mcap timer add zdf --start "2026-07-05 20:15" --end "2026-07-05 21:45"
uv run mcap timer add-epg "sportschau"     # Timer aus EPG-Suche
uv run mcap daemon                         # Timer ausführen (headless)
uv run mcap ntp                            # Systemzeit prüfen
```

In der GUI läuft der Timer-Daemon automatisch mit. Aufnahmen liegen unter
`~/Videos/mediathek-capture/sessions/<id>/` (Segment-Cache, `session.json`,
`preview.mkv`, `export/`). Konfiguration: `~/.config/mediathek-capture/config.toml`
(Puffer, Timeouts, Probing-Limits, Aufnahmepfad).

## Grenzen

- **Encoder-Restart**: Enthält das Segmentschema einen Startzeitstempel-Ordner
  (SWR-Muster), endet die Rückwärts-Reichweite am letzten Stream-Neustart.
- **ORF**: EPG für weiter entfernte Zukunftstage ist über die API nicht
  verfügbar; Streams sind teils geogeblockt (AT). Der API-Key in `epg/orf.py`
  kann mit App-Versionen rotieren.
- **SRF**: nur EPG/Suche, keine Livestream-URLs hinterlegt (geogeblockt).
- Die EPG-Endpunkte (ARD, ZDF-Futura, ORF) sind inoffiziell, bei Ausfall
  ist nur der jeweilige Provider in `src/mediathek_capture/epg/` anzupassen.
- Token-geschützte Segment-URLs: Query wird aktuell gehalten und bei 403
  erneuert; sind Tokens segmentgebunden, ist Probing für den Sender nicht
  möglich (wird erkannt und deaktiviert).

## Entwicklung

Es gilt TDD mit **100% Branch-Coverage als erzwungener Pflicht** (Details
und Testinfrastruktur: siehe Kommentare in `pyproject.toml` und
`tests/conftest.py`):

```bash
uv run pytest --cov      # volle Suite (336 Tests) mit Coverage-Gate
uv run pytest tests/test_schema.py -k ring   # schneller TDD-Zyklus
```

Der Pre-Commit-Hook formatiert (ruff) und lässt nur Commits durch, die das
Coverage-Gate bestehen. Netzwerk wird in Tests nie real angesprochen
(Fake-HLS-CDN via httpx.MockTransport); ffmpeg-Tests nutzen echte,
per lavfi generierte Mini-Clips; die GUI wird offscreen mit Fake-mpv
getestet.

Architektur: Kernbibliothek (`hls/`, `probing/`, `recorder/`, `epg/`,
`search/`, `scheduler/`, `ffmpeg/`) ist Qt-frei und async (httpx); die GUI
(`gui/`, PySide6 + qasync + python-mpv) setzt nur darauf auf. Segmentnummern
basieren auf der monotonen HLS `MEDIA-SEQUENCE`; Dateinamen-Zähler, die
umlaufen (SWR: alle 2000), und Blockordner werden als Funktionen davon
erkannt (`probing/schema.py`).

## Lizenz

GPL-3.0-or-later, siehe [LICENSE](LICENSE).
