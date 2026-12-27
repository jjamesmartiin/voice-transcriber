"""The "final_pass" setting: one pass over the whole recording on release."""
import numpy as np
import pytest

import micro_batcher
import t2


def _run(monkeypatch, final_pass):
    seen = []

    def fake(audio_data=None, sample_rate=16000, **_):
        seen.append(len(audio_data))
        return "Run it from the host to the NAS." if len(audio_data) > 6 * 16000 else "Run it."

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.final_pass = final_pass
    batcher.start()
    speech = (0.3 * np.sin(np.arange(1600) * 0.3)).astype(np.float32)
    quiet = np.zeros(1600, dtype=np.float32)
    for block in [speech] * 50 + [quiet] * 5 + [speech] * 20:
        batcher.feed_audio(block)
    return batcher.finish_and_get_text(), seen


def test_final_pass_replaces_the_stitched_chunks(monkeypatch):
    text, seen = _run(monkeypatch, True)
    assert text.strip() == "Run it from the host to the NAS."
    assert max(seen) > 6 * 16000


def test_final_pass_is_off_unless_asked_for(monkeypatch):
    _, seen = _run(monkeypatch, False)
    assert max(seen) < 6 * 16000


def test_auto_follows_the_device(monkeypatch):
    monkeypatch.setattr(t2, "FINAL_PASS", "auto")
    monkeypatch.setattr(t2, "get_device", lambda: "cuda")
    assert t2.final_pass_active()
    monkeypatch.setattr(t2, "get_device", lambda: "cpu")
    assert not t2.final_pass_active()


def _seam(monkeypatch, window_text, first="Run it from the host."):
    def fake(audio_data=None, sample_rate=16000, **_):
        seconds = len(audio_data) / sample_rate
        if seconds > 6:
            return window_text
        return first if seconds > 4 else "To the NAS."

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.seam_check = True
    batcher.start()
    speech = (0.3 * np.sin(np.arange(1600) * 0.3)).astype(np.float32)
    quiet = np.zeros(1600, dtype=np.float32)
    for block in [speech] * 50 + [quiet] * 5 + [speech] * 20:
        batcher.feed_audio(block)
    return batcher.finish_and_get_text().strip()


def test_a_stop_the_window_does_not_hear_is_removed(monkeypatch):
    assert _seam(monkeypatch, "Run it from the host to the NAS.") == "Run it from the host to the NAS."


def test_a_stop_the_window_also_hears_is_kept(monkeypatch):
    assert _seam(monkeypatch, "Run it from the host. To the NAS.") == "Run it from the host. To the NAS."


def test_a_window_that_lost_the_words_changes_nothing(monkeypatch):
    assert _seam(monkeypatch, "something else entirely") == "Run it from the host. To the NAS."


def test_a_question_mark_the_window_does_not_hear_is_removed(monkeypatch):
    text = _seam(monkeypatch, "Run it from the host to the NAS.", first="Run it from the host?")
    assert text == "Run it from the host to the NAS."


@pytest.mark.parametrize("first, window", [
    # the pair also occurs elsewhere in the window
    ("Run it from the host.", "the host to start. Run it from the host. To the NAS."),
    # a real question, where the window hears only a comma
    ("Run it from the host?", "Run it from the host, to the NAS."),
])
def test_an_unclear_window_keeps_the_ending(monkeypatch, first, window):
    assert _seam(monkeypatch, window, first=first) == f"{first} To the NAS."


@pytest.mark.parametrize("said, typed", [
    ("see where, uh, is it", "see where is it"),
    ("Restart the, um, server", "Restart the server"),
    ("Yes, uh, I think so", "Yes, I think so"),
    ("If it fails, uh, restart it", "If it fails, restart it"),
])
def test_commas_around_a_filler(said, typed):
    assert micro_batcher.clean_hallucinations(said, skip_slm=True).rstrip(".") == typed


def _forced(monkeypatch, window_text, first="It should have gotten turned.",
            second="turned into a number."):
    """Unbroken speech, so the only cut is a forced one."""
    calls = []

    def fake(audio_data=None, sample_rate=16000, **_):
        calls.append(len(audio_data) / sample_rate)
        if len(calls) == 1:
            return first
        return second if len(calls) == 2 else window_text

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.seam_check = True
    batcher.start()
    speech = (0.3 * np.sin(np.arange(1600) * 0.3)).astype(np.float32)
    for _ in range(100):
        batcher.feed_audio(speech)
    return batcher.finish_and_get_text().strip()


def test_a_word_heard_by_both_sides_of_a_forced_cut_is_written_once(monkeypatch):
    text = _forced(monkeypatch, "should have gotten turned into a number")
    assert text == "It should have gotten turned into a number."


@pytest.mark.parametrize("window", [
    "should have gotten turned turned into a number",  # really said twice
    "something else entirely",
])
def test_a_doubled_word_the_window_does_not_clear_is_kept(monkeypatch, window):
    assert _forced(monkeypatch, window).lower().count("turned") == 2


def test_part_of_a_version_number_is_not_a_doubled_word(monkeypatch):
    text = _forced(monkeypatch, "kernel to version 6.5.12 and pin it",
                   first="Upgrade to version 6", second="6.5.12 and pin it.")
    assert "6.5.12 and pin it." in text
