#!/usr/bin/env python3
"""Record the developer-vocabulary lines with your own microphone.

Press Enter to start, Enter again to stop. Lines already recorded are skipped,
so you can quit (q) and carry on later. Audio stays in ``recordings/``, which
git ignores.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE_RATE = 16000


def pending(items: list[dict], out_dir: str, redo: list[str]) -> list[dict]:
    """Lines still to record, plus any asked for again."""
    if redo:
        return [i for i in items if i["id"] in redo]
    return [i for i in items if not os.path.isfile(os.path.join(out_dir, i["id"] + ".wav"))]


def capture(sd, device):
    """Record until Enter; return mono float32 audio at 16 kHz."""
    import numpy as np

    rates = [SAMPLE_RATE, int(sd.query_devices(device, "input")["default_samplerate"])]
    for rate in rates:
        blocks: list = []
        try:
            stream = sd.InputStream(
                samplerate=rate, channels=1, dtype="float32", device=device,
                callback=lambda data, *_, sink=blocks: sink.append(data[:, 0].copy()))
        except sd.PortAudioError:
            if rate == rates[-1]:
                raise
            continue
        with stream:
            input("  recording... Enter to stop ")
        audio = np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)
        if rate != SAMPLE_RATE and audio.size:
            n = int(len(audio) * SAMPLE_RATE / rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, n),
                              np.arange(len(audio)), audio).astype(np.float32)
        return audio


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(HERE, "recordings"))
    ap.add_argument("--split", choices=("tune", "heldout"))
    ap.add_argument("--redo", default="", help="comma-separated ids to record again")
    ap.add_argument("--device", type=int, help="input device number (see --list-devices)")
    ap.add_argument("--list-devices", action="store_true")
    args = ap.parse_args(argv)

    import sounddevice as sd
    import soundfile as sf

    if args.list_devices:
        print(sd.query_devices())
        return 0

    with open(os.path.join(HERE, "manifest.jsonl"), encoding="utf-8") as f:
        items = [json.loads(line) for line in f if line.strip()]
    if args.split:
        items = [i for i in items if i["split"] == args.split]
    todo = pending(items, args.out, [x for x in args.redo.split(",") if x])
    # A fixed shuffle: developer lines and look-alikes are interleaved, so you
    # do not know which is coming and over-pronounce it.
    random.Random(7).shuffle(todo)
    os.makedirs(args.out, exist_ok=True)
    print(f"{len(todo)} lines to record. Read the quoted words naturally, as you would dictate.")

    for n, item in enumerate(todo, 1):
        print(f"\n[{n}/{len(todo)}] {item['id']}\n\n    \"{item['say']}\"\n")
        command = input("  Enter to record, s to skip, q to quit: ").strip().lower()
        if command == "q":
            break
        if command == "s":
            continue
        while True:
            audio = capture(sd, args.device)
            peak = float(abs(audio).max()) if audio.size else 0.0
            note = "  (very quiet - check the mic)" if peak < 0.02 else ""
            print(f"  {len(audio) / SAMPLE_RATE:.1f}s, peak {peak:.2f}{note}")
            choice = input("  Enter to keep, r to redo, p to play: ").strip().lower()
            while choice == "p":
                sd.play(audio, SAMPLE_RATE)
                sd.wait()
                choice = input("  Enter to keep, r to redo, p to play: ").strip().lower()
            if choice != "r":
                sf.write(os.path.join(args.out, item["id"] + ".wav"), audio, SAMPLE_RATE, subtype="FLOAT")
                break
            input("  Enter to record again ")
    print(f"\nrecordings are in {args.out}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nstopped; finished lines are saved")
        sys.exit(0)
