#!/usr/bin/env python3
"""Compare this app with the engines other open-source dictation tools run.

Same clips (eval/manifest.jsonl), same machine, same scoring as eval/score.py.
Numbers and limits: docs/comparison.md.

  run     transcribe with one engine, write JSON
  report  print the tables from those JSON files

Engines:
  vt             this app: live chunking, Cohere, rule-based cleanup
  cohere         the Cohere model alone, one call per clip, no cleanup
  parakeet       Parakeet TDT 0.6B v3 int8 (sherpa-onnx), one call per clip; for
                 Parakeet Unified EN set VT_PARAKEET_MODELS and --name
  whisper:PATH   whisper.cpp with the ggml model at PATH (needs --whisper-server)

Modes:
  accuracy  every clip as fast as possible; shards may run side by side
  latency   eight clips, alone on the machine. The figure is the wait after
            speech ends, so "vt" is fed at speaking speed and the others, which
            start when the key is released, are timed on the whole clip.

The shipped dictionary is used, never the personal one.
"""
import argparse
import contextlib
import json
import os
import random
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

EVAL = Path(__file__).resolve().parent
sys.path[:0] = [str(EVAL), str(EVAL.parent / "src")]
import score  # noqa: E402

RATE = 16000
LATENCY_SECONDS = (3, 4, 5, 6, 8, 11, 16, 24)


def shard(entries, index, count):
    """Every count-th clip, so each shard gets the same mix of slices."""
    return entries[index::count]


def latency_clips(entries):
    """One speech clip nearest each target length."""
    chosen = []
    for seconds in LATENCY_SECONDS:
        pool = [e for e in entries if e["ref"] and e not in chosen]
        chosen.append(min(pool, key=lambda e: abs(e["duration_s"] - seconds)))
    return chosen


def strip_sound_tags(text):
    """Drop whisper's [BLANK_AUDIO] and (wind blowing) notes: nobody types them."""
    return " ".join(re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text).split())


def use_shipped_dictionary():
    import post_processor as pp
    pp._CUSTOM_DICT_INITIALIZED = True
    pp.load_shipped_dictionary(EVAL.parent / "config" / "dictionary.yaml")
    pp._DICT_TRACKED_PATHS_MTIMES = {}
    pp.set_number_digits_mode("auto")


