#!/usr/bin/env python3
"""
Cross-platform runtime tests for the Windows CPU-speed fixes.

Covers four things that are easy to regress and must behave identically across
Linux / Windows / macOS:

1. ``transcribe_cohere._cpu_supports_bf16()`` — must keep using /proc/cpuinfo on
   Linux/macOS, and fall back to NumPy's CPUID feature table on Windows (where
   /proc does not exist). Before the fix Windows always loaded float32.
2. ``transcribe_cohere._configure_torch_runtime()`` — CPU thread count must use
   physical cores on Windows and keep the historical ``min(cpu_cnt, 8)`` on
   Linux/macOS.
3. ``SimpleVoiceTranscriber.process_recording()`` — the empty-audio guard must
   accept both a Python list (what ``record_audio_stream`` returns on the
   Windows/native fast path) and a NumPy array, without calling ``.size`` on a
   list.
4. ``t2.get_data_dir()`` / ``stats.stats_path()`` — the per-user data directory
   (where ``stats.json`` and the config live) must resolve to
   ``%LOCALAPPDATA%\vt`` on Windows and ``$XDG_DATA_HOME/vt`` or
   ``~/.local/share/vt`` elsewhere, and the stats file must be created there on
   first launch.

The transcribe_cohere tests require torch/transformers and are skipped where it
is not installed (the lightweight Windows CI runner). The process_recording
tests only need ``main`` and run on every platform.
"""
import builtins
import io
import os
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

# Ensure src is on sys.path
SRC_DIR = Path(__file__).resolve().parents[2] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _import_tc():
    """Import transcribe_cohere, skipping the test if torch isn't available."""
    return pytest.importorskip(
        "transcribe_cohere", reason="requires torch/transformers"
    )


class _FakeUm:
    def __init__(self, feats):
        self.__cpu_features__ = feats


class _FakeCore:
    def __init__(self, feats):
        self._multiarray_umath = _FakeUm(feats)


class _FakeNumpy:
    """Minimal stand-in exposing NumPy's nested __cpu_features__ table."""

    def __init__(self, feats):
        self._core = _FakeCore(feats)


# ===========================================================================
# 1. bf16 CPU detection (the exact behavior that made Windows 2x slower)
# ===========================================================================
@pytest.mark.slow
class TestCpuBf16Detection:
    def _proc_readable_as(self, monkeypatch, content):
        real_open = builtins.open

        def fake_open(path, *args, **kwargs):
            if path == "/proc/cpuinfo":
                return io.StringIO(content)
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", fake_open)

    def _proc_unreadable(self, monkeypatch):
        real_open = builtins.open

        def fake_open(path, *args, **kwargs):
            if path == "/proc/cpuinfo":
                raise FileNotFoundError(path)
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", fake_open)

    def test_proc_cpuinfo_avx512_bf16(self, monkeypatch):
        tc = _import_tc()
        self._proc_readable_as(monkeypatch, "flags\t\t: fpu sse avx512_bf16\n")
        assert tc._cpu_supports_bf16() is True

    def test_proc_cpuinfo_amx_bf16(self, monkeypatch):
        tc = _import_tc()
        self._proc_readable_as(monkeypatch, "flags\t\t: fpu sse amx_bf16\n")
        assert tc._cpu_supports_bf16() is True

    def test_proc_cpuinfo_without_bf16(self, monkeypatch):
        tc = _import_tc()
        self._proc_readable_as(monkeypatch, "flags\t\t: fpu sse avx2 avx512f\n")
        assert tc._cpu_supports_bf16() is False

    def test_windows_numpy_fallback_reports_bf16(self, monkeypatch):
        """No /proc (Windows) -> NumPy CPUID table enables bf16."""
        tc = _import_tc()
        self._proc_unreadable(monkeypatch)
        monkeypatch.setattr(tc, "np", _FakeNumpy({"AVX512BF16": True}), raising=True)
        assert tc._cpu_supports_bf16() is True

    def test_windows_numpy_fallback_amx_bf16(self, monkeypatch):
        tc = _import_tc()
        self._proc_unreadable(monkeypatch)
        monkeypatch.setattr(tc, "np", _FakeNumpy({"AMXBF16": True}), raising=True)
        assert tc._cpu_supports_bf16() is True

    def test_windows_numpy_fallback_without_bf16(self, monkeypatch):
        tc = _import_tc()
        self._proc_unreadable(monkeypatch)
        monkeypatch.setattr(
            tc, "np", _FakeNumpy({"AVX512BF16": False, "AMXBF16": False}), raising=True
        )
        assert tc._cpu_supports_bf16() is False

    def test_no_detection_source_returns_false(self, monkeypatch):
        """If neither /proc nor a NumPy features table is available -> False."""
        tc = _import_tc()
        self._proc_unreadable(monkeypatch)
        monkeypatch.setattr(tc, "np", object(), raising=True)
        assert tc._cpu_supports_bf16() is False


