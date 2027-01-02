"""
Streaming Micro-Batcher Engine
Splits live audio streams into real-time micro-batches based on natural pauses
and speech energy, transcribing chunks concurrently in the background.
"""

import difflib
import os
import sys
import queue
import threading
import time
import re
import logging
import numpy as np

logger = logging.getLogger(__name__)

# Put ``src/`` — the shim directory — on sys.path, not this package's own
# directory, which double-loaded every ``voice_transcriber`` module under its
# bare name. See docs/TODO.md.
_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
import transcribe2

from post_processor import (
    capitalize_opening, get_language, normalize_language,
    clean_speech_transcription,
    STUTTER_PROTECTED_WORDS,
    SEGMENT_SENTINEL,
    SOFT_SEGMENT_SENTINEL,
)

# Peak amplitude above which a block counts as definite speech (matches the live
# VAD / worker energy gate).
SPEECH_PEAK_THRESH = 0.015

def has_speech_activity(audio_data):
    """Check if audio contains actual speech energy rather than silence / noise floor"""
    if audio_data is None:
        return False
    if isinstance(audio_data, np.ndarray):
        arr = audio_data
    else:
        arr = np.asarray(audio_data, dtype=np.float32)
    if arr.size == 0:
        return False
    # Short-circuit peak computation first using max and min to avoid allocating an intermediate array
    max_val = float(np.max(arr))
    min_val = float(np.min(arr))
    peak = max(abs(max_val), abs(min_val))
    if peak >= SPEECH_PEAK_THRESH:
        return True
    # If peak is borderline, compute RMS energy via zero-allocation SIMD dot product
    if arr.dtype != np.float32:
        arr = arr.astype(np.float32, copy=False)
    if arr.ndim > 1:
        arr = arr.ravel()
    rms = float(np.sqrt(np.dot(arr, arr) / len(arr)))
    return rms >= 0.0035

#: A 25 ms frame at or above this RMS counts as voiced, and this much voiced
#: audio, rising well above the quiet parts, means somebody clearly spoke. Well above ``has_speech_activity``, which
#: only decides whether audio is worth transcribing at all (a click passes it).
CLEAR_SPEECH_RMS = 0.01
CLEAR_SPEECH_MIN_SEC = 0.15
#: Speech swells and pauses; a fan, hum or tone holds one level. The loud frames
#: must be this many times the RMS of the quiet ones.
CLEAR_SPEECH_DYNAMIC_RANGE = 3.0
#: Some mics open with a loud pop, which the recognizer hears as "you". It is
#: not evidence of speech.
CLEAR_SPEECH_SKIP_SEC = 0.1


def has_clear_speech(audio_data, sample_rate=16000):
    """True when the audio is loud and uneven enough to be somebody speaking."""
    if audio_data is None or len(audio_data) == 0:
        return False
    try:
        if isinstance(audio_data, list) and isinstance(audio_data[0], np.ndarray):
            audio_data = np.concatenate([c.ravel() for c in audio_data])
        arr = np.asarray(audio_data, dtype=np.float32).ravel()
    except (TypeError, ValueError):
        return False
    arr = arr[int(sample_rate * CLEAR_SPEECH_SKIP_SEC):]
    frame = max(1, int(sample_rate * 0.025))
    n = len(arr) // frame
    if n == 0:
        return False
    frames = arr[:n * frame].reshape(n, frame)
    # A mic that sits off zero would otherwise count silence as voice.
    frames = frames - frames.mean(axis=1, keepdims=True)
    mean_sq = np.einsum("ij,ij->i", frames, frames) / frame
    voiced = int(np.count_nonzero(mean_sq >= CLEAR_SPEECH_RMS ** 2))
    if voiced * frame < CLEAR_SPEECH_MIN_SEC * sample_rate:
        return False
    quiet, loud = np.percentile(mean_sq, (10, 95))
    return bool(loud >= quiet * CLEAR_SPEECH_DYNAMIC_RANGE ** 2)


def clean_hallucinations(text, skip_slm=False, is_intermediate=False, clear_speech=False):
    return clean_speech_transcription(
        text, skip_slm=skip_slm, is_intermediate=is_intermediate, clear_speech=clear_speech)

def _common_prefix_len(a: str, b: str) -> int:
    i = 0
    m = min(len(a), len(b))
    while i < m and a[i] == b[i]:
        i += 1
    return i

def _display_text(raw: str) -> str:
    """Strip the internal cut markers from a stitched transcript.

    The segment sentinels are how a pause survives the stitcher, but they are
    control characters and must never reach a terminal: a clean cut becomes a
    line break (a paragraph is what the final transcript renders it as), a soft
    cut a space.
    """
    return raw.replace(SEGMENT_SENTINEL, "\n").replace(SOFT_SEGMENT_SENTINEL, " ").strip()


