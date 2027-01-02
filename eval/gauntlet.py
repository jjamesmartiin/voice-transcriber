#!/usr/bin/env python3
"""A/B gate for final-pass changes: baseline against candidate on fresh cases.

Every round draws a new random seed, so no two rounds test the same audio:

* spliced: labelled eval clips joined into new long recordings, with random
  pauses, gain and noise (ground truth, so WER);
* silence: labelled silence clips (must stay empty);
* history: your own saved dictations never used by an earlier round (no ground
  truth, so the candidate is compared with the baseline).

A fifth of history is sealed. It is only drawn with ``--sealed``, to confirm a
candidate that already passed, and must not be used while tuning.

Audio and transcripts stay on this machine, under ``<data dir>/gauntlet``.

  nix develop --command python eval/gauntlet.py                      # A/A: noise floor
  nix develop --command python eval/gauntlet.py --cand VT_CPU_THREADS=12
  nix develop --command python eval/gauntlet.py --cand-src /path/to/other/src
  nix develop --command python eval/gauntlet.py --cand VT_FINAL_ROLL=10 --realtime
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(EVAL_DIR)
SR = 16000
REPLY = "@@GAUNTLET "


# -- worker: one process per variant, so load-time settings and code can differ

def worker(src: str, realtime: bool = False) -> None:
    sys.path.insert(0, src)
    import t2
    work = tempfile.mkdtemp()
    if os.path.exists(t2.CONFIG_FILE):  # never let a run write the live config
        copy = os.path.join(work, "config")
        shutil.copy(t2.CONFIG_FILE, copy)
        t2.CONFIG_FILE = copy
    t2.load_audio_config()
    import numpy as np
    import transcribe2
    from micro_batcher import StreamingMicroBatcher

    transcribe2.transcribe_audio(audio_data=np.random.default_rng(0).normal(0, 0.05, SR * 3).astype("float32"),
                                 sample_rate=SR)
    for line in sys.stdin:
        audio = np.load(line.strip())
        batcher = StreamingMicroBatcher(sample_rate=SR)
        batcher.final_pass = os.environ.get("VT_GAUNTLET_FINAL", "1") == "1"
        batcher.start()
        for i in range(0, len(audio), 1024):
            batcher.feed_audio(audio[i:i + 1024])
            if realtime:
                time.sleep(1024 / SR)
        # Audio arrives faster than speech here, so let the chunk queue drain
        # before timing what the user would wait for after release.
        # --realtime skips this: whatever is still running is part of the wait.
        while not realtime and (
                len(batcher.transcribed_chunks) + len(batcher.failed_chunks) < batcher.next_chunk_idx
                or getattr(batcher, "pending_segments", 0)):
            time.sleep(0.02)
        start = time.perf_counter()
        text = batcher.finish_and_get_text(skip_slm=False)
        print(REPLY + json.dumps({"text": text, "wait": time.perf_counter() - start}), flush=True)


class Variant:
    def __init__(self, src, env, realtime):
        self.proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--worker", src, str(int(realtime))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, env={**os.environ, **env})

    def run(self, path):
        self.proc.stdin.write(path + "\n")
        self.proc.stdin.flush()
        for line in self.proc.stdout:
            if line.startswith(REPLY):
                return json.loads(line[len(REPLY):])
        raise RuntimeError("worker exited; run it by hand with --worker to see why")


# -- cases

def sealed(clip_id: str) -> bool:
    return int(hashlib.sha256(clip_id.encode()).hexdigest(), 16) % 5 == 0


def build_cases(args, rng, used, work):
    import numpy as np
    import soundfile as sf

    def load(path):
        audio, rate = sf.read(path, dtype="float32")
        if rate != SR or audio.ndim != 1:
            raise ValueError(f"expected 16 kHz mono: {path}")
        return audio

    with open(os.path.join(EVAL_DIR, "manifest.jsonl")) as fh:
        rows = [json.loads(line) for line in fh]
    speech = [r for r in rows if r["slice"] not in ("silence", "long")]
    quiet = [r for r in rows if r["slice"] == "silence"]
    noise = np.random.default_rng(rng.randrange(2**32))
    cases = []

    def add(kind, clip_id, audio, ref=None):
        path = os.path.join(work, f"{len(cases)}.npy")
        np.save(path, audio.astype("float32"))
        cases.append({"kind": kind, "id": clip_id, "path": path, "ref": ref, "seconds": len(audio) / SR})

    for n in range(args.spliced):
        picks = rng.sample(speech, rng.randint(2, 8))
        parts = []
        for row in picks:
            parts += [load(os.path.join(EVAL_DIR, row["path"])),
                      np.zeros(int(rng.uniform(0.15, 1.5) * SR), "float32")]
        audio = np.concatenate(parts) * rng.uniform(0.4, 1.0)
        power = float(np.mean(audio**2)) / 10 ** (rng.uniform(18, 35) / 10)
        audio = audio + noise.normal(0, power**0.5, len(audio))
        add("spliced", f"splice-{n}", np.clip(audio, -1, 1), " ".join(r["ref"] for r in picks))
    for row in rng.sample(quiet, min(args.silence, len(quiet))):
        add("silence", row["id"], load(os.path.join(EVAL_DIR, row["path"])), "")

    root = os.path.expanduser(args.history_dir)
    pool = sorted(d for d in (os.listdir(root) if os.path.isdir(root) else [])
                  if d not in used and sealed(d) == args.sealed)
    rng.shuffle(pool)
    taken = 0
    for clip_id in pool:
        if taken >= args.history:
            break
        try:
            with open(os.path.join(root, clip_id, "record.json")) as fh:
                if not 5 <= json.load(fh)["duration_seconds"] <= 120:
                    continue
            add("history", clip_id, load(os.path.join(root, clip_id, "audio.flac")))
            taken += 1
        except (OSError, ValueError, KeyError):
            continue
    return cases


# -- verdict

def sentence_ends(text):
    words = text.split()
    return ([re.sub(r"\W", "", w).lower() for w in words],
            [w.rstrip("\"')").endswith((".", "?", "!")) for w in words])


def boundary_changes(base, cand):
    """Sentence ends gained or lost between words both transcripts share."""
    (bw, be), (cw, ce) = sentence_ends(base), sentence_ends(cand)
    matches = difflib.SequenceMatcher(None, bw, cw, autojunk=False).get_matching_blocks()
    changed = sum(be[m.a + i] != ce[m.b + i] for m in matches for i in range(m.size))
    return changed, sum(m.size for m in matches)


def judge(cases, args):
    sys.path.insert(0, os.path.join(REPO, "src"))
    sys.path.insert(0, EVAL_DIR)
    import score

    fails = []
    labelled = [c for c in cases if c["kind"] == "spliced"]
    pairs = []
    for c in labelled:
        base_edits, words = score.word_edits(c["ref"], c["base"]["text"])
        cand_edits, _ = score.word_edits(c["ref"], c["cand"]["text"])
        pairs.append((base_edits, cand_edits, words))
    total = sum(p[2] for p in pairs) or 1
    base_wer = sum(p[0] for p in pairs) / total
    cand_wer = sum(p[1] for p in pairs) / total
    boot = random.Random(1)
    deltas = sorted(
        sum(c - b for b, c, _ in s) / (sum(w for *_, w in s) or 1)
        for s in (boot.choices(pairs, k=len(pairs)) for _ in range(2000) if pairs))
    upper = deltas[int(len(deltas) * 0.95)] if deltas else 0.0
    if upper > args.wer_margin:
        fails.append(f"WER could be worse by {upper:.2%} (limit {args.wer_margin:.2%})")

    for c in cases:
        if c["kind"] == "silence" and c["cand"]["text"] and not c["base"]["text"]:
            fails.append(f"new text on silence: {c['id']}")

    history = [c for c in cases if c["kind"] == "history"]
    edits = words = 0
    for c in history:
        e, w = score.word_edits(c["base"]["text"], c["cand"]["text"])
        edits, words = edits + e, words + w
        digits = [re.findall(r"\d+", c[v]["text"]) for v in ("base", "cand")]
        if digits[0] != digits[1]:
            fails.append(f"numbers changed: {c['id']}")
    pairs_changed = [boundary_changes(c["base"]["text"], c["cand"]["text"])
                     for c in cases if c["kind"] != "silence"]
    boundaries = sum(p[0] for p in pairs_changed) / (sum(p[1] for p in pairs_changed) or 1)
    if boundaries > args.boundary_max:
        fails.append(f"sentence ends changed at {boundaries:.2%} of words (limit {args.boundary_max:.2%})")
    drift = edits / (words or 1)
    if drift > args.drift_max:
        fails.append(f"real dictations differ in {drift:.2%} of words (limit {args.drift_max:.2%})")

    def median(variant, longer_than=0):
        waits = sorted(c[variant]["wait"] for c in cases
                       if c["kind"] != "silence" and c["seconds"] > longer_than)
        return waits[len(waits) // 2] if waits else 0.0

    base_wait, cand_wait = median("base"), median("cand")
    gain = 1 - cand_wait / base_wait if base_wait else 0.0
    verdict = "FAIL" if fails else "PASS" if gain >= args.min_gain else "NO GAIN"
    return {"verdict": verdict, "fails": fails, "base_wer": base_wer, "cand_wer": cand_wer,
            "wer_delta_upper": upper, "history_drift": drift, "base_wait": base_wait,
            "cand_wait": cand_wait, "gain": gain, "boundary_changes": boundaries,
            "long_base_wait": median("base", 30), "long_cand_wait": median("cand", 30),
            "identical": sum(c["base"]["text"] == c["cand"]["text"] for c in cases), "cases": len(cases),
            "counts": {k: sum(c["kind"] == k for c in cases) for k in ("spliced", "silence", "history")}}


def main():
    import numpy as np
    if sys.argv[1:2] == ["--worker"]:
        return worker(sys.argv[2], sys.argv[3:] == ["1"])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = os.path.join(REPO, "src")
    ap.add_argument("--base-src", default=src)
    ap.add_argument("--cand-src", default=src)
    ap.add_argument("--base", action="append", default=[], metavar="K=V")
    ap.add_argument("--cand", action="append", default=[], metavar="K=V")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--spliced", type=int, default=25)
    ap.add_argument("--silence", type=int, default=4)
    ap.add_argument("--history", type=int, default=25)
    ap.add_argument("--sealed", action="store_true")
    ap.add_argument("--placebo", action="store_true",
                    help="control round: the candidate hears the audio 3%% quieter")
    ap.add_argument("--realtime", action="store_true", help="feed audio at speaking speed, as the app does")
    ap.add_argument("--boundary-max", type=float, default=0.005)
    ap.add_argument("--wer-margin", type=float, default=0.005)
    ap.add_argument("--drift-max", type=float, default=0.01)
    ap.add_argument("--min-gain", type=float, default=0.10)
    ap.add_argument("--history-dir", default="~/.local/share/vt/dictation-history")
    ap.add_argument("--out", default="~/.local/share/vt/gauntlet")
    args = ap.parse_args()

    out = os.path.expanduser(args.out)
    os.makedirs(out, mode=0o700, exist_ok=True)
    ledger = os.path.join(out, "ledger.jsonl")
    used = set()
    if os.path.exists(ledger):
        with open(ledger) as fh:
            for line in fh:
                used.update(json.loads(line)["history_ids"])
    seed = args.seed if args.seed is not None else random.SystemRandom().randrange(10**6)

    with tempfile.TemporaryDirectory(dir=out) as work:
        cases = build_cases(args, random.Random(seed), used, work)
        envs = [dict(kv.split("=", 1) for kv in pairs) for pairs in (args.base, args.cand)]
        variants = {"base": Variant(args.base_src, envs[0], args.realtime),
                    "cand": Variant(args.cand_src, envs[1], args.realtime)}
        for i, case in enumerate(cases):
            # Alternate which goes first so heat and background load hit both.
            for name in ("base", "cand") if i % 2 == 0 else ("cand", "base"):
                path = case["path"]
                if name == "cand" and args.placebo:
                    path = os.path.join(work, "placebo.npy")
                    np.save(path, np.load(case["path"]) * 0.97)
                case[name] = variants[name].run(path)
            print(f"{i + 1}/{len(cases)} {case['kind']} {case['seconds']:.0f}s "
                  f"{case['base']['wait']:.2f}s -> {case['cand']['wait']:.2f}s", flush=True)
        for v in variants.values():
            v.proc.stdin.close()
        result = judge(cases, args)

    stamp = time.strftime("%Y%m%dT%H%M%S")
    meta = {"stamp": stamp, "seed": seed, "sealed": args.sealed, "placebo": args.placebo, "base": args.base, "cand": args.cand,
            "base_src": args.base_src, "cand_src": args.cand_src}
    with open(ledger, "a") as fh:
        fh.write(json.dumps({**meta, **result,
                             "history_ids": [c["id"] for c in cases if c["kind"] == "history"]}) + "\n")
    report = os.path.join(out, f"{stamp}-{seed}.json")
    with open(report, "w") as fh:
        json.dump({**meta, **result, "case_results": [{k: v for k, v in c.items() if k != "path"} for c in cases]},
                  fh, indent=1)
    print(json.dumps(result, indent=1))
    print(f"report: {report}")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