# ===========================================================================
# 2. CPU thread selection (physical cores on Windows, 8-cap elsewhere)
# ===========================================================================
@pytest.mark.slow
class TestCpuThreadSelection:
    def _capture(self, monkeypatch):
        tc = _import_tc()
        calls = []
        # Force the setter branch to run and record the chosen thread count.
        monkeypatch.setattr(tc, "_cached_cpu_threads", None, raising=False)
        monkeypatch.setattr(tc.torch, "set_num_threads", lambda n: calls.append(int(n)))
        return tc, calls

    def test_linux_caps_at_8_threads(self, monkeypatch):
        tc, calls = self._capture(monkeypatch)
        monkeypatch.delenv("VT_CPU_THREADS", raising=False)
        monkeypatch.setattr(tc, "_is_windows", lambda: False)
        monkeypatch.setattr(tc.os, "cpu_count", lambda: 32)
        tc._configure_torch_runtime("cpu")
        assert calls == [8]

    def test_windows_uses_physical_cores(self, monkeypatch):
        tc, calls = self._capture(monkeypatch)
        monkeypatch.delenv("VT_CPU_THREADS", raising=False)
        monkeypatch.setattr(tc, "_is_windows", lambda: True)
        monkeypatch.setattr(tc.os, "cpu_count", lambda: 24)
        fake_psutil = types.SimpleNamespace(cpu_count=lambda logical=True: 12)
        monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
        tc._configure_torch_runtime("cpu")
        assert calls == [12]

    def test_windows_falls_back_when_psutil_unavailable(self, monkeypatch):
        tc, calls = self._capture(monkeypatch)
        monkeypatch.delenv("VT_CPU_THREADS", raising=False)
        monkeypatch.setattr(tc, "_is_windows", lambda: True)
        monkeypatch.setattr(tc.os, "cpu_count", lambda: 24)
        # A None entry in sys.modules makes ``import psutil`` raise ImportError.
        monkeypatch.setitem(sys.modules, "psutil", None)
        tc._configure_torch_runtime("cpu")
        assert calls == [12]  # cpu_cnt // 2 fallback

    def test_env_override_wins_on_all_platforms(self, monkeypatch):
        tc, calls = self._capture(monkeypatch)
        monkeypatch.setenv("VT_CPU_THREADS", "5")
        monkeypatch.setattr(tc, "_is_windows", lambda: False)
        monkeypatch.setattr(tc.os, "cpu_count", lambda: 24)
        tc._configure_torch_runtime("cpu")
        assert calls == [5]


