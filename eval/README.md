# Voice Transcriber accuracy evaluation

A real, reproducible **WER/CER accuracy set** for the English ASR pipeline,
replacing the meaningless 11-clean-clip smoke test.

- **`build_eval.py`** — builds `data/` (mono 16 kHz float32 WAVs) + `manifest.jsonl`.
- **`score.py`** — runs the **real** pipeline over the manifest and reports WER/CER,
  exact-match rate, silence hallucination rate, and worst offenders.
- **`score_diarization.py`** — scores **speaker diarization** (DER) on a committed
  synthetic fixture; see [Diarization (DER)](#diarization-der--evalscore_diarizationpy).
- **`diarization/`** — the tracked diarization fixture (WAV + RTTM + generator).
- **`devvocab/`** — developer-vocabulary evaluation on your own recordings; see
  [devvocab/README.md](devvocab/README.md).
- **`pinned_ids.json`** — the pinned source-sample ids that make network selection
  reproducible.
- **`data/`** — generated audio. **Never committed** (see `data/.gitignore`, which
  ignores everything except itself).

## Slices and counts (154 clips total)

Evaluation uses the application's `auto`/`words`/`digits` number-mode vocabulary
and defaults to `auto` when config is absent. `--number-digits` forces `digits`;
`--no-number-digits` forces `words`. Result metadata records exact `number_mode`
and retains the older Boolean `number_digits` field for compatibility. Older
runs that Boolean-cast a saved string may have used the wrong mode and should
not be treated as matched-config baselines. `--raw-numbers` only changes score
normalization, not recognition or formatting; punctuation/case fidelity needs
separate scoring. Reference-text checks are not new ASR/WER measurements.

| slice | n | what it is | source |
|---|---|---|---|
| `clean` | 44 | read speech, 3–10 s | `openslr/librispeech_asr` config `clean`, split `test` |
| `accented` | 22 | non-US English meeting speech, 3–10 s | `edinburghcstr/ami` config `ihm`, split `train` |
| `noisy` | 24 | clean/accented/technical + generated white/pink/babble noise, SNR 5/10/20 dB | derived |
| `long` | 12 | 15–40 s, consecutive utterances from one LibriSpeech speaker concatenated, `ref` = concatenated refs | derived from `librispeech_asr` |
| `silence` | 12 | pure silence / very low-level generated noise, `ref = ""` (hallucination probe) | synthetic |
| `technical` | 28 | generic infra/DevOps/hardware-AI sentences, TTS | `gTTS` (en), synthetic |
| `technical_noisy` | 12 | technical clips + generated noise, SNR 10/20 dB | derived |

Noise is generated locally (white, 1/f "pink", and a 6-voice amplitude-modulated
"babble"). No noise datasets are downloaded.

## Rebuild

```bash
cd /path/to/voice-transcriber    # the repo root
VTOUT=$(nix build .#default --print-out-paths --no-link | tail -1)
PY=$(grep -oE '/nix/store/[^ "]*python3[^ "]*/bin/python' "$VTOUT/bin/vt" | head -1)
PYTHONPATH=$PWD/src "$PY" eval/build_eval.py
```

- Network access to `huggingface.co` is required for the first build (LibriSpeech,
  AMI) and for `gTTS` (technical slice). Everything is written to disk so
  **scoring runs fully offline**.
- Audio is decoded without `torchcodec` by reading raw bytes (`Audio(decode=False)`)
  and decoding with `soundfile`/`librosa`.
- **Reproducibility:** on the first build the script writes `pinned_ids.json`
  (exact LibriSpeech/AMI/LibriSpeech-concat ids, technical sentence indices, and
  the noise plan). Subsequent builds select exactly those ids. Delete
  `pinned_ids.json` (or run `--reset-pins`) to re-select the first N qualifying
  samples deterministically from the streams.
- `--no-network` rebuilds only the synthetic/silence/noise slices (requires the
  source WAVs to already exist).

## Score

```bash
PYTHONPATH=$PWD/src "$PY" eval/score.py                     # all 154 clips
PYTHONPATH=$PWD/src "$PY" eval/score.py --limit 3           # smoke test
PYTHONPATH=$PWD/src "$PY" eval/score.py --slice clean --slice technical
PYTHONPATH=$PWD/src "$PY" eval/score.py --no-int8 --json eval/fp32.json
```

Clips are streamed through the app's real `StreamingMicroBatcher` (energy VAD,
micro-batch cuts, overlap de-duplication, trailing-silence trim) →
`transcribe2`/`transcribe_cohere` (Cohere ASR) →
`post_processor.clean_speech_transcription(skip_slm=True)`. 100 ms audio blocks are
fed as fast as possible (accuracy is unaffected by wall-clock pacing).

