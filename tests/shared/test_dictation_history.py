"""Opt-in collection of audio/correction pairs, without devices or models."""
import json
import os
import threading
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

import t2
from voice_transcriber import dictation_history as history


@pytest.fixture
def directory(tmp_path, monkeypatch):
    path = tmp_path / "dictation-history"
    monkeypatch.setenv("VT_HISTORY_DIR", str(path))
    return path


def test_off_is_default_and_constructing_writer_creates_nothing(directory):
    assert t2.DEFAULT_SETTINGS["DICTATION_HISTORY"] == "off"
    writer = history.HistoryWriter()
    assert writer._thread is None
    writer.close()
    assert not directory.exists()


def test_audio_round_trip_and_correction_record(directory):
    # Include near-clipping samples and exact 16-bit values, so a mistaken
    # scaling/subtype/channel/rate or lossy codec causes a real failure.
    pcm = np.tile(np.array([-32768, -200, 0, 200, 32767], dtype=np.int16), 3200)
    audio = pcm.astype(np.float32) / 32768
    original = audio.copy()
    writer = history.HistoryWriter()
    assert writer.submit([audio[:8000], audio[8000:]],
                         {"raw_text": "get ignored", "text": "Get ignored."})
    writer.close(timeout=5)
    entries = list(directory.iterdir())
    assert len(entries) == 1
    entry = entries[0]
    decoded, rate = sf.read(entry / "audio.flac", dtype="int16")
    np.testing.assert_array_equal(decoded, pcm)
    np.testing.assert_array_equal(audio, original)
    assert rate == 16000
    info = sf.info(entry / "audio.flac")
    assert (info.format, info.subtype, info.channels) == ("FLAC", "PCM_16", 1)
    record = json.loads((entry / "record.json").read_text())
    assert record["raw_text"] == "get ignored"
    assert record["text"] == "Get ignored."
    assert record["corrected_text"] is None
    assert record["duration_seconds"] == 1
    if os.name == "posix":
        assert entry.stat().st_mode & 0o777 == 0o700
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in entry.iterdir())


def test_storage_failure_is_visible_and_next_record_can_succeed(directory, monkeypatch):
    errors = []
    writer = history.HistoryWriter(on_error=errors.append)
    save = writer._save
    calls = 0

    def fail_once(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("disk full")
        save(*args)

    monkeypatch.setattr(writer, "_save", fail_once)
    assert writer.submit([np.zeros(1600)], {"text": "first"})
    assert writer.submit([np.zeros(1600)], {"text": "second"})
    writer.close(timeout=5)
    assert len(errors) == 1
    records = list(directory.glob("*/record.json"))
    assert len(records) == 1
    assert json.loads(records[0].read_text())["text"] == "second"


def test_quota_never_deletes_existing_records(directory, monkeypatch):
    directory.mkdir()
    existing = directory / "my-corrections.json"
    existing.write_text("keep me")
    monkeypatch.setattr(history, "MAX_BYTES", 8)
    writer = history.HistoryWriter()
    writer.submit([np.zeros(1600)], {"text": "new"})
    writer.close(timeout=5)
    assert list(directory.iterdir()) == [existing]
    assert existing.read_text() == "keep me"
    assert "1 GiB" in writer.last_error


def test_encoder_failure_removes_only_its_partial_record(directory, monkeypatch):
    monkeypatch.setattr(sf, "write", Mock(side_effect=OSError("encode failed")))
    writer = history.HistoryWriter()
    writer.submit([np.zeros(1600)], {"text": "new"})
    writer.close(timeout=5)
    assert not list(directory.iterdir())
    assert writer.last_error


def test_record_that_would_cross_quota_is_not_published(directory, monkeypatch):
    monkeypatch.setattr(history, "MAX_BYTES", 100)
    writer = history.HistoryWriter()
    writer.submit([np.zeros(1600)], {"text": "new"})
    writer.close(timeout=5)
    assert not list(directory.iterdir())
    assert "exceed" in writer.last_error


def test_busy_writer_does_not_block_submit(directory, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    writer = history.HistoryWriter()

    def slow(*args):
        entered.set()
        assert release.wait(timeout=5)

    monkeypatch.setattr(writer, "_save", slow)
    try:
        assert writer.submit([np.zeros(100)], {})
        assert entered.wait(timeout=5)
        assert writer.submit([np.zeros(100)], {})
        assert writer.submit([np.zeros(100)], {})
        assert not writer.submit([np.zeros(100)], {})
        assert "busy" in writer.last_error
    finally:
        release.set()
        writer.close(timeout=5)


def test_long_capture_is_not_silently_truncated(directory, monkeypatch):
    monkeypatch.setattr(history, "MAX_SAMPLES", 100)
    writer = history.HistoryWriter()
    assert not writer.submit([np.zeros(101)], {})
    assert writer._thread is None
    assert not directory.exists()


def test_setting_persists_and_old_config_defaults_off(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"dictation_history": "on", "unknown": 42}))
    monkeypatch.setattr(t2, "CONFIG_FILE", path)
    monkeypatch.setenv("VT_CONFIG_FILE", str(path))
    assert t2.set_dictation_history("on") == "on"
    assert json.loads(path.read_text())["unknown"] == 42
    t2.load_audio_config(path)
    assert t2.get_dictation_history() == "on"
    path.write_text("{}")
    t2.load_audio_config(path)
    assert t2.get_dictation_history() == "off"
    with pytest.raises(ValueError):
        t2.set_dictation_history("maybe")


