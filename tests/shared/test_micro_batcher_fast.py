#!/usr/bin/env python3
"""
Fast Unit Test Suite for Micro-Batching, Energy Gate, Silence Trimming, and Post-Processor.
Runs in milliseconds without requiring neural network model weights.
"""

import os
import sys
import unittest
from unittest import mock
import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from post_processor import (
    clean_speech_transcription,
    get_number_digits_mode,
    set_number_digits_mode,
)
import micro_batcher
from micro_batcher import trim_trailing_silence, StreamingMicroBatcher, has_speech_activity

class TestMicroBatchingEngine(unittest.TestCase):

    def test_has_speech_activity_silence(self):
        """Test energy gate detects pure silence"""
        silence = np.zeros(16000, dtype=np.float32)
        self.assertFalse(has_speech_activity(silence))

        low_noise = np.random.uniform(-0.001, 0.001, 16000).astype(np.float32)
        self.assertFalse(has_speech_activity(low_noise))

    def test_has_speech_activity_signal(self):
        """Test energy gate detects speech signal"""
        t = np.linspace(0, 1, 16000, endpoint=False)
        sine_speech = (0.05 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        self.assertTrue(has_speech_activity(sine_speech))

    def test_trim_trailing_silence(self):
        """Test VAD tail silence trimmer leaves speech + 100ms cushion"""
        sr = 16000
        # 1 sec signal + 2 sec silence
        speech = np.random.uniform(-0.05, 0.05, sr).astype(np.float32)
        silence = np.zeros(sr * 2, dtype=np.float32)
        audio = np.concatenate([speech, silence])

        trimmed = trim_trailing_silence(audio, sample_rate=sr, min_speech_cushion_ms=100)

        # Original was 3 sec (48000 samples). Trimmed should be around ~1.1 sec (~17600 samples)
        self.assertLess(len(trimmed), len(audio))
        expected_len = int(1.0 * sr + 0.1 * sr) # 1s speech + 100ms cushion
        self.assertAlmostEqual(len(trimmed), expected_len, delta=800)

    def test_quiet_consonant_crossing_boundary(self):
        """Preserve a quiet fricative, but trim low-frequency room hum."""
        for crossings, expected_end in ((59, 4800), (60, 5200)):
            with self.subTest(crossings=crossings):
                quiet = np.full(400, 0.002, dtype=np.float32)
                quiet[:crossings + 1] *= np.where(np.arange(crossings + 1) % 2 == 0, 1, -1)
                quiet[crossings + 1:] = quiet[crossings]
                audio = np.concatenate([
                    np.full(800, 0.05, dtype=np.float32),
                    quiet,
                    np.zeros(16000, dtype=np.float32),
                ])
                original = audio.copy()
                trimmed = trim_trailing_silence(audio)
                self.assertEqual(len(trimmed), expected_end)
                np.testing.assert_array_equal(trimmed, original[:expected_end])
                np.testing.assert_array_equal(audio, original)

    def test_one_sample_trim_frames(self):
        """A one-sample frame has no crossings and must not divide by zero."""
        audio = np.array([0.05, 0.05, 0.002, 0, 0], dtype=np.float32)
        trimmed = trim_trailing_silence(
            audio, sample_rate=1000, frame_len_ms=1, min_speech_cushion_ms=0,
        )
        np.testing.assert_array_equal(trimmed, audio[:2])

    def test_post_processor_artifacts(self):
        """Test post processor fixes false breaks, stutters, and trailing mutterings"""
        old_env = os.environ.get("VT_ENABLE_SLM")
        prev_number_mode = get_number_digits_mode()
        try:
            os.environ["VT_ENABLE_SLM"] = "0"
            # This test exercises legacy full digit conversion (e.g. "two" -> "2").
            set_number_digits_mode("digits")
            # Trailing mutterings (oops, whoops)
            self.assertEqual(clean_speech_transcription("This is important oops"), "This is important.")
            self.assertEqual(clean_speech_transcription("Hello world whoops"), "Hello world")

        # Verbal retractions & speech self-corrections
            self.assertEqual(clean_speech_transcription("Let's meet at 5 PM... actually 6 PM", cleanup_mode="full"), "Let's meet at 6 PM.")
            self.assertEqual(clean_speech_transcription("Send the report to John... I mean Alice", cleanup_mode="full"), "Send the report to Alice.")
            self.assertEqual(clean_speech_transcription("We should deploy on Tuesday... no wait Wednesday", cleanup_mode="full"), "We should deploy on Wednesday.")
            self.assertEqual(clean_speech_transcription("Add the class definition... scratch that", cleanup_mode="full"), "Add the class definition.")

            # Repeated stutters
            self.assertEqual(clean_speech_transcription("about. about this project"), "about this project.")
            self.assertEqual(clean_speech_transcription("the the repository"), "the repository")

            # Intentional repetitions & numbers are preserved
            self.assertEqual(clean_speech_transcription("really, really good"), "really, really good.")
            self.assertEqual(clean_speech_transcription("no, no, no"), "no, no, no.")
            self.assertEqual(clean_speech_transcription("two, two, three"), "2, 2, 3.")

            # Subordinating conjunctions after period
            self.assertEqual(clean_speech_transcription("specifically. because we might need"), "specifically because we might need.")

            # Conjunction after period
            self.assertEqual(clean_speech_transcription("commit code. and push"), "commit code, and push.")

            # Discourse markers
            self.assertEqual(clean_speech_transcription("So. I think we should proceed"), "So, I think we should proceed.")

            # Plural acronyms keep their casing mid-sentence ("LLMs", "VMs", "GPUs", ...)
            self.assertEqual(clean_speech_transcription("We use LLMs every day"), "We use LLMs every day.")
            self.assertEqual(clean_speech_transcription("We spin up VMs in the cloud"), "We spin up VMs in the cloud.")
            self.assertEqual(clean_speech_transcription("I have GPUs and SSDs in my rig"), "I have GPUs and SSDs in my rig.")
            self.assertEqual(clean_speech_transcription("The APIs and CLIs work great"), "The APIs and CLIs work great.")

            # ...while over-capitalized common words still get decapitalized
            self.assertEqual(clean_speech_transcription("This Is important"), "This is important.")
            self.assertEqual(clean_speech_transcription("He Asks about it"), "He asks about it.")

            # ASR mis-hearings of the "AI" acronym recover to "AI"
            self.assertEqual(clean_speech_transcription("Hey, if a shoe company can make a eyes, so can a plane company"), "Hey, if a shoe company can make AI, so can a plane company.")
            self.assertEqual(clean_speech_transcription("The agent used an eyes model"), "The agent used AI model.")
            # ...but valid "an eye" / "a eye" / bare "eyes" are untouched
            self.assertEqual(clean_speech_transcription("He has an eye for design"), "He has an eye for design.")
            self.assertEqual(clean_speech_transcription("She has a eye for detail"), "She has a eye for detail.")
            self.assertEqual(clean_speech_transcription("Her eyes are blue"), "Her eyes are blue.")

            # Ambiguous dressing phrases retain their spoken words.
            self.assertEqual(clean_speech_transcription("this issue needs a dressing"), "this issue needs a dressing.")
            self.assertEqual(clean_speech_transcription("I like salad with a dressing"), "I like salad with a dressing.")

            # Comma spacing normalization (missing space after comma, spaces before comma)
            self.assertEqual(clean_speech_transcription("whatever we're doing for that,we can do for DF"), "whatever we're doing for that, we can do for DF.")
            self.assertEqual(clean_speech_transcription("works for JK though ,so like whatever"), "works for JK though, so like whatever.")

            # Filler word space preservation & double-space cleanup
            self.assertEqual(clean_speech_transcription("building it right now for myself um and I'll let you know"), "building it right now for myself and I'll let you know.")
            self.assertEqual(clean_speech_transcription("how it goes.  -- this one"), "how it goes. -- this one.")
        finally:
            set_number_digits_mode(prev_number_mode)
            if old_env is None:
                os.environ.pop("VT_ENABLE_SLM", None)
            else:
                os.environ["VT_ENABLE_SLM"] = old_env

    def test_process_slm_llm_rewrite_fallback(self):
        """Test vLLM SLM pass gracefully falls back when vLLM port is unavailable"""
        from slm_client import process_slm_llm_rewrite
        old_enable = os.environ.get("VT_ENABLE_SLM")
        old_url = os.environ.get("VT_VLLM_URL")
        try:
            os.environ["VT_ENABLE_SLM"] = "1"
            os.environ["VT_VLLM_URL"] = "http://localhost:59999/v1/chat/completions"  # Unreachable port
            result = process_slm_llm_rewrite("Hello world", timeout_sec=0.05)
            self.assertEqual(result, "Hello world")
        finally:
            if old_enable is None:
                os.environ.pop("VT_ENABLE_SLM", None)
            else:
                os.environ["VT_ENABLE_SLM"] = old_enable
            if old_url is None:
                os.environ.pop("VT_VLLM_URL", None)
            else:
                os.environ["VT_VLLM_URL"] = old_url

    def test_micro_batcher_buffer_splitting(self):
        """Test StreamingMicroBatcher splits chunks correctly

        The worker thread must never reach the real backend: it would call
        ``ensure_local_cohere()`` and silently start a multi-gigabyte model
        download. This is a ``unittest.TestCase``, so the pytest ``fake_asr``
        fixture does not reach it - patch the backend explicitly instead.
        """
        with mock.patch.object(micro_batcher.transcribe2, "transcribe_audio",
                               return_value="hello world"):
            batcher = StreamingMicroBatcher(sample_rate=16000, mode="always")
            batcher.start()

            # Feed 4 seconds of speech audio (above threshold)
            sr = 16000
            speech_chunk = np.random.uniform(-0.05, 0.05, sr).astype(np.float32)
            for _ in range(4):
                batcher.feed_audio(speech_chunk)

            # Finish
            text = batcher.finish_and_get_text()
            self.assertIsInstance(text, str)

    def test_number_words_to_digits(self):
        """Test spoken number words convert to actual digits."""
        from post_processor import convert_number_words_to_digits as conv
        old_env = os.environ.get("VT_NUMBER_DIGITS")
        os.environ["VT_NUMBER_DIGITS"] = "1"
        try:
            # Phone-number / digit strings (continuous digits)
            self.assertEqual(conv("Six seven zero six seven zero six nine nine six"), "6706706996")
            self.assertEqual(conv("seven six oh six seven oh six nine nine six"), "7606706996")
            self.assertEqual(conv("double oh seven"), "007")
            self.assertEqual(conv("my number is one two three four five"), "my number is 12345")

            # Cardinals
            self.assertEqual(conv("twenty five people"), "25 people")
            self.assertEqual(conv("one hundred and fifty"), "150")
            self.assertEqual(conv("two thousand twenty four"), "2024")
            self.assertEqual(conv("a period of five years"), "a period of 5 years")

            # Ordinals
            self.assertEqual(conv("the fifth item"), "the 5th item")
            self.assertEqual(conv("twenty first birthday"), "21st birthday")
            self.assertEqual(conv("one hundred and first"), "101st")

            # Decimals, percent, times, years
            self.assertEqual(conv("three point one four"), "3.14")
            self.assertEqual(conv("fifty percent"), "50%")
            self.assertEqual(conv("five pm"), "5 PM")
            self.assertEqual(conv("meet at nine thirty am"), "meet at 9:30 AM")
            self.assertEqual(conv("nineteen eighty five"), "1985")
            self.assertEqual(conv("twenty twenty four"), "2024")

            # Protections: pronouns/idioms stay as words
            self.assertEqual(conv("no one is here"), "no one is here")
            self.assertEqual(conv("the one thing i need"), "the one thing i need")
            self.assertEqual(conv("wait a second"), "wait a second")
            self.assertEqual(conv("everyone is welcome"), "everyone is welcome")
        finally:
            if old_env is None:
                os.environ.pop("VT_NUMBER_DIGITS", None)
            else:
                os.environ["VT_NUMBER_DIGITS"] = old_env

    def test_number_words_disabled(self):
        """Test VT_NUMBER_DIGITS=0 disables number conversion."""
        from post_processor import convert_number_words_to_digits as conv
        old_env = os.environ.get("VT_NUMBER_DIGITS")
        os.environ["VT_NUMBER_DIGITS"] = "0"
        try:
            self.assertEqual(conv("twenty five people"), "twenty five people")
        finally:
            if old_env is None:
                os.environ.pop("VT_NUMBER_DIGITS", None)
            else:
                os.environ["VT_NUMBER_DIGITS"] = old_env

    def test_deduplicate_carries_a_boundary_only_on_a_clean_cut(self):
        """Only a clean silence cut is a pause, so only it carries a separator.

        The overlap branches splice two chunks mid-phrase, which is evidence of
        speech overlap rather than a pause, so they always join with a space —
        inserting a break there would cut a sentence (or a word) in half.
        """
        from micro_batcher import deduplicate_text_overlap
        from post_processor import SEGMENT_SENTINEL, SOFT_SEGMENT_SENTINEL

        assert deduplicate_text_overlap(
            "a b", "c d", has_speech_overlap=False, separator=SEGMENT_SENTINEL
        ) == "a b" + SEGMENT_SENTINEL + "c d"
        assert deduplicate_text_overlap(
            "a b", "c d", has_speech_overlap=False, separator=SOFT_SEGMENT_SENTINEL
        ) == "a b" + SOFT_SEGMENT_SENTINEL + "c d"
        # The default is unchanged, so every existing caller behaves as before.
        assert deduplicate_text_overlap("a b", "c d", has_speech_overlap=False) == "a b c d"
        assert deduplicate_text_overlap(
            "went to the", "the store today", has_speech_overlap=True,
            separator=SEGMENT_SENTINEL,
        ) == "went to the store today"

    def test_deduplicate_text_overlap_cases(self):
        """Test intelligent text overlap deduplication across chunk boundaries."""
        from micro_batcher import deduplicate_text_overlap

        # 1. Spoken repetitions across silence (has_speech_overlap=False) are preserved
        self.assertEqual(
            deduplicate_text_overlap("I counted two", "two three", has_speech_overlap=False),
            "I counted two two three"
        )
        self.assertEqual(
            deduplicate_text_overlap("Enter code two", "two three", has_speech_overlap=False),
            "Enter code two two three"
        )

        # 2. Acoustic multi-word overlap (has_speech_overlap=True) is collapsed
        self.assertEqual(
            deduplicate_text_overlap("speech recognition have evolved", "have evolved significantly over", has_speech_overlap=True),
            "speech recognition have evolved significantly over"
        )

        # 3. Single-word overlap of common function word is collapsed
        self.assertEqual(
            deduplicate_text_overlap("went to the", "the store today", has_speech_overlap=True),
            "went to the store today"
        )

        # 4. Single-word repetition of protected numbers is preserved even with overlap flag
        self.assertEqual(
            deduplicate_text_overlap("counted two", "two three", has_speech_overlap=True),
            "counted two two three"
        )

        # 5. Boundary stem truncations are healed
        self.assertEqual(
            deduplicate_text_overlap("both been hospitable", "Hospitably received", has_speech_overlap=True),
            "both been Hospitably received"
        )
        self.assertEqual(
            deduplicate_text_overlap("in the gate", "the gateway machine", has_speech_overlap=True),
            "in the gateway machine"
        )
        self.assertEqual(
            deduplicate_text_overlap("encoders with autoregressive", "progressive transformer", has_speech_overlap=True),
            "encoders with autoregressive transformer"
        )

class TestTailAndOverlapDispatch(unittest.TestCase):
    """Dispatch-level behaviour of the streaming chunker (no model, no worker thread)."""

    SR = 16000

    def _make_batcher(self):
        # Construct without start(): no worker thread is created, so nothing is
        # transcribed and the test stays fast.
        return StreamingMicroBatcher(sample_rate=self.SR, tui=None)

    def _speech(self, seconds, amp=0.05):
        t = np.linspace(0, seconds, int(self.SR * seconds), endpoint=False)
        return (amp * np.sin(2 * np.pi * 440 * t)).astype(np.float32)

    def _quiet(self, seconds):
        return np.full(int(self.SR * seconds), 0.0005, dtype=np.float32)

    def test_short_spoken_tail_is_kept(self):
        # A short final word after a pause ("yes"/"okay") is real speech and
        # must reach ASR; only silence or mic-release residue is dropped.
        b = self._make_batcher()
        b.audio_buffer = [self._quiet(0.25), self._speech(0.25)]
        b.total_samples = len(b.audio_buffer[0])
        b.next_chunk_idx = 1  # a chunk was already dispatched
        b._dispatch_current_chunk(keep_overlap=False, is_tail=True)
        self.assertFalse(b.chunk_queue.empty(), "short spoken tail must not be lost")
        _idx, audio, is_tail, _is_forced, _has_overlap = b.chunk_queue.get_nowait()
        self.assertTrue(is_tail)
        self.assertGreater(len(audio), 0)

    def test_implausibly_short_residue_is_dropped(self):
        b = self._make_batcher()
        b.audio_buffer = [self._speech(0.05)]
        b.total_samples = len(b.audio_buffer[0])
        b.next_chunk_idx = 1
        b._dispatch_current_chunk(keep_overlap=False, is_tail=True)
        self.assertTrue(b.chunk_queue.empty(), "tiny mic-release residue must be dropped")

    def test_short_silent_tail_is_dropped(self):
        b = self._make_batcher()
        b.audio_buffer = [self._quiet(0.4)]
        b.total_samples = len(b.audio_buffer[0])
        b.next_chunk_idx = 1
        b._dispatch_current_chunk(keep_overlap=False, is_tail=True)
        self.assertTrue(b.chunk_queue.empty(), "silent mic-release tail must be dropped")

    def test_speech_overlap_is_flagged_for_dedup(self):
        b = self._make_batcher()
        b.audio_buffer = [self._speech(1.0)]
        b.total_samples = len(b.audio_buffer[0])
        b._dispatch_current_chunk(keep_overlap=True, overlap_len=int(0.2 * self.SR))
        _, _, is_tail, _is_forced, has_overlap = b.chunk_queue.get_nowait()
        self.assertFalse(is_tail)
        self.assertFalse(has_overlap, "the first chunk has no incoming overlap")
        b._dispatch_current_chunk(keep_overlap=False, is_tail=True)
        _, _, is_tail, _is_forced, has_overlap = b.chunk_queue.get_nowait()
        self.assertTrue(is_tail)
        self.assertTrue(has_overlap, "the next chunk owns the retained speech overlap")

    def test_silence_overlap_is_not_flagged(self):
        b = self._make_batcher()
        b.audio_buffer = [self._quiet(1.0)]
        b.total_samples = len(b.audio_buffer[0])
        b._dispatch_current_chunk(keep_overlap=True, overlap_len=int(0.2 * self.SR))
        _, _, _is_tail, _is_forced, has_overlap = b.chunk_queue.get_nowait()
        self.assertFalse(has_overlap, "silence-only overlap must preserve spoken repetitions")


class TestLiveTranscript(unittest.TestCase):
    """The live (in-meeting) view: the optional ``on_text`` seam.

    Meeting mode shows text while it records, so the batcher can publish the
    running transcript as chunks land. The fold is asserted here; the socket send
    belongs to the front end and is pinned in ``test_meeting_screen.py``.
    """

    def _fresh(self, on_text=None):
        batcher = StreamingMicroBatcher(sample_rate=16000, on_text=on_text)
        batcher._live_text = ''
        batcher._live_index = -1
        return batcher

    def test_the_fold_dedups_the_boundary_and_keeps_control_chars_out(self):
        batcher = self._fresh()
        self.assertEqual(
            batcher._advance_live_text(0, 'the quick brown fox', True, False),
            'the quick brown fox')
        # An acoustic overlap is what the stitcher exists for: "fox" is one word.
        self.assertEqual(
            batcher._advance_live_text(1, 'fox jumps over', True, False),
            'the quick brown fox jumps over')
        # A clean pause carries a boundary sentinel, which must never reach a
        # terminal: it displays as a paragraph break.
        raw = batcher._advance_live_text(2, 'a new topic', False, False)
        shown = micro_batcher._display_text(raw)
        self.assertNotIn('\x1e', shown)
        self.assertNotIn('\x1f', shown)
        self.assertTrue(shown.endswith('a new topic'))

    def test_a_stale_or_empty_chunk_publishes_nothing(self):
        batcher = self._fresh()
        batcher._advance_live_text(1, 'second', True, False)
        self.assertIsNone(batcher._advance_live_text(0, 'stale', True, False))
        self.assertIsNone(batcher._advance_live_text(1, 'duplicate', True, False))
        self.assertEqual(batcher._live_index, 1)
        self.assertEqual(batcher.current_text(), 'second')
        self.assertIsNone(batcher._advance_live_text(2, '', True, False))
        self.assertEqual(batcher.current_text(), 'second')

    def test_boundaries_use_the_previous_chunks_outgoing_cut(self):
        from post_processor import SEGMENT_SENTINEL, SOFT_SEGMENT_SENTINEL

        batcher = self._fresh()
        batcher._advance_live_text(0, 'one', False, False)   # clean cut after 0
        raw = batcher._advance_live_text(1, 'two', False, True)  # forced cut after 1
        self.assertIn(SEGMENT_SENTINEL, raw)
        self.assertNotIn(SOFT_SEGMENT_SENTINEL, raw)
        raw = batcher._advance_live_text(2, 'three', False, False)
        self.assertIn(SOFT_SEGMENT_SENTINEL, raw)

    def test_on_text_fires_per_transcribed_chunk_with_clean_text(self):
        published = []
        with mock.patch.object(micro_batcher.transcribe2, 'transcribe_audio',
                               return_value='hello world'):
            batcher = self._fresh(on_text=published.append)
            batcher.start()
            speech = np.random.uniform(-0.05, 0.05, 16000).astype(np.float32)
            for _ in range(10):
                batcher.feed_audio(speech)
            batcher.finish_and_get_text()
        self.assertTrue(published, 'the live view never received a line')
        for text in published:
            self.assertNotIn('\x1e', text)
            self.assertNotIn('\x1f', text)

    def test_stop_releases_the_worker_without_a_final_stitch(self):
        """A control request must not block on a stitch it will never read."""
        with mock.patch.object(micro_batcher.transcribe2, 'transcribe_audio',
                               return_value='x'):
            batcher = self._fresh()
            batcher.start()
            batcher.stop()
        self.assertFalse(batcher.running)

    def test_finish_and_get_text_drains_slow_worker_queue(self):
        """finish_and_get_text must keep draining if worker takes longer than initial join bound."""
        import time

        batcher = self._fresh()
        batcher.start()
        batcher.join_timeout = 0.01  # Tiny join timeout

        def slow_transcribe(audio_data, sample_rate):
            time.sleep(0.04)
            return "chunk transcribed"

        with mock.patch.object(micro_batcher.transcribe2, "transcribe_audio", side_effect=slow_transcribe):
            speech = np.random.uniform(-0.05, 0.05, 16000).astype(np.float32)
            batcher.feed_audio(speech)
            text = batcher.finish_and_get_text()

        self.assertIn("chunk transcribed", text)



if __name__ == "__main__":
    unittest.main(argv=['first-arg'], exit=False)


@pytest.mark.parametrize('pause_peak', [0.0, 0.020])
def test_later_pause_never_rewrites_an_earlier_nonoverlapping_join(monkeypatch, pause_peak):
    words = iter(['the project', 'projector failed', 'again'])
    monkeypatch.setattr(micro_batcher.transcribe2, 'transcribe_audio', lambda **kw: next(words))
    monkeypatch.setattr(micro_batcher, 'clean_hallucinations', lambda text, **kw: text)
    batcher = StreamingMicroBatcher(mode='auto')
    batcher.start()
    for peak in (0.0, pause_peak):
        for _ in range(68):
            batcher.feed_audio(np.full(1024, .1, dtype=np.float32))
        for _ in range(4):
            pause = np.zeros(1024, dtype=np.float32)
            pause[900] = peak
            batcher.feed_audio(pause)
    for _ in range(10):
        batcher.feed_audio(np.full(1024, .1, dtype=np.float32))
    text = batcher.finish_and_get_text()
    assert text.lower().split() == 'the project projector failed again'.split()


def test_incoming_overlap_is_deduplicated_on_the_tail(monkeypatch):
    words = iter(['hello world', 'world again'])
    monkeypatch.setattr(micro_batcher.transcribe2, 'transcribe_audio', lambda **kw: next(words))
    monkeypatch.setattr(micro_batcher, 'clean_hallucinations', lambda text, **kw: text)
    batcher = StreamingMicroBatcher()
    batcher.start()
    batcher.audio_buffer = [np.full(16000, .1, dtype=np.float32)]
    batcher.total_samples = 16000
    batcher._dispatch_current_chunk(keep_overlap=True, overlap_len=3200)
    batcher.audio_buffer.append(np.full(4800, .1, dtype=np.float32))
    batcher.total_samples += 4800
    assert batcher.finish_and_get_text().split() == ['hello', 'world', 'again']


def test_failed_chunk_prevents_a_successful_partial_transcript(monkeypatch):
    def fail(**kw):
        raise RuntimeError('synthetic decode failure')
    monkeypatch.setattr(micro_batcher.transcribe2, 'transcribe_audio', fail)
    batcher = StreamingMicroBatcher()
    batcher.start()
    batcher.feed_audio(np.full(16000, .1, dtype=np.float32))
    with pytest.raises(micro_batcher.TranscriptionIncompleteError, match='failed'):
        batcher.finish_and_get_text()
    assert batcher.failed_chunks == [0]


def test_timeout_never_returns_successful_partial_text():
    batcher = StreamingMicroBatcher()
    batcher.join_timeout = 0
    batcher.worker_thread = mock.Mock()
    batcher.worker_thread.is_alive.return_value = True
    batcher.transcribed_chunks = [(0, 'partial', False, False)]
    with pytest.raises(micro_batcher.TranscriptionIncompleteError, match='timed out'):
        batcher.finish_and_get_text()
    assert batcher.worker_thread.join.call_count == 11


def test_history_keeps_decoder_chunks_before_cleanup(monkeypatch):
    monkeypatch.setattr(micro_batcher.transcribe2, 'transcribe_audio', lambda **kw: 'Original model words')
    monkeypatch.setattr(micro_batcher, 'clean_hallucinations', lambda text, **kw: 'cleaned')
    batcher = StreamingMicroBatcher()
    batcher.history_enabled = True
    batcher.start()
    batcher.feed_audio(np.full(16000, .1, dtype=np.float32))
    batcher.finish_and_get_text()
    assert batcher.asr_chunks == [{'index': 0, 'text': 'Original model words'}]