# ===========================================================================
# 3. process_recording empty-audio check: list vs NumPy (the .size crash)
# ===========================================================================
class TestAudioFramesEmptyCheck:
    def _make_app(self, monkeypatch, audio_frames, output_mode="clipboard"):
        from main import SimpleVoiceTranscriber
        import t2 as t2mod

        monkeypatch.setattr(t2mod, "ENABLE_SLM", False)
        monkeypatch.setattr(t2mod, "OUTPUT_MODE", output_mode)
        monkeypatch.setattr(t2mod, "AUTO_TYPE_TRAILING_SPACE", True)
        monkeypatch.setattr(t2mod, "AUTO_TYPE_AUTO_PUNCTUATE", True)
        monkeypatch.setattr(t2mod, "IS_MUTED", True)

        app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
        app.recording = False
        app.copy_to_clipboard = False
        app.start_time = 0.0
        app.release_time = 1.0
        app.last_finish_time = 0.0
        app.audio_frames = audio_frames
        app.last_transcription = ""
        app.model_load_error = None
        app._model_ready_event = MagicMock()
        app._model_ready_event.is_set.return_value = True
        app.tui = MagicMock()
        app.visual_notification = MagicMock()
        app.audio_cues = MagicMock()
        app.hotkey_system = MagicMock()
        app.hotkey_system.are_modifiers_pressed.return_value = False
        app.hotkey_system.type_text.return_value = True
        app.clipboard_sink = MagicMock()

        copy_done = threading.Event()

        def _fake_copy(text, sink=None):
            copy_done.set()
            return True

        monkeypatch.setattr("main.copy_to_clipboard_crossplatform", _fake_copy)
        app._copy_done = copy_done
        return app

    def test_list_audio_frames_without_batcher_does_not_raise(self, monkeypatch):
        """Regression: a list has no .size; the old guard raised AttributeError."""
        frames = [np.zeros(1024, dtype=np.float32)] * 3
        app = self._make_app(monkeypatch, frames)
        seen = []

        def _fake_process(f):
            seen.append(f)
            return "list path ok", 0.01

        monkeypatch.setattr("main.process_audio_stream", _fake_process)

        app.process_recording()  # must not raise
        assert len(seen) == 1
        assert isinstance(seen[0], list)

    def test_list_audio_frames_with_batcher_does_not_raise(self, monkeypatch):
        """Regression: the batcher check must short-circuit before touching .size."""
        frames = [np.zeros(1024, dtype=np.float32)] * 3
        app = self._make_app(monkeypatch, frames)
        app.micro_batcher = MagicMock()
        app.micro_batcher.finish_and_get_text.return_value = "batcher path ok"
        fallback_calls = []
        monkeypatch.setattr(
            "main.process_audio_stream", lambda f: (fallback_calls.append(f) or ("", 0.0))
        )

        app.process_recording()  # must not raise

        app.micro_batcher.finish_and_get_text.assert_called_once()
        assert fallback_calls == []

    def test_process_recording_times_out_when_model_never_ready(self, monkeypatch):
        frames = [np.zeros(1024, dtype=np.float32)] * 3
        app = self._make_app(monkeypatch, frames)
        app._model_ready_event = threading.Event()  # never set!
        monkeypatch.setattr("main.MODEL_READY_TIMEOUT_S", 0.05)

        app.process_recording()

        # Only an *unreported* load is terminal. A load that is merely slow sets
        # the event from the watcher and must not poison the session (see
        # tests/shared/test_model_load_watcher.py).
        assert app.model_load_error is not None
        assert "never finished loading" in app.model_load_error

    def test_numpy_audio_frames_still_work(self, monkeypatch):
        app = self._make_app(
            monkeypatch, np.ones(16000, dtype=np.float32) * 0.05
        )
        seen = []
        monkeypatch.setattr(
            "main.process_audio_stream",
            lambda f: (seen.append(f) or ("numpy path ok", 0.01)),
        )

        app.process_recording()
        assert len(seen) == 1
        assert isinstance(seen[0], np.ndarray)

    def test_process_recording_does_not_clear_subsequent_recording_frames(self, monkeypatch):
        """When recording #2 starts while #1 is processing, #2's frames must not be cleared."""
        frames1 = [np.zeros(1024, dtype=np.float32)] * 2
        app = self._make_app(monkeypatch, frames1)
        seen = []
        monkeypatch.setattr("main.process_audio_stream", lambda f: (seen.append(f) or ("ok", 0.01)))

        # Simulate recording #2 starting while #1 is processing
        frames2 = [np.ones(1024, dtype=np.float32)] * 5
        app.audio_frames = frames2

        app.process_recording(audio_frames=frames1)
        assert seen == [frames1]
        assert app.audio_frames is frames2

    def test_empty_list_without_batcher_returns_early(self, monkeypatch):
        app = self._make_app(monkeypatch, [])
        seen = []
        monkeypatch.setattr(
            "main.process_audio_stream", lambda f: (seen.append(f) or ("", 0.0))
        )

        app.process_recording()
        assert seen == []  # no transcription attempted

    def test_none_audio_frames_without_batcher_returns_early(self, monkeypatch):
        app = self._make_app(monkeypatch, None)
        seen = []
        monkeypatch.setattr(
            "main.process_audio_stream", lambda f: (seen.append(f) or ("", 0.0))
        )

        app.process_recording()
        assert seen == []


