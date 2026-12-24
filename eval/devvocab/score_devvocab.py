#!/usr/bin/env python3
"""Developer-vocabulary evaluation: does a vocabulary change help or hurt?

Three ways to get a transcript for each line of ``manifest.jsonl``:

* default      transcribe your recordings (loads the speech model)
* ``--rescore``  re-run today's post-processor on the raw ASR text saved by an
  earlier run (no model, no audio, deterministic)
* ``--text``     treat the line as if the ASR had heard it perfectly
  (no model, no audio; tests the post-processor only)

``--compare OLD NEW`` lists what got better or worse between two result files.
See README.md in this directory.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
EVAL_DIR = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(EVAL_DIR)
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

MANIFEST = os.path.join(HERE, "manifest.jsonl")
DICTIONARY = os.path.join(REPO_ROOT, "config", "dictionary.yaml")
SPLITS = ("tune", "heldout")


def _load_base_scorer():
    """The published harness, reused for WER so the two cannot drift."""
    spec = importlib.util.spec_from_file_location("eval_score_base", os.path.join(EVAL_DIR, "score.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


base = _load_base_scorer()


def load_manifest(path: str = MANIFEST) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def count_term(term: str, text: str, ignore_case: bool = False) -> int:
    """Occurrences of *term* as a whole token (``git`` is not in ``GitHub``)."""
    before = r"(?<![\w.\-/])" if term[:1].isalnum() else r"(?<![\w\-])"
    after = r"(?!\w|[.\-/]\w)" if term[-1:].isalnum() else ""
    flags = re.IGNORECASE if ignore_case else 0
    return len(re.findall(before + re.escape(term) + after, text, flags))


def vocabulary(items: list[dict]) -> list[str]:
    """Every developer form whose unwanted appearance counts as an insertion."""
    return sorted({t for i in items for t in (*i["terms"], *i.get("forbid", ()))})


def false_insertions(vocab: list[str], ref: str, hyp: str) -> dict[str, int]:
    """Developer terms that appear in *hyp* more often than in *ref*.

    All-capitals acronyms are matched case-sensitively ("a long rest" is not
    ``REST``); everything else ignores case, so "Git home" still counts.
    """
    found = {}
    for term in vocab:
        ignore_case = not (term.isupper() and term.isalpha())
        extra = count_term(term, hyp, ignore_case) - count_term(term, ref, ignore_case)
        if extra > 0:
            found[term] = extra
    return found


def has_phrase(phrase: str, text: str) -> bool:
    return f" {base.normalize(phrase)} " in f" {base.normalize(text)} "


def written_words(text: str) -> list[str]:
    """Words as typed: case and inner punctuation matter, trailing marks do not."""
    return [w for w in (t.strip("\"'()").rstrip(".,;:?!") for t in text.split()) if w]


def score_text(item: dict, hyp: str, vocab: list[str]) -> dict:
    ref = item["ref"]
    hits = nocase = total = 0
    missed = []
    for term in dict.fromkeys(item["terms"]):
        want = count_term(term, ref)
        got = min(want, count_term(term, hyp))
        total += want
        hits += got
        nocase += min(want, count_term(term, hyp, ignore_case=True))
        if got < want:
            missed.append(term)
    edits, words = base.word_edits(ref, hyp)
    r, h = written_words(ref), written_words(hyp)
    keep = item.get("keep")
    return {
        "term_hits": hits, "term_hits_nocase": nocase, "term_total": total, "missed": missed,
        "inserted": false_insertions(vocab, ref, hyp),
        "keep_lost": bool(keep) and not has_phrase(keep, hyp),
        "word_edits": edits, "ref_words": words,
        "written_edits": base._levenshtein(r, h), "written_words": len(r),
    }


def score_record(item: dict, raw: str, hyp: str, vocab: list[str]) -> dict:
    keep = item.get("keep")
    return {
        "id": item["id"], "split": item["split"], "kind": item["kind"],
        "category": item["category"], "say": item["say"], "ref": item["ref"],
        "raw": raw, "hyp": hyp,
        "raw_score": score_text(item, raw, vocab),
        "score": score_text(item, hyp, vocab),
        # The ASR heard the ordinary phrase and the post-processor destroyed it.
        "damaged_by_post": bool(keep) and has_phrase(keep, raw) and not has_phrase(keep, hyp),
    }


def _ratio(a: int, b: int) -> float | None:
    return a / b if b else None


def aggregate(records: list[dict], key: str = "score") -> dict:
    s = [r[key] for r in records]
    ordinary = [r for r in records if r["kind"] == "ordinary"]

    def total(name):
        return sum(x[name] for x in s)

    return {
        "n": len(records),
        "terms": total("term_total"),
        "term_recall": _ratio(total("term_hits"), total("term_total")),
        "term_recall_nocase": _ratio(total("term_hits_nocase"), total("term_total")),
        "false_insertions": sum(sum(x["inserted"].values()) for x in s),
        "ordinary": len(ordinary),
        "ordinary_rewritten": sum(1 for r in ordinary if r[key]["inserted"] or r[key]["keep_lost"]),
        "damaged_by_post": sum(1 for r in ordinary if r["damaged_by_post"]),
        "wer": _ratio(total("word_edits"), total("ref_words")),
        "written_wer": _ratio(total("written_edits"), total("written_words")),
    }


def summarize(records: list[dict]) -> dict:
    out = {}
    for split in SPLITS:
        rows = [r for r in records if r["split"] == split]
        if rows:
            out[split] = {"raw": aggregate(rows, "raw_score"), "final": aggregate(rows, "score")}
    return out


def _pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def print_report(records: list[dict], show_heldout: bool = False) -> None:
    print(f"\n{'split':<9}{'text':<7}{'n':>4}{'recall':>9}{'nocase':>9}{'false ins':>11}"
          f"{'ord. rewritten':>16}{'WER':>8}{'written':>9}")
    for split, pair in summarize(records).items():
        for label in ("raw", "final"):
            a = pair[label]
            print(f"{split:<9}{label:<7}{a['n']:>4}{_pct(a['term_recall']):>9}"
                  f"{_pct(a['term_recall_nocase']):>9}{a['false_insertions']:>11}"
                  f"{a['ordinary_rewritten']:>10}/{a['ordinary']:<5}{_pct(a['wer']):>8}"
                  f"{_pct(a['written_wer']):>9}")
        print(f"{split:<9}ordinary phrases heard by ASR, lost in post-processing: "
              f"{pair['final']['damaged_by_post']}")

    print("\nterm recall by category (final):")
    for cat in sorted({r["category"] for r in records if r["kind"] == "term"}):
        cells = []
        for split in SPLITS:
            rows = [r for r in records if r["category"] == cat and r["split"] == split]
            if rows:
                cells.append(f"{split} {_pct(aggregate(rows)['term_recall']):>7}")
        print(f"  {cat:<12}{'   '.join(cells)}")

    # Held-out failures stay hidden so that tuning cannot be fitted to them.
    visible = SPLITS if show_heldout else ("tune",)
    bad = [r for r in records if r["split"] in visible
           and (r["score"]["missed"] or r["score"]["inserted"] or r["score"]["keep_lost"])]
    print(f"\nfailures ({', '.join(visible)}): {len(bad)}")
    for r in bad:
        s = r["score"]
        why = []
        if s["missed"]:
            why.append("missed " + ", ".join(s["missed"]))
        if s["inserted"]:
            why.append("inserted " + ", ".join(s["inserted"]))
        if s["keep_lost"]:
            why.append("phrase lost")
        print(f"  {r['id']}: {'; '.join(why)}\n    raw   {r['raw']}\n    final {r['hyp']}")


# ---------------------------------------------------------------------------
# Comparing two runs
# ---------------------------------------------------------------------------
def _quality(record: dict) -> tuple[int, int, int]:
    """Bigger is better: terms right, then nothing invented, then fewer edits."""
    s = record["score"]
    harm = sum(s["inserted"].values()) + int(s["keep_lost"])
    return (s["term_hits"] - harm, -harm, -s["written_edits"])


def compare(old: list[dict], new: list[dict]) -> dict:
    before = {r["id"]: r for r in old}
    result = {"better": [], "worse": []}
    for r in new:
        o = before.get(r["id"])
        if o is None or o["ref"] != r["ref"]:
            continue
        a, b = _quality(o), _quality(r)
        if a != b:
            result["better" if b > a else "worse"].append((o, r))
    return result


def print_comparison(old: dict, new: dict, show_heldout: bool = False) -> None:
    # A line that was edited between the runs is not the same test any more.
    shared = ({(r["id"], r["ref"]) for r in old["results"]}
              & {(r["id"], r["ref"]) for r in new["results"]})
    a = [r for r in old["results"] if (r["id"], r["ref"]) in shared]
    b = [r for r in new["results"] if (r["id"], r["ref"]) in shared]
    print(f"comparing {len(shared)} shared items: "
          f"{old['meta'].get('mode')} -> {new['meta'].get('mode')}")
    before, after = summarize(a), summarize(b)
    changes = compare(a, b)
    for split in after:
        if split not in before:
            continue
        x, y = before[split]["final"], after[split]["final"]
        print(f"\n{split}: recall {_pct(x['term_recall'])} -> {_pct(y['term_recall'])}, "
              f"false insertions {x['false_insertions']} -> {y['false_insertions']}, "
              f"ordinary rewritten {x['ordinary_rewritten']} -> {y['ordinary_rewritten']}, "
              f"WER {_pct(x['wer'])} -> {_pct(y['wer'])}, "
              f"written {_pct(x['written_wer'])} -> {_pct(y['written_wer'])}")
        for verdict, pairs in changes.items():
            rows = [(o, r) for o, r in pairs if r["split"] == split]
            print(f"  {verdict}: {len(rows)}")
            if split == "tune" or show_heldout:
                for o, r in rows:
                    print(f"    {r['id']}\n      was {o['hyp']}\n      now {r['hyp']}")


# ---------------------------------------------------------------------------
# Producing transcripts
# ---------------------------------------------------------------------------
def configure_post_processor(number_mode: str, extra: list[str], personal: bool) -> None:
    """Pin the post-processor. Never reads config.yaml.

    By default only the shipped dictionary is loaded, so results do not depend
    on the personal one; ``--personal-dictionary`` loads the app's usual layers.
    """
    import post_processor as pp

    pp.set_number_digits_mode(number_mode)
    if personal:
        pp.load_merged_dictionaries()
    else:
        pp.load_custom_dictionary_from_file(DICTIONARY)
        pp._DICT_TRACKED_PATHS_MTIMES.clear()  # no hot reload of other layers
    for path in extra:
        if not os.path.isfile(path):
            raise SystemExit(f"no such dictionary: {path}")
        pp.load_custom_dictionary_from_file(path, merge=True)
        pp._DICT_TRACKED_PATHS_MTIMES.clear()


def replay(chunks: list[dict], lone_clear_reply: bool = False) -> str:
    """Post-process saved raw chunks the way the micro-batcher does live."""
    import micro_batcher as mb

    batcher = mb.StreamingMicroBatcher()
    for i, c in enumerate(chunks):
        text = mb.clean_hallucinations(
            c["text"].strip(), skip_slm=True, is_intermediate=not c["tail"],
            clear_speech=c["tail"] and lone_clear_reply)
        if not c["tail"] and c["forced"] and text:
            text = text.rstrip(". \t\r\n")
        batcher.transcribed_chunks.append((i, text, c["overlap"], c["forced"]))
    batcher.lone_clear_reply = lone_clear_reply
    return batcher.finish_and_get_text(skip_slm=True)


def join_raw(chunks: list[dict]) -> str:
    import micro_batcher as mb

    text = ""
    for c in chunks:
        text = mb.deduplicate_text_overlap(text, c["text"].strip(), has_speech_overlap=c["overlap"])
    return text


def transcribe(audio, blocks_ms: int = 100) -> tuple[list[dict], str, bool]:
    """Run the live pipeline; return (raw chunks, final text, lone-reply flag)."""
    import micro_batcher as mb

    batcher = mb.StreamingMicroBatcher(sample_rate=base.TARGET_SR)
    batcher.history_enabled = True  # makes the batcher keep the raw ASR text
    batcher.start()
    block = int(blocks_ms / 1000 * base.TARGET_SR)
    for i in range(0, len(audio), block):
        batcher.feed_audio(audio[i:i + block])
    final = batcher.finish_and_get_text(skip_slm=True)
    meta = {c[0]: (c[2], c[3]) for c in batcher.transcribed_chunks}
    last = max(meta, default=0)
    chunks = [
        {"text": c["text"], "overlap": meta[c["index"]][0], "forced": meta[c["index"]][1],
         "tail": c["index"] == last}
        for c in sorted(batcher.asr_chunks, key=lambda c: c["index"])
    ]
    return chunks, final, batcher.lone_clear_reply


def run_text(items, vocab):
    records = []
    for item in items:
        chunks = [{"text": item["say"], "overlap": False, "forced": False, "tail": True}]
        rec = score_record(item, item["say"], replay(chunks), vocab)
        rec.update(chunks=chunks, lone_clear_reply=False)
        records.append(rec)
    return records


def run_rescore(items, vocab, saved: dict):
    by_id = {r["id"]: r for r in saved["results"]}
    records = []
    for item in items:
        old = by_id.get(item["id"])
        if old is None:
            continue
        if old["say"] != item["say"]:
            print(f"NOTE: {item['id']} was edited since that run; skipped (record it again)",
                  file=sys.stderr)
            continue
        rec = score_record(item, old["raw"], replay(old["chunks"], old["lone_clear_reply"]), vocab)
        rec.update(chunks=old["chunks"], lone_clear_reply=old["lone_clear_reply"])
        records.append(rec)
    return records


def run_audio(items, vocab, audio_dir: str, backend: str, verbose: bool):
    present = [(i, os.path.join(audio_dir, i["id"] + ".wav")) for i in items]
    present = [(i, p) for i, p in present if os.path.isfile(p)]
    if not present:
        raise SystemExit(f"no recordings in {audio_dir}; run eval/devvocab/record.py first")
    if len(present) < len(items):
        print(f"NOTE: {len(items) - len(present)} of {len(items)} lines have no recording; skipped",
              file=sys.stderr)
    import transcribe2

    name = transcribe2.set_backend(backend or None)
    records = []
    with open(os.devnull, "w") as devnull:
        quiet = contextlib.nullcontext() if verbose else contextlib.redirect_stdout(devnull)
        with quiet:
            transcribe2.get_model(device="cpu")
            for n, (item, path) in enumerate(present, 1):
                chunks, final, lone = transcribe(base.load_audio(path))
                rec = score_record(item, join_raw(chunks), final, vocab)
                rec.update(chunks=chunks, lone_clear_reply=lone)
                records.append(rec)
                print(f"  {n}/{len(present)} {item['id']}", file=sys.stderr, flush=True)
    return records, name


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--text", action="store_true", help="perfect-ASR post-processor check (no model)")
    mode.add_argument("--rescore", metavar="JSON", help="re-post-process a saved run (no model)")
    mode.add_argument("--compare", nargs=2, metavar=("OLD", "NEW"), help="diff two result files")
    ap.add_argument("--audio-dir", default=os.path.join(HERE, "recordings"))
    ap.add_argument("--split", choices=SPLITS, help="only this split")
    ap.add_argument("--dictionary", action="append", default=[], metavar="YAML",
                    help="candidate vocabulary layered over the shipped dictionary (repeatable)")
    ap.add_argument("--personal-dictionary", action="store_true",
                    help="also load your own dictionary layers, as the app does")
    ap.add_argument("--number-mode", default="auto", choices=("auto", "words", "digits"))
    ap.add_argument("--backend", default="", help="ASR backend (default: the shipped one)")
    ap.add_argument("--json", dest="json_out", help="save results (needed for --rescore/--compare)")
    ap.add_argument("--show-heldout", action="store_true", help="list held-out failures too")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    if args.compare:
        loaded = []
        for path in args.compare:
            with open(path, encoding="utf-8") as f:
                loaded.append(json.load(f))
        print_comparison(*loaded, show_heldout=args.show_heldout)
        return 0

    manifest = load_manifest()
    vocab = vocabulary(manifest)  # from the whole manifest, whatever the split
    items = [i for i in manifest if not args.split or i["split"] == args.split]
    configure_post_processor(args.number_mode, args.dictionary, args.personal_dictionary)

    backend = None
    if args.text:
        kind, records = "text", run_text(items, vocab)
        print("TEXT MODE: perfect-ASR transcripts. This says nothing about recognition.")
    elif args.rescore:
        with open(args.rescore, encoding="utf-8") as f:
            saved = json.load(f)
        kind, records = "rescore", run_rescore(items, vocab, saved)
        backend = saved["meta"].get("backend")
    else:
        kind = "audio"
        records, backend = run_audio(items, vocab, args.audio_dir, args.backend, args.verbose)

    print_report(records, show_heldout=args.show_heldout)
    if args.json_out:
        rev, dirty = base._git_revision()
        meta = {
            "mode": kind, "backend": backend, "n": len(records), "git_rev": rev, "git_dirty": dirty,
            "number_mode": args.number_mode, "personal_dictionary": args.personal_dictionary,
            "extra_dictionaries": [os.path.basename(p) for p in args.dictionary],
            "int8_dynamic": os.environ.get("VT_INT8_DYNAMIC", "0"),
        }
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({"meta": meta, "summary": summarize(records), "results": records}, f, indent=2)
        print(f"wrote {args.json_out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
