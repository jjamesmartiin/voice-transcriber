#!/usr/bin/env python3
"""Try whole dictation setups on the same long recordings.

Labelled clips are joined to about 5, 15, 30 and 45 s with random pauses, gain
and background sound. The labelled clips are split in two halves by id: tune on
``--half tune``, report on ``--half report``, and use a new seed each round.

  python eval/setups.py run --seed 1 --half tune --shard 0/2 --out a.json
  python eval/setups.py report a.json b.json

Background sound is real microphone noise when the dictation history has
recordings that heard no words, and white noise otherwise. Seconds are compute
time left after release, not a measured wait: see --realtime in gauntlet.py.
Results and limits: docs/comparison.md.
"""
import argparse
import difflib
import hashlib
import json
import os
import random
import re
import sys
import time
from pathlib import Path

import numpy as np

EVAL = Path(__file__).resolve().parent
sys.path[:0] = [str(EVAL), str(EVAL.parent / "src")]
import score  # noqa: E402

RATE = 16000
TARGETS = (5, 15, 30, 45)
WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")


def half(clip_id):
    return "tune" if int(hashlib.sha256(f"half:{clip_id}".encode()).hexdigest(), 16) % 2 else "report"


def lost_run(ref, hyp):
    """Most reference words in a row with nothing in their place."""
    a, b = (score.normalize(t).split() for t in (ref, hyp))
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return max([(i2 - i1) - (j2 - j1) for tag, i1, i2, j1, j2 in ops if tag != "equal"] or [0])


def mic_noise():
    root = Path.home() / ".local/share/vt/dictation-history"
    found = []
    import soundfile as sf
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        try:
            record = json.load(open(d / "record.json"))
            if record.get("outcome") == "empty" and d.name >= "20261225":
                a = sf.read(d / "audio.flac", dtype="float32")[0][4000:-1600]
                if len(a) > 8000 and np.sqrt(((a - a.mean()) ** 2).mean()) < 0.012:
                    found.append(a)
        except (OSError, ValueError, RuntimeError):
            continue
    return found


def build_cases(seed, which, per_target, silent, targets=TARGETS):
    rng = random.Random(seed)
    rows = [json.loads(line) for line in open(EVAL / "manifest.jsonl") if line.strip()]
    speech = [r for r in rows if r["slice"] not in ("silence", "long") and half(r["id"]) == which]
    noise = mic_noise()
    white = np.random.default_rng(seed)

    def bed(n):
        if not noise:
            return white.normal(0, 0.002, n).astype("float32")
        parts = []
        while sum(map(len, parts)) < n:
            parts.append(rng.choice(noise))
        # One mic offset per recording: a jump at every join is a click no mic makes.
        offset = float(rng.choice(parts).mean())
        return np.concatenate([a - a.mean() for a in parts])[:n] + offset

    cases = []
    for target in targets:
        for k in range(per_target):
            picks, parts, pool = [], [], rng.sample(speech, len(speech))
            while sum(map(len, parts)) < (target - 2) * RATE:
                row = pool.pop()
                picks.append(row)
                parts += [score.load_audio(str(EVAL / row["path"])),
                          np.zeros(int(rng.uniform(0.15, 1.5) * RATE), "float32")]
            audio = np.concatenate(parts) * rng.uniform(0.4, 1.0)
            cases.append({"id": f"{seed}-{target}-{k}", "target": target, "ref": " ".join(r["ref"] for r in picks),
                          "audio": np.clip(audio + bed(len(audio)), -1, 1).astype("float32")})
    for k in range(silent):
        cases.append({"id": f"{seed}-silent-{k}", "target": 0, "ref": "",
                      "audio": bed(int(rng.uniform(4, 25) * RATE)).astype("float32")})
    return cases


