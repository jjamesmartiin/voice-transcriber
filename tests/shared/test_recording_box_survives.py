"""A finishing recording must not close the box of the one that just started."""

from unittest.mock import MagicMock

from notifications import VisualNotification


def test_earlier_recording_cannot_close_the_new_box(monkeypatch):
    box = VisualNotification(app_name="test", tui=MagicMock())
    made = []
    monkeypatch.setattr(box, "_create_overlay", lambda *a, **k: made.append(a[0]))
    closed = []
    monkeypatch.setattr(box, "_cleanup_overlays", lambda: closed.append(True))
    box.recording_active = lambda: True
    box.hide_notification()
    box.show_processing()
    box.show_completed(sub_text="earlier words")
    box.show_error("earlier failure")
    box.show_warning("earlier warning")
    assert closed == [] and made == []
    box.tui.update_state.assert_not_called()
    # Failures and words from the earlier recording are still reported.
    box.tui.print_error.assert_called_once()
    box.tui.print_warning.assert_called_once()
    box.tui.print_transcription.assert_called_once()
