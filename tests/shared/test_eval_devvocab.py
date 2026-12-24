"""Model-free tests for the developer-vocabulary eval (``eval/devvocab``).

Transcripts are faked: no speech model is loaded and no audio is produced.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

DEVVOCAB = Path(__file__).resolve().parents[2] / "eval" / "devvocab"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"devvocab_{name}", DEVVOCAB / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def dv():
    return _load("score_devvocab")


@pytest.fixture
def post_processor_state():
    """Put back the dictionary and number mode the scorer configures."""
    import post_processor as pp

    names = ("_CUSTOM_DICTIONARY", "_CUSTOM_DICT_INITIALIZED", "_CONTEXTUAL_RULES",
             "_DICT_TRACKED_PATHS_MTIMES")
    saved = {n: getattr(pp, n) for n in names}
    saved = {n: v.copy() if hasattr(v, "copy") else v for n, v in saved.items()}
    mapping = dict(pp.get_custom_dictionary())
    mode = pp.get_number_digits_mode()
    yield pp
    pp.set_custom_dictionary(mapping or None)
    for name, value in saved.items():
        setattr(pp, name, value)
    pp.set_number_digits_mode(mode)


def _item(ref, terms=(), **extra):
    kind = "ordinary" if "keep" in extra else "term"
    return {"id": "x", "split": "tune", "kind": kind, "category": kind, "say": ref,
            "ref": ref, "terms": list(terms), **extra}


def test_manifest_is_balanced_and_splits_share_nothing(dv):
    items = dv.load_manifest()
    assert len({i["id"] for i in items}) == len(items)
    term = [i for i in items if i["kind"] == "term"]
    ordinary = [i for i in items if i["kind"] == "ordinary"]
    assert len(term) == len(ordinary)
    for i in term:
        assert i["terms"], i["id"]
        for t in i["terms"]:
            assert dv.count_term(t, i["ref"]) >= 1, (i["id"], t)
    for i in ordinary:
        assert dv.has_phrase(i["keep"], i["ref"]), i["id"]
        assert not dv.false_insertions(i["forbid"], "", i["ref"]), i["id"]
    split_terms = [{t.lower() for i in term if i["split"] == s for t in i["terms"]} for s in dv.SPLITS]
    assert all(split_terms) and not split_terms[0] & split_terms[1]
    assert {i["split"] for i in ordinary} == set(dv.SPLITS)


def test_terms_match_whole_tokens(dv):
    assert dv.count_term("git", "Push to GitHub.") == 0
    assert dv.count_term("nixos", "run nixos-rebuild") == 0
    assert dv.count_term("10.0.0.1", "ping 10.0.0.1.") == 1
    assert dv.count_term("10.0.0.1", "ping 10.0.0.10") == 0
    assert dv.count_term("--force", "push --force now") == 1
    assert dv.count_term("-f", "push --f now") == 0


def test_recall_is_case_sensitive_and_reports_the_casing_gap(dv):
    item = _item("Check DNS and DHCP.", ["DNS", "DHCP"])
    score = dv.score_text(item, "Check dns and D H C P.", ["DNS", "DHCP"])
    assert (score["term_hits"], score["term_hits_nocase"], score["term_total"]) == (0, 1, 2)
    assert score["missed"] == ["DNS", "DHCP"]


def test_false_insertions_and_lost_phrases(dv):
    item = _item("I need to get home.", keep="get home", forbid=["git"])
    bad = dv.score_text(item, "I need to Git home.", ["git", "REST"])
    assert bad["inserted"] == {"git": 1} and bad["keep_lost"]
    # An ordinary word is not the acronym that spells the same.
    rest = _item("Take a rest.", keep="a rest", forbid=["REST"])
    assert not dv.score_text(rest, "Take a rest.", ["REST"])["inserted"]
    assert dv.score_text(rest, "Take a REST.", ["REST"])["inserted"] == {"REST": 1}


def test_damage_is_blamed_on_post_processing_only_when_asr_was_right(dv):
    item = _item("My sequel is done.", keep="My sequel", forbid=["MySQL"])
    post = dv.score_record(item, "my sequel is done", "MySQL is done.", ["MySQL"])
    asr = dv.score_record(item, "MySQL is done", "MySQL is done.", ["MySQL"])
    assert post["damaged_by_post"] and not asr["damaged_by_post"]
    total = dv.summarize([post, asr])["tune"]
    assert total["final"]["ordinary_rewritten"] == 2
    assert total["final"]["damaged_by_post"] == 1
    assert total["final"]["false_insertions"] == 2
    assert total["raw"]["false_insertions"] == 1


def test_wer_ignores_case_but_written_wer_does_not(dv):
    score = dv.score_text(_item("Check DNS now."), "Check dns now", [])
    assert score["word_edits"] == 0
    assert (score["written_edits"], score["written_words"]) == (1, 3)


def test_compare_separates_better_from_worse(dv):
    term = _item("Use SSH.", ["SSH"])
    plain = _item("Get home.", keep="Get home", forbid=["git"])
    old = [dv.score_record(term, "use ssh", "Use ssh.", ["SSH", "git"]),
           {**dv.score_record(plain, "get home", "Get home.", ["SSH", "git"]), "id": "y"}]
    new = [dv.score_record(term, "use ssh", "Use SSH.", ["SSH", "git"]),
           {**dv.score_record(plain, "get home", "Git home.", ["SSH", "git"]), "id": "y"}]
    changes = dv.compare(old, new)
    assert [r["id"] for _, r in changes["better"]] == ["x"]
    assert [r["id"] for _, r in changes["worse"]] == ["y"]


def test_rescore_applies_a_candidate_dictionary_to_saved_raw_text(
        dv, post_processor_state, tmp_path, capsys):
    item = next(i for i in dv.load_manifest() if i["id"] == "package-01")
    saved = tmp_path / "old.json"
    chunk = {"text": "We put engine x in front of the app.", "overlap": False,
             "forced": False, "tail": True}
    saved.write_text(json.dumps({"meta": {"mode": "audio"}, "results": [
        {"id": item["id"], "say": item["say"], "raw": chunk["text"], "chunks": [chunk],
         "lone_clear_reply": False}]}))
    candidate = tmp_path / "candidate.yaml"
    candidate.write_text("dictionary:\n  engine x: nginx\n")
    before, after = tmp_path / "before.json", tmp_path / "after.json"

    assert dv.main(["--rescore", str(saved), "--json", str(before)]) == 0
    assert dv.main(["--rescore", str(saved), "--dictionary", str(candidate),
                    "--json", str(after)]) == 0
    a, b = (json.loads(p.read_text())["results"][0] for p in (before, after))
    assert a["score"]["term_hits"] == 0 and b["score"]["term_hits"] == 1
    assert b["raw"] == chunk["text"] and "nginx" in b["hyp"]
    capsys.readouterr()
    assert dv.main(["--compare", str(before), str(after)]) == 0
    assert "better: 1" in capsys.readouterr().out


def test_audio_path_keeps_raw_asr_text_beside_the_final_text(dv, post_processor_state, monkeypatch):
    import transcribe2

    monkeypatch.setattr(transcribe2, "transcribe_audio",
                        lambda **_: "um we use git hub")
    t = np.linspace(0, 1, 16000, dtype=np.float32)
    dv.configure_post_processor("auto", [], personal=False)
    chunks, final, lone = dv.transcribe(0.2 * np.sin(2 * np.pi * 220 * t))
    assert dv.join_raw(chunks) == "um we use git hub"
    assert "GitHub" in final
    assert dv.replay(chunks, lone) == final


def test_recorder_resumes_where_it_stopped(tmp_path):
    record = _load("record")
    items = [{"id": "a"}, {"id": "b"}]
    (tmp_path / "a.wav").write_bytes(b"")
    assert record.pending(items, str(tmp_path), []) == [{"id": "b"}]
    assert record.pending(items, str(tmp_path), ["a"]) == [{"id": "a"}]
