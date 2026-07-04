"""Unit-Tests für den MarksController (In/Out-Logik + Keyframe-Snap)."""

from mediathek_capture.gui.player.marks import MarksController


class TestMarksController:
    def test_set_in_and_out(self, qtbot):
        m = MarksController()
        emitted = []
        m.marks_changed.connect(lambda a, b: emitted.append((a, b)))

        m.set_in(1.2)
        assert m.mark_in == 1.2 and m.mark_out is None
        m.set_out(3.0)
        assert m.mark_out == 3.0
        assert emitted == [(1.2, None), (1.2, 3.0)]

    def test_in_behind_out_discards_out(self, qtbot):
        m = MarksController()
        m.set_in(1.0)
        m.set_out(3.0)
        m.set_in(3.5)
        assert m.mark_in == 3.5 and m.mark_out is None

    def test_out_before_in_discards_in(self, qtbot):
        m = MarksController()
        m.set_in(2.0)
        m.set_out(1.0)
        assert m.mark_in is None and m.mark_out == 1.0

    def test_clear(self, qtbot):
        m = MarksController()
        m.set_in(1.0)
        m.set_out(2.0)
        m.clear()
        assert m.mark_in is None and m.mark_out is None

    def test_snap_text_without_mark_or_keyframes(self, qtbot):
        m = MarksController()
        assert m.snap_text() == ''
        m.set_in(1.0)
        assert m.snap_text() == ''  # keine Keyframes

    def test_snap_text_with_keyframes(self, qtbot):
        m = MarksController()
        m.set_keyframes([0.0, 2.0, 4.0])
        m.set_in(2.5)
        text = m.snap_text()
        assert 'Keyframe-Cut beginnt' in text
        assert '0:00:02.000' in text  # Keyframe davor
        assert '0:00:04.000' in text  # naechster Keyframe

    def test_snap_text_behind_last_keyframe(self, qtbot):
        m = MarksController()
        m.set_keyframes([0.0, 2.0])
        m.set_in(5.0)
        text = m.snap_text()
        # kein naechster Keyframe -> beide Angaben zeigen den davor
        assert text.count('0:00:02.000') == 2
