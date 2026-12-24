# Current plan

**This is the only active work list.** Started 2026-12-24 from a new-user audit
of `2e2f3a7`. If another document asks for work that is not listed here, treat it
as background, not as a task.

| Document | What it is now |
| --- | --- |
| This file | What to work on |
| [`TODO.md`](TODO.md) | Known limitations and verification log: reference only |
| [`archive/`](archive/README.md) | Old plans and audits: history, do not act on them |

Every claim in an older document must be checked against the code before use.

## To fix

P1 to P5 fixed 2026-12-24, uncommitted. P1 to P4 are covered by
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

- [ ] **P6. Two small leftovers.** `test_a_squatter_that_cannot_share_the_port_is_not_trusted`
  failed once in a parallel run and passed 3 times alone; `ruff check` reports an
  unused `t2` import at `tests/shared/test_control.py:1010`, which predates this
  plan.

## Needs a maintainer decision (do not start)

- [ ] **D1. Short real phrases are deleted.** A whole utterance of "Thank you.",
  "Thanks.", "Bye." or "You." becomes empty in the default cleanup mode.
- [ ] **D2. Retractions depend on phrasing.** "meet on Tuesday, no wait, make
  that Wednesday" resolves; without "on", and "send it to John, scratch that,
  send it to Jane", do not.
- [ ] **D3. No `input` group means no app at all**, including terminal and
  control-API recording. Start degraded with a warning, or keep the hard exit?

## Not yet verified by anyone in this audit

Real global hotkeys, typing into windows, real clipboard and microphone,
middle-click, meeting mode, formatter with its model, downloads, AppImage,
`setup.sh`, Windows, macOS.

## Rules for this plan

- A fix lands with a test that fails without it.
- Tick an item only after verifying it, and note how.
- New findings go here, not into a new plan file.
