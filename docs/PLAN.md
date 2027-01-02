# Current plan

**This is the only active work list.** Started 2026-12-24 from a new-user audit
of `aee7b74`. If another document asks for work that is not listed here, treat it
as background, not as a task.

| Document | What it is now |
| --- | --- |
| This file | What to work on |
| [`TODO.md`](TODO.md) | Known limitations and verification log: reference only |

Every claim in an older document must be checked against the code before use.

## To fix

P1 to P5 fixed and committed 2026-12-24 (`d504b2d`). P1 to P4 are covered by
`tests/shared/test_new_user_fixes.py` (fails on the old source); P5 was checked
by running the e2e tier (28 passed, 1 skipped). None has been tried on a real
desktop with real hotkeys and clipboard.

- [x] **P1. Transcript hidden when the clipboard copy fails.** No card, no error
  on screen (`main.py`, `finalize_transcription`). Done when the card shows with
  the failure marked.
- [x] **P2. `hotkey add ctrl+shift` rejected.** Only the quoted form works,
  unlike the README. Done when both forms work.
- [x] **P3. A flag before the verb launches the app** (`--json status`,
  `--socket PATH status`). Done when both query the running engine.
- [x] **P4. Formatter "download needed" notice is dropped** because it fires on
  the processing thread (`main.py`, `_on_model_download_status`). Done when the
  notice reaches the screen.
- [x] **P5. End-to-end tier unreliable.** Runs in parallel by default (7 failed,
  3 errors; serial 19 passed, 1 failed), and the offline sample-audio fixture
  feeds synthetic tones to a text assertion. Done when serial is the default for
  e2e and the fixture skips without real speech.

- [x] **P6. Small leftovers.** `test_a_squatter_that_cannot_share_the_port_is_not_trusted`
  failed once in a parallel run and passed 3 times alone. `ruff check` reports an
  unused `t2` import at `tests/shared/test_control.py:1010`. Both predate this
  plan. Fixed: the flake was the 0.2 s settle window losing to a slow stub
  start (reproduced with a zero window; the test now allows 3 s), and the
  import is gone.
- [x] **P8. README too long for a new reader.** Split into an overview plus
  `docs/` pages; unmeasured Whisper comparison and archive links removed. Local
  links and anchors checked, full suite 2418 passed, 3 skipped.
- [x] **P9. Shipped dictionary rewrote ordinary speech.** "server's ram" became
  "server'SRAM", "get tea" after "and" became "Gitea", "10.130.8.1" and URLs were
  altered. Fixed, and developer terms added. To tick: run
  `tests/shared/test_dictionary_precision.py` (its cases pass in a plain script;
  pytest and the accuracy benchmark not re-run). Existing packaged installs keep their
  seeded copy of the old dictionary.
- [x] **P7. The full suite hung about one run in six.** Tests that build a
  Windows hotkey manager started real pynput listeners on the developer's
  desktop, and `listener.stop()` sometimes never returned. `tests/conftest.py`
  now stubs the listeners. Checked: no hang or error in 6 full runs on 4 cores.

From the pre-publication security review, 2026-12-24 (not yet fixed):

- [x] **S1. Dictated text in process arguments.** `osascript`, `ydotool` and
  `xdotool` now get it on stdin. Fake-process tests only; needs a real-host
  typing test.
- [x] **S2. An existing model directory is loaded with `trust_remote_code` and no
  hash check.** Verify at least the `.py` and JSON files before loading.
  Fixed 2026-12-25: code files are hashed before loading; two known
  tokenizer versions are accepted.
- [x] **S3. Meeting audio spill file survives a crash.** Files untouched for a
  day are swept when the next one is created.
- [ ] **S4. Windows control API:** endpoint file has no explicit ACL, and 32 idle
  connections can block control verbs before authentication.
  2026-12-25: idle connections now drop after 2 s. The ACL is unchanged; the
  file sits in the per-user temp folder. Needs a Windows machine.
