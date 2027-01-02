# Comparison with other open-source dictation tools

Features were read from each project's own pages on 2026-12-31. None of the
other apps was installed or used: this compares what they document, plus the
speech engines they run, measured here on the same audio.

## Where this app loses

- **Languages.** English only in practice. Handy, OpenWhispr, Voxtype and
  FluidVoice document many.
- **Model choice and size.** One 4 GB default model and one opt-in alternative.
  The others offer a list, starting in the tens or hundreds of megabytes.
- **GPU.** Only NVIDIA through CUDA, and not in the AppImage. Voxtype and
  OpenWhispr document Vulkan for AMD and Intel as well.
- **Desktop integration.** It lives in a terminal window. On Linux there is no
  start at login.
- **Windows and macOS.** Unit-tested only; nobody has checked them on a real
  machine.
- **Adoption.** The others have thousands of users finding their bugs.

## Measured: accuracy and wait

These are the speech engines, not the apps. 154 clips from
`eval/manifest.jsonl` (142 speech, 12 silent) on an AMD Ryzen AI 9 HX PRO 370,
CPU only, 2026-12-31.

| Engine | Word errors, all speech | Without the accented clips | Gap to this app, without accented (90% range) | Median wait | Longest wait |
| --- | ---: | ---: | ---: | ---: | ---: |
| **This app**, final pass off (Cohere, live chunks, cleanup) | 3.38% | 2.47% | | 0.52 s | 0.67 s |
| Cohere alone, whole clip | 2.32% | 2.43% | -0.75 to +0.66 | 0.80 s | 2.43 s |
| Parakeet V3, int8 | 4.93% | 3.51% | +0.22 to +1.86 | 0.28 s | 0.95 s |
| Parakeet Unified EN, int8 | 3.09% | 2.69% | -0.52 to +0.91 | 0.28 s | 0.96 s |
| Whisper large-v3-turbo, q5_0 | 6.40% | 3.82% | +0.44 to +2.28 | 5.41 s | 5.56 s |
| Whisper small.en, q5_1 | 6.99% | 4.60% | +1.09 to +3.25 | 1.12 s | 1.50 s |
| Vosk small en-us 0.15 | 18.75% | 16.65% | +12.19 to +16.63 | 0.02 s | 0.03 s |

What it shows:

- This app makes fewer word errors than Parakeet V3, both Whisper models and
  Vosk small, which is what nerd-dictation's setup steps install.
- **Parakeet Unified EN is as accurate as this app on these clips** and quicker.
  Handy recommends it. It does worse on longer dictation with microphone noise:
  see the setup rounds below.
- **Parakeet V3 is quicker for short dictation**: 0.15 to 0.31 s up to 8 s of
  speech, against 0.10 to 0.67 s here. This app transcribes while you talk, so
  its wait does not grow with length and it was quicker on the 25 s clip
  (0.38 s against 0.95 s).
- **Cohere alone is as accurate as the whole app.** Voxtype, OpenWhispr and
  FluidVoice offer Cohere too, so the model is not an advantage over them. What
  this app adds is the shorter wait, and cleanup that helps technical words
  (4.52% to 3.19% on the same Cohere text).

Read with care:

- **The accented clips punish tidying.** Their references keep "gonna" and
  repeated words. Whisper writes "going to", and this app drops repeats; both
  count as errors. Hence the column without them.
- **The technical clips favour this app.** They are synthetic speech, and its
  dictionary was developed with them in view.
- Parakeet Unified EN ran as the int8 export from sherpa-onnx, not the GGUF file
  Handy uses. FluidVoice's own models and Vosk's large model were **not**
  measured.
- The Whisper models were quantised versions, run without a GPU. A GPU would
  cut their wait a lot.
- Whisper turbo wrote something ("Thank you." or a lone full stop) on all 12
  silent clips. Handy filters silence before the model, which should prevent
  most of that; the other engines here wrote nothing.
- The wait covers eight clips of 3 to 25 s, one run each, 8 threads, with the
  user's own app open in the background. Typing the text is not included.