# ===========================================================================
# 4. Data-directory selection (where stats.json / config land)
# ===========================================================================
class TestDataDirSelection:
    """``get_data_dir()`` picks the platform data dir; ``stats.json`` lives there.

    ``t2.os`` is replaced with a tiny namespace instead of patching the real
    ``os`` module: ``os.name`` also selects the ``pathlib`` flavour, so flipping
    it globally would break ``Path`` construction (and pytest) on the host.
    """

    def _isolate_home(self, monkeypatch, tmp_path):
        """Never touch the real home: creating ~/AppData on Linux would be a mess."""
        home = tmp_path / "home"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        return home

    def _pretend_platform(self, monkeypatch, name):
        import t2

        monkeypatch.setattr(t2, "os", types.SimpleNamespace(name=name, environ=os.environ))

    def test_windows_uses_localappdata(self, monkeypatch, tmp_path):
        import t2

        home = self._isolate_home(monkeypatch, tmp_path)
        self._pretend_platform(monkeypatch, "nt")
        assert t2.get_data_dir() == home / "AppData" / "Local" / "vt"

    def test_windows_honors_redirected_localappdata(self, monkeypatch, tmp_path):
        import t2
        from voice_transcriber import paths

        self._isolate_home(monkeypatch, tmp_path)
        redirected = tmp_path / "redirected-local"
        monkeypatch.setenv("LOCALAPPDATA", str(redirected))
        self._pretend_platform(monkeypatch, "nt")
        monkeypatch.setattr(paths, "os", types.SimpleNamespace(
            name="nt", environ=os.environ, path=os.path))
        assert t2.get_data_dir() == redirected / "vt"
        assert paths._data_dir() == str(redirected / "vt")

    def test_posix_uses_xdg_local_share(self, monkeypatch, tmp_path):
        import t2

        home = self._isolate_home(monkeypatch, tmp_path)
        self._pretend_platform(monkeypatch, "posix")
        assert t2.get_data_dir() == home / ".local" / "share" / "vt"

    def test_xdg_data_home_wins_on_any_platform(self, monkeypatch, tmp_path):
        import t2

        self._isolate_home(monkeypatch, tmp_path)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
        for platform_name in ("nt", "posix"):
            self._pretend_platform(monkeypatch, platform_name)
            assert t2.get_data_dir() == tmp_path / "xdg" / "vt"

    def test_an_empty_xdg_data_home_means_unset(self, monkeypatch, tmp_path):
        """The XDG basedir spec: an *empty* ``XDG_DATA_HOME`` means "not set".

        It used to be read as set, which resolved ``Path("") / "vt"`` - a
        relative path - so the data dir followed the current working directory
        and settings, stats and transcripts landed wherever the app happened to
        be launched from. ``voice_transcriber.paths`` (which serves the model
        installer and the dictionary) already treated it as unset.
        """
        import t2

        home = self._isolate_home(monkeypatch, tmp_path)
        monkeypatch.setenv("XDG_DATA_HOME", "")
        self._pretend_platform(monkeypatch, "posix")
        data_dir = t2.get_data_dir()
        assert data_dir.is_absolute(), f"relative data dir: {data_dir!r}"
        assert data_dir == home / ".local" / "share" / "vt"

    def test_the_installer_and_the_app_resolve_the_same_windows_dir(self, monkeypatch, tmp_path):
        """``paths`` and ``t2`` must answer the same directory on Windows.

        ``paths`` serves the weight cache and the local dictionary; ``t2`` serves
        stats, device config and meeting output. Divergent answers mean the
        installer caches gigabytes where the app never looks - and ``paths`` used
        the *roaming* profile, which must not carry a model cache at all. The
        equality is the assertion: the shape alone would have passed while they
        disagreed.
        """
        import t2
        from voice_transcriber import paths

        home = self._isolate_home(monkeypatch, tmp_path)
        # ``paths`` resolves the home with os.path.expanduser, t2 with Path.home;
        # pin both so the comparison is about the platform branch and nothing else.
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        self._pretend_platform(monkeypatch, "nt")
        monkeypatch.setattr(paths, "os", types.SimpleNamespace(
            name="nt", environ=os.environ, path=os.path))

        app_dir = str(t2.get_data_dir())
        installer_dir = paths._data_dir()
        assert installer_dir == app_dir, (
            f"the installer writes to {installer_dir!r} but the app reads {app_dir!r}")
        assert installer_dir.endswith(os.path.join("AppData", "Local", "vt")), installer_dir

    def test_first_launch_creates_stats_in_the_windows_data_dir(self, monkeypatch, tmp_path):
        """End-to-end: Windows path resolution + automatic file creation."""
        import stats

        home = self._isolate_home(monkeypatch, tmp_path)
        self._pretend_platform(monkeypatch, "nt")
        monkeypatch.delenv("VT_STATS_FILE", raising=False)  # use the platform default
        monkeypatch.setattr(stats, "_cleaned_temp_files", False)

        target = home / "AppData" / "Local" / "vt" / "stats.json"
        assert stats.stats_path() == target
        assert not target.exists()

        stats.record_session_start()  # what engine startup does

        assert target.exists(), "first launch must create stats.json in the data dir"
        assert stats.snapshot()["sessions"] == 1

    def test_first_launch_creates_stats_in_the_posix_data_dir(self, monkeypatch, tmp_path):
        import stats

        home = self._isolate_home(monkeypatch, tmp_path)
        self._pretend_platform(monkeypatch, "posix")
        monkeypatch.delenv("VT_STATS_FILE", raising=False)
        monkeypatch.setattr(stats, "_cleaned_temp_files", False)

        target = home / ".local" / "share" / "vt" / "stats.json"
        assert stats.stats_path() == target
        stats.record_session_start()
        assert target.exists()


