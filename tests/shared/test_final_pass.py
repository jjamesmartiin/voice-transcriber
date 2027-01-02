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


@pytest.mark.parametrize("first, second, window, expected", [
    # the capital and the stop came from the cut, not from the speaker
    ("26, twelve, 30, and then.", "Underscore and then time.",
     "twelve, 30, and then underscore and then time.",
     "26, twelve, 30, and then underscore and then time."),
    # a sentence really did end there
    ("I get that.", "Yeah, seems fine to me.", "I get that. Yeah, seems fine to me.",
     "I get that. Yeah, seems fine to me."),
    # a name keeps the capital the window also hears
    ("we listened to.", "Gorillas all day.", "we listened to Gorillas all day.",
     "We listened to Gorillas all day."),
    ("add something to the Google?", "calendar if it shows up.",
     "something to the Google calendar if it shows up.",
     "add something to the Google calendar if it shows up."),
])
def test_a_forced_cut_takes_its_punctuation_from_the_window(monkeypatch, first, second, window, expected):
    assert _forced(monkeypatch, window, first=first, second=second) == expected


def test_a_forced_cut_the_window_cannot_settle_is_left_to_the_word_list(monkeypatch):
    text = _forced(monkeypatch, "something else entirely",
                   first="click the open recordings.", second="Thing in the menu.")
    assert text == "click the open recordings thing in the menu."


def test_a_forced_cut_is_placed_by_the_words_after_it(monkeypatch):
    text = _forced(monkeypatch, "I say, open the window in a new session.",
                   first="I say, open the win.", second="In a new session.")
    assert text == "I say, open the win in a new session."


SPEECH = (0.3 * np.sin(np.arange(1600) * 0.3)).astype(np.float32)
QUIET = np.zeros(1600, dtype=np.float32)


LIVE = ("Restart the server after lunch. Then check that the backup finished "
        "and the disk has room. Send me the log.")


@pytest.mark.parametrize("final, lost", [
    # a whole sentence is gone
    ("Restart the server after lunch. Send me the log.", True),
    # the end is gone
    ("Restart the server after lunch.", True),
    # only a few words are gone
    ("Restart the server after lunch. Then check the disk has room. Send me the log.", False),
    # reworded at about the same length
    ("Restart the server after lunch. Next make sure this backup is done "
     "plus that drive shows space. Send me the log.", False),
    # punctuation, case and fillers are not words
    ("restart the server, uh, after lunch, then check that the backup finished "
     "and the disk has room, send me the log", False),
    # more text than the chunks had
    (LIVE + " And tell the others.", False),
])
def test_what_counts_as_lost_words(final, lost):
    assert micro_batcher.final_pass_lost_words(LIVE, final) is lost


@pytest.mark.parametrize("missing, lost", [(7, False), (8, True)])
def test_the_length_of_a_lost_run(missing, lost):
    words = [f"word{chr(97 + i)}" for i in range(20)]
    final = " ".join(words[:5] + words[5 + missing:])
    assert micro_batcher.final_pass_lost_words(" ".join(words), final) is lost


@pytest.mark.parametrize("whole, typed", [
    ("Restart it.", "live"),
    ("One pass over the whole recording, with no words missing at all, "
     "restart the server after lunch and check the backup and the disk.", "final"),
])
def test_a_final_pass_that_drops_a_run_keeps_the_live_text(monkeypatch, whole, typed):
    first = "Restart the server after lunch and check the backup and the disk."

    def fake(audio_data=None, sample_rate=16000, **_):
        seconds = len(audio_data) / sample_rate
        if seconds > 6:
            return whole
        return first if seconds > 4 else "Send me the log."

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.final_pass = True
    batcher.start()
    speech = (0.3 * np.sin(np.arange(1600) * 0.3)).astype(np.float32)
    quiet = np.zeros(1600, dtype=np.float32)
    for block in [speech] * 50 + [quiet] * 5 + [speech] * 20:
        batcher.feed_audio(block)
    text = batcher.finish_and_get_text()
    if typed == "live":
        assert "check the backup" in text and "Send me the log" in text
    else:
        assert "no words missing" in text