def deduplicate_text_overlap(
    prev_text: str,
    new_text: str,
    has_speech_overlap: bool = True,
    separator: str = " ",
) -> str:
    """
    Deduplicates overlapping word sequences between consecutive micro-batch transcripts.
    Preserves genuine repeated words (e.g. 'two two three', 'really really') while
    collapsing acoustic overlaps and healing cut-word truncations ('hospitable' + 'hospitably' -> 'hospitably').
    """
    if not prev_text:
        return new_text or ''
    if not new_text:
        return prev_text or ''

    # If there was no acoustic speech overlap between chunks (e.g. cut cleanly in silence
    # or at an energy valley), genuine spoken repetitions must be preserved untouched.
    #
    # This is also the only branch that saw a real pause, so it is the only one that
    # carries a boundary: `separator` is a segment sentinel when the cut was clean in
    # silence, a softer one at an energy trough, and a plain space otherwise. The
    # branches below all splice two chunks mid-phrase, which is evidence of speech
    # overlap rather than a pause, so they always join with a space.
    if not has_speech_overlap:
        return prev_text.strip() + separator + new_text.strip()

    prev_words = prev_text.strip().split()
    new_words = new_text.strip().split()

    if not prev_words:
        return ' '.join(new_words)
    if not new_words:
        return ' '.join(prev_words)

    max_overlap = min(6, len(prev_words), len(new_words))
    clean_prev = [w.lower().strip(',.!?";:()[]{}') for w in prev_words]
    clean_new = [w.lower().strip(',.!?";:()[]{}') for w in new_words]

    # 1. Multi-word exact overlap (k >= 2): genuine acoustic duplicate across chunk boundary
    for overlap_len in range(max_overlap, 1, -1):
        if clean_prev[-overlap_len:] == clean_new[:overlap_len]:
            deduped_new = ' '.join(new_words[overlap_len:])
            return (prev_text.strip() + ' ' + deduped_new).strip() if deduped_new else prev_text.strip()

    # 1b. Multi-word overlap with trailing stem truncation (e.g. 'the gate' vs 'the gateway')
    for overlap_len in range(max_overlap, 1, -1):
        if clean_prev[-overlap_len:-1] == clean_new[:overlap_len-1]:
            w_p = clean_prev[-1]
            w_n = clean_new[overlap_len-1]
            min_l = min(len(w_p), len(w_n))
            pref = _common_prefix_len(w_p, w_n)
            if pref >= 4 and pref >= min_l - 2:
                better_word = new_words[overlap_len-1] if len(w_n) >= len(w_p) else prev_words[-1]
                prefix_part = ' '.join(prev_words[:-1])
                suffix_part = ' '.join(new_words[overlap_len:])
                return f"{prefix_part} {better_word} {suffix_part}".strip()

    # 2. Single-word exact overlap (k == 1):
    # Only deduplicate if NOT a protected number/intensifier (e.g. 'two', 'three', 'no', 'really')
    # to avoid deleting intentional spoken repetitions.
    if clean_prev[-1] == clean_new[0]:
        cand = clean_prev[-1]
        if cand not in STUTTER_PROTECTED_WORDS:
            deduped_new = ' '.join(new_words[1:])
            return (prev_text.strip() + ' ' + deduped_new).strip() if deduped_new else prev_text.strip()

    # 3. Truncation / boundary stem match (e.g. 'hospitable' vs 'hospitably')
    w_prev = clean_prev[-1]
    w_new = clean_new[0]
    min_l = min(len(w_prev), len(w_new))
    if min_l >= 4:
        pref = _common_prefix_len(w_prev, w_new)
        if pref >= 4 and pref >= min_l - 2:
            better_word = new_words[0] if len(w_new) >= len(w_prev) else prev_words[-1]
            prefix_part = ' '.join(prev_words[:-1])
            suffix_part = ' '.join(new_words[1:])
            return f"{prefix_part} {better_word} {suffix_part}".strip()

        # Shared root morpheme suffix >= 5 chars ('autoregressive' / 'progressive' -> 'gressive')
        common_suf = 0
        for c1, c2 in zip(reversed(w_prev), reversed(w_new), strict=False):
            if c1 == c2:
                common_suf += 1
            else:
                break
        if common_suf >= 5 and (common_suf / min_l) >= 0.60:
            better_word = prev_words[-1] if len(w_prev) >= len(w_new) else new_words[0]
            prefix_part = ' '.join(prev_words[:-1])
            suffix_part = ' '.join(new_words[1:])
            return f"{prefix_part} {better_word} {suffix_part}".strip()

    return prev_text.strip() + ' ' + new_text.strip()