Key flags:

| flag | meaning |
|---|---|
| `--blocks-ms N` | feed block size (default 100 ms) |
| `--slice NAME` | restrict to a slice (repeatable) |
| `--ids a,b,c` | restrict to specific clip ids |
| `--limit N` | first N selected clips |
| `--int8` / `--no-int8` | force `VT_INT8_DYNAMIC=1` / `0` (A/B quantisation) |
| `--number-digits` / `--no-number-digits` | override `number_digits` from `config/config.yaml` |
| `--json OUT` | write full per-clip results + aggregates |
| `--verbose` | don't silence model/pipeline stdout |
| `--no-skip-slm` | run the optional SLM rewrite pass (default: skip it) |

The JSON `meta` block records the full configuration and the exact invocation so
a baseline can state how it was produced: `backend`, `int8_dynamic`,
`number_digits` (+ `number_digits_config`), `blocks_ms`, `skip_slm`, `device`,
`git_rev`/`git_dirty`, `config_source` (path + whether it loaded), `manifest`,
`invocation` (argv), `env` (the relevant environment variables, verbatim), and
`reproduce` (a single copy-pasteable shell line). Extra keys are additive; older
result JSON files that predate them still load.

The app's **real config is honoured**: `number_digits` is read from
`config/config.yaml` (currently `false`) and applied via
`post_processor.set_number_digits_enabled(...)` before any transcription.
`VT_INT8_DYNAMIC` is read by the backend as usual.

## Diarization (DER) — `eval/score_diarization.py`

A second, independent eval entry that scores **speaker diarization** (meeting
mode) rather than ASR. It drives the shipped path
(`voice_transcriber.diarize.diarize`, including `diarizers/sherpa_onnx.py`) on
the committed synthetic two-voice fixture in `eval/diarization/` and computes
DER with a collar and an optimal 1-to-1 speaker mapping, mirroring NIST
`md-eval.pl` / `wq2012/mdeval`. The metric is self-contained here because
sherpa-onnx ships **no** DER computation at all.

**This is a regression smoke gate, never an accuracy claim.** A 4-turn A-B-A-B
clip of maximally separated voices exercises almost none of the failure modes
that matter (crosstalk, overlap, similar voices, far-field, short backchannels).
The meaningful number is **AMI SDM** — see `docs/TODO.md`.

```bash
nix develop --command env PYTHONPATH=$PWD/src python eval/score_diarization.py
nix develop --command env PYTHONPATH=$PWD/src python eval/score_diarization.py --speakers auto
```

| flag | meaning |
|---|---|
| `--fixture PATH` | WAV to score (default `eval/diarization/fixture.wav`) |
| `--rttm PATH` | reference RTTM (default `eval/diarization/fixture.rttm`) |
| `--manifest PATH` | path to `manifest.jsonl` for multi-clip benchmark |
| `--limit N` | limit scoring to first N clips from manifest |
| `--json OUT` | results JSON (default `eval/diarization_results.json`) |
| `--collar S` | no-score collar around reference boundaries (default `0.25`) |
| `--speakers N\|auto` | known speaker count or auto-clustering (default `2`) |
| `--threshold F` | clustering threshold, auto only |
| `--verbose` | keep backend stdout |

The scorer **skips with a clear message and exits 0** when the diarization
graphs (or `sherpa_onnx`) are absent — the same fail-safe the backend uses — so
a fresh machine can run it before downloading the models. The graphs resolve
through the model registry (`diarization` `ModelSpec`), not a hand-placed
directory.