@pytest.mark.slow
class TestQuantizeDynamicDefaults:
    def test_default_is_off_on_cpu(self, monkeypatch):
        tc = _import_tc()
        monkeypatch.delenv("VT_INT8_DYNAMIC", raising=False)
        fake_model = object()
        assert tc._maybe_quantize_dynamic(fake_model, device="cpu") is fake_model



# ===========================================================================
# 3b. The batcher handed to the worker is the one that gets finished
# ===========================================================================
class TestTheRecordingOwnsItsBatcher:
    """Regression: process_recording ignored the batcher it was given.

    It re-read ``self.micro_batcher`` instead, so a second push-to-talk while the
    first utterance was still transcribing finished the *new* recording's
    batcher: that worker stopped, the new recording's audio was discarded, and
    the first utterance was never transcribed. One deleted line.
    """

    def test_the_handed_over_batcher_is_finished_and_the_live_one_is_not(self, monkeypatch):
        from main import SimpleVoiceTranscriber
        import t2 as t2mod

        monkeypatch.setattr(t2mod, "ENABLE_SLM", False)
        monkeypatch.setattr(t2mod, "OUTPUT_MODE", "clipboard")
        monkeypatch.setattr(t2mod, "AUTO_TYPE_TRAILING_SPACE", True)
        monkeypatch.setattr(t2mod, "AUTO_TYPE_AUTO_PUNCTUATE", True)
        monkeypatch.setattr(t2mod, "IS_MUTED", True)

        app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
        app.recording = False
        app.copy_to_clipboard = False
        app.start_time = 0.0
        app.release_time = 1.0
        app.last_finish_time = 0.0
        app.audio_frames = None
        app.last_transcription = ""
        app.model_load_error = None
        app._model_ready_event = MagicMock()
        app._model_ready_event.is_set.return_value = True
        app.tui = MagicMock()
        app.visual_notification = MagicMock()
        app.audio_cues = MagicMock()
        app.hotkey_system = MagicMock()
        app.hotkey_system.are_modifiers_pressed.return_value = False
        app.hotkey_system.type_text.return_value = True
        app.clipboard_sink = MagicMock()

        first = MagicMock()
        first.finish_and_get_text.return_value = "the first utterance"
        second = MagicMock()
        second.finish_and_get_text.return_value = "the second utterance"
        # The recording in flight belongs to `first`; `second` is already live.
        app.micro_batcher = second

        app.process_recording(micro_batcher=first)  # must not raise

        first.finish_and_get_text.assert_called_once()
        second.finish_and_get_text.assert_not_called()


