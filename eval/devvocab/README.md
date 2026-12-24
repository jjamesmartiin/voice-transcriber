# Developer-vocabulary evaluation

Answers one question: does a vocabulary change make developer dictation better,
or does it also rewrite ordinary speech? It is separate from the published
154-clip accuracy set in `eval/`, and changes none of its numbers.

`manifest.jsonl` has 128 lines: 64 with developer terms (commands, flags, paths,
versions, addresses, packages, acronyms, identifiers) and 64 ordinary sentences
with a near-collision ("get home", "my sequel", "see pipeline"). `say` is what to
read aloud, `ref` is what should be typed, `terms` are the target spellings, and
for ordinary lines `keep` is the phrase at risk and `forbid` the developer forms
it must not become.

## Tune and held-out

80 lines are `tune` and 48 are `heldout`, with no target string in both. Fit
changes to the tune lines only. The report hides held-out failures unless you
pass `--show-heldout`; do not add vocabulary because a held-out line failed, or
open the held-out rows while writing rules. Once you have, they are tuning data.

## Record

```bash
unset LD_LIBRARY_PATH
nix develop --command python eval/devvocab/record.py
```

Enter starts and stops each line. Quit whenever you like; the next run records
only what is missing. `--redo id1,id2` records lines again, `--list-devices` and
`--device N` choose a microphone. The lines are shuffled. Recordings go to
`recordings/` and saved results to `results/`; git ignores both.

## Score

```bash
# 1. Baseline, once: loads the speech model.
nix develop --command env VT_INT8_DYNAMIC=1 OMP_NUM_THREADS=4 nice -n 19 taskset -c 0-3 \
  python eval/devvocab/score_devvocab.py --json eval/devvocab/results/base.json

# 2. After changing the dictionary or post-processor: no model, seconds.
nix develop --command python eval/devvocab/score_devvocab.py \
  --rescore eval/devvocab/results/base.json --json eval/devvocab/results/new.json

# 3. What got better and what got worse.
nix develop --command python eval/devvocab/score_devvocab.py \
  --compare eval/devvocab/results/base.json eval/devvocab/results/new.json
```

To try candidate entries without editing the shipped dictionary, add
`--dictionary candidate.yaml` to step 2 (same format as
`config/dictionary.yaml`, repeatable).

`--rescore` replays the saved raw ASR text, so it only measures changes made
after recognition. A change to recognition itself (biasing, another model or
backend, audio or chunking) needs step 1 again with the same recordings.

`--text` needs no recordings or model: it feeds each `say` line to the
post-processor as if recognition were perfect and wrote every symbol out in
words. The real model often writes digits and product names itself, so treat
this as a check for damage and for rule coverage, never as accuracy.

Synthetic speech in `--audio-dir` (files named `<id>.wav`) is only a smoke test
of the pipeline. It does not show how your voice and microphone are heard.

Only the shipped `config/dictionary.yaml` is loaded, and `config.yaml` is never
read, so two machines agree. `--personal-dictionary` adds your own layers and
`--number-mode` changes the number setting.

## Metrics

Each is reported for the raw ASR text and the final text, per split.

| column | meaning |
|---|---|
| recall | target terms typed exactly, case included |
| nocase | the same ignoring case; the gap is a casing problem |
| false ins | developer terms that appeared but were not asked for, in any line |
| ord. rewritten | ordinary lines that gained a developer term or lost the phrase at risk |
| WER | word error rate, normalised as in `eval/score.py` |
| written | word error rate on case and punctuation inside words (`--force`, `src/main.py`) |

"Lost in post-processing" counts ordinary phrases present in the raw text and
gone from the final one: damage the vocabulary rules did, not the recogniser.
"Lost" alone can also be a recognition error.

With this few lines, one term is one to two points of recall. Read the
better/worse list, not only the percentages.