class Probe:
    """How sure Cohere was of a text it just wrote: one more decoder pass over it."""

    def __init__(self, backend):
        self.model, self.processor = backend.get_model(device="cpu")
        prompt = self.processor(audio=[np.zeros(RATE, "float32")], text=[self.model.build_prompt("en")],
                                sampling_rate=RATE, return_tensors="pt")
        self.prompt = prompt["input_ids"][0].tolist()
        self.seen = []
        self.model.encoder.register_forward_hook(self.remember, with_kwargs=True)

    def remember(self, _module, args, kwargs, out):
        length = kwargs["length"] if "length" in kwargs else args[1]
        self.seen.append((out[0], length))

    def sureness(self, text):
        import torch
        from transformers.modeling_outputs import BaseModelOutput
        seen, self.seen = self.seen, []
        if not text or len(seen) != 1 or len(seen[0][0]) != 1:  # over 35 s is heard in pieces
            return None
        tokenizer = self.processor.tokenizer
        said = tokenizer.encode(text, add_special_tokens=False) + [tokenizer.eos_token_id]
        ids = self.prompt + said
        with torch.inference_mode():
            logits = self.model(input_ids=torch.tensor([ids]), positions=torch.arange(len(ids))[None],
                                encoder_outputs=BaseModelOutput(last_hidden_state=seen[0][0]),
                                length=seen[0][1], use_cache=False).logits[0]
        logs = logits[len(self.prompt) - 1:-1].float().log_softmax(-1)
        logs = logs[torch.arange(len(said)), torch.tensor(said)]
        return [round(float(logs.mean()), 4), round(float(logs.min()), 4), len(text.split())]


class Ears:
    """The recognizers, remembering what they heard and how long it took."""

    def __init__(self, sureness=False):
        import transcribe2
        from voice_transcriber import transcribe_cohere, transcribe_parakeet
        transcribe2.set_backend("cohere")
        self.engines = {"cohere": transcribe_cohere.transcribe_audio,
                        "parakeet": transcribe_parakeet.transcribe_audio,
                        "beam4": lambda **k: self.tweaked(transcribe_cohere, k, beams=4),
                        "fp32 head": lambda **k: self.tweaked(transcribe_cohere, k, full_head=True)}
        self.unified = None
        self.probe = Probe(transcribe_cohere) if sureness else None
        self.memory = {}
        self.log = []  # seconds of every request, remembered ones included
        self.sureness = {}
        transcribe2.transcribe_audio = lambda audio_data=None, sample_rate=RATE, **_: self(audio_data)[0]

    def __call__(self, audio, engine="cohere"):
        audio = np.asarray(audio, "float32")
        key = engine, hashlib.sha1(audio.tobytes()).digest()
        if key not in self.memory:
            begin = time.perf_counter()
            if engine == "unified":
                text = self.unified_text(audio)
            else:
                text = self.engines[engine](audio_data=audio, sample_rate=RATE)
            self.memory[key] = (text or "").strip(), time.perf_counter() - begin
            if engine == "cohere" and self.probe:
                self.sureness[key] = self.probe.sureness(self.memory[key][0])
        self.log.append(self.memory[key][1])
        return self.memory[key]

    @staticmethod
    def tweaked(backend, call, beams=1, full_head=False):
        """Cohere with beam search, or with its output scores at full precision."""
        import torch
        model, _ = backend.get_model(device="cpu")
        generate, head = model.generate, model.log_softmax
        plain = head.forward
        layer = head.mlp.layer0
        if full_head:
            weight, bias = layer.weight.float(), layer.bias.float()
            head.forward = lambda h: torch.nn.functional.linear(h.float(), weight, bias).log_softmax(-1)
        if beams > 1:
            model.generate = lambda **k: generate(**{**k, "num_beams": beams})
        try:
            return backend.transcribe_audio(**call)
        finally:
            head.forward = plain
            if beams > 1:
                del model.generate

    def sure(self, audio):
        """[mean, lowest, words] log-probability of what Cohere wrote, or None."""
        self(audio)
        return self.sureness.get(("cohere", hashlib.sha1(np.asarray(audio, "float32").tobytes()).digest()))

    def unified_text(self, audio):
        """Parakeet Unified EN, from the folder in $VT_UNIFIED_MODEL."""
        from micro_batcher import has_speech_activity
        if not has_speech_activity(audio):
            return ""
        if self.unified is None:
            import sherpa_onnx
            d = os.environ["VT_UNIFIED_MODEL"]
            self.unified = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=f"{d}/encoder.int8.onnx", decoder=f"{d}/decoder.int8.onnx",
                joiner=f"{d}/joiner.int8.onnx", tokens=f"{d}/tokens.txt", model_type="nemo_transducer",
                num_threads=int(os.environ.get("VT_PARAKEET_THREADS", 8)))
        stream = self.unified.create_stream()
        stream.accept_waveform(RATE, audio)
        self.unified.decode_stream(stream)
        return stream.result.text


