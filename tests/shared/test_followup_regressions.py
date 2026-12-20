"""Regression tests for the 2026-12-20 follow-up audit fixes."""
from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

import numpy as np


class TestEngineLifecycle:
    def _engine(self):
        import main

        engine = main.SimpleVoiceTranscriber.__new__(main.SimpleVoiceTranscriber)
        engine.tui = MagicMock()
        engine.tui.state = "READY"
        engine.recording = False
        engine.hotkey_system = None
        engine.meeting = None
        engine.visual_notification = MagicMock()
        engine.control_server = MagicMock()
        return engine

    def test_cleanup_restores_system_state_even_if_a_step_raises(self, monkeypatch):
        import control
        import formatter
        import t2

        engine = self._engine()
        engine.tui.stop.side_effect = RuntimeError("tui stop exploded")
        calls = []
        monkeypatch.setattr(formatter, "shutdown", lambda: calls.append("formatter"))
        monkeypatch.setattr(
            t2, "restore_bluetooth_autoswitch", lambda: calls.append("bluetooth")
        )
        monkeypatch.setattr(
            t2, "_close_cached_input_streams", lambda: calls.append("streams")
        )
        monkeypatch.setattr(
            control, "release_instance_lock", lambda: calls.append("lock")
        )

        engine.cleanup()

        assert calls == ["formatter", "bluetooth", "streams", "lock"]

    def test_tui_quit_runs_cleanup_before_os_exit(self, monkeypatch):
        import main

        engine = self._engine()
        order = []
        monkeypatch.setattr(
            engine, "cleanup", lambda: order.append("cleanup")
        )
        monkeypatch.setattr(main.os, "_exit", lambda code: order.append(("exit", code)))
        engine._on_tui_quit()
        assert order == ["cleanup", ("exit", 0)]

    def test_start_recording_rolls_back_when_batcher_start_fails(self, monkeypatch):
        import micro_batcher

        engine = self._engine()
        engine._model_ready_event = threading.Event()
        engine._model_ready_event.set()
        engine.visual_notification = MagicMock()
        engine.audio_cues = MagicMock()
        engine.command_mode = False
        engine._recording_lock = threading.RLock()

        class BadBatcher:
            def __init__(self, **kwargs):
                self.stopped = False

            def start(self):
                raise RuntimeError("audio device missing")

            def stop(self):
                self.stopped = True

        monkeypatch.setattr(micro_batcher, "StreamingMicroBatcher", BadBatcher)
        engine.start_recording()

        assert engine.recording is False
        assert engine.stop_event.is_set()
        assert engine.tui.update_state.called

    def test_record_audio_exception_aborts_batcher_and_returns_to_idle(self, monkeypatch):
        import main

        engine = self._engine()
        engine._recording_lock = threading.RLock()
        engine.stop_event = threading.Event()
        batcher = MagicMock()
        engine.micro_batcher = batcher
        engine.recording = True
        engine.command_capture = False
        monkeypatch.setattr(
            main, "record_audio_stream",
            lambda **kwargs: (_ for _ in ()).throw(RuntimeError("mic vanished")),
        )

        engine.record_audio()

        assert engine.recording is False
        batcher.stop.assert_called_once()
        engine.visual_notification.show_error.assert_called_once()
        engine.tui.update_state.assert_called_with("READY")

    def test_model_load_error_is_reported_even_after_ready_event(self, monkeypatch):
        engine = self._engine()
        engine.model_load_error = "weights missing"
        engine._model_ready_event = threading.Event()
        engine._model_ready_event.set()
        engine.last_capture_seq = 0
        engine.last_capture_outcome = None
        engine.last_transcription = ""
        engine.audio_frames = [np.ones(1600, dtype=np.float32)]
        engine.command_capture = False
        batcher = MagicMock()
        batcher.finish_and_get_text.return_value = "should not be called"

        engine.process_recording(
            micro_batcher=batcher,
            audio_frames=engine.audio_frames,
            start_time=time.time() - 1.0,
            release_time=time.time(),
        )

        batcher.finish_and_get_text.assert_not_called()
        engine.visual_notification.show_error.assert_called_once()
        assert "weights missing" in engine.visual_notification.show_error.call_args[0][0]
        assert engine.last_capture_seq == 1
        assert engine.last_capture_outcome == "error"

    def test_empty_capture_advances_sequence_and_marks_empty(self, monkeypatch):
        engine = self._engine()
        engine._process_lock = threading.RLock()
        engine.last_capture_seq = 0
        engine.last_capture_outcome = None
        engine.last_transcription = "old command"
        engine.command_capture = False
        engine.audio_frames = None
        engine.visual_notification = MagicMock()
        engine.offer_device_change = MagicMock()

        engine.process_recording(
            audio_frames=[],
            start_time=time.time() - 1.0,
            release_time=time.time(),
        )

        assert engine.last_capture_seq == 1
        assert engine.last_capture_outcome == "empty"
        assert engine.last_transcription == "old command"