- [ ] **S5. Release jobs install unpinned packages** while holding write access.
  2026-12-25: pip and the build no longer see the write token. Dependencies
  are version-pinned but not hash-pinned, and the job still has write access.

From the slowness and repeated-keys investigation, 2026-12-24:

- [x] **K1. Tests created real virtual keyboards** (thousands in a day), the
  likely cause of the lag and repeated keys. `tests/conftest.py` now fakes the
  device layer; a full run adds none (checked in the kernel log). Not yet
  confirmed by the user that the symptom is gone.
- [x] **K2. A lost mouse release could stick a button.** After `SYN_DROPPED` the
  missed releases are now delivered. Fake-device test only; no live overflow.
- [x] **K3. Blocking work on the mouse-forwarding thread** (`callback_start`,
  the sleeps in `_grab_mouse` and its error path).
  Fixed 2026-12-25: closing a box no longer waits on the hotkey thread. The
  one-off 0.15 s pause when a mouse is first grabbed remains.
- [x] **K4. Text was typed while modifiers were still held.** It now waits up to
  3 s, then leaves the text on the clipboard instead. Not tried by hand.
- [x] **K5. The fallback typer could type text twice.** A `ydotool` timeout now
  goes to the clipboard instead of retyping. Test only; not tried on real tools.
Also open:

- [x] **V1. Existing packaged installs kept the old dictionary.** A per-user
  copy identical to any shipped version is now updated; edited ones are not.
- [x] **V2. URLs and paths were split into sentences.** Fixed; tested with no
  dictionary loaded.

## Wanted features

- [x] **M1. Speaker labels installable and honest (FluidVoice comparison, 2026-12-29).**
  `diarization: on` used to have no in-app download and silently degrade to one
  speaker when the graphs were missing. `VT_MODEL_DIR` could also point an
  optional-model install at the Cohere directory, and `_assemble_parts` could
  delete that directory. Done when:
  - `VT_MODEL_DIR` is used for Cohere, or for an optional model already
    complete there; an install into a destination containing foreign files
    refuses without deleting anything;
  - `diarization-download` fetches the verified graphs with explicit consent,
    non-blocking, reports success/failure, and respects `VT_DIARIZATION_MODELS`;
  - `status` reports `diarization_ready`; meeting start and the finished
    transcript warn through `meeting_warning` when labels were requested but
    unavailable, while still producing the one-speaker transcript;
  - download progress never replaces the meeting screen;
  - model-free tests and docs cover it. No settings row or Rust change.
  **Verified 2026-12-29:** `./scripts/test.sh` passed (2531 passed, 3 skipped);
  Ruff passed; `nix build --offline --no-link` produced
  `/nix/store/bfq4fprv8nbgflzc6a8p09fg88s0wys2-vt-1.7.2`; a real
  `python -m voice_transcriber.model_download --model diarization --dest <tmp>`
  downloaded both PREREQUISITES parts, verified both SHA-256 hashes, installed
  the two graphs, and passed `--verify-only`. Not yet hand-tested: starting a
  real two-speaker microphone meeting and checking labels live/in the saved
  transcript (no real desktop/microphone run in this session).

- [ ] **F1. Live preview overlay.** First version built 2026-12-25 (Linux only,
  off by default, `live-preview on`); tried by hand and working. Still open:
  Windows and macOS, and the Latest button has not been tried. Asked for by the user 2026-12-24, raised again
  2026-12-25 as "more accurate or live" transcription. Its own task, after H1.
  - While recording, an overlay shows the transcription so far. A setting turns
    it on and off.
  - Older text scrolls up and off as more arrives.
  - When latched hands-free, the user can scroll up to read back. New speech
    must not pull the view down while scrolled up.
  - A button jumps back to the bottom, for long meetings or notes.
  - Starting point: meeting mode already produces live text
    (`status.meeting_live_transcript`); dictation has no live view.
  - Constraint: no extra CPU or memory while idle.

