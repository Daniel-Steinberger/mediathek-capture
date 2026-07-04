"""Tests für das PlayerPanel (Skelett: Videofläche + Transportleiste)."""

import pytest

from mediathek_capture.gui.player import mpv_widget as mw
from mediathek_capture.gui.player.panel import PlayerPanel
from tests.test_gui_player import FakeMpv


@pytest.fixture
def fake_mpv(monkeypatch):
    FakeMpv.instances.clear()
    monkeypatch.setattr(mw, 'MPV_AVAILABLE', True)
    monkeypatch.setattr(mw, 'mpv', type('m', (), {'MPV': FakeMpv}))
    return FakeMpv


class TestPlayerPanel:
    def test_construction_bundles_player_and_transport(self, qtbot, fake_mpv):
        panel = PlayerPanel()
        qtbot.addWidget(panel)
        assert panel.player.available
        assert panel.transport.player is panel.player

    def test_playback_reaches_backend(self, qtbot, fake_mpv):
        panel = PlayerPanel()
        qtbot.addWidget(panel)
        panel.player.play('https://x/master.m3u8')
        assert fake_mpv.instances[0].played == ['https://x/master.m3u8']