Repeat it with `eval/compare_tools.py` (its header explains the modes). The
Whisper runs used whisper.cpp 1.9.5 and the models from
[ggerganov/whisper.cpp](https://huggingface.co/ggerganov/whisper.cpp).

## Finding our best setup

The table above uses short clips. These rounds use clips joined to about 5, 15,
30 and 45 s, with random pauses and loudness and real microphone noise
(`eval/setups.py`, 2026-12-31). The labelled clips are split in two halves:
rounds 1 and 2 tuned on one, round 3 reports on the other. Every round has a new
seed.

- **Skipped** counts recordings missing 7 or more words in a row.
- **Bad** counts recordings with more than 20% of their words wrong.
- **On noise** counts noise-only recordings that still gave text. The noise comes
  from recordings in which this app once heard no words.
- **Left at 45 s** is computing time left at release for the longest recordings,
  with two jobs running side by side. Compare it within a round only.

"Final pass" is this app with `final-pass on`: live chunks, then the whole
recording again on release, keeping the live text if 8 or more words vanished.

| Round | Setup | Word errors | Skipped | Bad | On noise | Left at 45 s |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 (32 + 6 silent) | Live chunks only | 7.79% | 2 | 0 | 2 | 0.5 s |
| | **Final pass** | 8.69% | 1 | 1 | 4 | 9.9 s |
| | Final pass, skipped words put back | 8.59% | 1 | 1 | 4 | 9.9 s |
| | Longer live chunks, 9-14 s | 11.33% | 4 | 4 | 1 | 1.5 s |
| | Longer live chunks, 15-20 s | 10.88% | 4 | 3 | 3 | 2.0 s |
| | Rolling 10 s, no overlap | 7.74% | 0 | 0 | 3 | 2.3 s |
| | Rolling 15 s, no overlap | 7.84% | 0 | 1 | 4 | 2.6 s |
| | **Rolling 10 s, 4 s overlap** | 7.49% | 0 | 0 | 3 | 2.8 s |
| | Rolling 15 s, 4 s overlap | 7.64% | 0 | 1 | 4 | 3.2 s |
| | Rolling 20 s, 5 s overlap | 7.04% | 0 | 1 | 4 | 5.1 s |
| | Final pass if Parakeet V3 disagrees by 5 / 10 / 20% | 8.94 / 8.84 / 8.24% | 1 / 2 / 2 | 1 | 2 | 11.8 / 3.6 / 3.6 s |
| | Final pass if Parakeet Unified disagrees by 5 / 10 / 20% | 8.29 / 8.69 / 7.79% | 2 / 3 / 2 | 1 / 1 / 0 | 2 | 3.6 s |
| | Parakeet V3 alone | 23.07% | 14 | 12 | 0 | 3.5 s |
| | Parakeet Unified alone | 11.73% | 6 | 5 | 0 | 3.5 s |
| 2 (40 + 12 silent) | Live chunks only | 9.68% | 3 | 5 | 2 | 0.9 s |
| | **Final pass** | 8.92% | 3 | 6 | 7 | 10.1 s |
| | Rolling 7 s, 7 s overlap | 9.39% | 3 | 7 | 6 | 3.5 s |
| | **Rolling 10 s, 4 s overlap** | 8.67% | 1 | 5 | 6 | 3.4 s |
| | Rolling 10 s, 8 s overlap | 8.50% | 1 | 5 | 6 | 4.2 s |
| | Rolling 20 s, 5 s overlap | 8.67% | 2 | 5 | 7 | 5.8 s |
| | Parakeet Unified alone | 12.21% | 8 | 11 | 0 | 3.6 s |
| | Parakeet Unified alone, 80 Hz high-pass | 12.33% | 8 | 11 | 0 | 3.4 s |
| 3, other half (32 + 12 silent) | Live chunks only | 8.41% | 3 | 3 | 3 | 0.6 s |
| | **Final pass** | 7.27% | 0 | 1 | 4 | 9.5 s |
| | **Rolling 10 s, 4 s overlap** | 6.73% | 1 | 2 | 3 | 3.3 s |
| | Parakeet Unified alone | 9.44% | 5 | 5 | 0 | 3.4 s |

Rounds 4 to 6 score the app's own rolling code, and the noise keeps one mic
offset per recording (it used to jump, which real recordings do not).

| Round | Setup | Word errors | Skipped | Bad | On noise | Left at 45 s |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 4, tuning half (64 + 24 silent) | Live chunks only | 8.68% | 4 | 3 | 1 | 0.9 s |
| | **Final pass** | 7.43% | 2 | 3 | 3 | 13.5 s |
| | **Rolling 10 s, 4 s overlap** | 7.30% | 3 | 2 | 3 | 4.2 s |
| | Rolling 10 s, 8 s / 12 s overlap | 7.81 / 7.43% | 4 | 4 / 3 | 3 | 4.7 / 5.5 s |
| | Rolling 15 s, 8 s overlap | 7.40% | 4 | 3 | 3 | 5.0 s |
| 5, same recordings | Final pass only when Cohere was least sure of a live chunk (run on 75 / 50 / 25%) | 7.53 / 7.84 / 8.12% | | | | |
| 6, tuning half (48) | Live chunks only | 10.01% | 6 | 5 | | 0.7 s |
| | **Final pass** | 8.19% | 2 | 3 | | 13.8 s |
| | **Rolling 10 s, 4 s overlap** | 8.66% | 3 | 4 | | 3.8 s |
| | Output scores at full precision: final / rolling | 8.09 / 8.66% | 2 / 3 | 3 / 4 | | 14.2 / 3.4 s |
| | Beam search, 4 wide: final / rolling | 8.84 / 8.91% | 4 | 4 | | 19.7 / 3.7 s |
| 7, **other half** (80 + 24 silent) | Live chunks only | 7.26% | 1 | 2 | 8 | 0.8 s |
| | **Final pass** | 6.52% | 0 | 1 | 8 | 14.1 s |
| | **Rolling 10 s, 4 s overlap** | 5.96% | 0 | 1 | 8 | 3.4 s |
| | Parakeet Unified alone | 8.57% | 10 | 7 | 0 | 3.9 s |

Rounds 4 to 6 brought no clear gain. Round 7 repeats the two bold setups on the
held-out half, with 80 recordings:

- Rolling is at least level with the final pass: between 1.20 points better and
  0.04 worse (90% range). It did better on 18 recordings, worse on 13.
- Parakeet Unified alone is clearly worse: 0.75 to 3.60 points behind.
- **Text on noise is not solved.** All three Cohere setups typed something on 8
  of 24 noise recordings: "Thank you." on 2, other words on 6. The final pass
  wrote up to 49 words, rolling up to 27, live chunks up to 10. Earlier rounds
  did not count a typed "Thank you.", so their noise columns read too low.

"Rolling" does the final pass while you talk, in stretches cut at the quietest
spot. Each stretch is heard again with the seconds before it, and the texts are
joined at words both heard. Only the last stretch is left for release.

Real waits after release, audio fed at speaking speed, 8 threads, nothing else
of ours running, two recordings per length, one run each:

| Setup | 4 and 6 s | 21 and 19 s | 48 and 44 s |
| --- | ---: | ---: | ---: |
| Final pass | 0.64, 0.98 s | 2.43, 2.89 s | 5.24, 5.12 s |
| Final pass with a draft | 0.58, 0.81 s | 1.80, 2.15 s | 4.25, 3.58 s |
| **Rolling 10 s, 4 s overlap, with a draft** | 0.60, 0.81 s | 1.47, 1.58 s | 2.01, 1.38 s |

The draft is the live text: the model checks several of its words per step
instead of finding them one at a time. It keeps only its own choices, so the
text should not change. It matched plain decoding in 20 of 21 recordings; the
other differed. In a second check 23 of 24 matched, and the other was an exact
tie between two words in the model's low-precision scores.

### Recommended setup

**Cohere, live chunks while you talk, then the whole recording again on release
with the live text as a draft:** `final-pass on` and `VT_FINAL_DRAFT=1`. The
draft is still off by default.

- **Accuracy:** that of the final pass. On the held-out half (round 7): 6.52%
  word errors, no recording with skipped words and 1 of 80 bad, against 7.26%
  for live chunks only and 8.57% for Parakeet Unified alone. Round 7 ran without
  the draft, which does not change the text: see the gate below.
- **Wait after release:** 0.7 s for 5 s of speech, 2.0 s for 21 s, 4.0 s for
  43 s. Without the draft: 0.8, 2.6 and 5.6 s.
- **Memory:** about 5 GB at peak for the process, the same with or without the
  draft or rolling.
- **Cost:** it waits longer than live chunks only (0.5 to 0.7 s), and than
  Parakeet on short dictation. It can type invented words on noise.

`eval/gauntlet.py`, 2027-01-01, against the final pass as it is:

| Candidate | Recordings | Word errors | Sentence ends changed (limit 0.5%) | Real dictations differ (limit 1%) | Verdict |
| --- | ---: | ---: | ---: | ---: | --- |
| **Draft** (seed 510211) | 48 | 7.33%, same as now | 0.08% | 0% | **pass**, 47 texts identical |
| Rolling 10 s + 4 s, drafted (seed 530437) | 58 | 7.21%, now 7.25% | 1.49% | 3.64% | **fail** |

**Rolling is the quicker option, not the recommended one.** It waits 0.7, 1.4 and
2.5 s for the same three recordings. Its word errors are level with the final
pass in round 7 and in this gate; an earlier small gate had it worse. It fails
because it changes the text of real dictations, and without a reference text
nobody can say which version is right. Reading those differences would settle it.

Waits: one new recording per length (seed 7002), one run each, 8 threads, fed at
speaking speed, with the user's other programs open.

Still weak:

- **Text on noise.** In rounds 1 and 2 the final pass invented sentences on
  recordings where the live chunks heard nothing. It is now skipped then (in
  place from round 3). The live chunks still invent text on some noise; Parakeet
  wrote nothing on any of it.
- Joined clips switch speakers and have hard edges, which may be harder on every
  engine than one person talking. The Parakeet rows are one call on the whole
  recording; Handy also filters silence and cuts long audio first, so the app may
  do better than its row.
- Round 3 used each setup's text from the evaluation script. The app's own code
  for it was used for the real waits.


## Features

"Not stated" means the pages below do not mention it, not that it is missing.

| | This app | Handy | OpenWhispr | Voxtype | FluidVoice | nerd-dictation |
| --- | --- | --- | --- | --- | --- | --- |
| Version read | `main`, after 1.7.4 | 0.10.3 | 1.12.8 | 2.0.0 | 1.6.16 | no releases |
| Licence | MIT | MIT | MIT | MIT | GPL-3.0 | GPL-3.0 |
| Platforms | Linux; Windows and macOS unverified | Linux, Windows, macOS | Linux, Windows, macOS | Linux, macOS | macOS; separate Windows and Linux betas | Linux |
| Local engines | Cohere Transcribe, Parakeet | Whisper, Parakeet V3 and Unified EN | Whisper, Parakeet, Cohere, others | Whisper (default), Parakeet, Cohere, others | Parakeet, Cohere, Whisper, own models, others | Vosk |
| Cloud option | none | for text cleanup, off by default | yes | yes, off by default | for text cleanup | none |
| Hold to talk on Wayland | yes, reads the input device (`input` group) | set up through the desktop's own shortcuts | yes; GNOME 48+, or the `input` group | through the compositor, or the `input` group | not stated | bind begin/end commands yourself |
| Text cleanup | rules, or an optional local model | filler removal; optional language model | local or cloud model | spoken punctuation; optional external command | optional local or cloud model | your own Python script |
| Custom words | dictionary with context rules | word list | dictionary | word list and replacements | dictionary and replacements | your own Python script |
| Live text while speaking | Linux, off by default | overlay style, hidden by default on Linux | not stated for dictation | streaming models | yes | not stated |
| Meetings with speaker labels | yes, optional download | not stated | yes | yes | yes | no |
| Scripting | [control API](control_api.md), JSON | command-line flags, text hook | API and MCP (paid plans) | command line, JSON status | command line and local API for meetings | command line |

Also looked at:

- [VoiceInk](https://github.com/Beingpax/VoiceInk): macOS only. The source is
  open; the packaged app is sold with a free trial.
- [Speech Note](https://github.com/mkiol/dsnote): a Linux note-taking app with
  many offline engines, speech synthesis and translation.
- [whisper-writer](https://github.com/savbell/whisper-writer): last change
  August 2024.
- [whisper.cpp](https://github.com/ggml-org/whisper.cpp): the engine under many
  of these tools. It is what the Whisper rows above measure.

## Sources

All read 2026-12-31.

- Handy: [README](https://github.com/cjpais/Handy/blob/main/README.md) and
  [default settings](https://github.com/cjpais/Handy/blob/main/src-tauri/src/settings.rs)
- OpenWhispr: [README](https://github.com/OpenWhispr/openwhispr/blob/main/README.md)
  and [Linux guide](https://docs.openwhispr.com/platform/linux)
- Voxtype: [README](https://github.com/peteonrails/voxtype/blob/main/README.md)
- FluidVoice: [README](https://github.com/altic-dev/FluidVoice/blob/main/README.md)
- nerd-dictation: [README](https://github.com/ideasman42/nerd-dictation/blob/main/readme.rst)
- This app: [README](../README.md), [privacy](privacy.md) and
  [installation](installation.md)