- [ ] **F3. Vocabulary packs by field.** Built 2026-12-27: General always on;
  Tech, Medical and Government toggle. Tests only, not yet tried by the user.
  Medical and Government lists were expanded by research the same day. Still
  open: someone in medicine and in government should check those
  lists, and formatting by field is not started.

- [ ] **F4. Voice visualizer in the recording box.** Built 2026-12-27: `wave`,
  `bars`, `pulse` (Linux, off by default). Unit tests, and the box screenshotted
  on a virtual screen. The user tried `pulse` with their microphone and likes
  it. `wave` and `bars` have not been judged live.

## Decided 2026-12-24

- [x] **D1. Short real phrases were deleted.** "Thank you.", "Thanks.", "Bye."
  and "You." are now kept when they are the whole recording and the audio is
  clearly speech (`has_clear_speech`). Checked: the benchmark on 154 clips
  matches the previous code exactly, 0 of 17 synthetic noise, hum, tone and
  click clips produce text, and 141 of 142 speech clips pass the measure. Its
  thresholds have not been tried with a real microphone or a real spoken
  "thanks"; a quiet microphone still loses the phrase, as before.
- [x] **D2. Retractions depend on phrasing.** Left alone until there are real
  examples: over-eager rewriting can delete words the speaker meant.
- [x] **D3. No `input` group meant no app at all.** Linux now starts with a
  "Global hotkeys are off" warning. Checked in a sandbox with no input devices:
  the built app started and recorded from Space.

## Not yet verified by anyone in this audit

Real global hotkeys, typing into windows, real clipboard and microphone,
middle-click, meeting mode, formatter with its model, downloads, AppImage,
`setup.sh`, Windows, macOS.

## Rules for this plan

- A fix lands with a test that fails without it.
- Tick an item only after verifying it, and note how.
- New findings go here, not into a new plan file.

## From hand testing, 2026-12-25

Tests 1, 2, 4, 6, 8 and 10 of the hand list passed. Meeting mode saved a
transcript; whether live text showed is not confirmed.

- [x] **H1. Recording box disappears.** Cause found 2026-12-25: an earlier
  recording still finishing closed the new recording's box. Fixed with a test;
  the user confirmed by hand that it works. Linux only; Windows and macOS are unchecked.
- [ ] **H2. "get tea" heard as "get T".** Narrow rule added with a test; not yet
  confirmed by voice.
- **H3, noted only.** "Open example.com" once came out as "OpenExample.com". The
  recognizer produced it; later tries were correct.

## New-user walkthrough, 2026-12-25

From a fresh-clone review. The app was not launched, so first run is unchecked.

- [x] **N1. Docs said typing needs `ydotool`/`xdotool`.** Docs and `doctor`
  corrected; re-checked by the reviewer.
- [ ] **N2. NixOS and udev steps for `/dev/uinput`.** Written; not tried on a
  clean machine.
- [x] **N3. Setup never downloaded or verified the model** (the script it called
  did nothing). Fixed with a test. Nix setup also now uses the same folder as
  `nix run`. A real download through setup has not been run.
- [x] **N4. Docs said `nix run` uses the clone's config and dictionary.**
  Corrected.
- [x] **N5. Smaller new-user gaps** (`vt` install, flakes, daily use, preview and
  final-pass settings, `doctor` wording, bare `python`). Fixed and re-checked by
  the reviewer. A failed model download now fails setup.
- [x] **N6.** An inherited `LD_LIBRARY_PATH` broke audio in the Nix build. The
  launcher now drops `/nix/store` entries from it. Script checked; not tried
  with a GPU.

## Asked for 2026-12-25

- [x] **G1. Real demo video** replaced the drawn GIF (`tools/demo/record.sh`).
  Hotkeys and uinput typing are staged in it.