def live_pieces(ears, audio):
    """Text and sureness of each live chunk, and the audio level under it."""
    from micro_batcher import StreamingMicroBatcher
    batcher = StreamingMicroBatcher(sample_rate=RATE)
    sent = []
    batcher.chunk_queue.put = lambda item: sent.append(item)
    batcher.start()
    for i in range(0, len(audio), 1024):
        batcher.feed_audio(audio[i:i + 1024])
    if batcher.audio_buffer:
        batcher._dispatch_current_chunk(keep_overlap=False, is_tail=True)
    batcher.running = False
    return [{"text": ears(c[1])[0], "sure": ears.sure(c[1]), "seconds": len(c[1]) / RATE} for c in sent if c]


def live(ears, audio, low=4.5, high=7.0):
    """Chunks as the app cuts them. Returns raw text, and the last chunk's seconds."""
    from micro_batcher import StreamingMicroBatcher
    batcher = StreamingMicroBatcher(sample_rate=RATE, min_chunk_sec=low, max_chunk_sec=high)
    sent = []
    put = batcher.chunk_queue.put
    batcher.chunk_queue.put = lambda item: (sent.append(item), put(item))[1]
    batcher.start()
    for i in range(0, len(audio), 1024):
        batcher.feed_audio(audio[i:i + 1024])
    batcher.finish_and_get_text(skip_slm=True)
    last = [c for c in sent if c and not isinstance(c[0], str)][-1:]
    return batcher.last_raw_text, sum(ears(c[1])[1] for c in last if c[2]), batcher.next_chunk_idx


def app(ears, audio, engine="cohere", **settings):
    """The app's own batcher with ``settings``. Returns its text, and the seconds
    of the last live chunk and the work left for release. ``engine`` hears the
    final pass only."""
    from micro_batcher import StreamingMicroBatcher
    batcher = StreamingMicroBatcher(sample_rate=RATE)
    for name, value in {"final_pass": True, **settings}.items():
        if not hasattr(batcher, name):
            raise AttributeError(name)
        setattr(batcher, name, value)
    sent, left = [], []
    put, final = batcher.chunk_queue.put, batcher._run_final_pass

    def timed_final():
        before = len(ears.log)
        text = final()
        left.extend(ears.log[before:])
        return text

    batcher.chunk_queue.put = lambda item: (sent.append(item), put(item))[1]
    batcher._run_final_pass = timed_final
    if engine != "cohere":
        batcher._hear_final = lambda piece: ears(piece, engine)[0]
    batcher.start()
    for i in range(0, len(audio), 1024):
        batcher.feed_audio(audio[i:i + 1024])
    text = batcher.finish_and_get_text(skip_slm=True)
    last = [c for c in sent if c and not isinstance(c[0], str)][-1:]
    return text, sum(ears(c[1])[1] for c in last if c[2]) + sum(left)


