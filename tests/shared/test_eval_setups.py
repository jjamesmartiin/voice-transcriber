"""The model-free parts of eval/setups.py."""
import json
import sys
from pathlib import Path

import numpy as np

EVAL = Path(__file__).resolve().parents[2] / "eval"
sys.path.insert(0, str(EVAL))
import setups  # noqa: E402

RATE = setups.RATE


def test_both_halves_have_enough_clips_of_every_kind_and_share_none():
    rows = [json.loads(line) for line in open(EVAL / "manifest.jsonl") if line.strip()]
    kinds = {r["slice"] for r in rows} - {"silence", "long"}
    for name in ("tune", "report"):
        ids = [r for r in rows if setups.half(r["id"]) == name]
        assert {r["slice"] for r in ids} >= kinds
        assert len(ids) > 50


def test_lost_run_counts_missing_words_and_not_reworded_ones():
    said = "one two three apples and then seven green pears on the table"
    assert setups.lost_run(said, said) == 0
    assert setups.lost_run(said, "one two three on the table") == 6
    assert setups.lost_run(said, said.replace("green pears", "red plums")) == 0


def test_patch_puts_a_skipped_sentence_back_where_it_was():
    live = "restart the server. Then check that the backup finished and the disk has room. Send me the log"
    final = "Restart the server. Send me the log."
    fixed = setups.patch(live, final)
    assert fixed.index("server") < fixed.index("backup finished") < fixed.index("Send me")
    assert setups.patch(live, "Restart the server. Then check the backup finished and the disk has room. "
                              "Send me the log.").count("backup") == 1


def test_background_sound_keeps_one_offset_through_a_recording(monkeypatch):
    rng = np.random.default_rng(0)
    takes = [(offset + rng.normal(0, 0.001, RATE)).astype("float32") for offset in (0.0, 0.03)]
    monkeypatch.setattr(setups, "mic_noise", lambda: takes)
    for case in setups.build_cases(1, "tune", 0, 6):
        seconds = case["audio"][:len(case["audio"]) // RATE * RATE].reshape(-1, RATE).mean(axis=1)
        assert np.ptp(seconds) < 0.001


class FakeEars:
    """Hears one word a second, numbered from loudness."""

    def __init__(self):
        self.heard, self.log = [], []

    def __call__(self, audio, engine="cohere"):
        self.heard.append(len(audio) / RATE)
        self.log.append(1.0)
        level = np.round(np.abs(audio) * 100).astype(int)
        words, counts = np.unique(level, return_counts=True)
        return " ".join(f"w{w}" for w, n in zip(words, counts, strict=True) if w and n > 0.6 * RATE), 1.0


def test_the_apps_rolling_pass_is_scored_with_only_the_end_left_for_release(monkeypatch):
    import transcribe2
    sign = np.where(np.arange(RATE) % 2, 1, -1)
    audio = np.concatenate([sign * (i / 100) for i in range(10, 50)]).astype("float32")
    ears = FakeEars()
    monkeypatch.setattr(transcribe2, "transcribe_audio", lambda audio_data=None, **_: ears(audio_data)[0])
    text, left = setups.app(ears, audio, roll_sec=10.0, roll_context_sec=4.0)
    assert text.lower().rstrip(".").split() == [f"w{i}" for i in range(10, 50)]
    assert left == 2.0  # the last live chunk and the last stretch
    assert max(ears.heard) < 20


def test_a_misspelt_setting_is_not_scored_as_the_default():
    import pytest
    with pytest.raises(AttributeError):
        setups.app(FakeEars(), np.zeros(RATE, "float32"), roll_seconds=10.0)