- [ ] **G2. Comparison graphs** (latency and accuracy against Parakeet, Handy and
  other tools) saying why this app exists. Measure on the same audio and
  machine, after G1; start from `asr-bakeoff.md`. Includes release latency with
  the live preview on and off.
  2026-12-31: `docs/comparison.md` written, with engines measured by
  `eval/compare_tools.py`. Still open: Parakeet Unified EN (the model Handy
  recommends, 731 MB), Vosk, graphs, and the live-preview wait.
  Later the same day: Parakeet Unified EN (as accurate on short clips) and Vosk
  small measured. Still open: graphs, and the live-preview wait.

## From a review of real dictations, 2026-12-30

- [x] **R1. Stray capitals and lost stops at forced cuts.** Each cut is re-heard
  across the join (`_settle_forced_cut`). Checked by replaying the newest 230
  recordings through old and new code on identical cuts: likely stray capitals
  129 to 53 (most of the rest are names); wording changed in 7 recordings, 6 by
  the new vocabulary and 1 by number format. Not yet tried live.
- [x] **R3. Cleanup eats a letter from spelled words.** "s. s. h." was typed as
  "SH": the repeat remover took the doubled letter. Fixed 2027-01-01: a doubled
  letter next to other spelled letters is kept. The test fails on the old code.
- [ ] **R2. Words glued together by the recognizer** ("timeand", "thenupdate").
  Seen in about 6 of 2,339 chunks; it comes from the model, no safe rule yet.

## Faster final pass (in progress, 2026-12-31)

A staged final pass (stretches cut at long pauses) and a microphone high-pass
were tried and **removed** on 2027-01-01. The staged pass failed the gate
(`eval/gauntlet.py`): sentence ends changed at 0.70% to 1.08% of words (limit
0.5%), and real dictations rarely had a pause long enough to split, because this
mic's quiet floor (median 0.031 RMS) is above `silence_thresh` (0.015). The
high-pass did not measurably help accuracy.

- [ ] **Rolling final pass** (2026-12-31), the replacement for the staged one:
  `VT_FINAL_ROLL=10` with `VT_FINAL_DRAFT=1`, both off by default. Cuts at the
  quietest spot, so it does not depend on the mic's noise floor. Rounds and real
  waits are in `docs/comparison.md` (`eval/setups.py`). **Failed the gate** on
  seed 440417 (22 cases): wait 2.7 -> 1.2 s, but WER 6.5% -> 7.9%, sentence ends
  changed 1.3%. **Failed again** 2027-01-01 (seed 530437, 58 cases): WER level
  (7.25% -> 7.21%), but sentence ends changed 1.5% and real dictations 3.6%.
  Next: someone reads those differences. Keep it off.
- [x] **Drafted final pass** (`VT_FINAL_DRAFT=1`): passed the gate 2027-01-01
  (seed 510211, 47 of 48 texts identical, 33% less wait). It is the recommended
  setup in `docs/comparison.md`. Making it the default needs the user's word.
- [x] **Invented text on noise.** With the final pass on, a recording without
  speech could be typed as sentences, though the live chunks heard nothing. The
  pass is now skipped then; the test fails without it. Recordings where the live
  chunks also invent text remain.
  2026-12-31, later: a lone "Thank you." heard in noise still let it run; fixed,
  with a test that fails without it.
- Rounds 4 to 6 (longer overlap, sureness, beam search, full-precision scores)
  brought no gain. Round 7 checked the setups on the held-out half. The setup
  rounds are finished.
- [ ] **Text on noise.** Every Cohere setup typed something on 8 of 24
  noise-only recordings in round 7; Parakeet Unified on none.
- int8 (less accurate) and 12 threads (no gain) were rejected by the gate.
- The single final pass was seen dropping whole sentences (2026-12-31). The
  guard against that keeps the live text when the pass misses 8 or more words in
  a row. On 180 spliced clips, word errors were 9.67% with the pass off, 12.28%
  unguarded and 8.95% guarded. The user turned `final-pass` on the same day.
