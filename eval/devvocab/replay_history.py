#!/usr/bin/env python3
"""Replay your dictation history against the sentences in dictation_set.txt.

Turn dictation history on, read each sentence as its own dictation, then run
this. Only recordings that match a sentence are transcribed again; all other
history is skipped and never printed. Nothing leaves the machine.

  nix develop --command env PYTHONPATH=src OMP_NUM_THREADS=4 nice -n 19 \\
    python eval/devvocab/replay_history.py
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [os.path.join(REPO, "src"), os.path.join(REPO, "eval")]

#: name -> arguments for StreamingMicroBatcher
VARIANTS = {
    "pause 0.25s (today)": {},
    "pause 0.6s": {"min_silence_sec": 0.6},
    "pause 1.0s": {"min_silence_sec": 1.0},
    "whole recording": {"mode": "disabled"},
}


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def match(text: str, sentences: list[str], floor: float = 0.6) -> str | None:
    """The sentence this dictation was an attempt at, or None."""
    def ratio(sentence):
        return difflib.SequenceMatcher(None, words(sentence), words(text)).ratio()
    best = max(sentences, key=ratio)
    return best if ratio(best) >= floor else None


def extra_stops(ref: str, hyp: str) -> int:
    """Sentence endings the dictation gained: the pause-period symptom."""
    stop = re.compile(r"[.?!](?=\s|$)")
    return max(0, len(stop.findall(hyp)) - len(stop.findall(ref)))


def main() -> int:
    import score
    from micro_batcher import StreamingMicroBatcher
    from voice_transcriber.dictation_history import history_dir

    with open(os.path.join(HERE, "dictation_set.txt"), encoding="utf-8") as f:
        sentences = [line.strip() for line in f if line.strip()]

    takes = {}  # the newest take of each sentence wins
    for record in sorted(history_dir().glob("*/record.json")):
        data = json.loads(record.read_text(encoding="utf-8"))
        ref = match(data.get("text") or "", sentences)
        if ref:
            takes[ref] = record.parent / "audio.flac"
    print(f"{len(takes)} of {len(sentences)} sentences found in history")
    if not takes:
        return 1

    for name, options in VARIANTS.items():
        edits = total = stops = 0
        misses = []
        for ref, path in takes.items():
            audio = score.load_audio(str(path))
            batcher = StreamingMicroBatcher(sample_rate=16000, **options)
            batcher.start()
            for i in range(0, len(audio), 1600):
                batcher.feed_audio(audio[i:i + 1600])
            hyp = batcher.finish_and_get_text(skip_slm=True)
            e, n = score.word_edits(ref, hyp)
            edits, total, stops = edits + e, total + n, stops + extra_stops(ref, hyp)
            if e:
                misses.append((ref, hyp))
        print(f"\n== {name}: WER {100 * edits / total:.2f}%, extra sentence breaks {stops}")
        for ref, hyp in misses:
            print(f"  said: {ref}\n  got:  {hyp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
