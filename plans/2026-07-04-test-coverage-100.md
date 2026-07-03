# Plan: Vollständige Testabdeckung mit 100%-Pflicht (TDD-Basis)

Stand: 2026-07-04, umgesetzt (Commit "Testsuite auf 100% Branch-Coverage
ausbauen und als Pflicht verankern").

## Kontext

Vor dem Umbau existierten 22 Tests (Schema-Erkennung, Prober, Ranking,
Netz-Resilienz), Gesamtabdeckung 20%. GUI, CLI, EPG-Provider, Scheduler,
ffmpeg-Wrapper und Teile des Recorders waren ungetestet. Ziel: alles
vertesten, damit künftige Entwicklung als TDD stattfinden kann, plus eine
Coverage-Messung, die 100% erreicht und dauerhaft hält.

## Entscheidungen (mit Nutzer abgestimmt)

1. **Scope**: 100%-Pflicht gilt inklusive GUI-Code (pytest-qt offscreen).
2. **Pragma-Regel**: `# pragma: no cover` nur mit Begründungskommentar,
   eng begrenzt auf prinzipiell nicht testbare Stellen. Ergebnis: genau
   eine Ausnahme (gui/app.py::run_gui, blockierender Qt-Eventloop).
3. **Durchsetzung**: Pre-Commit-Hook führt die volle Suite mit
   `--cov` aus; `fail_under = 100` (Branch-Coverage) blockiert den Commit.

## Ansatz

- **Werkzeug**: pytest-cov (coverage.py) mit `branch = true`,
  Konfiguration in pyproject.toml; `-m live`-Marker für optionale Tests
  gegen echte Endpunkte (nicht im Gate, standardmäßig deselektiert).
- **Netzwerk**: nie real. `FakeCdn` in tests/conftest.py simuliert einen
  HLS-Sender über httpx.MockTransport (Master/Media-Playlists mit
  PROGRAM-DATE-TIME, nummerierte Segmente, Probing-Grenzen
  `oldest_available`, Lücken, Token-Query, Playlist-Ausfälle, Endlist,
  Fenster-Vorrücken für Live-Simulation).
- **EPG**: JSON-Fixtures in der Form der echten API-Antworten
  (ARD-timeSlots, ZDF-epgCluster, ORF-livestreams/schedule, SRF-programGuide).
- **ffmpeg**: echte Mini-Clips per lavfi (128x72, ultrafast, session-scoped
  Fixtures `mini_video`/`segment_files`), keine Mocks — die Wrapper werden
  gegen echtes ffmpeg-Verhalten getestet.
- **CLI**: typer CliRunner; Netz-/Recorder-/ffmpeg-Schichten am
  cli-Modul gemockt.
- **GUI**: pytest-qt mit `QT_QPA_PLATFORM=offscreen`; libmpv durch
  `FakeMpv`-Klasse ersetzt (API-Nachbildung inkl. property_observer);
  `run_bg` in View-Tests durch synchronen Runner ersetzt; Dialoge
  (QInputDialog/QMessageBox/QFileDialog) gepatcht.
- **Zeit**: `LiveRecorder._sleep_or_stop`, `POLL_INTERVAL_S` und
  NTP-Abfragen werden gepatcht — keine echten Wartezeiten in Tests.

## Ergebnis

- 336 Tests, 100.00% Branch-Coverage über alle 50 Quelldateien,
  Laufzeit ~50 s (Gate im Pre-Commit).
- Durch die Tests gefundene echte Fehler: siehe
  docs/erkenntnisse.md, Abschnitt "Erkenntnisse aus dem Testausbau".
