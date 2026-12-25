"""The live preview re-reads the open chunk for display only."""

import numpy as np

import micro_batcher
import t2


def _speech(seconds):
    t = np.arange(int(16000 * seconds), dtype=np.float32) / 16000
    return (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def test_open_chunk_is_shown_without_entering_the_transcript(monkeypatch):
    seen = []
    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio",
                        lambda **kwargs: "hello there")
    batcher = micro_batcher.StreamingMicroBatcher(on_text=seen.append)
    batcher.audio_buffer = [_speech(1.0)]
    read = batcher._publish_partial()
    assert seen == ["hello there"]
    assert batcher.transcribed_chunks == []
    # Unchanged audio is not read a second time.
    batcher._publish_partial(read)
    assert seen == ["hello there"]


def test_waits_for_a_cut_chunk_to_land(monkeypatch):
    seen = []
    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio",
                        lambda **kwargs: "later words")
    batcher = micro_batcher.StreamingMicroBatcher(on_text=seen.append)
    batcher.audio_buffer = [_speech(1.0)]
    batcher.next_chunk_idx = 1
    batcher._publish_partial()
    assert seen == []


def test_setting_defaults_off_and_rejects_junk(monkeypatch):
    assert t2.DEFAULT_SETTINGS["LIVE_PREVIEW"] == "off"
    monkeypatch.setattr(t2, "save_audio_config", lambda: None)
    monkeypatch.setattr(t2, "LIVE_PREVIEW", "off")
    assert t2.set_live_preview("on") == "on"
    try:
        t2.set_live_preview("maybe")
    except ValueError:
        pass
    else:
        raise AssertionError("junk accepted")