def vt_engine(realtime):
    import transcribe2
    from micro_batcher import StreamingMicroBatcher
    transcribe2.set_backend("cohere")
    transcribe2.get_model(device="cpu")
    use_shipped_dictionary()

    def run(audio, _path):
        batcher = StreamingMicroBatcher(sample_rate=RATE)
        batcher.start()
        begin = time.perf_counter()
        for i in range(0, len(audio), RATE // 10):
            batcher.feed_audio(audio[i:i + RATE // 10])
            if realtime:
                due = begin + min(len(audio), i + RATE // 10) / RATE
                time.sleep(max(0.0, due - time.perf_counter()))
        released = time.perf_counter()
        text = batcher.finish_and_get_text(skip_slm=True)
        return text, time.perf_counter() - (released if realtime else begin)
    return run


def whole_clip_engine(name):
    import importlib
    backend = importlib.import_module(f"voice_transcriber.transcribe_{name}")
    backend.get_model(device="cpu")

    def run(audio, _path):
        begin = time.perf_counter()
        text = backend.transcribe_audio(audio_data=audio, sample_rate=RATE)
        return text, time.perf_counter() - begin
    return run


@contextlib.contextmanager
def whisper_engine(server, model, threads):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with tempfile.TemporaryDirectory() as work:
        proc = subprocess.Popen(
            [server, "-m", model, "-t", str(threads), "-l", "en", "-ng",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(300):
                if proc.poll() is not None:
                    raise RuntimeError("whisper-server exited early")
                try:
                    socket.create_connection(("127.0.0.1", port), 1).close()
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("whisper-server did not start")

            def run(audio, _path):
                import soundfile as sf
                wav = Path(work) / "clip.wav"
                sf.write(wav, audio, RATE, subtype="PCM_16")
                mark = uuid.uuid4().hex
                body = (f'--{mark}\r\nContent-Disposition: form-data; name="response_format"'
                        f'\r\n\r\njson\r\n--{mark}\r\nContent-Disposition: form-data; '
                        f'name="file"; filename="clip.wav"\r\nContent-Type: audio/wav\r\n\r\n'
                        ).encode() + wav.read_bytes() + f"\r\n--{mark}--\r\n".encode()
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/inference", body,
                    {"Content-Type": f"multipart/form-data; boundary={mark}"})
                begin = time.perf_counter()
                with urllib.request.urlopen(request, timeout=300) as reply:
                    text = json.load(reply)["text"]
                return strip_sound_tags(text), time.perf_counter() - begin
            yield run
        finally:
            proc.terminate()
            proc.wait(10)


def run(args):
    os.environ["VT_CPU_THREADS"] = os.environ["VT_PARAKEET_THREADS"] = str(args.threads)
    os.environ["OMP_NUM_THREADS"] = str(args.threads)
    entries = [json.loads(line) for line in open(EVAL / "manifest.jsonl") if line.strip()]
    realtime = args.mode == "latency"
    if realtime:
        entries = latency_clips(entries)
    else:
        index, count = map(int, args.shard.split("/"))
        entries = shard(entries, index, count)
    if args.engine.startswith("whisper:"):
        engine = whisper_engine(args.whisper_server, args.engine[8:], args.threads)
    elif args.engine == "vt":
        engine = contextlib.nullcontext(vt_engine(realtime))
    else:
        engine = contextlib.nullcontext(whole_clip_engine(args.engine))
    rows = []
    with engine as transcribe:
        transcribe(score.load_audio(str(EVAL / entries[0]["path"])), None)  # warm up
        for e in entries:
            audio = score.load_audio(str(EVAL / e["path"]))
            hyp, seconds = transcribe(audio, None)
            edits, words = score.word_edits(e["ref"], hyp)
            rows.append({"id": e["id"], "slice": e["slice"], "duration_s": e["duration_s"],
                         "hyp": hyp, "seconds": round(seconds, 3), "edits": edits, "words": words})
    name = args.name or (Path(args.engine[8:]).stem if args.engine.startswith("whisper:") else args.engine)
    json.dump({"engine": name, "mode": args.mode, "threads": args.threads, "rows": rows},
              open(args.out, "w"), indent=1)
    print(f"{name} {args.mode} {len(rows)} clips -> {args.out}", file=sys.stderr)


def wer(rows):
    return 100 * sum(r["edits"] for r in rows) / max(1, sum(r["words"] for r in rows))


def difference_range(ours, theirs, rounds=2000):
    """90% range of (their WER - our WER), resampling clips in pairs."""
    ids = sorted(ours)
    rng = random.Random(0)
    gaps = sorted(wer([theirs[i] for i in pick]) - wer([ours[i] for i in pick])
                  for pick in (rng.choices(ids, k=len(ids)) for _ in range(rounds)))
    return gaps[rounds // 20], gaps[-rounds // 20]


def report(args):
    accuracy, latency = {}, {}
    for path in args.files:
        data = json.load(open(path))
        table = accuracy if data["mode"] == "accuracy" else latency
        table.setdefault(data["engine"], {}).update({r["id"]: r for r in data["rows"]})
    speech = {k: {i: r for i, r in v.items() if r["slice"] != "silence"} for k, v in accuracy.items()}
    slices = sorted({r["slice"] for v in speech.values() for r in v.values()})
    for name, rows in speech.items():
        silent = [r for r in accuracy[name].values() if r["slice"] == "silence"]
        line = f"{name}: clips {len(rows)} WER {wer(rows.values()):.2f}%"
        line += "".join(f" {s} {wer([r for r in rows.values() if r['slice'] == s]):.2f}" for s in slices)
        line += f" text on silence {sum(bool(r['hyp'].strip()) for r in silent)}/{len(silent)}"
        # The accented references keep "gonna" and "you know"; an engine that tidies
        # them is marked wrong, so the figure without that slice is given too.
        plain = {i: r for i, r in rows.items() if r["slice"] != "accented"}
        line += f" WER without accented {wer(plain.values()):.2f}%"
        if name != "vt" and speech.get("vt", {}).keys() == rows.keys():
            for label, part in (("all", rows), ("without accented", plain)):
                low, high = difference_range({i: speech["vt"][i] for i in part}, part)
                line += f" gap to vt ({label}) {low:+.2f}..{high:+.2f}"
        print(line)
    for name, rows in latency.items():
        waits = sorted(r["seconds"] for r in rows.values())
        middle = (waits[(len(waits) - 1) // 2] + waits[len(waits) // 2]) / 2
        print(f"{name}: wait median {middle:.2f}s max {waits[-1]:.2f}s  " +
              " ".join(f"{r['duration_s']:.0f}s:{r['seconds']:.2f}" for r in rows.values()))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    one = sub.add_parser("run")
    one.add_argument("--engine", required=True)
    one.add_argument("--mode", choices=("accuracy", "latency"), default="accuracy")
    one.add_argument("--shard", default="0/1", help="index/count")
    one.add_argument("--threads", type=int, default=8)
    one.add_argument("--whisper-server", default="whisper-server")
    one.add_argument("--name", help="name in the report, if not the engine's")
    one.add_argument("--out", required=True)
    one.set_defaults(call=run)
    many = sub.add_parser("report")
    many.add_argument("files", nargs="+")
    many.set_defaults(call=report)
    args = ap.parse_args()
    args.call(args)


if __name__ == "__main__":
    main()