`eval/diarization/` is tracked and holds `fixture.wav` (20.653 s, 16 kHz mono
PCM16, 645 KiB), `fixture.rttm` (ground truth) and `gen_fixture.py` (the espeak
recipe). Re-running the recipe needs `nix run nixpkgs#espeak-ng`, but **scoring
never does** — the WAV is committed. (`eval/data/` is untracked and irrelevant
here.)

Recorded on the reference machine 2026-10-09 (sherpa-onnx 1.13.3,
`num_speakers=2`): **DER 0.0145**, missed 0.0145, false_alarm 0.0000,
speaker_confusion 0.0000, turn count 4, ordering A,B,A,B, `ref_speech_s` 14.053.
`--speakers auto` measured identically. The gate in the script is the recorded
value plus ~0.01 margin (`DER <= 0.025`, `missed` and `false_alarm` each
`< 0.025`), tightened from the spec's initial `0.10` / `0.05`. The metric is
pinned model-free by `tests/shared/test_diarization_der.py`.

## Metrics

- **WER** — corpus word error rate = Σ word-level Levenshtein edits / Σ reference
  words, computed across all clips in a slice (and overall over all speech clips).
- **CER** — corpus character error rate (spaces removed), same aggregation.
- **exact** — fraction of clips whose normalised hypothesis equals the normalised ref.
- **silence hallucination rate** — fraction of `silence` clips with non-empty output.
- Editing is Levenshtein DP implemented in `score.py`; **no extra dependencies**.

Scoring normalisation: lowercase, every non-`[a-z0-9]` character replaced by a
space, whitespace collapsed. This deliberately splits identifiers, paths,
versions, IPs and CIDRs into tokens on both sides
(`server_setup` → `server setup`, `192.168.1.10` → `192 168 1 10`,
`10.0.0.0/24` → `10 0 0 0 24`) so WER measures word accuracy, not punctuation
conventions. The `silence` slice is excluded from WER/CER aggregates (its
reference is empty); it is reported only via the hallucination rate.

## Baseline (reference machine, CPU, `VT_INT8_DYNAMIC=1`)

Regenerated 2026-12-24 with `number_digits=false`, `skip_slm=True`, 100 ms blocks,
4 CPU threads, all 154 clips, `eval/results.json`. The exact command and all settings are recorded
in `results.json` → `meta` (`backend`, `int8_dynamic`, `number_digits`, `blocks_ms`,
`skip_slm`, `git_rev`, `config_source`, `invocation`, `env`, `reproduce`), so the
baseline is self-describing rather than depending on this paragraph:

```bash
nix develop --command env PYTHONPATH=$PWD/src VT_INT8_DYNAMIC=1 OMP_NUM_THREADS=4 \
  python eval/score.py --backend cohere --int8 --no-number-digits \
  --blocks-ms 100 --json eval/results.json
```

| slice | n | WER | CER | exact |
|---|---|---|---|---|
| clean | 44 | 2.07% | 0.79% | 79.55% |
| accented | 22 | 8.21% | 3.05% | 36.36% |
| noisy | 24 | 3.01% | 1.64% | 75.00% |
| long | 12 | 1.92% | 0.66% | 33.33% |
| technical | 28 | 5.59% | 3.41% | 75.00% |
| technical_noisy | 12 | 0.64% | 0.25% | 91.67% |
| **overall (speech)** | **142** | **3.49%** | **1.55%** | **68.31%** |
| silence | 12 | — | — | hallucination **0/12** |

