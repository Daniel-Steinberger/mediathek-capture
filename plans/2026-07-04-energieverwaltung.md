# Energieverwaltung: Suspend verhindern / rechtzeitiges Aufwachen (mediathek-capture)

> **Status: umgesetzt am 2026-07-04** (Paket `power/`, Integration in
> TimerManager/CLI/GUI, Tests; Ende-zu-Ende-Verifikation auf dem Zielsystem
> steht noch aus, siehe Abschnitt Verifikation).

## Kontext

Während auf Timer-Aufnahmen gewartet wird oder eine Aufnahme läuft, darf das
System nicht in den Suspend gehen (besonders Notebooks mit Suspend-on-idle).
Bildschirmschoner/Lockscreen sollen ausdrücklich erlaubt bleiben. Optional
soll das System schlafen dürfen und rechtzeitig vor dem Timer per RTC-Alarm
aufwachen, konfigurierbar durch den Nutzer.

## Recherche-Ergebnisse (validiert, 2026-07-04)

- **Wachhalten**: logind `org.freedesktop.login1.Manager.Inhibit(what, who,
  why, mode)` über den System-Bus; Rückgabe ist ein Unix-FD, der Lock lebt
  solange der FD offen ist (crash-sicher). `what=sleep`, `mode=block`
  blockiert Suspend inkl. GNOME-/KDE-Idle-Suspend und logind-IdleAction,
  beeinflusst Screensaver/Lock NICHT (das täte nur `idle`, das wir bewusst
  nicht nehmen).