def _pause(monkeypatch, window_text, first="I do not see the", second="Constant noise now.",
           case_check=True):
    calls = []

    def fake(audio_data=None, sample_rate=16000, **_):
        seconds = len(audio_data) / sample_rate
        calls.append(seconds)
        if seconds > 6:
            return window_text
        return first if seconds > 4 else second

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.case_check = case_check
    batcher.start()
    speech = (0.3 * np.sin(np.arange(1600) * 0.3)).astype(np.float32)
    quiet = np.zeros(1600, dtype=np.float32)
    for block in [speech] * 50 + [quiet] * 5 + [speech] * 20:
        batcher.feed_audio(block)
    return " ".join(batcher.finish_and_get_text().split()), len(calls)


def test_a_capital_from_a_pause_is_lowered_when_the_window_hears_it_so(monkeypatch):
    text, _ = _pause(monkeypatch, "I do not see the constant noise now.")
    assert text == "I do not see the constant noise now."


@pytest.mark.parametrize("window", [
    "I do not see the Constant noise now.",   # a name
    "I do not see the. Constant noise now.",  # a sentence ended
    "something else entirely",
])
def test_a_capital_the_window_does_not_clear_is_kept(monkeypatch, window):
    text, _ = _pause(monkeypatch, window)
    assert "Constant" in text


@pytest.mark.parametrize("first, second, case_check", [
    ("I do not see the", "constant noise now.", True),   # no capital to check
    ("I do not see it.", "Constant noise now.", True),   # a finished sentence
    ("I do not see the", "I can hear it.", True),
    ("I do not see the", "Constant noise now.", False),  # switched off
])
def test_no_window_is_heard_when_there_is_nothing_to_check(monkeypatch, first, second, case_check):
    _, calls = _pause(monkeypatch, "unused", first=first, second=second, case_check=case_check)
    assert calls == 2


@pytest.mark.parametrize("window, expected", [
    ("I do not see the constant noise now.", "constant"),
    ("I do not see the Constant noise now.", "Constant"),
])
def test_a_capital_at_a_forced_cut_is_checked_without_the_seam_check(monkeypatch, window, expected):
    calls = []

    def fake(audio_data=None, sample_rate=16000, **_):
        calls.append(len(audio_data))
        if len(calls) == 1:
            return "I do not see the."
        return "Constant noise now." if len(calls) == 2 else window

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.case_check = True
    batcher.start()
    speech = (0.3 * np.sin(np.arange(1600) * 0.3)).astype(np.float32)
    for _ in range(100):
        batcher.feed_audio(speech)
    assert f"see the {expected} noise" in batcher.finish_and_get_text()


NAMES = ("apple bridge candle desert engine forest garden hammer island jacket kettle ladder "
         "market needle orange pencil quarry ribbon saddle tunnel umbrella valley window "
         "yellow zebra anchor").split()


def _rolling(monkeypatch, fail=None, share=True):
    """One word a second, told apart by loudness. Returns raw text and seconds heard."""
    seen, drafts = [], []
    level = [0.1 + 0.02 * i for i in range(len(NAMES))]

    def fake(audio_data=None, sample_rate=16000, draft=None, **_):
        seconds = len(audio_data) / sample_rate
        seen.append(seconds)
        drafts.append(draft)
        if fail and seconds > 8 and len([s for s in seen if s > 8]) == fail:
            raise RuntimeError("model fell over")
        heard = [name for name, loud in zip(NAMES, level, strict=True)
                 if np.count_nonzero(np.isclose(np.abs(audio_data), loud, atol=1e-4)) > 9000]
        if not share and seconds > 8 and heard[0] != "apple":
            return "nothing alike"
        return " ".join(heard)

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    monkeypatch.setenv("VT_FINAL_ROLL", "8")
    monkeypatch.setenv("VT_FINAL_DRAFT", "1")
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.final_pass = True
    batcher.start()
    sign = np.where(np.arange(16000) % 2, 1, -1).astype(np.float32)
    for loud in level:
        for block in np.split(sign * np.float32(loud), 10):
            batcher.feed_audio(block)
    batcher.finish_and_get_text()
    return batcher.last_raw_text, seen, drafts