def patch(live_text, final, least=8):
    """Put runs of words the final pass skipped back in from the live text."""
    flat = re.sub(r"[\x1e\x1f]", " ", live_text)
    a, b = list(WORD.finditer(flat)), list(WORD.finditer(final))
    ops = difflib.SequenceMatcher(None, [m.group().lower() for m in a],
                                  [m.group().lower() for m in b], autojunk=False).get_opcodes()
    for tag, i1, i2, j1, j2 in reversed(ops):
        if tag == "equal" or (i2 - i1) - (j2 - j1) < least:
            continue
        end_a = a[i2].start() if i2 < len(a) else len(flat)
        start_b = b[j1].start() if j1 < len(b) else len(final)
        end_b = b[j2].start() if j2 < len(b) else len(final)
        final = f"{final[:start_b].rstrip()} {flat[a[i1].start():end_a].strip()} {final[end_b:]}".strip()
    return final


def differ(a, b):
    a, b = ([m.group().lower() for m in WORD.finditer(t)] for t in (a, b))
    return 1 - difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def highpass(audio, hz=80):
    from scipy.signal import butter, sosfiltfilt
    return sosfiltfilt(butter(2, hz, "highpass", fs=RATE, output="sos"), audio).astype("float32")


def setups(ears, audio, only=""):
    """Every setup's typed text and the compute seconds left after release."""
    from micro_batcher import clean_hallucinations, trim_trailing_silence
    from post_processor import capitalize_opening
    out = {}

    def add(name, make):
        if re.search(only, name) or name in ("live only", "final pass"):
            text, seconds = make()
            # The app's own text is finished already; cleaning it again would
            # hide a "Thank you." it types.
            if not name.startswith(("live only", "final pass", "rolling")) or "differs" in name:
                text = capitalize_opening(clean_hallucinations(text, skip_slm=True))
            out[name] = {"text": text,
                         "seconds": round(seconds, 3)}

    trimmed = trim_trailing_silence(audio, sample_rate=RATE)
    raw, tail, chunks = live(ears, audio)
    long = chunks > 1 and bool(raw.strip())  # else the app skips the final pass

    add("live only", lambda: app(ears, audio, final_pass=False, case_check=True))
    add("final pass", lambda: app(ears, audio))
    add("final pass, last chunk once", lambda: app(ears, audio, skip_tail=True))
    add("rolling 10 s, 4 s again, last chunk once",
        lambda: app(ears, audio, roll_sec=10.0, roll_context_sec=4.0, skip_tail=True))
    for low, high in ((9, 14), (15, 20)):
        add(f"longer live chunks {low}-{high} s", lambda w=(low, high): live(ears, audio, *w)[:2])
    for length, context in ((10, 0), (15, 0), (7, 7), (10, 4), (10, 8), (10, 12), (15, 4), (15, 8), (20, 5), (20, 10)):
        add(f"rolling {length} s, {context} s again",
            lambda w=(length, context): app(ears, audio, roll_sec=float(w[0]), roll_context_sec=float(w[1])))
    for engine in ("fp32 head", "beam4"):
        add(f"final pass, {engine}", lambda e=engine: app(ears, audio, e))
        add(f"rolling 10 s, 4 s again, {engine}",
            lambda e=engine: app(ears, audio, e, roll_sec=10.0, roll_context_sec=4.0))
    for engine in ("parakeet", "unified"):
        if engine == "unified" and not os.environ.get("VT_UNIFIED_MODEL"):
            continue
        add(f"{engine} alone", lambda e=engine: ears(trimmed, e))
        add(f"{engine} alone, high-pass", lambda e=engine: ears(highpass(trimmed), e))
        for limit in (0.05, 0.1, 0.2):
            def doubtful(e=engine, limit=limit):
                second, seconds = ears(trimmed, e)
                if not long or differ(raw, second) <= limit:
                    return raw, max(tail, seconds)
                whole, more = ears(trimmed)
                return patch(raw, whole) if whole else raw, max(tail, seconds) + more
            add(f"final pass if {engine} differs {limit}", doubtful)
    return out