- **Same-UID-Lücke (betrifft das Zielsystem!)**: Bis systemd 256 umgeht
  logind Block-Inhibitoren bei D-Bus-Suspend vom selben User (Fix erst in
  systemd 257, PR #30307). XFCE xfpm 4.18 (Ubuntu 24.04, systemd 255) prüft
  Inhibitoren selbst nicht und suspendiert als selber User → logind-Lock
  greift dort nicht zuverlässig. Wirksam auf XFCE ≤4.18:
  `org.freedesktop.PowerManagement.Inhibit` (Session-Bus, von xfpm
  respektiert; Nebenwirkung: unterdrückt dort u.U. auch Lock/DPMS).
- **Lid-Switch**: `block:sleep` schützt NICHT vor Deckel-zu
  (LidSwitchIgnoreInhibited=yes); dafür separater
  `handle-lid-switch`-Inhibitor; DEs übernehmen Lid-Handling teils selbst →
  nicht garantierbar, nur Opt-in.
- **Aufwachen**: Keine unprivilegierte Wake-API (kein CAP_WAKE_ALARM für
  User, `WakeSystem=true` nur in System-Units, keine logind-Wake-API bis
  systemd 258). Etablierter Weg (MythTV-Praxis):
  `sudo -n rtcwake -m no -t <epoch>` mit sudoers-NOPASSWD-Eintrag.
  Muster für manuellen Suspend: dauerhafter `delay:sleep`-Inhibitor +
  `PrepareForSleep`-Signal; bei `true` Alarm setzen und Delay-Lock
  freigeben (Budget: InhibitDelayMaxSec=5 s), bei `false` Lock neu nehmen.
  Achtung: pro RTC nur EIN Alarm (kollidiert mit suspend-then-hibernate);
  RTC-Zeitbasis via /etc/adjtime (rtcwake handhabt das).
- **asyncio-Falle**: CLOCK_MONOTONIC steht im Suspend still →
  `asyncio.sleep(lang)` verschläft Deadlines (CPython-Wontfix #106940).
  Unsere 2-s-Poll-Schleife im TimerManager ist bereits suspend-sicher;
  nach Resume müssen Timer sofort neu evaluiert + NTP geprüft werden.
- **Bibliothek**: `dbus-fast` (asyncio-nativ, FD-Passing über
  `negotiate_unix_fd=True`). jeepney kann unter asyncio keine FDs; QtDBus
  würde den headless Daemon an Qt koppeln. Fallback:
  `systemd-inhibit`-Subprozess (Kindprozess halten/terminieren).

## Entschieden mit dem Nutzer

- `power_mode` Default **`inhibit`**: solange Timer geplant sind oder eine
  Aufnahme läuft, wird Suspend blockiert. `sleep_wake` (schlafen + RTC-Weck)
  und `off` als Konfig-Alternativen.
- **XFCE-Kompat auto-detect** (`XDG_CURRENT_DESKTOP` enthält XFCE → Session-
  PM-Inhibit zusätzlich aktiv), per Config abschaltbar.
- **Lid-Inhibit Opt-in, Default aus** (`power_inhibit_lid`).
- **`mcap power setup`** gibt sudoers-Snippet/Anleitung aus; App probt
  `sudo -n rtcwake` und zeigt Aufwach-Fähigkeit in GUI-Statusbar und
  `mcap power status`.

## Umsetzung

### Neues Paket `src/mediathek_capture/power/`

- **`backend.py`**, schmale, mockbare Schnittstellen:
  - `InhibitBackend` (Protocol): `async take(what: str, why: str) -> Lock`,
    `Lock.release()`. Implementierungen:
    - `LogindBackend` (dbus-fast, System-Bus, `negotiate_unix_fd=True`,
      `Inhibit(...)-FD` halten; `subscribe_prepare_for_sleep(cb)` für das
      Signal).
    - `SubprocessInhibitBackend` (Fallback: `systemd-inhibit --what=...
      --mode=block sleep infinity`-Kind, release = terminate).
    - `SessionPmBackend` (Session-Bus `org.freedesktop.PowerManagement`
      `Inhibit/UnInhibit`, Cookie statt FD; für XFCE-Kompat).
  - `detect_xfce() -> bool` (XDG_CURRENT_DESKTOP).
- **`inhibit.py`**, `SleepInhibitor`: Referenzzähler-basierte „Gründe"
  (`hold(reason)`-Contextmanager/`add/remove`), nimmt bei >0 Gründen die
  konfigurierten Locks (`sleep` [+ `handle-lid-switch` wenn
  `power_inhibit_lid`] + Session-PM wenn XFCE-Kompat) und gibt sie bei 0
  frei. Fehler einzelner Backends loggen, nie crashen; Status-Property für
  UI (`active`, `backends_ok`).
- **`wake.py`**, `WakeScheduler` (nur bei `power_mode='sleep_wake'`):
  dauerhafter `delay:sleep`-Lock, `PrepareForSleep`-Abo. Bei `True`:
  `next_wake_epoch()`-Callback abfragen (nächster Timer-Start minus
  `power_wake_lead_s`), Alarm via konfigurierbarem Kommando-Template
  (`power_wake_command`, Default `sudo -n /usr/sbin/rtcwake -m no -t
  {epoch}`) setzen, Delay-Lock schließen. Bei `False` (Resume): Delay-Lock
  neu nehmen, `on_resume`-Callbacks feuern. `async probe() -> bool`
  (`sudo -n rtcwake --version`) für die Statusanzeige.
- **`manager.py`**, `PowerManager`: bündelt beides nach `cfg.power_mode`;
  API: `recording_started/stopped(id)`, `timers_changed(next_start:
  datetime | None)`, `on_resume`-Callback-Liste, `status()` für UI/CLI.
  Logik: Aufnahme aktiv → Grund „recording“ (immer, auch bei sleep_wake);
  Timer anstehend → bei `inhibit` Grund „timer-pending“, bei `sleep_wake`
  stattdessen WakeScheduler aktiv.

### Integration (bestehende Dateien)

- **`config.py`**: `power_mode: Literal['inhibit','sleep_wake','off'] =
  'inhibit'`, `power_wake_lead_s: int = 180`, `power_inhibit_lid: bool =
  False`, `power_xfce_compat: Literal['auto','on','off'] = 'auto'`,
  `power_wake_command: str = 'sudo -n /usr/sbin/rtcwake -m no -t {epoch}'`.
- **`scheduler/timers.py`** (`TimerManager`): optionaler `power:
  PowerManager | None`; nach jedem add/remove/Statuswechsel
  `power.timers_changed(nächster scheduled-Start)`; um `_run_job` herum
  `power.recording_started/stopped`; `on_resume`: sofortige
  Neu-Evaluation (NTP `ensure_fresh` erzwingen via checked_at-Reset,
  fällige Jobs starten, die 2-s-Schleife bleibt die Basis).
- **`cli.py`**: `record`-Befehl hält Grund „recording“ um `recorder.run()`;
  `daemon` erzeugt PowerManager und verdrahtet ihn mit dem TimerManager;
  neue Befehle `mcap power status` (Modus, aktive Locks, Backends,
  Aufwachen möglich: ja/nein) und `mcap power setup` (sudoers-Snippet +
  Schritte, prüft Ergebnis mit probe()).
- **`gui/services.py`** (`AppServices`): PowerManager erzeugen, an
  TimerManager geben; `start_recording` meldet recording_started/stopped;
  neues Signal `power_status_changed(str)`.
- **`gui/main_window.py`**: Statusbar-Label (z.B. „⏻ wachgehalten (2
  Gründe)“ / „Aufwachen: eingerichtet/fehlt“), gespeist aus
  `power_status_changed`; Warnhinweis-Tooltip zur systemd<257-Lücke.
- **Kern bleibt Qt-frei**: power/ nutzt nur dbus-fast/Subprozesse.

### Dependency

`uv add dbus-fast` (Laufzeit). In Tests wird der MessageBus nie real
verbunden (Backend-Protocol wird gefakt); optionale echte D-Bus-Tests als
`-m live` außerhalb des Coverage-Gates.

### Dokumentation

- `docs/benutzerhandbuch.md`: neuer Abschnitt „Energieverwaltung“ (Modi,
  XFCE-Hinweis, Lid-Grenzen, sudoers-Einrichtung über `mcap power setup`).
- `docs/erkenntnisse.md`: validierte Fakten (Same-UID-Lücke systemd<257,
  Lid-Semantik, CLOCK_MONOTONIC-Suspend-Falle, rtcwake-Muster).
- `plans/2026-07-04-energieverwaltung.md`: dieses Dokument (Konvention).
- CHANGELOG „Unreleased/Added“.
- CLAUDE.md: kurzer Hinweis auf power/-Architektur + Testmuster.

## Tests (TDD, 100%-Gate, ty, ANN)

- `tests/test_power_inhibit.py`: FakeInhibitBackend (zeichnet take/release
  auf); Referenzzählung (2 Gründe → 1 Lock; 0 → release), Lid-/XFCE-Flags
  steuern Lock-Menge, Backend-Fehler → Warnung statt Crash,
  Fallback-Kette logind→Subprozess.
- `tests/test_power_wake.py`: PrepareForSleep-Sequenzen (True→False,
  doppeltes True, Resume ohne vorheriges True), Alarm-Kommando via
  gefaktem `create_subprocess_exec` (Epoch = nächster Timer − lead),
  kein Alarm ohne anstehende Timer, probe() ok/fehlend, Delay-Lock-Zyklus.
- `tests/test_power_manager.py`: Modus-Matrix (inhibit/sleep_wake/off ×
  recording/timer/none), timers_changed-Übergänge, on_resume-Weiterleitung.
- `tests/test_scheduler.py` erweitern: TimerManager meldet
  recording_started/stopped und timers_changed; Resume triggert sofortige
  Ausführung eines währenddessen fällig gewordenen Jobs.
- CLI-Tests: `power status`/`power setup` (Snippet enthält rtcwake-Pfad),
  record hält Grund.
- GUI-Tests: Statusbar-Update über Signal.
- Subprozess-Backend: Fake-Binary-Muster wie in test_ffmpeg (fake_bin).

## Verifikation (Ende-zu-Ende auf dem Zielsystem)

1. `uv run pytest -q --cov` → 338+ Tests, 100%; `uv run ty check src tests`.
2. `mcap daemon` mit Zukunfts-Timer starten → `systemd-inhibit --list`
   zeigt den block:sleep-Lock von mediathek-capture; Timer löschen → Lock
   verschwindet.
3. XFCE-Kompat: `xfconf-query`/xfpm-Log bzw. D-Bus `HasInhibit` auf
   org.freedesktop.PowerManagement prüfen, solange gewartet wird.
4. `mcap power status` ohne sudoers → „Aufwachen: nicht eingerichtet“;
   nach `mcap power setup`-Anleitung (sudoers-Eintrag) → „möglich“;
   `power_mode=sleep_wake` setzen, Timer +10 min, manuell suspenden →
   Alarm gesetzt (vorher per `sudo rtcwake -m show` einsehbar), System
   wacht ~3 min vor Timer auf, Aufnahme startet (Netz-Retry greift).
5. GUI: Statusbar zeigt Wachhalte-/Aufwach-Status während Timer ansteht.
