"""Non-injecting voice-command capture must never type or overwrite clipboard."""
import threading
from unittest.mock import MagicMock

import numpy as np

import t2


def _make_app(monkeypatch, output_mode="type_fast"):
    from main import SimpleVoiceTranscriber

    monkeypatch.setattr(t2, "OUTPUT_MODE", output_mode)
    monkeypatch.setattr(t2, "AUTO_TYPE_TRAILING_SPACE", True)
    monkeypatch.setattr(t2, "AUTO_TYPE_AUTO_PUNCTUATE", True)
    monkeypatch.setattr(t2, "IS_MUTED", True)

    app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
    app.recording = False
    app.copy_to_clipboard = False
    app.start_time = 0.0
    app.release_time = 1.0
    app.last_finish_time = 0.0
    app.audio_frames = np.ones(16000, dtype=np.float32) * 0.05
    app.last_transcription = ""
    app.model_load_error = None
    app._model_ready_event = MagicMock()
    app._model_ready_event.is_set.return_value = True
    app.tui = MagicMock()
    app.tui.state = "READY"
    app.visual_notification = MagicMock()
    app.audio_cues = MagicMock()
    app.hotkey_system = MagicMock()
    app.hotkey_system.are_modifiers_pressed.return_value = False
    app.clipboard_sink = MagicMock()

    app.typed_text = []
    app.hotkey_system.type_text.side_effect = (
        lambda text, fast=False: app.typed_text.append(text) or True
    )
    app.copied_text = []
    monkeypatch.setattr(
        "main.copy_to_clipboard_crossplatform",
        lambda text, sink=None: app.copied_text.append(text) or True,
    )
    return app


def test_command_mode_toggles_in_status_without_touching_output_mode(monkeypatch, tmp_path):
    from main import SimpleVoiceTranscriber

    monkeypatch.setattr(t2, "CONFIG_FILE", str(tmp_path / "config.yaml"))
    saved = []
    monkeypatch.setattr(t2, "save_audio_config", lambda *a, **k: saved.append(True))

    engine = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
    engine.tui = MagicMock()
    engine.tui.state = "READY"
    engine.recording = False
    engine.hotkey_system = None

    reply = engine.handle_control("command-mode", {"value": "on"})
    assert reply["command_mode"] is True
    assert engine.handle_control("status", {})["command_mode"] is True
    assert engine.handle_control("status", {})["output_mode"] == t2.OUTPUT_MODE

    reply = engine.handle_control("command-mode", {})
    assert reply["command_mode"] is False
    assert engine.handle_control("status", {})["command_mode"] is False
    assert saved == [], "command mode is session-only and must not persist config"


def test_command_capture_sets_transcript_but_never_types_or_copies(monkeypatch):
    app = _make_app(monkeypatch)
    app.command_mode = True
    app.command_capture = True
    monkeypatch.setattr("main.process_audio_stream", lambda frames: ("open mousepad", 0.05))

    app.process_recording()

    assert app.last_transcription == "open mousepad"
    assert app.typed_text == []
    assert app.copied_text == []
    app.hotkey_system.type_text.assert_not_called()
    app.visual_notification.hide_notification.assert_called()
    app.visual_notification.show_completed.assert_not_called()
    assert app.tui.state == "READY"


def test_normal_direct_process_recording_still_types(monkeypatch):
    app = _make_app(monkeypatch)
    monkeypatch.setattr("main.process_audio_stream", lambda frames: ("normal dictation", 0.05))

    app.process_recording()

    assert app.last_transcription == "normal dictation."
    assert app.typed_text == ["normal dictation. "]


def test_stop_recording_passes_command_capture_flag_to_processor(monkeypatch):
    from main import SimpleVoiceTranscriber

    monkeypatch.setattr(t2, "IS_MUTED", True)
    app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
    app.recording = True
    app.command_mode = True
    app.command_capture = True
    app.release_time = 0.0
    app.start_time = 0.0
    app.copy_to_clipboard = False
    app.stop_event = threading.Event()
    app.record_thread = None
    app.micro_batcher = None
    app.audio_frames = []
    app._process_lock = threading.Lock()
    app.tui = MagicMock()
    app.visual_notification = MagicMock()
    app.hotkey_system = MagicMock()
    app.audio_cues = MagicMock()

    processed = []
    app.process_recording = lambda **kwargs: processed.append(kwargs)

    app.stop_recording()
    app.process_thread.join(timeout=5.0)

    assert len(processed) == 1
    assert processed[0]["command"] is True
    assert app.command_capture is False