def run(args):
    os.environ["VT_CPU_THREADS"] = os.environ["VT_PARAKEET_THREADS"] = str(args.threads)
    os.environ["OMP_NUM_THREADS"] = str(args.threads)
    import compare_tools
    compare_tools.use_shipped_dictionary()
    ears = Ears(args.sureness)
    ears(np.random.default_rng(0).normal(0, 0.05, RATE * 3))
    index, count = map(int, args.shard.split("/"))
    rows = []
    for case in build_cases(args.seed, args.half, args.cases, args.silent, args.targets)[index::count]:
        rows.append({k: v for k, v in case.items() if k != "audio"} | {"duration": len(case["audio"]) / RATE,
                                                                        "setups": setups(ears, case["audio"], args.only)})
        if args.sureness:
            rows[-1]["pieces"] = live_pieces(ears, case["audio"])
        ears.memory.clear()
        ears.sureness.clear()
        json.dump({"seed": args.seed, "half": args.half, "rows": rows}, open(args.out, "w"))


def report(args):
    rows = [r for path in args.files for r in json.load(open(path))["rows"]]
    speech = [r for r in rows if r["ref"]]
    targets = sorted({r["target"] for r in speech})
    print(f"{len(speech)} recordings, {len(rows) - len(speech)} without speech")
    print(f"{'setup':40s} WER%  by length {'/'.join(map(str, targets))}  lost7 bad20 silent | seconds left {'/'.join(map(str, targets))}")
    base = None
    for name in speech[0]["setups"]:
        scored = [(r, *score.word_edits(r["ref"], r["setups"][name]["text"])) for r in speech]
        base = base or {}
        base[name] = scored

        def wer(part):
            return 100 * sum(e for _, e, _ in part) / max(1, sum(w for *_, w in part))
        by = [[s for s in scored if s[0]["target"] == t] for t in targets]
        waits = [sorted(s[0]["setups"][name]["seconds"] for s in part) for part in by]
        line = f"{name:40s} {wer(scored):5.2f}  {' '.join(f'{wer(p):5.1f}' for p in by)}  "
        line += f"{sum(lost_run(r['ref'], r['setups'][name]['text']) >= 7 for r in speech):3d} {sum(e > 0.2 * w for _, e, w in scored):4d} "
        line += f"{sum(bool(r['setups'][name]['text'].strip()) for r in rows if not r['ref']):4d}    | "
        line += " ".join(f"{w[len(w) // 2]:5.2f}" for w in waits if w)
        ref = base.get(args.base)
        if ref and name != args.base:
            rng, n = random.Random(0), len(scored)
            gaps = []
            for _ in range(1000):
                pick = [rng.randrange(n) for _ in range(n)]
                gaps.append(wer([scored[i] for i in pick]) - wer([ref[i] for i in pick]))
            gaps.sort()
            line += f"  gap {gaps[50]:+.2f}..{gaps[-50]:+.2f}"
        print(line)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    one = sub.add_parser("run")
    one.add_argument("--seed", type=int, required=True)
    one.add_argument("--half", choices=("tune", "report"), default="tune")
    one.add_argument("--cases", type=int, default=8, help="recordings per length")
    one.add_argument("--targets", type=lambda v: tuple(map(int, v.split(","))), default=TARGETS,
                     help="lengths in seconds, such as 7,10,15")
    one.add_argument("--silent", type=int, default=6)
    one.add_argument("--only", default="", help="regular expression for the setups to run")
    one.add_argument("--sureness", action="store_true", help="also store how sure Cohere was of each live chunk")
    one.add_argument("--shard", default="0/1")
    one.add_argument("--threads", type=int, default=4)
    one.add_argument("--out", required=True)
    one.set_defaults(call=run)
    many = sub.add_parser("report")
    many.add_argument("files", nargs="+")
    many.add_argument("--base", default="final pass")
    many.set_defaults(call=report)
    args = ap.parse_args()
    args.call(args)


if __name__ == "__main__":
    main()