def find_energy_trough_cut(audio_pcm, sample_rate=16000, search_window_sec=1.5, frame_ms=25) -> int:
    """Find the frame with lowest RMS energy in the search window to cut during a natural speech dip."""
    n = len(audio_pcm)
    search_samples = int(search_window_sec * sample_rate)
    if n <= search_samples:
        return n
    frame_size = int(frame_ms * sample_rate / 1000)
    if frame_size <= 0:
        return n
    start_idx = n - search_samples
    window = audio_pcm[start_idx:]
    num_frames = len(window) // frame_size
    if num_frames <= 1:
        return n
    frames_2d = window[:num_frames * frame_size].reshape(num_frames, frame_size)
    mean_sq = np.einsum('ij,ij->i', frames_2d, frames_2d) / frame_size
    min_j = int(np.argmin(mean_sq))
    return start_idx + (min_j * frame_size) + (frame_size // 2)

def trim_trailing_silence(audio_pcm, sample_rate=16000, frame_len_ms=25, silence_thresh=0.004, min_speech_cushion_ms=250):
    """
    Trim trailing room silence from the end of an audio buffer using Dynamic VAD Energy Decay.
    Preserves quiet unvoiced trailing consonants (t, d, p, k, s, board, on) via dynamic decay thresholding
    and zero-crossing rate turbulence analysis, with a safe 250ms speech cushion.
    Optimized with NumPy SIMD vectorization over contiguous frame views.
    """
    if audio_pcm is None or len(audio_pcm) == 0:
        return audio_pcm

    if isinstance(audio_pcm, np.ndarray) and audio_pcm.dtype == np.float32 and audio_pcm.ndim == 1:
        flat = audio_pcm
    else:
        flat = np.asarray(audio_pcm, dtype=np.float32).ravel()
    n = len(flat)
    frame_size = int(frame_len_ms * sample_rate / 1000)
    if frame_size <= 0 or n < frame_size:
        return flat

    cushion_size = int(min_speech_cushion_ms * sample_rate / 1000)
    decayed_thresh_sq = (silence_thresh * 0.35) ** 2
    silence_thresh_sq = silence_thresh * silence_thresh
    peak_thresh = silence_thresh * 2.0

    # Vectorized 2D frame evaluation
    num_frames = (n - 1) // frame_size
    if num_frames <= 0:
        return flat

    slice_len = num_frames * frame_size
    # frames_2d shape: (num_frames, frame_size), covering contiguous samples [n - slice_len : n]
    frames_2d = flat[n - slice_len : n].reshape(num_frames, frame_size)

    # 1. RMS Energy calculation (mean of squares using vector SIMD)
    mean_sq = np.einsum('ij,ij->i', frames_2d, frames_2d) / frame_size

    # 2. Peak calculation (fast per-frame max/min)
    peak = np.maximum(np.max(frames_2d, axis=1), -np.min(frames_2d, axis=1))

    # Fast path: detect frames with definite speech energy (high RMS or peak)
    high_energy = (mean_sq >= silence_thresh_sq) | (peak >= peak_thresh)
    high_indices = np.nonzero(high_energy)[0]
    last_frame_j = high_indices[-1] if len(high_indices) > 0 else -1

    # Check trailing candidate frames after last_frame_j for quiet unvoiced consonants via ZCR
    if last_frame_j < num_frames - 1:
        start_idx = last_frame_j + 1
        cand_mask = (~high_energy[start_idx:]) & (mean_sq[start_idx:] >= decayed_thresh_sq)
        cand_indices = np.nonzero(cand_mask)[0]
        if len(cand_indices) > 0:
            for rel_idx in reversed(cand_indices):
                j = start_idx + rel_idx
                f = frames_2d[j]
                signs = np.signbit(f)
                # Count boolean crossings directly; np.mean performs a floating
                # reduction for every candidate frame (often room hum).
                zcr = np.count_nonzero(signs[1:] ^ signs[:-1]) / max(1, len(signs) - 1)
                if zcr >= 0.15:
                    last_frame_j = j
                    break

    if last_frame_j >= 0:
        i = n - (num_frames - last_frame_j) * frame_size
        last_speech_idx = min(n, i + frame_size + cushion_size)
        if last_speech_idx < n:
            return flat[:last_speech_idx]

    return flat

#: Longest recording the final pass re-transcribes. Past this the wait after
#: release gets long, and the audio kept for it would keep growing.
FINAL_PASS_MAX_SEC = 300

#: Audio taken from each side of a pause cut for the seam check. Shorter windows
#: disagreed with a whole-recording pass on some cuts; five seconds did not.
SEAM_WINDOW_SEC = 5.0
_SEAM_WORD = re.compile(r"[A-Za-z0-9']+")

#: The final pass can skip whole sentences. If it is missing this many words in
#: a row that the live chunks heard, the live transcript is kept.
FINAL_PASS_LOST_WORDS = 8
_COMPARE_WORD = re.compile(r"[^\W_]+")


def final_pass_lost_words(live, final):
    """Whether ``final`` is missing a long run of words that ``live`` has.

    A run replaced by something shorter counts by how much shorter it is, so a
    rewording of about the same length does not.
    """
    live_words, final_words = (
        _COMPARE_WORD.findall(clean_hallucinations(text, skip_slm=True).lower())
        for text in (live, final))
    matcher = difflib.SequenceMatcher(None, live_words, final_words, autojunk=False)
    return any(
        (i2 - i1) - (j2 - j1) >= FINAL_PASS_LOST_WORDS
        for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal")


def words_added(live, final):
    """How many words ``final`` has after the last place it agrees with ``live``.

    Words at the end of ``live`` that it disagrees with are taken off, so what
    is left was said after ``live`` ends. 0 when the two share no two words in
    a row.
    """
    live_words, final_words = (
        _COMPARE_WORD.findall(clean_hallucinations(text, skip_slm=True).lower())
        for text in (live, final))
    blocks = [b for b in difflib.SequenceMatcher(
        None, live_words, final_words, autojunk=False).get_matching_blocks() if b.size >= 2]
    if not blocks:
        return 0
    last = blocks[-1]
    return max(0, (len(final_words) - last.b) - (len(live_words) - last.a))


#: With ``skip_tail``, the final pass must add this many words for each second
#: of the last chunk, and at least one, or that chunk is heard on its own too.
TAIL_WORDS_PER_SEC = 1.0

#: A rolling final pass cuts at the quietest spot within this many seconds.
ROLL_SEARCH_SEC = 5.0
_JOIN_WORD = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)*")


def quietest_spot(audio, start, end, window=1600):
    """Sample in the middle of the quietest 0.1 s between ``start`` and ``end``."""
    frames = audio[start:end][:(end - start) // window * window].reshape(-1, window)
    frames = frames - frames.mean(axis=1, keepdims=True)  # a mic can sit off zero
    return start + int(np.argmin((frames ** 2).mean(axis=1))) * window + window // 2


def join_overlapping(left, right, reach=40):
    """Join transcripts of overlapping audio at words both heard.

    Returns None when they do not share at least two words in a row.
    """
    a = list(_JOIN_WORD.finditer(left))[-reach:]
    b = list(_JOIN_WORD.finditer(right))[:reach]
    match = difflib.SequenceMatcher(
        None, [m.group().lower() for m in a], [m.group().lower() for m in b],
        autojunk=False).find_longest_match()
    if match.size < 2:
        return None
    middle = match.size // 2
    return left[:a[match.a + middle].start()] + right[b[match.b + middle].start():]


class TranscriptionIncompleteError(RuntimeError):
    """A failed or unfinished chunk must never masquerade as complete dictation."""


class StreamingMicroBatcher:
    def __init__(self, sample_rate=16000, mode=None, min_chunk_sec=4.5, max_chunk_sec=7.0, silence_thresh=0.015, min_silence_sec=0.25, overlap_sec=0.3, tui=None, on_text=None, speaker_tracker=None):
        self.sample_rate = sample_rate
        self.mode = mode or os.environ.get('VT_MICRO_BATCHING', 'auto').lower()
        self.tui = tui
        #: Optional online speaker tracker for live meeting diarization.
        self.speaker_tracker = speaker_tracker
        #: Called with the running transcript after each transcribed chunk, for
        #: a live view (meeting mode). Optional: dictation passes none, so this
        #: costs it nothing. See :meth:`_advance_live_text` for why the running
        #: text is folded incrementally instead of re-stitched per chunk.
        self.on_text = on_text
        self._live_text = ''
        self._live_index = -1
        self._live_turns = []
        # Outgoing boundary flag of the last non-empty chunk folded into the
        # live text; it describes the boundary *before* the next non-empty chunk.
        self._live_pending_forced = False

        # Configure thresholds based on mode
        if self.mode == 'always' or self.mode == '1' or self.mode == 'true':
            min_chunk_sec = 3.0
            max_chunk_sec = 5.5
        elif self.mode == 'disabled' or self.mode == '0' or self.mode == 'false':
            # Disabled: large limit so it never triggers background chunks
            min_chunk_sec = 999999.0
            max_chunk_sec = 999999.0

        self.min_chunk_len = int(min_chunk_sec * sample_rate)
        self.max_chunk_len = int(max_chunk_sec * sample_rate)
        self.silence_thresh = silence_thresh
        self.silence_thresh_sq = silence_thresh * silence_thresh
        self.min_silence_len = int(min_silence_sec * sample_rate)
        self.overlap_len = int(overlap_sec * sample_rate)

        self.audio_buffer = []
        self.total_samples = 0
        self.lone_clear_reply = False
        self.silence_samples = 0
        self.next_chunk_idx = 0
        self._incoming_speech_overlap = False
        self.failed_chunks = []
        self.asr_chunks = []
        #: Re-transcribe the whole recording on release (the "final_pass"
        #: setting). Off unless the caller turns it on before start().
        self.final_pass = False
        self._full_audio = []
        self._full_samples = 0
        #: Rolling final pass: while recording, each stretch of about this many
        #: seconds is transcribed together with ``roll_context_sec`` of the audio
        #: before it, and the texts are joined at words both heard. Only the last
        #: stretch is left for release. None (the default) keeps the single pass.
        self.roll_sec = float(os.environ.get("VT_FINAL_ROLL") or 0) or None
        self.roll_context_sec = float(os.environ.get("VT_FINAL_ROLL_CONTEXT") or 4)
        #: Decode the final pass with the live text as a draft, which is quicker.
        self.draft_final = os.environ.get("VT_FINAL_DRAFT", "0") == "1"
        #: Leave the last live chunk to the final pass, which hears the same
        #: audio, instead of transcribing it twice while the user waits.
        self.skip_tail = os.environ.get("VT_FINAL_SKIP_TAIL", "0") == "1"
        self._held_tail = None
        self._reset_stretches()
        #: Re-check pause cuts that left a full stop (the cheap alternative to
        #: ``final_pass``). Off unless the caller turns it on before start().
        self.seam_check = False
        #: Re-check a capital that starts a chunk when no stop precedes it, at
        #: pause cuts and forced ones alike. Runs
        #: only at such cuts; off unless the caller turns it on before start().
        self.case_check = False
        self._seam_prev = None
        self._joined = set()

        self.chunk_queue = queue.Queue()
        self.results_lock = threading.Lock()
        #: Seconds between re-reads of the unfinished chunk, so a live view
        #: shows words before the next pause. None (the default) costs nothing.
        self.partial_interval = None
        self._partial_stop = threading.Event()
        self.transcribed_chunks = []
        self.accumulated_text = ''
        self.worker_thread = None
        self.running = False

    def start(self):
        """Start the background worker"""
        self._held_tail = None
        self.audio_buffer = []
        self.total_samples = 0
        self.accumulated_text = ''
        self.lone_clear_reply = False
        self.silence_samples = 0
        self.transcribed_chunks = []
        self.next_chunk_idx = 0
        self._incoming_speech_overlap = False
        self.failed_chunks = []
        self.asr_chunks = []
        self._full_audio = []
        self._full_samples = 0
        self._reset_stretches()
        self._seam_prev = None
        self._joined = set()
        self._live_text = ''
        self._live_index = -1
        self._live_turns = []
        self._live_pending_forced = False
        if self.speaker_tracker is not None:
            self.speaker_tracker.reset()
        self.running = True
        self.join_timeout = 25.0

        self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker_thread.start()
        self._partial_stop.clear()
        if self.partial_interval and self.on_text is not None:
            threading.Thread(target=self._partial_loop, daemon=True).start()

    def stop(self):
        """Release the worker without waiting for a final stitch.

        For the live-view use (meeting mode) the authoritative transcript comes
        from elsewhere, so its teardown must not join: the caller is a control
        request that has to return immediately.
        """
        self.running = False
        self._partial_stop.set()
        self.chunk_queue.put(None)

    def _partial_loop(self):
        seen = 0
        pause = self.partial_interval
        while not self._partial_stop.wait(pause):
            began = time.monotonic()
            try:
                seen = self._publish_partial(seen)
            except Exception as e:
                logger.debug("Live preview re-read failed: %s", e)
            # On a slow machine, back off so re-reads stay a minority of the
            # CPU and the final transcription is rarely stuck behind one.
            pause = max(self.partial_interval, 2 * (time.monotonic() - began))

    def _publish_partial(self, seen=0):
        """Show the committed text plus a tentative read of the open chunk.

        Display only: nothing here reaches the typed transcript. Returns the
        number of samples read, so unchanged audio is not read twice.
        """
        chunk = self.next_chunk_idx
        blocks = list(self.audio_buffer)
        samples = sum(len(b) for b in blocks)
        # Wait while a cut chunk is still being transcribed, or its words
        # would drop out of the view until it lands.
        if (samples == seen or samples < self.sample_rate // 2
                or self._live_index != chunk - 1):
            return seen
        audio = np.concatenate(blocks)
        if not has_speech_activity(audio):
            return samples
        heard = transcribe2.transcribe_audio(audio_data=audio, sample_rate=self.sample_rate)
        heard = clean_hallucinations((heard or '').strip(), skip_slm=True, is_intermediate=True)
        publish = self.on_text  # cleared when the recording stops
        if heard and publish and chunk == self.next_chunk_idx and not self._partial_stop.is_set():
            publish(f"{self.current_text()} {_display_text(heard)}".strip())
        return samples

    def current_text(self):
        """The running transcript so far, safe to show in a terminal."""
        with self.results_lock:
            return _display_text(self._live_text)

    def refresh_live_text(self):
        """Re-render the running transcript with updated speaker names."""
        with self.results_lock:
            if not getattr(self, '_live_turns', None):
                return
            lines = []
            for turn in self._live_turns:
                label = (
                    self.speaker_tracker.format_label(turn['spk_id'])
                    if self.speaker_tracker is not None
                    else turn['spk_label']
                )
                body = (
                    turn['text']
                    .replace(SEGMENT_SENTINEL, " ")
                    .replace(SOFT_SEGMENT_SENTINEL, " ")
                    .strip()
                )
                if body:
                    lines.append(f"[{label}] {body}")
            self._live_text = "\n".join(lines)
            live = self._live_text
        if live and self.on_text is not None:
            try:
                self.on_text(_display_text(live))
            except Exception as e:
                logger.debug("Micro-batch refresh live text callback error: %s", e)

    def _advance_live_text(self, chunk_index, text, has_overlap, is_forced, spk_id=None, spk_label=None):
        """Fold one chunk's transcript into the running text (caller holds the lock).

        Returns the raw running text, or ``None`` when there is nothing new to
        publish. This is the same fold ``finish_and_get_text`` does over the whole
        list, done incrementally: the overlap search only looks at the boundary
        between two chunks (a few words), so a long meeting stays O(1) per chunk
        instead of re-stitching the entire transcript every time.
        """
        if chunk_index <= self._live_index:
            # Out of order or a repeat. The final pass re-stitches from the
            # whole list, so skipping this one costs nothing but a late line.
            return None
        self._live_index = chunk_index
        if not text:
            return None
        incoming_forced = bool(getattr(self, "_live_pending_forced", False))

        if spk_label is not None and spk_id is not None:
            # Live speaker tracking branch: group consecutive chunks by speaker
            if not self._live_turns:
                self._live_turns.append({'spk_id': spk_id, 'spk_label': spk_label, 'text': text.strip()})
            elif self._live_turns[-1]['spk_id'] == spk_id:
                sep = SOFT_SEGMENT_SENTINEL if incoming_forced else " "
                self._live_turns[-1]['text'] = deduplicate_text_overlap(
                    self._live_turns[-1]['text'], text, has_speech_overlap=has_overlap, separator=sep
                )
            else:
                self._live_turns.append({'spk_id': spk_id, 'spk_label': spk_label, 'text': text.strip()})

            lines = []
            for turn in self._live_turns:
                lbl = (
                    self.speaker_tracker.format_label(turn['spk_id'])
                    if self.speaker_tracker is not None
                    else turn['spk_label']
                )
                body = (
                    turn['text']
                    .replace(SEGMENT_SENTINEL, " ")
                    .replace(SOFT_SEGMENT_SENTINEL, " ")
                    .strip()
                )
                if body:
                    lines.append(f"[{lbl}] {body}")
            self._live_text = "\n".join(lines)
            self._live_pending_forced = bool(is_forced)
            return self._live_text

        if not self._live_text:
            self._live_text = text.strip()
        else:
            separator = SOFT_SEGMENT_SENTINEL if incoming_forced else SEGMENT_SENTINEL
            self._live_text = deduplicate_text_overlap(
                self._live_text, text, has_speech_overlap=has_overlap, separator=separator
            )
        self._live_pending_forced = bool(is_forced)
        return self._live_text

    def _check_seam(self, chunk_index, audio, raw, text, is_forced):
        """Drop the sentence ending a pause cut left mid-sentence.

        Each chunk is punctuated on its own, so a short pause can end a
        sentence that had not ended. Transcribe a few seconds from both sides of
        the cut together; only if the same two words come back with no stop
        between them is the stop removed, using that window's casing for the
        second word. Anything less certain leaves the text alone.
        """
        previous, self._seam_prev = self._seam_prev, None
        if not (self.seam_check or self.case_check) or not text:
            return text
        self._seam_prev = (chunk_index, audio[-int(SEAM_WINDOW_SEC * self.sample_rate):], raw, is_forced)
        if previous is None:
            return text
        prev_index, prev_audio, prev_raw, prev_forced = previous
        with self.results_lock:
            position = next((i for i, item in enumerate(self.transcribed_chunks)
                             if item[0] == prev_index), None)
            prev_text = self.transcribed_chunks[position][1] if position is not None else ''
        # With seam_check on, forced cuts get the fuller repair below.
        if (self.case_check and prev_text and not (prev_forced and self.seam_check)
                and not prev_text.rstrip().endswith(('.', '?', '!'))):
            return self._settle_stray_capital(chunk_index, prev_raw, prev_audio, audio, raw, text)
        if not self.seam_check:
            return text
        if prev_forced:
            joined = self._drop_doubled_word(chunk_index, position, prev_text, prev_audio, audio, text)
            if chunk_index in self._joined:
                return joined
            return self._settle_forced_cut(
                chunk_index, position, prev_text, prev_raw, prev_audio, audio, raw, text)
        left, right = _SEAM_WORD.findall(prev_raw), _SEAM_WORD.findall(raw)
        first = _SEAM_WORD.search(text)
        if not (prev_text.rstrip().endswith(('.', '?', '!')) and left and right and first
                and first.group().lower() == right[0].lower()):
            return text
        try:
            window = np.concatenate([prev_audio, audio[:int(SEAM_WINDOW_SEC * self.sample_rate)]])
            heard = transcribe2.transcribe_audio(audio_data=window, sample_rate=self.sample_rate) or ''
        except Exception as e:
            logger.debug("Seam check failed: %s", e)
            return text
        # The pair must occur exactly once, so an earlier "to the" elsewhere in
        # the window cannot answer for this cut. A question or exclamation mark
        # is only dropped when the window hears nothing at all between them.
        found = list(re.finditer(
            rf"(?<![\w']){re.escape(left[-1])}([^\w']+)({re.escape(right[0])})(?![\w'])",
            heard, re.IGNORECASE))
        allowed = r"\s*[,;:]?\s+" if prev_text.rstrip().endswith('.') else r"\s+"
        if len(found) != 1 or not re.fullmatch(allowed, found[0].group(1)):
            return text
        with self.results_lock:
            item = self.transcribed_chunks[position]
            self.transcribed_chunks[position] = (item[0], item[1].rstrip().rstrip('.?!'), *item[2:])
            self._joined.add(chunk_index)
        # Only ever lower the sentence capital: the window's raw spelling must
        # not replace a dictionary casing such as pfSense or NGINX.
        word = first.group()
        if found[0].group(2)[0].islower() and word[0].isupper() and word[1:] == word[1:].lower():
            word = word[0].lower() + word[1:]
        return text[:first.start()] + word + text[first.end():]

    def _settle_stray_capital(self, chunk_index, prev_raw, prev_audio, audio, raw, text):
        """Lowercase a chunk's first word if the sentence was still going.

        Each chunk is capitalised as if it started a sentence, so a cut in the
        middle of one leaves a stray capital. A window across the cut says
        whether the word is a name: it is lowered only if the window places it
        exactly once, right after the same words, in lower case.
        """
        left, right = _SEAM_WORD.findall(prev_raw), _SEAM_WORD.findall(raw)
        first = _SEAM_WORD.search(text)
        if not (left and right and first and first.group().lower() == right[0].lower()):
            return text
        word = first.group()
        # Names with inner capitals and the word "I" are never touched.
        if not (word[0].isupper() and word[1:] == word[1:].lower()) or word == "I" or word.startswith("I'"):
            return text
        try:
            window = np.concatenate([prev_audio, audio[:int(SEAM_WINDOW_SEC * self.sample_rate)]])
            heard = transcribe2.transcribe_audio(audio_data=window, sample_rate=self.sample_rate) or ''
        except Exception as e:
            logger.debug("Seam check failed: %s", e)
            return text
        found = re.findall(
            rf"(?<![\w']){re.escape(left[-1])}([^\w']+)({re.escape(right[0])})(?![\w'])",
            heard, re.IGNORECASE)
        if not found and len(right) > 1:
            # A filler or a clipped word before the cut may be spelled
            # differently; the two words after it still place it.
            found = re.findall(
                rf"(?<=[\w'])([^\w']+)({re.escape(right[0])})[^\w']+{re.escape(right[1])}(?![\w'])",
                heard, re.IGNORECASE)
        if (len(found) != 1 or not re.fullmatch(r"\s*[,;:]?\s+", found[0][0])
                or not found[0][1][0].islower()):
            return text
        with self.results_lock:
            self._joined.add(chunk_index)  # mid-sentence: no break either
        return text[:first.start()] + word[0].lower() + word[1:] + text[first.end():]

    def _settle_forced_cut(self, chunk_index, position, prev_text, prev_raw, prev_audio, audio, raw, text):
        """Take the punctuation and capital at a forced cut from a window across it.

        A forced cut lands in unbroken speech, so the stop and the capital the
        two chunks put there say nothing about the sentence. The window hears
        both sides together. When it does not place the cut exactly once, the
        text is left for the post-processor's word lists.
        """
        left, right = _SEAM_WORD.findall(prev_raw), _SEAM_WORD.findall(raw)
        first = _SEAM_WORD.search(text)
        if not (prev_text and left and right and first
                and first.group().lower() == right[0].lower()):
            return text
        word = first.group()
        ended = prev_raw.rstrip().endswith(('.', '?', '!'))
        if not ended and (not word[0].isupper() or word == "I" or word.startswith("I'")):
            return text  # nothing at this cut to correct
        try:
            window = np.concatenate([prev_audio, audio[:int(SEAM_WINDOW_SEC * self.sample_rate)]])
            heard = transcribe2.transcribe_audio(audio_data=window, sample_rate=self.sample_rate) or ''
        except Exception as e:
            logger.debug("Seam check failed: %s", e)
            return text
        found = re.findall(
            rf"(?<![\w']){re.escape(left[-1])}([^\w']+)({re.escape(right[0])})(?![\w'])",
            heard, re.IGNORECASE)
        if not found and len(right) > 1:
            # The cut can clip the word before it, so the window spells that
            # one differently; the two words after the cut still place it.
            found = re.findall(
                rf"(?<=[\w'])([^\w']+)({re.escape(right[0])})[^\w']+{re.escape(right[1])}(?![\w'])",
                heard, re.IGNORECASE)
        if len(found) != 1 or not re.fullmatch(r"\s*[,;:.?!]?\s+", found[0][0]):
            return text
        mark = found[0][0].strip()
        with self.results_lock:
            item = self.transcribed_chunks[position]
            self.transcribed_chunks[position] = (
                item[0], item[1].rstrip().rstrip('.?!,;:') + mark, *item[2:])
            self._joined.add(chunk_index)
        # Only the capital is taken, as in _check_seam: dictionary casing stays.
        if found[0][1][0].islower() and word[0].isupper() and word[1:] == word[1:].lower():
            word = word[0].lower() + word[1:]
        return text[:first.start()] + word + text[first.end():]

    def _drop_doubled_word(self, chunk_index, position, prev_text, prev_audio, audio, text):
        """Remove a word that both sides of a forced cut transcribed.

        A forced cut can land inside a word, and then both chunks report it.
        It is removed only if a window across the cut hears it exactly once
        between its two neighbours; a word really said twice stays.
        """
        # Whole words: "6" and "6.5.12" are not the same word.
        left = [w.strip(',.;:?!"()') for w in prev_text.split()]
        right = [w.strip(',.;:?!"()') for w in text.split()]
        if len(left) < 2 or len(right) < 2 or left[-1].lower() != right[0].lower():
            return text
        try:
            window = np.concatenate([prev_audio, audio[:int(SEAM_WINDOW_SEC * self.sample_rate)]])
            heard = transcribe2.transcribe_audio(audio_data=window, sample_rate=self.sample_rate) or ''
        except Exception as e:
            logger.debug("Seam check failed: %s", e)
            return text
        once = r"[^\w']+".join(re.escape(w) for w in (left[-2], right[0], right[1]))
        if len(re.findall(rf"(?<![\w']){once}(?![\w'])", heard, re.IGNORECASE)) != 1:
            return text
        with self.results_lock:
            item = self.transcribed_chunks[position]
            self.transcribed_chunks[position] = (item[0], item[1].rstrip().rstrip('.?!,'), *item[2:])
            self._joined.add(chunk_index)
        return " ".join(text.split()[1:])

    def _worker_loop(self):
        while self.running or not self.chunk_queue.empty():
            chunk_data = None
            chunk_index = -1
            try:
                try:
                    chunk_data = self.chunk_queue.get(timeout=0.2)
                except queue.Empty:
                    continue

                if chunk_data is None:
                    break

                if chunk_data[0] == "roll":
                    try:
                        self._roll_text = self._roll_on(self._roll_text, *chunk_data[1:])
                    except Exception as e:
                        logger.warning("Final-pass stretch failed: %s", e)
                        self._stretch_failed = True
                    with self.results_lock:
                        self.pending_segments -= 1
                    continue

                if len(chunk_data) == 5:
                    chunk_index, audio_chunk, is_tail, is_forced, has_overlap = chunk_data
                elif len(chunk_data) == 3:
                    chunk_index, audio_chunk, has_overlap = chunk_data
                    is_tail, is_forced = False, False
                else:
                    chunk_index, audio_chunk = chunk_data[:2]
                    is_tail, is_forced, has_overlap = False, False, True

                # Check energy gate: is this chunk purely silence/background noise?
                if isinstance(audio_chunk, np.ndarray) and audio_chunk.dtype == np.float32 and audio_chunk.ndim == 1:
                    flat = audio_chunk
                else:
                    flat = np.asarray(audio_chunk, dtype=np.float32).ravel()
                n = len(flat)
                raw = ''
                if n == 0:
                    text = ''
                else:
                    is_inter = not is_tail
                    # A lone "Thank you." is only believable as the whole
                    # recording: after other text it is the decoder filling in
                    # the noise that followed it.
                    clear = (is_tail
                             and not any(c[1] for c in self.transcribed_chunks)
                             and has_clear_speech(flat, self.sample_rate))
                    if clear:
                        self.lone_clear_reply = True
                    # Fast speech energy detection: check peak first
                    peak = max(float(np.max(flat)), -float(np.min(flat)))
                    if peak >= SPEECH_PEAK_THRESH:
                        # Definite speech energy: transcribe chunk directly
                        text = transcribe2.transcribe_audio(audio_data=flat, sample_rate=self.sample_rate)
                        raw = text or ''
                        if getattr(self, 'history_enabled', False):
                            self.asr_chunks.append({"index": chunk_index, "text": text or ''})
                        text = clean_hallucinations(text.strip() if text else '', skip_slm=True, is_intermediate=is_inter, clear_speech=clear)
                    else:
                        # Low peak: check RMS energy to confirm silence
                        mean_sq = float(np.dot(flat, flat)) / n
                        if mean_sq < (0.0035 * 0.0035):
                            text = ''
                        else:
                            text = transcribe2.transcribe_audio(audio_data=flat, sample_rate=self.sample_rate)
                            raw = text or ''
                            if getattr(self, 'history_enabled', False):
                                self.asr_chunks.append({"index": chunk_index, "text": text or ''})
                            text = clean_hallucinations(text.strip() if text else '', skip_slm=True, is_intermediate=is_inter, clear_speech=clear)
                    if is_inter and is_forced and text:
                        text = text.rstrip('. \t\r\n')

                if raw and self.draft_final:
                    self._raw_texts.append(raw.strip())
                text = self._check_seam(chunk_index, flat if n else None, raw, text, is_forced)

                spk_id = None
                spk_label = None
                if text and self.speaker_tracker is not None:
                    try:
                        spk_id, spk_label, _ = self.speaker_tracker.identify(flat, self.sample_rate)
                    except Exception as e:
                        logger.debug("Live speaker tracker identify error: %s", e)

                with self.results_lock:
                    # Overlap is INCOMING; is_forced describes the OUTGOING cut.
                    # The final/live folds carry outgoing cuts to the next join.
                    self.transcribed_chunks.append((chunk_index, text, has_overlap, is_forced))
                    live_text = self._advance_live_text(
                        chunk_index, text, has_overlap, is_forced, spk_id=spk_id, spk_label=spk_label)

                # Published outside the results lock, because the callback writes
                # to a socket. Guarded separately so a display failure is not
                # reported as a transcription failure.
                if live_text and self.on_text is not None:
                    try:
                        self.on_text(_display_text(live_text))
                    except Exception as e:
                        print(f'Micro-batch live-text callback error: {e}')
            except Exception:
                with self.results_lock:
                    self.failed_chunks.append(chunk_index)
                logger.error("Transcription chunk %s failed", chunk_index)
                logger.debug("Chunk failure", exc_info=True)
            finally:
                if chunk_data is not None:
                    try:
                        self.chunk_queue.task_done()
                    except Exception:
                        pass

    def feed_audio(self, pcm_chunk):
        """Feed a live incoming block of PCM audio (float32, 16kHz)"""
        if not self.running or pcm_chunk is None:
            return

        if isinstance(pcm_chunk, np.ndarray) and pcm_chunk.dtype == np.float32 and pcm_chunk.ndim == 1:
            flat = pcm_chunk
        else:
            flat = np.asarray(pcm_chunk, dtype=np.float32).ravel()
        n_samples = len(flat)
        if n_samples == 0:
            return

        self.audio_buffer.append(flat)
        self.total_samples += n_samples
        if self.final_pass and self._full_samples <= FINAL_PASS_MAX_SEC * self.sample_rate:
            self._full_audio.append(flat)
            self._full_samples += n_samples
            if (self.roll_sec and self._full_samples - self._roll_cut
                    >= (self.roll_sec + ROLL_SEARCH_SEC) * self.sample_rate):
                self._dispatch_roll()
        # Calculate RMS energy of this block using SIMD dot product
        sum_sq = float(np.dot(flat, flat))
        mean_sq = sum_sq / n_samples

        if self.tui:
            rms = np.sqrt(mean_sq)
            self.tui.update_vu_level(float(rms))

        if mean_sq < self.silence_thresh_sq:
            self.silence_samples += n_samples
        else:
            self.silence_samples = 0

        # Check if we should dispatch a micro-batch chunk
        if self.total_samples >= self.min_chunk_len and self.silence_samples >= self.min_silence_len:
            # The cut already sits in a detected pause. Re-adding the fixed overlap
            # would reach back past the pause into the previous word (overlap_sec 0.3
            # > min_silence_sec 0.25), making the next chunk start mid-word; the ASR
            # then hallucinates the word tail (e.g. "autoregressive" -> "Progressive").
            # Keep only the detected silence, which is clean lead-in context.
            self._dispatch_current_chunk(keep_overlap=True, is_tail=False,
                                         overlap_len=self.silence_samples)
        elif self.total_samples >= self.max_chunk_len:
            self._dispatch_current_chunk(keep_overlap=False, is_tail=False, is_forced=True)

    def _reset_stretches(self):
        self._roll_text = ''
        self._roll_cut = 0
        self._stretch_failed = False
        self._raw_texts = []
        #: Stretches handed to the worker and not yet transcribed.
        self.pending_segments = 0

    def _dispatch_roll(self):
        """Queue the next stretch of a rolling final pass."""
        audio = np.concatenate(self._full_audio)
        self._full_audio = [audio]
        cut = quietest_spot(audio, self._roll_cut + int(self.roll_sec * self.sample_rate), len(audio))
        item = self._roll_item(audio, cut)
        self._roll_cut = cut
        with self.results_lock:
            self.pending_segments += 1
        self.chunk_queue.put(("roll", *item))

    def _roll_item(self, audio, end):
        """Audio from the last cut to ``end``, and how much older audio leads it."""
        start = max(0, self._roll_cut - int(self.roll_context_sec * self.sample_rate))
        return audio[start:end], self._roll_cut - start

    def _roll_on(self, text, audio, lead):
        """``text`` continued with a stretch whose first ``lead`` samples it covers."""
        heard = self._hear_final(audio)
        if not (text and heard):
            return text or heard
        joined = join_overlapping(text, heard) if lead else None
        if joined is None:  # nothing in common: hear only the new audio
            heard = self._hear_final(audio[lead:])
            joined = f"{text} {heard}".strip()
        return joined

    def _hear_final(self, audio):
        """Transcribe for the final pass, drafted from the live text if asked."""
        extra = {}
        if self.draft_final and self._raw_texts:
            # About 4 words a second at most, and some to spare.
            words = int(len(audio) / self.sample_rate * 5) + 20
            extra["draft"] = " ".join(" ".join(self._raw_texts).split()[-words:])
        text = transcribe2.transcribe_audio(audio_data=audio, sample_rate=self.sample_rate, **extra)
        return (text or '').strip()

    def _dispatch_current_chunk(self, keep_overlap=False, is_tail=False, overlap_len=None, is_forced=False):
        if not self.audio_buffer:
            return
        incoming_overlap = self._incoming_speech_overlap

        if len(self.audio_buffer) == 1:
            full_chunk = self.audio_buffer[0]
        else:
            full_chunk = np.concatenate(self.audio_buffer)

        # Trim dead silence from trailing tail chunk so the ASR decoder never sees room silence
        if is_tail:
            full_chunk = trim_trailing_silence(full_chunk, sample_rate=self.sample_rate)
            # Drop trailing room breath / mic-release residue, but never a real
            # final word: a 0.25s "yes" after a pause is shorter than the old
            # fixed 0.55s cutoff and was silently lost. Silence-only audio (or
            # implausibly short residue <120ms) is still skipped to suppress
            # trailing phantom hallucinations.
            if self.next_chunk_idx > 0 and (
                len(full_chunk) < int(0.12 * self.sample_rate)
                or not has_speech_activity(full_chunk)
            ):
                self.audio_buffer = []
                self.total_samples = 0
                return
            chunk_idx = self.next_chunk_idx
            self.next_chunk_idx += 1
            item = (chunk_idx, full_chunk, True, False, incoming_overlap)
            if (self.skip_tail and self.final_pass and chunk_idx > 0
                    and self._full_samples <= FINAL_PASS_MAX_SEC * self.sample_rate):
                self._held_tail = item
            else:
                self.chunk_queue.put(item)
            self._incoming_speech_overlap = False
            self.audio_buffer = []
            self.total_samples = 0
            self.silence_samples = 0
            return
        elif is_forced:
            cut_idx = find_energy_trough_cut(full_chunk, sample_rate=self.sample_rate, search_window_sec=1.5)
            if cut_idx < len(full_chunk):
                rem = full_chunk[cut_idx:].copy()
                full_chunk = full_chunk[:cut_idx]
                self.audio_buffer = [rem]
                self.total_samples = len(rem)
                self.silence_samples = 0
                chunk_idx = self.next_chunk_idx
                self.next_chunk_idx += 1
                self.chunk_queue.put((chunk_idx, full_chunk, False, True, incoming_overlap))
                self._incoming_speech_overlap = False
                return

        chunk_idx = self.next_chunk_idx
        self.next_chunk_idx += 1

        if keep_overlap:
            eff_overlap = self.overlap_len if overlap_len is None else min(self.overlap_len, overlap_len)
        else:
            eff_overlap = 0
        if keep_overlap and eff_overlap > 0 and len(full_chunk) > eff_overlap:
            overlap_data = full_chunk[-eff_overlap:].copy()
            self.audio_buffer = [overlap_data]
            self.total_samples = len(overlap_data)
            # Measure, don't assume: the overlap needs de-duplicating only if it
            # actually contains speech. A silence-only overlap (the energy-valley
            # cut) must set this False so genuine spoken repetitions survive.
            overlap_peak = float(np.max(np.abs(overlap_data))) if len(overlap_data) else 0.0
            has_speech_overlap = overlap_peak >= SPEECH_PEAK_THRESH
        else:
            self.audio_buffer = []
            self.total_samples = 0
            has_speech_overlap = False

        self.chunk_queue.put((chunk_idx, full_chunk, False, is_forced, incoming_overlap))
        self._incoming_speech_overlap = has_speech_overlap
        self.silence_samples = 0

    def _run_final_pass(self):
        """Transcribe the whole recording in one go, or return ''.

        Each live chunk is punctuated on its own, which leaves full stops at
        pauses; one pass over everything does not. Skipped when there was only
        one chunk (it already saw all the audio) and past the length limit. Any
        failure keeps the stitched chunk text.
        """
        if (not self.final_pass or self.next_chunk_idx < 2 or not self._full_audio
                or self._full_samples > FINAL_PASS_MAX_SEC * self.sample_rate):
            return ''
        try:
            audio = trim_trailing_silence(
                np.concatenate(self._full_audio), sample_rate=self.sample_rate)
            if self._roll_cut and not self._stretch_failed:
                if len(audio) <= self._roll_cut:  # only silence since the last cut
                    return self._roll_text
                return self._roll_on(self._roll_text, *self._roll_item(audio, len(audio)))
            return self._hear_final(audio)
        except Exception as e:
            logger.warning("Final pass failed; keeping the live transcript: %s", e)
            return ''

    def _final_pass_for_tail(self):
        """The final pass in place of the held last chunk, or '' after hearing it.

        The chunk is heard after all when the earlier ones held no words, when
        the pass fails, and when the pass adds too few words to have covered it.
        """
        tail, self._held_tail = self._held_tail, None
        live = ' '.join(c[1] for c in sorted(self.transcribed_chunks, key=lambda c: c[0]) if c[1])
        final = self._run_final_pass() if clean_hallucinations(live, skip_slm=True).strip() else ''
        need = max(1, int(len(tail[1]) / self.sample_rate * TAIL_WORDS_PER_SEC))
        if final and words_added(live, final) >= need:
            return final
        self.chunk_queue.put(tail)
        self.chunk_queue.put(None)
        self._worker_loop()  # the worker thread has ended, so run it here
        return final

    def finish_and_get_text(self, skip_slm: bool = True) -> str:
        """
        Stop background worker loop, join worker thread, stitch all audio micro-chunks
        chronologically, and execute final cleaning pass.
        """
        self._partial_stop.set()
        # Dispatch any trailing audio in buffer
        if self.audio_buffer:
            self._dispatch_current_chunk(keep_overlap=False, is_tail=True)

        self.running = False

        # Put sentinel None to unblock worker loop
        self.chunk_queue.put(None)

        if self.worker_thread and self.worker_thread.is_alive():
            self.worker_thread.join(timeout=self.join_timeout)
            drains = 0
            while self.worker_thread.is_alive() and drains < 10:
                self.worker_thread.join(timeout=self.join_timeout)
                drains += 1
            if self.worker_thread.is_alive():
                raise TranscriptionIncompleteError("Transcription timed out; no partial text was delivered")

        # A failed chunk drops the whole text below, so skip the extra work then.
        held = self._held_tail is not None and not self.failed_chunks
        early_final = self._final_pass_for_tail() if held else ''

        if self.failed_chunks:
            raise TranscriptionIncompleteError(
                f"Transcription failed for {len(self.failed_chunks)} chunk(s); no partial text was delivered")

        with self.results_lock:
            # Sort by chunk index and stitch full transcript with overlap deduplication
            self.transcribed_chunks.sort(key=lambda x: x[0])

            raw_full = ''
            pending_forced = False
            for item in self.transcribed_chunks:
                if len(item) >= 4:
                    _, t, has_overlap, is_forced = item[:4]
                elif len(item) == 3:
                    _, t, has_overlap = item
                    is_forced = False
                else:
                    _, t = item[:2]
                    has_overlap = True
                    is_forced = False
                if not t:
                    continue
                # A boundary is only meaningful when there is already text to
                # separate, and only when the cut was clean (see dedup above).
                if raw_full:
                    separator = SOFT_SEGMENT_SENTINEL if pending_forced else SEGMENT_SENTINEL
                    if item[0] in self._joined:
                        separator = " "  # mid-sentence: no break of any kind
                else:
                    separator = " "
                raw_full = deduplicate_text_overlap(
                    raw_full, t, has_speech_overlap=has_overlap, separator=separator
                )
                pending_forced = bool(is_forced)

            # A sentinel counts as whitespace here, so a stray full stop that
            # starts a new chunk still attaches to the sentence before it.
            raw_full = re.sub(r"[\s\x1e\x1f]+([.,!?;:])", r"\1", raw_full)
            raw_full = re.sub(r"([.!?])\s*\1+", r"\1", raw_full)

            # When no chunk held words there is nothing to improve, and a pass
            # over a stretch of room noise can invent sentences. A lone "Thank
            # you." counts as none: it stays as heard, but is too often what
            # the recognizer makes of noise to let the pass loose on the rest.
            heard = clean_hallucinations(raw_full, skip_slm=True)
            final = early_final
            if not held and heard.strip():
                final = self._run_final_pass()
            if final and final_pass_lost_words(raw_full, final):
                logger.warning("Final pass dropped words; keeping the live transcript")
            elif final:
                raw_full = final

            # Execute final cleaning pass (skip_slm=True for instant ASR, skip_slm=False for vLLM SLM)
            self.last_raw_text = raw_full
            full_text = clean_hallucinations(
                raw_full, skip_slm=skip_slm, is_intermediate=False,
                clear_speech=self.lone_clear_reply)
            if normalize_language(get_language()) == "en":
                full_text = capitalize_opening(full_text)

        return full_text