class TestStuckCaptureThread:
    """A capture thread wedged in PortAudio must not be raced.

    ``record_thread.join(timeout=10)`` was unchecked: on a timeout the processing
    thread built the tail chunk from ``audio_buffer``/``total_samples`` while the
    capture thread could still be appending to them, so the last block was
    dispatched twice or dropped.
    """

    def test_a_wedged_capture_thread_drops_the_utterance_loudly(self, monkeypatch):
        from main import SimpleVoiceTranscriber
        import t2 as t2mod

        monkeypatch.setattr("main.RECORD_THREAD_JOIN_TIMEOUT_S", 0.01)
        monkeypatch.setattr(t2mod, "IS_MUTED", False)

        class _StuckThread:
            def join(self, timeout=None):
                return None

            def is_alive(self):
                return True

        batcher = MagicMock()
        app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
        app.recording = True
        app.release_time = 0.0
        app.start_time = 0.0
        app.copy_to_clipboard = False
        app.stop_event = MagicMock()
        app.record_thread = _StuckThread()
        app.micro_batcher = batcher
        app.audio_frames = None
        app._process_lock = threading.Lock()
        app.tui = MagicMock()
        app.visual_notification = MagicMock()
        app.hotkey_system = MagicMock()
        app.audio_cues = MagicMock()

        processed = []
        app.process_recording = lambda **kwargs: processed.append(kwargs)

        app.stop_recording()
        app.process_thread.join(timeout=5.0)

        assert processed == [], "the tail must not be dispatched onto a live buffer"
        batcher.stop.assert_called_once()          # released without stitching
        batcher.finish_and_get_text.assert_not_called()
        assert app.visual_notification.show_error.called


@pytest.mark.parametrize('owned_capture', [False, True])
def test_stop_worker_keeps_original_audio_when_a_new_recording_publishes(owned_capture):
    from main import SimpleVoiceTranscriber
    a = [np.ones(100, dtype=np.float32)]
    b = [np.zeros(200, dtype=np.float32)]
    app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
    app.recording = True
    app.stop_event = threading.Event()
    app.audio_frames = a
    app.micro_batcher = types.SimpleNamespace(history_enabled=True)
    if owned_capture:
        app._active_capture = {'stop_event': app.stop_event, 'batcher': app.micro_batcher, 'frames': a}
    app._process_lock = threading.Lock()
    app.start_time = 1.0
    received = []
    app.process_recording = lambda **kw: received.append(kw)
    app.record_thread = types.SimpleNamespace(
        join=lambda **kw: setattr(app, 'audio_frames', b), is_alive=lambda: False)
    app.stop_recording()
    app.process_thread.join(timeout=2)
    assert len(received) == 1
    assert received[0]['audio_frames'] is a
    assert received[0]['history_enabled'] is True
    assert app.audio_frames is b


def test_capture_worker_uses_its_bound_event_and_batcher(monkeypatch):
    import main
    app = main.SimpleVoiceTranscriber.__new__(main.SimpleVoiceTranscriber)
    old_stop = threading.Event()
    old_batcher = MagicMock()
    old_frames = [np.ones(100, dtype=np.float32)]
    capture = {'stop_event': old_stop, 'batcher': old_batcher, 'frames': []}
    new_frames = [np.zeros(200, dtype=np.float32)]
    app.stop_event = threading.Event()
    app.micro_batcher = MagicMock()
    app.audio_frames = new_frames
    def record(*, stream_callback, stop_event):
        assert stop_event is old_stop
        assert stream_callback == old_batcher.feed_audio
        return old_frames
    monkeypatch.setattr(main, 'record_audio_stream', record)
    app.record_audio(capture)
    assert capture['frames'] is old_frames
    assert app.audio_frames is new_frames


def test_cohere_does_not_turn_inference_failure_into_silence(monkeypatch):
    tc = _import_tc()
    model = types.SimpleNamespace(transcribe=MagicMock(side_effect=RuntimeError('fake failure')))
    monkeypatch.setattr(tc, 'get_model', lambda **kw: (model, object()))
    monkeypatch.setattr(tc, '_configure_torch_runtime', lambda device: None)
    with pytest.raises(RuntimeError, match='Cohere inference failed'):
        tc.transcribe_audio(audio_data=np.full(16000, .1, dtype=np.float32), device='cpu')
