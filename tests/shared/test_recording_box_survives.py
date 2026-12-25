"""A finishing recording must not close the box of the one that just started."""

import threading
import time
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

def test_a_dead_preview_leaves_the_plain_box(monkeypatch):
    box = VisualNotification(app_name="test", tui=MagicMock())
    made = []
    monkeypatch.setattr(box, "_create_overlay", lambda *a, **k: made.append(a[0]))
    box.recording_active = lambda: True
    child = object()
    box.overlay_processes = [child]
    box._preview_died(child)
    assert made == ["RECORDING"] and box.overlay_processes == []
    # One we closed ourselves is already off the list: nothing to replace.
    box._preview_died(child)
    assert made == ["RECORDING"]

def test_a_new_recording_cancels_the_earlier_hide_timer(monkeypatch):
    box = VisualNotification(app_name="test", tui=MagicMock())
    monkeypatch.setattr(box, "_create_overlay", lambda *a, **k: None)
    timer = MagicMock()
    box._notification_timers = [timer]
    box.show_recording()
    timer.cancel.assert_called_once()

def test_closing_a_box_does_not_wait_for_it():
    box = VisualNotification(app_name="test", tui=MagicMock())
    gate = threading.Event()
    child = MagicMock()
    child.poll.return_value = None
    child.wait.side_effect = lambda timeout=None: gate.wait(5)
    box.overlay_processes = [child]
    started = time.monotonic()
    box._cleanup_overlays()
    assert time.monotonic() - started < 1
    child.terminate.assert_called_once()
    gate.set()
