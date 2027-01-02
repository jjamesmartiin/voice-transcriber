#!/usr/bin/env python3
"""Unit tests for the meeting-mode capture lifecycle (milestone D2).

Everything here is model-free and device-free: the new
``voice_transcriber.meeting`` module is exercised through its injected capture
and audio-consumer seams, so the state machine, the spill buffer and the
progress arithmetic are all proven without a microphone and without the
~50 MB of diarization weights (the diarization design plan sec 9).

Hermeticity: ``tests/shared/conftest.py`` blocks real non-loopback connects, and
the synthetic capture below never opens a PortAudio stream.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_transcriber import meeting  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
class SyntheticCapture:
    """A capture source that feeds canned chunks and then waits to be stopped."""

    def __init__(self, chunks, *, fail=None, ready=None):
        self.chunks = list(chunks)
        self.fail = fail
        self.ready = ready or threading.Event()
        self.device = "UNSET"

    def __call__(self, on_chunk, stop, sample_rate, device):
        self.device = device
        try:
            for chunk in self.chunks:
                if stop.is_set():
                    break
                on_chunk(chunk)
        finally:
            self.ready.set()
        if self.fail is not None:
            raise self.fail
        stop.wait(5.0)


def _audio_seconds(seconds, sample_rate=16000, value=0.1):
    return np.full(int(seconds * sample_rate), value, dtype=np.float32)


def _start_and_wait_ready(session, capture, **kwargs):
    status = session.start(**kwargs)
    assert status.state == "recording"
    assert capture.ready.wait(5.0), "capture never started"
    return status


# ---------------------------------------------------------------------------
# The import-free rule (mirrors test_diarize.py)
# ---------------------------------------------------------------------------
def test_importing_meeting_does_not_import_sounddevice_or_t2():
    code = (
        "import sys; sys.path.insert(0, %r); "
        "from voice_transcriber import meeting; "
        "assert 'sounddevice' not in sys.modules, 'sounddevice leaked into import'; "
        "assert 't2' not in sys.modules, 't2 leaked into import'; "
        "assert 'main' not in sys.modules, 'main leaked into import'; "
        "print('OK')" % str(SRC_DIR)
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


# ---------------------------------------------------------------------------
# Spill threshold arithmetic / normalisation
# ---------------------------------------------------------------------------
def test_default_spill_threshold_is_ten_minutes():
    """600 s x 16 000 frames/s x 4 bytes = ~38.4 MB of in-memory tail."""
    assert meeting.DEFAULT_SPILL_MINUTES == 10
    assert meeting.MIN_SPILL_MINUTES == 1
    assert meeting.MAX_SPILL_MINUTES == 240
    # The shipped value must be one the settings modal can reach, i.e. inside the
    # accepted range (the cycle list itself lives in t2.MEETING_SPILL_CHOICES;
    # meeting.py used to carry a third copy that nothing read).
    assert meeting.MIN_SPILL_MINUTES <= meeting.DEFAULT_SPILL_MINUTES <= meeting.MAX_SPILL_MINUTES


@pytest.mark.parametrize("value,expected", [
    (None, 10),
    (5, 5),
    ("20", 20),
    (" 30 ", 30),
    (0, 10),
    (-5, 10),
    (999, 10),
    (True, 10),          # a bool is not a minute count
    ("ten", 10),
    (10.9, 10),
])
def test_normalize_spill_minutes(value, expected):
    assert meeting.normalize_spill_minutes(value) == expected


# ---------------------------------------------------------------------------
# Progress arithmetic
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("processed,total,expected", [
    (0, 0, 0),
    (0, 10, 0),
    (1, 3, 33),
    (2, 3, 67),
    (3, 3, 100),
    (5, 3, 100),          # clamped
    (-1, 10, 0),
    ("x", 10, 0),
    (None, 10, 0),
    (1, None, 0),
    (1, -10, 0),
    ("2", "4", 50),
])
def test_progress_percent(processed, total, expected):
    assert meeting.progress_percent(processed, total) == expected


def test_set_progress_updates_the_status():
    session = meeting.MeetingSession()
    assert session.set_progress(1, 4) == 25
    status = session.status()
    assert status.progress_pct == 25
    assert status.processed == 1
    assert status.total == 4


# ---------------------------------------------------------------------------
# AudioSpillBuffer: retention, order, and the temp file
# ---------------------------------------------------------------------------
def test_buffer_below_the_threshold_never_creates_a_temp_file(tmp_path):
    buffer = meeting.AudioSpillBuffer(
        sample_rate=1000, spill_after_s=1, directory=str(tmp_path)
    )
    buffer.append(np.ones(500, dtype=np.float32))
    assert buffer.spilled is False
    assert buffer.temp_path is None

    audio = buffer.read_all()
    assert audio.shape == (500,)
    assert buffer.temp_path is None  # still no file, even after read-back
    buffer.close()


def test_buffer_spills_past_the_threshold_and_frees_memory(tmp_path):
    buffer = meeting.AudioSpillBuffer(
        sample_rate=1000, spill_after_s=1, directory=str(tmp_path)
    )
    for _ in range(3):
        buffer.append(np.zeros(500, dtype=np.float32))

    assert buffer.spilled is True
    assert buffer.total_frames == 1500
    # The tail is what is left in memory; the first 1000 frames went to disk.
    assert buffer.memory_frames == 500
    assert buffer.memory_frames <= buffer.spill_after_frames
    path = buffer.temp_path
    assert path is not None and os.path.exists(path)

    buffer.close()
    assert not os.path.exists(path)


def test_spilled_read_back_preserves_order_and_values(tmp_path):
    buffer = meeting.AudioSpillBuffer(
        sample_rate=1000, spill_after_s=1, directory=str(tmp_path)
    )
    buffer.append(np.full(1000, 1.0, dtype=np.float32))
    buffer.append(np.full(700, 2.0, dtype=np.float32))

    audio = buffer.read_all()
    assert audio.shape == (1700,)
    assert np.allclose(audio[:1000], 1.0)
    assert np.allclose(audio[1000:], 2.0)
    assert buffer.closed is False
    buffer.close()


def test_read_back_reports_progress_per_block(tmp_path):
    buffer = meeting.AudioSpillBuffer(
        sample_rate=100, spill_after_s=1, directory=str(tmp_path)
    )
    buffer.append(np.zeros(250, dtype=np.float32))
    seen = []
    buffer.read_all(progress=lambda done, total: seen.append((done, total)))
    assert seen
    assert seen[-1] == (250, 250)
    assert all(done <= total for done, total in seen)
    buffer.close()


def test_read_all_flags_a_truncated_spill_file(tmp_path):
    """A short spill file is recorded, not silently papered over."""
    buffer = meeting.AudioSpillBuffer(
        sample_rate=1000, spill_after_s=1, directory=str(tmp_path)
    )
    buffer.append(np.zeros(2000, dtype=np.float32))
    assert buffer.truncated is False
    os.truncate(buffer.temp_path, 800 * meeting._BYTES_PER_SAMPLE)

    audio = buffer.read_all()

    assert audio.shape == (800,)  # the real frames, not uninitialised memory
    assert buffer.truncated is True
    buffer.close()


def test_buffer_close_is_idempotent_and_removes_the_file(tmp_path):
    buffer = meeting.AudioSpillBuffer(
        sample_rate=1000, spill_after_s=1, directory=str(tmp_path)
    )
    buffer.append(np.zeros(2000, dtype=np.float32))
    path = buffer.temp_path
    assert path is not None
    buffer.close()
    buffer.close()  # must not raise or double-unlink
    assert not os.path.exists(path)
    with pytest.raises(meeting.MeetingStateError):
        buffer.append(np.zeros(1, dtype=np.float32))


def test_long_capture_does_not_grow_memory_without_bound(tmp_path):
    """The whole reason the spill exists: capture memory is capped, always."""
    buffer = meeting.AudioSpillBuffer(
        sample_rate=1000, spill_after_s=1, directory=str(tmp_path)
    )
    chunk = np.zeros(250, dtype=np.float32)
    peak = 0
    for _ in range(400):  # 100 000 frames == 100 s at 1 kHz
        buffer.append(chunk)
        peak = max(peak, buffer.memory_frames)

    assert buffer.total_frames == 100_000
    assert peak <= buffer.spill_after_frames + int(chunk.size)
    buffer.close()


# ---------------------------------------------------------------------------
# State machine transitions
# ---------------------------------------------------------------------------
def test_a_capture_runs_to_completion(tmp_path):
    capture = SyntheticCapture([_audio_seconds(0.1, sample_rate=1000)])
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path)
    )
    _start_and_wait_ready(session, capture, spill_minutes=1)
    assert session.state == "recording"

    session.stop()
    assert session.wait(5.0) is True
    assert session.state == "idle"
    status = session.status()
    assert status.duration_s == pytest.approx(0.1, abs=1e-6)
    assert status.progress_pct == 100


def test_stopping_when_not_started_is_an_error():
    session = meeting.MeetingSession()
    with pytest.raises(meeting.MeetingStateError, match="not recording"):
        session.stop()


def test_starting_twice_is_an_error(tmp_path):
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path)
    )
    _start_and_wait_ready(session, capture, spill_minutes=1)
    try:
        with pytest.raises(meeting.MeetingStateError, match="already recording"):
            session.start(spill_minutes=1)
    finally:
        session.stop()
        session.wait(5.0)


def test_state_enum_values_are_the_reported_strings():
    assert meeting.MeetingState.IDLE == "idle"
    assert meeting.MeetingState.RECORDING == "recording"
    assert meeting.MeetingState.PROCESSING == "processing"


# ---------------------------------------------------------------------------
# Temp-file cleanup on the failure paths
# ---------------------------------------------------------------------------
def test_temp_file_is_deleted_when_capture_fails(tmp_path):
    capture = SyntheticCapture(
        [_audio_seconds(0.05, sample_rate=1000)] * 4,
        fail=RuntimeError("microphone died"),
    )
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path)
    )
    _start_and_wait_ready(session, capture, spill_minutes=1)

    assert session.wait(5.0) is True
    status = session.status()
    assert status.state == "idle"
    assert status.error and "microphone died" in status.error
    assert session.temp_path is None
    assert list(tmp_path.iterdir()) == []  # nothing left behind


def test_temp_file_is_deleted_when_the_consumer_fails(tmp_path):
    def explode(_audio, _rate):
        raise RuntimeError("turn slicer exploded")

    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path), on_audio=explode
    )
    _start_and_wait_ready(session, capture, spill_minutes=1)
    session.stop()
    assert session.wait(5.0) is True
    assert session.state == "idle"
    assert list(tmp_path.iterdir()) == []


def test_close_deletes_the_temp_file_while_recording(tmp_path):
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path)
    )
    # 10 frames per frame? sample_rate=10 -> 1 min == 600 frames; spill quickly.
    session.start(spill_minutes=1, sample_rate=10)
    capture.ready.wait(5.0)
    # Append enough through the buffer to force a spill, then close mid-capture.
    for _ in range(10):
        session._append_chunk(np.zeros(100, dtype=np.float32))
    assert session.spilled is True

    session.close()
    assert session.state == "idle"
    assert session.temp_path is None
    assert list(tmp_path.iterdir()) == []


def test_close_waits_for_the_finalize_it_cannot_see_yet(tmp_path):
    """Regression: ``close()`` never joined the finalize thread.

    ``_finalize`` is started by the capture thread's ``finally``, so it is still
    ``None`` when ``close()`` builds its join tuple. ``close()`` therefore forced
    the session idle while the finalize was still reading, and the finalize's own
    ``finally`` then reset the buffer and state of whatever session was live by
    the time it finished: every later chunk was dropped and ``stop()`` raised.
    """
    capture = SyntheticCapture([_audio_seconds(0.02, sample_rate=1000) for _ in range(4)])
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path)
    )
    session.start(sample_rate=1000)
    assert capture.ready.wait(5.0), "capture never started"

    in_read = threading.Event()
    release = threading.Event()

    def gated_progress(processed, total):
        # Hold the finalize mid-read-back, which is where the old ``close()``
        # raced past it.
        in_read.set()
        release.wait(5.0)
        session.set_progress(processed, total)

    session._on_read_progress = gated_progress

    closed = threading.Thread(target=session.close, name="test-close")
    closed.start()
    try:
        assert in_read.wait(5.0), "the finalize never began reading the audio back"
        # The finalize owns the session until it finishes. A new capture starting
        # here is exactly what let the stale finalize wipe it.
        assert session.state == "processing"
        with pytest.raises(meeting.MeetingStateError):
            session.start(sample_rate=1000)
    finally:
        release.set()
        closed.join(10.0)

    assert closed.is_alive() is False
    assert session.state == "idle"

    # ...and the session is genuinely reusable once the finalize has finished.
    second = SyntheticCapture([_audio_seconds(0.02, sample_rate=1000)])
    session._capture = second
    session.start(sample_rate=1000)
    assert second.ready.wait(5.0), "the second capture never started"
    session._append_chunk(np.zeros(50, dtype=np.float32))
    session.stop()
    assert session.wait(5.0) is True
    assert list(tmp_path.iterdir()) == []


def test_spill_oserror_marks_buffer_truncated(tmp_path):
    buf = meeting.AudioSpillBuffer(sample_rate=16000, directory=str(tmp_path), spill_after_s=0)
    buf.append(np.ones(1000, dtype=np.float32))

    class BrokenHandle:
        def write(self, data):
            raise OSError(28, "No space left on device")
        def flush(self):
            pass

    buf._handle = BrokenHandle()
    buf._chunks = [np.ones(500, dtype=np.float32)]
    buf._spill()
    assert buf.truncated is True


def test_every_captured_chunk_is_tapped_for_a_live_view(tmp_path):
    """The live transcript is fed by the capture, not by the read-back at the end.

    The session stays model-free: it only forwards each chunk to whoever asked
    (main.py feeds a micro-batcher, so the meeting screen can show words).
    """
    seen = []
    capture = SyntheticCapture([_audio_seconds(0.02, sample_rate=1000) for _ in range(3)])
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path), on_chunk=seen.append
    )
    _start_and_wait_ready(session, capture)
    session.close()

    assert len(seen) == 3
    assert all(hasattr(chunk, "size") for chunk in seen)


def test_a_failing_live_tap_cannot_break_the_capture(tmp_path):
    """A displayed line is optional; the recording is not."""
    def boom(chunk):
        raise RuntimeError("the live view died")

    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path), on_chunk=boom
    )
    _start_and_wait_ready(session, capture)

    assert session.state == "recording"
    assert session.status().error is None
    session.close()
    assert session.state == "idle"


def test_audio_consumer_receives_the_read_back_audio(tmp_path):
    received = {}

    def consume(audio, rate):
        received["audio"] = np.array(audio)
        received["rate"] = rate

    chunks = [_audio_seconds(0.05, sample_rate=1000, value=0.25)]
    capture = SyntheticCapture(chunks)
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path), on_audio=consume
    )
    _start_and_wait_ready(session, capture, spill_minutes=1)
    session.stop()
    assert session.wait(5.0) is True
    assert received["rate"] == 1000
    assert received["audio"].shape == (50,)
    assert np.allclose(received["audio"], 0.25)


def test_a_truncated_spill_file_is_reported_as_an_incomplete_recording(tmp_path):
    """A short spill must reach the consumer, but with a loud error attached."""
    received = {}

    def consume(audio, rate):
        received["audio"] = np.array(audio)

    capture = SyntheticCapture([])
    session = meeting.MeetingSession(
        sample_rate=10, capture=capture, directory=str(tmp_path), on_audio=consume
    )
    session.start(spill_minutes=1, sample_rate=10)
    assert capture.ready.wait(5.0), "capture never started"
    # Two 600-frame chunks each cross the 600-frame threshold, so nothing is
    # left in memory: the temp file is the whole recording the moment we stop.
    for _ in range(2):
        session._append_chunk(np.full(600, 0.5, dtype=np.float32))
    path = session.temp_path
    assert path is not None and os.path.exists(path)
    # Simulate a full disk mid-spill: the file is shorter than the capture.
    os.truncate(path, 800 * meeting._BYTES_PER_SAMPLE)

    session.stop()
    assert session.wait(5.0) is True
    status = session.status()
    assert status.error and "incomplete" in status.error.lower()
    assert received["audio"].shape == (800,)


# ---------------------------------------------------------------------------
# Status callback / TUI wiring seam
# ---------------------------------------------------------------------------
def test_on_change_is_notified_of_transitions(tmp_path):
    seen = []
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    session = meeting.MeetingSession(
        sample_rate=1000,
        capture=capture,
        directory=str(tmp_path),
        on_change=lambda status: seen.append(status.state),
    )
    _start_and_wait_ready(session, capture, spill_minutes=1)
    session.stop()
    session.wait(5.0)
    assert "recording" in seen
    assert seen[-1] == "idle"


def test_elapsed_is_frozen_once_processing_begins(tmp_path):
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    session = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path)
    )
    _start_and_wait_ready(session, capture, spill_minutes=1)
    time.sleep(0.05)
    session.stop()
    session.wait(5.0)
    first = session.status().elapsed_s
    time.sleep(0.05)
    assert session.status().elapsed_s == first


# ---------------------------------------------------------------------------
# Engine + control-API wiring
# ---------------------------------------------------------------------------
def _make_engine(tmp_path, monkeypatch):
    """A real ``SimpleVoiceTranscriber`` with no TUI, no audio, no model."""
    from unittest.mock import MagicMock

    import main
    import t2

    monkeypatch.setattr(t2, "CONFIG_FILE", str(tmp_path / "config.yaml"))
    # Tests must not depend on whatever a previous test left in the globals.
    t2.set_meeting("off")
    t2.set_meeting_spill_minutes(10)
    engine = main.SimpleVoiceTranscriber.__new__(main.SimpleVoiceTranscriber)
    engine.tui = MagicMock()
    engine.tui.state = "READY"
    engine.recording = False
    engine.hotkey_system = None
    engine.last_transcription = ""
    return engine


def test_meeting_start_refuses_while_mode_is_off(tmp_path, monkeypatch):
    import t2

    engine = _make_engine(tmp_path, monkeypatch)
    engine.meeting = meeting.MeetingSession(sample_rate=1000)
    t2.set_meeting("off")
    try:
        with pytest.raises(ValueError, match="meeting mode is off"):
            engine.handle_control("meeting-start", {})
        assert engine.meeting.state == "idle"
        assert engine.meeting.temp_path is None
    finally:
        t2.set_meeting("off")


def test_meeting_control_lifecycle(tmp_path, monkeypatch):
    import t2

    engine = _make_engine(tmp_path, monkeypatch)
    t2.set_meeting("on")
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    engine.meeting = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path / "meetings")
    )
    (tmp_path / "meetings").mkdir()
    try:
        reply = engine.handle_control("meeting-start", {})
        assert reply["ok"] is True
        assert reply["meeting_state"] == "recording"
        assert reply["meeting_progress"] == 0
        assert capture.ready.wait(5.0)

        # Starting twice is an error, not a second capture.
        with pytest.raises(ValueError, match="already recording"):
            engine.handle_control("meeting-start", {})

        engine.handle_control("meeting-stop", {})
        assert engine.meeting.wait(5.0)
        status = engine.handle_control("status", {})
        assert status["meeting_state"] == "idle"
        assert status["meeting_progress"] == 100
        # The read-back freed the temp file on the success path too.
        assert list((tmp_path / "meetings").iterdir()) == []
    finally:
        t2.set_meeting("off")


def test_meeting_control_start_wires_the_live_view(tmp_path, monkeypatch):
    """``meeting-start`` must start the live transcript batcher, like the
    settings-modal action; otherwise a scripted capture shows only a timer."""
    import t2

    engine = _make_engine(tmp_path, monkeypatch)
    t2.set_meeting("on")
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    engine.meeting = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path / "meetings")
    )
    (tmp_path / "meetings").mkdir()
    started, stopped = [], []
    monkeypatch.setattr(
        engine, "_start_meeting_live_batcher", lambda: started.append(True)
    )
    monkeypatch.setattr(
        engine, "_stop_meeting_live_batcher", lambda: stopped.append(True)
    )
    try:
        engine.handle_control("meeting-start", {})
        assert started == [True], "control start skipped the live view"
        assert capture.ready.wait(5.0)

        engine.handle_control("meeting-stop", {})
        assert engine.meeting.wait(5.0)
        assert stopped == [True], "control stop left the live view running"
    finally:
        t2.set_meeting("off")


def test_meeting_start_warns_when_diarization_model_is_missing(tmp_path, monkeypatch):
    import t2
    from voice_transcriber import diarize
    from unittest.mock import MagicMock

    engine = _make_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(t2, "CONFIG_FILE", str(tmp_path / "config.yaml"))
    monkeypatch.delenv("VT_DIARIZATION_MODELS", raising=False)
    t2.set_meeting("on")
    t2.set_diarization("on")
    monkeypatch.setattr(diarize, "available", lambda backend=None: False)
    engine.visual_notification = MagicMock()
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    engine.meeting = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path / "meetings")
    )
    (tmp_path / "meetings").mkdir()
    monkeypatch.setattr(engine, "_start_meeting_live_batcher", lambda: None)
    monkeypatch.setattr(engine, "_stop_meeting_live_batcher", lambda: None)
    try:
        reply = engine.handle_control("meeting-start", {})
        assert reply["meeting_warning"]
        assert "diarization-download" in reply["meeting_warning"]
        assert reply["diarization_ready"] is False
        assert engine.tui.print_warning.called
        assert engine.visual_notification.hide_notification.called
        assert capture.ready.wait(5.0)
        engine.handle_control("meeting-stop", {})
        assert engine.meeting.wait(5.0)
    finally:
        t2.set_meeting("off")
        t2.set_diarization("off")


def test_meeting_start_warning_respects_diarization_override(tmp_path, monkeypatch):
    import t2
    from voice_transcriber import diarize

    engine = _make_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(t2, "CONFIG_FILE", str(tmp_path / "config.yaml"))
    t2.set_meeting("on")
    t2.set_diarization("on")
    monkeypatch.setenv("VT_DIARIZATION_MODELS", str(tmp_path / "custom"))
    monkeypatch.setattr(diarize, "available", lambda backend=None: False)
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    engine.meeting = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path / "meetings")
    )
    (tmp_path / "meetings").mkdir()
    monkeypatch.setattr(engine, "_start_meeting_live_batcher", lambda: None)
    monkeypatch.setattr(engine, "_stop_meeting_live_batcher", lambda: None)
    try:
        reply = engine.handle_control("meeting-start", {})
        assert "VT_DIARIZATION_MODELS" in reply["meeting_warning"]
        assert "diarization-download" not in reply["meeting_warning"]
        assert capture.ready.wait(5.0)
        engine.handle_control("meeting-stop", {})
        assert engine.meeting.wait(5.0)
    finally:
        t2.set_meeting("off")
        t2.set_diarization("off")


def test_meeting_start_without_labels_does_not_warn(tmp_path, monkeypatch):
    import t2
    from voice_transcriber import diarize

    engine = _make_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(t2, "CONFIG_FILE", str(tmp_path / "config.yaml"))
    monkeypatch.delenv("VT_DIARIZATION_MODELS", raising=False)
    t2.set_meeting("on")
    t2.set_diarization("off")
    monkeypatch.setattr(diarize, "available", lambda backend=None: False)
    capture = SyntheticCapture([_audio_seconds(0.05, sample_rate=1000)])
    engine.meeting = meeting.MeetingSession(
        sample_rate=1000, capture=capture, directory=str(tmp_path / "meetings")
    )
    (tmp_path / "meetings").mkdir()
    monkeypatch.setattr(engine, "_start_meeting_live_batcher", lambda: None)
    monkeypatch.setattr(engine, "_stop_meeting_live_batcher", lambda: None)
    try:
        reply = engine.handle_control("meeting-start", {})
        assert reply["meeting_warning"] is None
        assert not engine.tui.print_warning.called
        assert capture.ready.wait(5.0)
        engine.handle_control("meeting-stop", {})
        assert engine.meeting.wait(5.0)
    finally:
        t2.set_meeting("off")
        t2.set_diarization("off")


def test_transcript_warning_is_surfaced_in_status(tmp_path, monkeypatch):
    from meeting_pipeline import MeetingTranscript

    engine = _make_engine(tmp_path, monkeypatch)
    transcript = MeetingTranscript(
        warning="Speaker labels unavailable",
        path=str(tmp_path / "meeting.txt"),
    )

    engine._on_meeting_transcript(transcript)

    assert engine.meeting_warning == "Speaker labels unavailable"
    assert engine.tui.print_warning.called
    assert engine._meeting_fields()["meeting_warning"] == "Speaker labels unavailable"


def test_download_progress_does_not_clobber_meeting_state(tmp_path, monkeypatch):
    from types import SimpleNamespace

    engine = _make_engine(tmp_path, monkeypatch)
    engine.process_thread = None
    engine.meeting = SimpleNamespace(
        status=lambda: SimpleNamespace(state="recording")
    )

    engine._on_model_download_status("Downloading model", 10, "Downloading...")

    assert engine.tui.update_state.call_count == 0

    engine.meeting = SimpleNamespace(status=lambda: SimpleNamespace(state="idle"))
    engine._on_model_download_status("Downloading model", 10, "Downloading...")
    engine.tui.update_state.assert_called_with("PROCESSING", "Downloading...")


def test_diarization_download_completion_reports_and_restores_state(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    engine = _make_engine(tmp_path, monkeypatch)
    engine.process_thread = None
    engine._model_ready_event = threading.Event()
    engine._model_ready_event.set()
    engine.visual_notification = MagicMock()
    engine.meeting_warning = "stale warning"
    engine._diarization_ready = lambda: True

    engine._on_diarization_download_done(True)
    assert engine.tui.print_event.called
    assert engine.meeting_warning is None
    assert engine.visual_notification.hide_notification.called
    engine.tui.update_state.assert_any_call("READY")

    engine.tui.reset_mock()
    engine.visual_notification.hide_notification.reset_mock()
    engine._model_ready_event.set()
    engine._on_diarization_download_done(False, "disk full")
    assert engine.tui.print_warning.called
    failure_text = str(engine.tui.print_warning.call_args)
    assert "disk full" in failure_text
    assert engine.visual_notification.hide_notification.called
    engine.tui.update_state.assert_any_call("READY")


def test_diarization_download_completion_warns_when_runtime_is_missing(
        tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    engine = _make_engine(tmp_path, monkeypatch)
    engine.process_thread = None
    engine.visual_notification = MagicMock()
    engine._diarization_ready = lambda: False

    engine._on_diarization_download_done(True)

    assert engine.tui.print_warning.called
    assert "sherpa-onnx" in str(engine.tui.print_warning.call_args)


def test_meeting_state_transitions_arm_and_cancel_the_watchdog(tmp_path, monkeypatch):
    """A TUI-started capture must arm the same ceiling as a control start.

    Periodic ticker callbacks repeat state="recording"; only the entry into
    recording may arm, or every tick would extend the deadline.
    """
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import main

    engine = main.SimpleVoiceTranscriber.__new__(main.SimpleVoiceTranscriber)
    engine.tui = MagicMock()
    engine.control_server = MagicMock()
    recording = SimpleNamespace(state="recording", elapsed_s=0.0, progress_pct=0)
    processing = SimpleNamespace(state="processing", elapsed_s=0.0, progress_pct=10)

    engine._on_meeting_change(recording)
    engine._on_meeting_change(recording)  # ticker repeat must not re-arm
    engine._on_meeting_change(processing)
    engine._on_meeting_change(SimpleNamespace(state="idle", elapsed_s=0.0, progress_pct=100))

    assert engine.control_server.note_meeting_started.call_count == 1
    assert engine.control_server.note_meeting_stopped.call_count == 1
    phases = [
        call.kwargs.get("phase")
        for call in engine.tui.update_state.call_args_list
        if call.args and call.args[0] == "MEETING"
    ]
    assert "recording" in phases and "processing" in phases


def test_meeting_stop_when_idle_is_an_error(tmp_path, monkeypatch):
    engine = _make_engine(tmp_path, monkeypatch)
    engine.meeting = meeting.MeetingSession(sample_rate=1000)
    with pytest.raises(ValueError, match="not recording"):
        engine.handle_control("meeting-stop", {})


def test_meeting_setting_and_spill_verbs(tmp_path, monkeypatch):
    import t2

    engine = _make_engine(tmp_path, monkeypatch)
    try:
        reply = engine.handle_control("meeting", {"value": "on"})
        assert reply["ok"] is True
        assert reply["meeting"] == "on"
        assert reply["meeting_setting"] == "on"

        # Omitting the value flips the toggle, per the verb's "toggles" spec.
        reply = engine.handle_control("meeting", {})
        assert reply["meeting"] == "off"
        engine.handle_control("meeting", {})
        assert t2.get_meeting() == "on"

        reply = engine.handle_control("meeting-spill", {"value": "20"})
        assert reply["meeting_spill_minutes"] == 20

        with pytest.raises(ValueError, match="expects minutes"):
            engine.handle_control("meeting-spill", {"value": "soon"})
    finally:
        t2.set_meeting("off")
        t2.set_meeting_spill_minutes(10)


def test_status_reports_meeting_while_off(tmp_path, monkeypatch):
    engine = _make_engine(tmp_path, monkeypatch)
    engine.meeting = meeting.MeetingSession(sample_rate=1000)
    status = engine.handle_control("status", {})
    assert status["meeting"] == "off"
    assert status["meeting_setting"] == "off"
    assert status["meeting_state"] == "idle"
    assert status["meeting_progress"] == 0
    assert status["meeting_elapsed_s"] == 0.0
    assert status["meeting_spill_minutes"] == 10


# ---------------------------------------------------------------------------
# The off gate: with meeting mode off the dictation path is unchanged
# ---------------------------------------------------------------------------
def test_meeting_off_does_not_touch_the_dictation_path(tmp_path, monkeypatch):
    """Regression pin for the plan's "off is byte-identical" requirement.

    A full dictation cycle is driven with meeting mode off, and the produced
    text must be exactly the established golden value while the meeting session
    is never started and leaves nothing on disk.
    """
    from unittest.mock import MagicMock

    import main
    import t2

    monkeypatch.setattr(t2, "CONFIG_FILE", str(tmp_path / "config.yaml"))
    meetings_dir = tmp_path / "meetings"
    meetings_dir.mkdir()
    t2.set_meeting("off")
    monkeypatch.setattr(t2, "OUTPUT_MODE", "type_fast")
    monkeypatch.setattr(t2, "AUTO_TYPE_TRAILING_SPACE", False)
    monkeypatch.setattr(t2, "AUTO_TYPE_AUTO_PUNCTUATE", False)

    try:
        engine = main.SimpleVoiceTranscriber.__new__(main.SimpleVoiceTranscriber)
        engine.recording = False
        engine.copy_to_clipboard = False
        engine._model_ready_event = MagicMock()
        engine._model_ready_event.is_set.return_value = True
        engine.model_load_error = None
        engine.tui = MagicMock()
        engine.visual_notification = MagicMock()
        engine.clipboard_sink = MagicMock()
        engine.start_time = 0.0
        engine.release_time = 1.0
        engine.last_finish_time = 0.0
        engine.audio_frames = np.ones(16000, dtype=np.float32) * 0.05
        engine.last_transcription = ""
        engine.hotkey_system = MagicMock()
        engine.hotkey_system.are_modifiers_pressed.return_value = False
        typed = []
        engine.hotkey_system.type_text.side_effect = (
            lambda text, fast=False: typed.append(text) or True
        )

        # A spy session: starting it here would be the bug this test catches.
        session = meeting.MeetingSession(sample_rate=1000, directory=str(meetings_dir))
        start_calls = []
        monkeypatch.setattr(
            session, "start", lambda **kwargs: start_calls.append(kwargs)
        )
        engine.meeting = session

        monkeypatch.setattr(
            "main.process_audio_stream", lambda frames: ("hello world", 0.1)
        )
        monkeypatch.setattr(
            "main.copy_to_clipboard_crossplatform", lambda text, sink=None: True
        )

        engine.process_recording()

        assert typed == ["hello world"]  # unchanged dictation output
        assert start_calls == []          # meeting capture never started
        assert session.state == "idle"
        assert list(meetings_dir.iterdir()) == []
    finally:
        t2.set_meeting("off")