@pytest.mark.parametrize("capture_enabled,current_setting,expected", [
    (False, "off", False), (False, "on", False),
    (True, "on", True), (True, "off", False),
])
def test_real_delivery_path_respects_capture_time_opt_in(
        monkeypatch, capture_enabled, current_setting, expected):
    from main import SimpleVoiceTranscriber
    monkeypatch.setattr(t2, "DICTATION_HISTORY", current_setting)
    monkeypatch.setattr(t2, "OUTPUT_MODE", "type_fast")
    monkeypatch.setattr(t2, "AUTO_TYPE_AUTO_PUNCTUATE", True)
    app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
    app.tui = Mock()
    app.visual_notification = Mock()
    app._model_ready_event = threading.Event()
    app._model_ready_event.set()
    app.history_writer = Mock()
    app._refresh_lifetime_stats = Mock()
    app.offer_device_change = Mock()
    batcher = Mock()
    batcher.finish_and_get_text.return_value = "Get ignored"
    batcher.last_raw_text = "get ignored"
    frames = [np.ones(1600, dtype=np.float32) * 0.1]
    # Command captures publish through the control API and avoid clipboard or
    # keyboard access; they use the same final recognition/cleanup path.
    app.process_recording(micro_batcher=batcher, audio_frames=frames,
                          start_time=1, release_time=2, command=True,
                          history_enabled=capture_enabled)
    assert app.last_transcription == "Get ignored"
    assert app.history_writer.submit.called is expected
    if expected:
        saved_frames, record = app.history_writer.submit.call_args.args
        assert saved_frames is frames
        assert record["raw_text"] == "get ignored"
        assert record["text"] == "Get ignored"
        assert record["outcome"] == "ok"


def test_partial_transcription_is_not_delivered_or_saved_as_success(monkeypatch):
    import main
    from micro_batcher import TranscriptionIncompleteError
    monkeypatch.setattr(t2, 'DICTATION_HISTORY', 'on')
    copy = Mock()
    monkeypatch.setattr(main, 'copy_to_clipboard_crossplatform', copy)
    app = main.SimpleVoiceTranscriber.__new__(main.SimpleVoiceTranscriber)
    app.tui = Mock()
    app.visual_notification = Mock()
    app._model_ready_event = threading.Event()
    app._model_ready_event.set()
    app.history_writer = Mock()
    app._refresh_lifetime_stats = Mock()
    app.offer_device_change = Mock()
    app.hotkey_system = Mock()
    app.last_transcription = 'previous successful dictation'
    batcher = Mock()
    batcher.finish_and_get_text.side_effect = TranscriptionIncompleteError('one chunk failed')
    batcher.asr_chunks = [{'index': 0, 'text': 'partial recognition'}]
    batcher.failed_chunks = [1]
    frames = [np.ones(1600, dtype=np.float32) * .1]
    app.process_recording(micro_batcher=batcher, audio_frames=frames,
                          start_time=1, release_time=2, command=False,
                          history_enabled=True)
    assert app.last_capture_outcome == 'error'
    assert app.last_transcription == 'previous successful dictation'
    app.hotkey_system.type_text.assert_not_called()
    copy.assert_not_called()
    app._refresh_lifetime_stats.assert_not_called()
    app.offer_device_change.assert_not_called()
    app.visual_notification.show_error.assert_called_once_with('one chunk failed')
    saved_frames, record = app.history_writer.submit.call_args.args
    assert saved_frames is frames
    assert record['outcome'] == 'error'
    assert record['failed_chunks'] == [1]
    assert record['asr_chunks'][0]['text'] == 'partial recognition'
    assert record['raw_text_stage'] == 'chunk_cleaned_before_final_cleanup'