`technical-0018` is referenced as spoken words ("tilde slash dot SSH slash
config") but the app now types `~/.ssh/config`, so it counts as 4 word errors.
Without that one clip's change the overall figure is 3.35%.

The thread count changes int8 arithmetic enough to move a few transcripts: the
same code scored 3.46% overall WER on this host's default thread count. Treat
differences of about 0.1 points as noise unless the thread counts match.

> The previous baseline recorded **5.10%** WER with `git_rev` unrecorded. It no longer
> reproduced: 85 of 154 hypotheses changed with the refs identical, because the app
> (post-processor / chunker) improved underneath it. The table above is the
> current, reproducing number. See the parity tracker §4E.
>
> `normalize()` used to call `post_processor.set_number_digits_enabled(True)` and
> never restore it, so in a `number_digits=false` run only clip 1 was actually
> transcribed with number words; the rest ran in digits mode. Fixed 2026-10-09
> (`convert_number_words_to_digits(..., mode="digits")` is now applied locally and
> the scorer writes no product state). 17 of 154 hypotheses changed -- `3`→`three`,
> `2`→`two`, `1st`→`first`, `16th`→`sixteenth` -- with overall WER unchanged at
> 3.57% (the scorer normalises both sides), CER 1.42%→1.43% and exact
> 69.72%→70.42%. The `long` slice did not move. Pinned by
> `tests/shared/test_eval_score.py`.

This harness is about accuracy, not latency. The latencies in the current
`results.json` were recorded at low priority on a busy machine, so do not quote
them.

## Review report (human-verifiable, no model run)

`review_report.py` turns a recorded results JSON + the manifest into a single
self-contained page for checking **what the audio was** against **what was
transcribed**: every clip gets an inline `<audio>` player (referenced by relative
path — the WAVs are not embedded), the reference, the hypothesis, a word-level
diff, and per-clip WER, plus a per-slice roll-up.

Regenerate it from the recorded results **without re-running the model**:

```bash
nix develop --command python eval/review_report.py
```

Inputs default to `eval/results.json` + `eval/manifest.jsonl`; outputs are
`eval/report.html` (committed — the human artifact) and `eval/review.json`
(machine readable, **gitignored**: it is pure derived data whose only inputs are
`results.json` + `manifest.jsonl`, so tracking it would add ~500 KiB of diff
noise to every future results change). Both paths are overridable with
`--out`/`--json`. The diff compares whitespace tokens on a lowercased `[a-z0-9]`
key, so case/punctuation-only differences (which scoring normalisation ignores)
are not flagged.

## What this set covers

- Real human read speech (LibriSpeech), non-US English meeting speech (AMI).
- Additive white / pink / babble noise at a range of SNRs.
- Multi-utterance long-form inputs that exercise micro-batch boundaries.
- Technical vocabulary/identifiers (commands, tools, IPs, versions, hex, paths,
  snake/kebab/camel tokens).
- Silence/hallucination probing.

## Honest caveats — what it does NOT cover

- **TTS is not human speech.** The `technical` / `technical_noisy` slices are
  synthesised with gTTS, which pronounces acronyms and tool names
  (`systemctl`, `nginx`, `journalctl`, `0xDEADBEEF`, paths) differently from a
  human. This slice therefore **under-tests the exact jargon errors real
  dictation produces**, even though `ref` is the literal text fed to TTS.
  Treat technical WER as a lower bound on real-world difficulty.
- **The `accented` source is AMI meeting speech**, not a clean accented
  read corpus. Its references contain disfluencies/repetitions that the app's
  post-processor intentionally removes, so its WER is an upper bound / partly a
  post-processing artifact rather than pure acoustic error. `google/fleurs` only
  publishes `en_us` on the Hub — `en_gb`/`en_au`/`en_in` configs do not exist —
  and `mozilla-foundation/common_voice` needs auth, so those were skipped (per the
  "do not fail the build on auth" rule).
- **Not dictation-from-mic.** Audio goes straight into the batcher; the live mic
  capture path, device gain, Bluetooth hands-free mode, and real-time chunking
  jitter are not reproduced.
- **No crosstalk, overlapping speakers, or code-switching.** Single speaker per
  clip (except AMI's natural meeting overlaps are minimal in the headset channel).
- **No music, far-field reverberation, or domain-specific hard accents** beyond
  AMI's speaker pool.
- Noise is synthetic and stationary(ish) — not real cafés, streets, or keyboards.
- The set tests the **ASR + post-processor** path with `skip_slm=True`; the
  optional SLM rewrite pass is not part of this evaluation.
