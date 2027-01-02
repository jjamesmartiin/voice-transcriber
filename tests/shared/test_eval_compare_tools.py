"""The tool comparison must be fair: same clips, no personal words, no typed tags."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location("compare_tools", ROOT / "eval" / "compare_tools.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ct = _load()


def test_shards_cover_every_clip_once():
    entries = list(range(154))
    got = sum((ct.shard(entries, i, 4) for i in range(4)), [])
    assert sorted(got) == entries


def test_latency_clips_are_distinct_speech_near_the_target_lengths():
    entries = [json.loads(line) for line in open(ROOT / "eval" / "manifest.jsonl") if line.strip()]
    chosen = ct.latency_clips(entries)
    assert len({e["id"] for e in chosen}) == len(ct.LATENCY_SECONDS)
    assert all(e["ref"] for e in chosen)
    assert all(abs(e["duration_s"] - s) < 1.5 for e, s in zip(chosen, ct.LATENCY_SECONDS, strict=True))


def test_whisper_sound_notes_are_not_counted_as_words():
    assert ct.strip_sound_tags(" [BLANK_AUDIO] hello\n (wind blowing) there ") == "hello there"


def test_personal_dictionary_is_not_used(monkeypatch):
    import post_processor as pp

    for name in ("_CUSTOM_DICT_INITIALIZED", "_DICT_TRACKED_PATHS_MTIMES", "_number_digits_mode"):
        monkeypatch.setattr(pp, name, getattr(pp, name))
    monkeypatch.setattr(pp, "load_merged_dictionaries",
                        lambda: (_ for _ in ()).throw(AssertionError("personal dictionary read")))
    try:
        ct.use_shipped_dictionary()
        pp.clean_speech_transcription("push it to get tea", skip_slm=True)
        assert pp.get_custom_dictionary()
    finally:
        pp.reset_custom_dictionary()


def test_gap_is_zero_for_identical_results():
    rows = {i: {"edits": i % 2, "words": 10} for i in range(20)}
    assert ct.difference_range(rows, rows) == (0, 0)