class TestFirstRunPromptPolicy:
    def test_prompt_policy_is_disabled_before_preload_starts(self, monkeypatch):
        import main
        import model_download
        import t2
        import control

        seen = {}

        def fake_preload(**kwargs):
            seen["prompt_allowed"] = model_download._prompt_allowed
            seen["handler"] = model_download._status_handler
            return InterruptingThread()

        class InterruptingThread:
            def is_alive(self):
                return True

            def join(self, timeout=None):
                raise KeyboardInterrupt()

        monkeypatch.setattr(main, "preload_model", fake_preload)
        monkeypatch.setattr(main, "create_tui", lambda: MagicMock())
        monkeypatch.setattr(main.SimpleVoiceTranscriber, "_wire_tui_callbacks", lambda self: None)
        monkeypatch.setattr(main.SimpleVoiceTranscriber, "_safe_tui_start", lambda self: None)
        monkeypatch.setattr(main.SimpleVoiceTranscriber, "_sync_tui_state", lambda self: None)
        monkeypatch.setattr(main, "load_audio_config", lambda: None)
        monkeypatch.setattr(main, "get_active_device_name", lambda **kw: "vic")
        monkeypatch.setattr(main.SimpleVoiceTranscriber, "_refresh_lifetime_stats", lambda self, **kw: None)
        monkeypatch.setattr(t2, "check_microphone_health", lambda: (True, []))
        monkeypatch.setattr(t2, "register_meeting_hooks", lambda **kw: None)
        monkeypatch.setattr(t2, "register_speaker_hooks", lambda **kw: None)
        monkeypatch.setattr(
            main.SimpleVoiceTranscriber, "_start_model_load_watcher", lambda self: None
        )
        monkeypatch.setattr(
            main.SimpleVoiceTranscriber, "_start_formatter_warm", lambda self: None
        )
        monkeypatch.setattr(main.hal, "detect_platform", lambda: "linux")
        monkeypatch.setattr(main.hal, "get_clipboard_sink", lambda p: MagicMock())
        monkeypatch.setattr(main.hal, "get_audio_cue_player", lambda p: MagicMock())
        monkeypatch.setattr(main.hal, "get_visual_notification", lambda **kw: MagicMock())
        monkeypatch.setattr(main.SimpleVoiceTranscriber, "cleanup", lambda self: None)
        monkeypatch.setattr(control, "ControlServer", lambda *a, **k: MagicMock(start=lambda: False))
        monkeypatch.setattr(main.SimpleVoiceTranscriber, "init_hotkeys", lambda self: None)
        try:
            main.SimpleVoiceTranscriber()
        except KeyboardInterrupt:
            pass

        assert seen.get("prompt_allowed") is False
        assert seen.get("handler") is not None


class TestRecordingModuleOverrides:
    def test_diarize_duration_handles_stereo_frames_first_and_channels_first(self, monkeypatch):
        import diarize

        seen = []

        class FakeBackend:
            @staticmethod
            def available():
                return True

            @staticmethod
            def diarize(audio, sample_rate, **kwargs):
                seen.append(np.asarray(audio).shape)
                return [diarize.Turn(0.0, 1.0, 0)]

        monkeypatch.setattr(diarize, "load_backend", lambda *a, **k: FakeBackend)
        assert len(diarize.diarize(np.zeros((16000, 2), np.float32), 16000)) == 1
        assert len(diarize.diarize(np.zeros((2, 16000), np.float32), 16000)) == 1
        assert seen == [(16000,), (16000,)]
