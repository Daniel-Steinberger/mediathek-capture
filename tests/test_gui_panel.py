"""Tests für das PlayerPanel (Video + Transport + Schnittleiste)."""

import pytest

from mediathek_capture.gui.player import mpv_widget as mw
from mediathek_capture.gui.player import panel as panel_mod
from mediathek_capture.gui.player.panel import PlayerPanel
from tests.conftest import zdf_channel
from tests.test_ffmpeg import make_media_session
from tests.test_gui_player import FakeMpv
from tests.test_gui_views import sync_run_bg


@pytest.fixture
def fake_mpv(monkeypatch):
    FakeMpv.instances.clear()
    monkeypatch.setattr(mw, 'MPV_AVAILABLE', True)
    monkeypatch.setattr(mw, 'mpv', type('m', (), {'MPV': FakeMpv}))
    return FakeMpv


@pytest.fixture
def panel(qtbot, gui_services, fake_mpv, monkeypatch):
    monkeypatch.setattr(panel_mod, 'run_bg', sync_run_bg)
    p = PlayerPanel(gui_services)
    qtbot.addWidget(p)
    return p


class PanelWithSession(PlayerPanel):
    """Deklariert das dynamische Testattribut für ty."""

    test_session: object


@pytest.fixture
def cut_panel(qtbot, gui_services, fake_mpv, monkeypatch, segment_files):
    """PlayerPanel mit echter Mini-Session (reale ffmpeg-Verarbeitung)."""
    monkeypatch.setattr(panel_mod, 'run_bg', sync_run_bg)
    p = PanelWithSession(gui_services)
    qtbot.addWidget(p)
    p.test_session = make_media_session(
        gui_services.store, zdf_channel(), segment_files, audio=False
    )
    return p


class TestPlayerPanel:
    def test_construction_bundles_player_and_transport(self, panel):
        assert panel.player.available
        assert panel.transport.player is panel.player

    def test_play_file_resets_cut_context(self, panel, fake_mpv):
        panel.session_id = 'alt'
        panel.mark_in = 1.0
        panel.play_file('/x/film.mkv')
        assert fake_mpv.instances[0].played[-1] == '/x/film.mkv'
        assert panel.session_id is None and panel.mark_in is None


class TestPanelCut:
    def test_load_session_builds_preview_and_keyframes(self, cut_panel, fake_mpv):
        p = cut_panel
        p.load_session(p.test_session.id)
        assert p.preview_path and p.preview_path.exists()
        assert p.keyframes
        assert fake_mpv.instances[0].played[-1] == str(p.preview_path)
        assert 'Keyframes' in p.cut_bar.info.text()

    def test_marks_and_snap_info(self, cut_panel, fake_mpv):
        p = cut_panel
        p.load_session(p.test_session.id)
        backend = fake_mpv.instances[0]

        backend.time_pos = 1.2
        p.set_in()
        assert p.mark_in == 1.2
        backend.time_pos = 3.0
        p.set_out()
        assert p.mark_out == 3.0
        assert 'Keyframe-Cut beginnt' in p.cut_bar.snap_label.text()

        p._goto(None)  # kein Marker -> no-op
        p._goto(p.mark_in)
        assert (1.2, 'absolute') in backend.seeks

    def test_export_requires_preview_and_marks(self, cut_panel):
        p = cut_panel
        p._export()
        assert 'Keine Vorschau' in p.cut_bar.status.text()
        p.load_session(p.test_session.id)
        p._export()
        assert 'In- und Out-Punkt' in p.cut_bar.status.text()

    def test_keyframe_cut_export(self, cut_panel):
        p = cut_panel
        p.load_session(p.test_session.id)
        p.mark_in, p.mark_out = 0.5, 2.5
        p.cut_bar.name_edit.setText('schnitt-test')
        p._export()
        out = p.services.store.path(p.test_session.id) / 'export' / 'schnitt-test.mkv'
        assert out.exists()
        assert 'Fertig' in p.cut_bar.status.text()

    def test_smart_cut_export_default_name(self, cut_panel):
        p = cut_panel
        p.load_session(p.test_session.id)
        p.mark_in, p.mark_out = 0.7, 2.2
        p.cut_bar.smart_check.setChecked(True)
        p._export()
        assert 'Fertig' in p.cut_bar.status.text()

    def test_cut_error_is_shown(self, cut_panel, monkeypatch):
        from mediathek_capture.ffmpeg.runner import FfmpegError

        p = cut_panel
        p.load_session(p.test_session.id)
        p.mark_in, p.mark_out = 0.5, 2.0

        async def boom(*a, **kw):
            raise FfmpegError(1, 'kaputt')

        monkeypatch.setattr(panel_mod, 'keyframe_cut', boom)
        p._export()
        assert 'fehlgeschlagen' in p.cut_bar.status.text()

    def test_shortcuts_trigger_player(self, cut_panel, fake_mpv):
        p = cut_panel
        p.load_session(p.test_session.id)
        backend = fake_mpv.instances[0]
        backend.time_pos = 1.0
        from PySide6.QtGui import QShortcut

        keys = {sc.key().toString(): sc for sc in p.findChildren(QShortcut)}
        keys['I'].activated.emit()
        assert p.mark_in == 1.0
        backend.time_pos = 2.0
        keys['O'].activated.emit()
        assert p.mark_out == 2.0
        keys[','].activated.emit()
        keys['.'].activated.emit()
        assert ('frame-back-step',) in backend.commands
        keys['Space'].activated.emit()
        assert backend.pause is True

    def test_snap_info_without_keyframes(self, cut_panel):
        p = cut_panel
        p.keyframes = []
        p.mark_in = 1.0
        p._update_labels()
        assert p.cut_bar.snap_label.text() == ''