def test_a_rolling_final_pass_joins_its_stretches_without_gaps_or_repeats(monkeypatch):
    text, seen, drafts = _rolling(monkeypatch)
    assert text.split() == NAMES
    assert max(seen) < 18  # never the whole 26 s
    assert any(d and "apple" in d for d in drafts)


def test_a_failed_rolling_stretch_falls_back_to_the_whole_recording(monkeypatch):
    text, seen, _ = _rolling(monkeypatch, fail=1)
    assert text.split() == NAMES
    assert max(seen) > 25


def test_rolling_stretches_with_nothing_in_common_are_not_joined_by_guess(monkeypatch):
    # The live text is then the better one, and the guard keeps it.
    text, _, _ = _rolling(monkeypatch, share=False)
    assert "apple" in text and "anchor" in text


def test_rolling_is_off_by_default(monkeypatch):
    monkeypatch.delenv("VT_FINAL_ROLL", raising=False)
    monkeypatch.delenv("VT_FINAL_DRAFT", raising=False)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    assert batcher.roll_sec is None and not batcher.draft_final


@pytest.mark.parametrize("tail", ["", "Thank you."])
def test_a_recording_no_chunk_heard_words_in_gets_no_final_pass(monkeypatch, tail):
    def fake(audio_data=None, sample_rate=16000, **_):
        if len(audio_data) > 8 * 16000:
            return "I don't know what to do."
        return tail if len(audio_data) < 4 * 16000 else ""  # only the last chunk is short

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    monkeypatch.setattr(micro_batcher, "has_clear_speech", lambda *_: True)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.final_pass = True
    batcher.start()
    for block in [SPEECH] * 150:
        batcher.feed_audio(block)
    assert batcher.finish_and_get_text() == tail


def _skip_tail(monkeypatch, whole, first="Run it from the host.", blocks=None):
    """Two chunks; returns the typed text and the seconds of every request."""
    seen = []

    def fake(audio_data=None, sample_rate=16000, **_):
        seconds = len(audio_data) / sample_rate
        seen.append(seconds)
        if seconds > 6:
            if isinstance(whole, Exception):
                raise whole
            return whole
        return first if seconds > 4 else "To the NAS."

    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio", fake)
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.final_pass = batcher.skip_tail = True
    batcher.start()
    speech = (0.3 * np.sin(np.arange(1600) * 0.3)).astype(np.float32)
    quiet = np.zeros(1600, dtype=np.float32)
    for block in blocks or [speech] * 50 + [quiet] * 5 + [speech] * 20:
        batcher.feed_audio(block)
    return batcher.finish_and_get_text().strip(), seen


def test_the_last_chunk_is_left_to_the_final_pass(monkeypatch):
    text, seen = _skip_tail(monkeypatch, "Run it from the host to the NAS.")
    assert text == "Run it from the host to the NAS."
    assert [s > 6 for s in seen] == [False, True]


@pytest.mark.parametrize("whole, typed", [
    ("Run it from the host.", "Run it from the host."),  # it missed the ending
    ("", "Run it from the host. To the NAS."),
    (RuntimeError("no"), "Run it from the host. To the NAS."),
])
def test_a_final_pass_without_the_ending_has_the_last_chunk_heard(monkeypatch, whole, typed):
    text, seen = _skip_tail(monkeypatch, whole)
    assert text == typed
    assert len(seen) == 3 and seen[-1] < 4


def test_no_final_pass_runs_when_the_earlier_chunks_heard_nothing(monkeypatch):
    text, seen = _skip_tail(monkeypatch, "Invented words from noise.", first="")
    assert text == "To the NAS."
    assert max(seen) < 6


def test_the_last_chunk_is_heard_by_default(monkeypatch):
    monkeypatch.delenv("VT_FINAL_SKIP_TAIL", raising=False)
    assert not micro_batcher.StreamingMicroBatcher(sample_rate=16000).skip_tail


@pytest.mark.parametrize("live, final, added", [
    ("Run it from the host.", "Run it from the host to the NAS.", 3),
    ("Run it from the hose.", "Run it from the host to the NAS.", 3),
    ("Run it from the host.", "Run it from the host.", 0),
    ("Run it from the host.", "Something else.", 0),
])
def test_words_added_after_the_live_text(live, final, added):
    assert micro_batcher.words_added(live, final) == added
