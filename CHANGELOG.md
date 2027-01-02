# Changelog

All notable changes to Voice Transcriber are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Entries are grouped as Added / Changed / Fixed / Security.

Prerequisites are versioned **separately** from the app: the ASR weights, the
formatter's weights and the pinned `llama-server` all live in the shared
`PREREQUISITES` release, addressed by content (model revision / upstream pin)
rather than by app release. They are republished only when that content changes
— never per app release — so a new app version normally reuses the existing
assets. See [`docs/releasing.md`](docs/releasing.md).

## [Unreleased]

### Changed

- Phone numbers read out after a phrase such as "call" or "phone number" are
  now written with dashes (`702-555-1234`), including when the transcript put
  commas between the groups or no space before them.
- A stray capital where a recording was split in the middle of a sentence ("the Constant
  noise"). The words on both sides are heard together, and the capital is dropped
  only if they come out in lower case. Runs even with `final-pass off`.
- The final pass no longer replaces the live transcript when it is missing
  eight or more words in a row that the live chunks heard.
- The final pass is skipped when the live chunks heard no words, so room noise
  no longer comes out as invented sentences.

### Added

- Three switches for a quicker final pass, all off by default.
  `VT_FINAL_DRAFT=1` decodes it with the live text as a draft.
  `VT_FINAL_SKIP_TAIL=1` stops the last stretch being transcribed twice.
  `VT_FINAL_ROLL=10` does it in overlapping stretches while you talk, leaving
  only the last one for release. Measurements: `docs/comparison.md`.
- **Speaker labels work on a first run:** `diarization-download` fetches the
  ~40 MB speaker-diarization graphs with explicit consent, reports completion or
  failure, and does not block dictation or the UI. `status` reports
  `diarization_ready` and `meeting_warning`.
- Meeting mode now warns when speaker labels are on but the model is missing,
  still writes the one-speaker transcript, and keeps the warning after the
  transcript is saved. `VT_DIARIZATION_MODELS` is respected instead of
  downloading somewhere the backend will not read.

### Fixed

- "I meant", "actually" inside a longer word and names that start like a filler
  ("Erin") are no longer read as corrections, which deleted words.
- Spelled words keep their doubled letters: "s. s. h." is typed as "SSH", not "SH".
- A lone "Thank you." heard in noise no longer starts the final pass, which could
  then type invented sentences.
- `VT_MODEL_DIR` no longer redirects optional formatter or diarization installs
  into the Cohere ASR directory. Installing into a destination that contains
  files belonging to another model is refused without deleting anything.
- Stray capitals and missing full stops in long unbroken speech. Where a
  recording is cut without a pause, the words on both sides are now heard
  together, and that decides the punctuation and capital. Costs about a second
  of extra background work per cut on a desktop CPU; `final-pass off` skips the
  punctuation repair, but capitals are still checked.
- "Okay, cool. That's good." no longer loses its first full stop.
- Tech vocabulary: more mishearings of tmux, Samba and `claude -p`,
  Let's Encrypt and self-signed certificates.
- Background model-download progress no longer replaces the meeting screen
  during a meeting capture or its batch finalize.

## [1.7.4] — 2026-12-29

Another "tmux" fix.

### Fixed

- The Tech vocabulary also writes "T-Mooks" and "T-Marks" as "tmux", and
  "T Marks" as "tmux" beside "window", "session", "pane" or "config".

## [1.7.3] — 2026-12-29

A first-run install fix.

### Fixed

- **A fresh Cohere install no longer stops on a SHA-256 mismatch.** The
  published bundle carries a tokenizer file that the load check accepted but the
  installer refused. Both now use the same list of trusted hashes.

## [1.7.2] — 2026-12-29

Fixes for "tmux" and capital letters, and clearer first-run documentation.

### Fixed

- The Tech vocabulary also writes "T-Mux", "tea mux", "T-Mox" and "Timurx" as
  "tmux", and "T-Max" as "tmux" before "window", "session", "pane" or "config".
- A dictation that began in lowercase ("yeah, ...") now starts with a capital,
  and fewer words keep a capital picked up where a long recording was cut.

## [1.7.1] — 2026-12-28

Fixes for sentence ends and a few names that came out wrong.

### Added

- The Tech vocabulary fixes "codecs" to "Codex" next to coding-agent wording
  (for example "running codecs"). "codec", and dictations that mention audio or
  video, are left alone.
- The Tech vocabulary writes "Cloud Code" (and "Cloudcode", "clod code",
  "quad code") as "Claude Code". "Google Cloud Code" keeps its name.

### Changed

- The Tech vocabulary writes "chat GBT" and "chat GPT" as "ChatGPT".

### Fixed

- A personal dictionary file created while the app is running now applies from
  the next dictation, without a restart. Edits to an existing file already did.
- Cleanup no longer removes the full stop between two sentences when the first
  ends in a word such as "on" or "that", or drops the repeated word in
  "connect it. It should".
- The Tech vocabulary writes "Sampa" or "Sama" as "Samba" before "server",
  "share", "client" or "mount".
- A microphone that opens with a pop, or sits off zero, no longer makes a
  silent recording count as clear speech.

## [1.7.0] — 2026-12-27

Vocabulary packs for your field, a voice visualizer, and settings that are
quicker to get around.

### Added

- **Vocabulary packs**, switched on and off under *Vocabulary* in settings, or
  with `vocabulary tech,medical`. Tech is on by default. Medical and Government
  (about 370 and 340 entries) are off by default. They were researched but have
  not been checked by anyone working in those fields: please report mistakes.
- **Voice visualizer** in the recording box (Linux, off by default): `wave`,
  `bars` or `pulse`, with a dashed line marking full volume.

### Changed

- "pseudo" on its own is now written as `sudo` while the Tech pack is on,
  because that is how the recognizer hears it. "pseudonym", "pseudocode",
  "pseudo code", "pseudo-random" and similar stay as spoken.
- Settings are grouped into Hotkeys, Output, Look & Sound, Vocabulary,
  Formatting, Meeting and Advanced. Arrow keys open and close a group, and
  typing searches all of them.
- The shipped dictionary now holds only general entries; developer terms moved
  to the Tech pack. If you edited your installed dictionary it keeps the old
  developer terms, so turning Tech off will not remove them.

### Fixed

- Audio library errors no longer print over the microphone picker.
- Linux: the recording box no longer goes missing when the app is started from a
  shell left over from an earlier login.
- A word split by a length-limit cut is no longer written twice ("turned turned").
- In `auto` number mode, a number before a spelled-out unit stays a digit
  ("7 centimeters", as "7 cm" already did).
- Extra dictionary files with context rules now load instead of being rejected.

## [1.6.0] — 2026-12-26

First published release since 1.5.0, so it also carries everything under 1.5.1.

### Added

- Windows: a first-run window offers to download the model files, or to install
  them from a folder you already have.
- Networking, Linux and sysadmin terms in the shipped dictionary.
- Live preview (`live-preview on`, Linux, off by default): the recording box
  shows the words as you speak.
- Opt-in dictation history (audio and transcript pairs), off by default.
- Linux one-button hands-free dictation with the middle mouse button
  (`middle-click-latch`), off by default.

- **Voice-command mode (session-only, non-injecting).** The `command-mode`
  control verb (`on`/`off`, or omit the value to toggle) makes captures started
  while it is on transcribe without typing into the focused window, touching
  the clipboard, or showing the normal completion card; the transcript is
  exposed only as `last_transcription` on `status`/`wait`. `status` reports
  `command_mode`. It is never persisted, so an engine restart restores normal
  dictation output. See [`docs/control_api.md`](docs/control_api.md).

- **Voice command controller (`src/command_controller.py`).** A safe,
  allowlist-only client for command mode: exact normalised phrase matching from
  a YAML file to `argv` actions, `shell=False`, dry-run by default,
  confirmation for `confirm: true` actions (TTY prompt or explicit `--yes`),
  per-action timeout/cwd, and automatic restoration of the engine's
  command-mode setting on exit. See [`docs/command_mode.md`](docs/command_mode.md)
  and [`config/example-config/commands.yaml.example`](config/example-config/commands.yaml.example).

- **POSIX formatter spawn uses a private `AF_UNIX` socket.** `llama-server`
  spawn mode on Linux/macOS now binds inside an owner-only `0700` directory and
  refuses TCP on that path, removing the shared-loopback-port squatter boundary
  for POSIX; Windows keeps the loopback TCP fallback. See
  [`docs/TODO.md`](docs/TODO.md) for the remaining Windows note.

- **Local CLI flags and KDE accent support.** `--help`/`-h` and
  `--version`/`-V` are answered without launching the engine. `ui_theme: auto`
  now also reads KDE Plasma's `kdeglobals` `AccentColor` (GNOME continues via
  `gsettings`). The Python wheel now ships the compatibility shims and sound
  assets, and adds `vt-dictionary` / `vt-command-controller` console scripts.
- **Single-instance enforcement on Linux/macOS** via an advisory lock beside the
  control socket, matching the existing Windows mutex.

### Changed

- The README is now a short overview. Installation, usage, configuration,
  privacy and testing details moved to their own pages under `docs/`.
- Old plans, audits and drafts in `docs/archive/` were removed from the tree.

### Fixed

- The transcript is shown even when the clipboard copy fails.
- `hotkey add ctrl+shift` works without quotes.
- Flags before the verb (`--json status`) no longer launch the app.
- The formatter "not installed" notice is no longer dropped during processing.
- `test.sh e2e` runs serially.
- A spoken "Thank you.", "Thanks.", "Bye." or "You." on its own is no longer
  deleted as a silence hallucination when the audio is clearly speech.
- Linux without the `input` group starts without global hotkeys instead of
  exiting.

- **Reset to Defaults now persists `language` and `enable_slm`.** The resolved
  values are mirrored into `VT_LANGUAGE` / `VT_ENABLE_SLM` for the ASR backend,
  and the save path mistook those mirrors for user-supplied environment
  overrides, preserving the old file values. The same confusion made loading a
  second config file re-apply the previous file's mirrored values.
- **Meetings started through `meeting-start` now show the live transcript**
  while recording, matching the settings-modal action; previously the control
  path skipped starting the live-view micro-batcher.
- **Live speaker tracking respects the continuity bonus** when deciding whether
  to split off a new speaker, so a borderline chunk from the active speaker no
  longer creates a duplicate cluster.
- **Control-API TCP sockets pick `SO_EXCLUSIVEADDRUSE` by availability** instead
  of branching on `sys.platform` outside the HAL.
- **The Meeting Capture settings row now says "Finishing" while the batch pass
  runs** (Rust frontend): the `state` wire message carries an optional `phase`
  (`recording`/`processing`) while the run state stays `MEETING`.
- **`VT_MEETING_MAX_SECONDS` now bounds TUI/settings-modal meeting captures too**,
  not only control-API starts; the engine arms/cancels the watchdog on meeting
  state transitions.
- **Remaining direct `sys.platform` branches moved behind the HAL**
  (`llama_server.py`, `transcribe_cohere.py`, `t2.py`), with an AST guard in
  `test_hal_contract.py` preventing new ones.
- **Language config now reaches every ASR path** (previously the default
  `language="en"` shadowed `VT_LANGUAGE`), and non-English transcripts no
  longer have English filler/retraction/number rules applied. Cleanup-mode
  overrides no longer leak globally between calls.
- **Core lifecycle hardening:** recording start/stop is lock-protected and rolls
  back on capture failure; model-load errors are surfaced after the ready event;
  TUI quit performs explicit formatter/Bluetooth/stream cleanup before
  `os._exit`; spawned `llama-server` is terminated/reaped on exit and timeout
  (with an atexit backstop); quick-tap SLM no longer leaks a batcher thread.
- **Speech pipeline fixes:** short final words after a pause are no longer
  dropped by the micro-batcher; pause/forced boundary metadata is applied to the
  correct chunk; ASR backends return raw text so cleanup/formatter runs once at
  the consumer; the SLM sanitizer preserves decimals/domains/times/apostrophes
  and rejects truncated responses; stereo diarization duration and speaker
  exemplar contamination are fixed.
- **Command controller no longer replays the previous command after an
  empty/error capture** (capture sequence/outcome in status) and can see
  captures that complete between polls.
- **Device selection fixes:** `override_mode: secondary` and auto fallback keep
  the selected device; rescan clears stale missing indices; index `0` is a
  valid default-device fallback; meeting capture uses the configured mic; and
  default-rate capture reports the true rate when scipy is unavailable.
- **Control API validates catalogue choices/required values**, rejects invalid
  values before mutating state, and resolves the no-XDG control socket fallback
  deterministically in the per-user data dir instead of leaking random temp dirs.
  `rescan-mics` is refused during a meeting capture.
- **Security/state hygiene:** stats writes use `mkstemp` (no predictable symlink
  target); macOS clipboard/typing subprocesses are timeout-bounded;
  `reset_terminal` no longer `pkill`s other apps' `wl-copy`/`wl-paste`
  processes; `TEMP`-based control/socket paths check ownership and mode.
- **First-run/packaging/release:** prompt policy is set before model preload and
  under the first-run window; `LOCALAPPDATA` is honored consistently; the Nix
  wrapper no longer puts an empty CWD entry on `PYTHONPATH` and sets the
  bundled `llama-server`; release workflow checks out the tag, verifies
  tag==version, runs Linux/Windows/macOS gates, uploads to a private draft and
  publishes only after checksum verification; `REQUIREMENTS.txt` lists hosted
  bundle URLs and tag-pinned licence references.
- **Explicit model verification now hashes required files** (`--verify-only`
  cannot pass a truncated/corrupted file), Windows frozen installs download new
  weights into `%LOCALAPPDATA%\vt` as documented, and packaged installs seed the
  editable common dictionary from a bundled copy. The final SLM pass is now
  wired into normal final delivery when enabled with `cleanup_mode: full`.

### Fixed

- A finishing recording no longer closes the box of the one just started, and
  its errors are still reported.
- Selecting a transcript line in the terminal copies only that line.
- `setup` now checks for and downloads the model; before, it did neither.
- Audio no longer breaks in the Nix build when another shell's library path is
  inherited.
- The shipped dictionary no longer rewrites ordinary speech, and unedited
  installed copies of it now update.
- URLs and paths are kept whole, and pauses no longer leave stray punctuation.
- Held keys no longer turn typed text into shortcuts: after 3 seconds the text is
  left on the clipboard instead. A typing timeout no longer types it twice.
- A lost mouse button release no longer leaves the button stuck.

### Security

- Dictated text is no longer passed to typing tools in process arguments.
- Model code files are checked against known hashes before they are loaded.
- The control API drops a silent connection after 2 seconds.

## [1.5.1] — 2026-11-29

### Added

- **`VT_FORMATTER_TIMEOUT_S`** sets the formatter's request budget (default
  `3` seconds). It is a latency promise, not a model limit: past it the rewrite
  is discarded and the cleaned transcript is used, silently. On a machine busy
  enough the two longest generations — a whole email, a whole list — need longer
  than 3 s while the ASR model is resident, and the feature then simply looks
  switched off. Raise this if formatted text stops appearing.

- **`VT_CONFIG_FILE`** overrides the settings file, the way `VT_STATS_FILE` and
  `VT_LOG_FILE` already override theirs. It exists because the test suite needed
  it: in a checkout with no `config/config.yaml`, the app falls back to the
  per-user `audio_device_config.json` — the file a packaged install *and a
  running engine* share — so a test that called any setting setter rewrote the
  developer's microphone, output mode and theme and still passed. The suite now
  points this at a temp file, and a new guard in `tests/conftest.py` fails any
  test that writes real user state (it also caught a Bluetooth borrow record
  being left in the live data dir, and 19 tests that asserted on a config save
  which had silently failed).

### Changed

- **`docs/` now holds only living documentation.** Completed plans, audits,
  session notes and superseded trackers moved to `docs/archive/` (which says so
  at the top); every link was rewritten to match.
- **The Windows installer and executable carry PE version metadata**
  (`VersionInfo*` in `installer.iss`, a generated `VSVersionInfo` file passed to
  PyInstaller), so they are no longer anonymous stubs to reputation scoring.
  `platforms/windows/sign.ps1` self-signs a local build and can trust the cert in
  `Cert:\CurrentUser\Root` without administrator rights.

### Removed

- **Windows-via-WSL2 support.** The `wsl` HAL platform, `platforms/wsl/`, the
  PowerShell hotkey bridge, `scripts/{setup,run}_wsl.bat`, the simulated WSL CI
  job and `tests/wsl/` are gone. Native Windows is the supported path; the
  `hal.WSL` constant, `WSL*` backend classes and `keybinds.encode_vk_binds` no
  longer exist. `hotkeys.is_running_in_wsl()` is kept as an always-`False`
  import shim. `VT_PLATFORM=wsl` is now a hard error, as every unknown value is.
- **Stale evaluation dumps.** Six superseded comparison sweeps
  (`eval/A2_overlapfix_int8.json`, `baseline.json`, `current.json`,
  `D_oldchunk_newpost.json`, `E_overlaponly.json`, `fp32.json`) were deleted.
  `eval/results.json` and `eval/diarization_results.json` stay: tests pin them.
- **Duplicate Windows launchers.** `platforms/windows/{run,setup}.bat` were
  byte-identical forwarders to the canonical `scripts/` verb entries.

### Fixed

- **A missing audio backend no longer kills the process at import.**
  `import sounddevice` calls `Pa_Initialize()`, which raises where no audio stack
  answers (a container, a headless session, an AppImage whose private `/nix`
  store cannot resolve the host's ALSA config). That aborted the whole app with a
  traceback, so even `help` and `doctor` — neither of which touches audio — died
  with it. The failure is now reported where audio is used, and as a doctor
  warning, instead of as an import crash.
- **The AppImage had no microphone on NixOS.** It runs in a private `/nix`
  chroot, so a NixOS `/etc/alsa/conf.d` (symlinks into the host store) is
  unreadable there and ALSA aborted the entire config load: PortAudio then
  reported no host API at all. The bundle now ships its own ALSA config, picked
  up only where the host one is an unreachable NixOS store path; other distros
  keep using their own pipewire/pulse config. Verified with `doctor` inside the
  built AppImage: 2 input devices found where there were none.

- **A config-file `dictionary:` block no longer replaces the dictionaries.** It is
  now one *layer* of the merge, so copying the documented example config keeps the
  shipped entries and whatever `dictionary add` wrote (measured before: 167 entries
  became 1).
- **`VT_*` overrides are no longer written back on save.** A one-off
  `VT_IS_MUTED=0` run used to persist `is_muted: false` the next time any setting
  was saved.
- **One malformed setting no longer desyncs the run.** A value YAML reads as a
  bool (`sound_theme: off`) aborted the settings load before the snapshot was
  published, leaving the UI and the post-processor disagreeing; the snapshot is
  published in a `finally` and the value is coerced.
- **Linux: a device that emits a bound key is monitored.** The input scan required
  Alt+Shift before opening a device, so a foot pedal or macropad emitting only F13
  never fired while `vt hotkey add f13` reported success.
- **macOS: letters and digits in a chord resolve.** `ctrl+a` produced an empty key
  set and could never match; a chord that resolves to nothing is now refused and
  the previous bind stays live.
- **The engine no longer loses audio, text or time on the main path**: a slow model
  load cannot delay the start of recording, a wedged typing helper is bounded
  instead of holding the transcription thread, and 48 kHz input is handled.
- **`dictionary add-contextual` refuses a rule with no trigger**, which used to
  save, list and never fire.
- **`vt hotkey keys` / `vt hotkey` print their answer** instead of only
  `✓ hotkey → READY`; any verb now echoes the values its catalogue entry documents.
- **`formatter_context: email` produces its layout again.** The greeting /
  body / sign-off blocks were discarded by the line-break guardrail ("output
  contains line breaks but structure was 'prose'") on every backend that answered
  the way the model card describes, so the setting could not do the one thing it
  exists for. Line breaks are now allowed where they are harmless - the clipboard
  path - and typed output still stays one paragraph, because a newline is an
  Enter keypress in the focused window. Pinned by
  `tests/shared/test_formatter.py` and `tests/shared/test_post_processor.py`; the
  e2e formatter tier went from 6 to 8 passing against a real `llama-server`.
- **A `llama-server` on `PATH` is reachable from the Nix dev shell.** The backend
  refuses a `PATH` binary unless `VT_ALLOW_PATH_LLAMA_SERVER=1` (a packaged app
  must not run whichever one it finds first), which the shell now sets because
  it is the one place that installs one - so `nix develop --command python -m
  pytest tests/e2e` exercises the formatter instead of skipping it. Documented in
  the README, and named in the backend's own "not found" message.
- **The AppImage's workarounds stay inside the AppImage**, and a missing PortAudio
  is reported where audio is used rather than at import.

### Security

- The control socket's `/tmp` fallback directory must belong to the user and be
  private, and the value-length cap now covers `name`/`mode` as well as `value`.

## [1.5.0] — 2026-11-05

### Added

- **Meeting mode speaker tracking**: online diarization labels speakers live as the
  meeting is captured, and the final transcript is written with speaker turns.
- **Windows desktop UX**: system tray, focus-safe overlay, single-instance guard
  with duplicate-launch feedback, and autostart that survives an upgrade.
- **Windows standalone build**: prebuilt zips run without a Python install.
- **Cleanup mode defaults to `artifacts`** so normal dictation is not rewritten
  while filler/retraction cleanup is still available.
- `doctor --fix` repairs a muted default microphone with no engine running; the
  NixOS uinput/`input`-group prerequisite is diagnosed rather than silently fatal.

### Changed

- **Nix contextual rules** for spoken symbols and code identifiers (comment
  markers, arrows, comparisons) so dictating into code editors is not mangled.
- Post-processing refuses formatter output that contains line breaks in prose /
  inline modes, and newlines are stripped before synthetic typing — Enter can
  no longer be injected by a transcript.
- Linux hotkey handling skips the mouse grab while a button is held and caches
  ignored paths instead of re-scanning them on every event.
- Perf: Cohere prompt/token caches and the meeting capture queue are bounded.

### Fixed

- **Zombie subprocesses**: overlay and audio-cue children are reaped, and the
  audio worker no longer clears the active frame buffer of a new recording.
- **IPC hardening**: tolerant config parsing, lossy UTF-8 decoding, read/write
  timeouts, a wall-clock deadline on connection reading, EOF without a trailing
  newline, and rejection of un-terminated oversized requests.
- **Control API**: `sendall`/`recv` failures surface as errors instead of
  tracebacks, `wait` scales its client timeout, and dictionary responses are
  validated.
- **Model download**: HTTPS only, environment proxies ignored, archive members
  allowlisted, `LICENSE`/`NOTICE`/subdirectory members accepted, and all Cohere
  digests pinned.
- **`llama-server`**: an unvetted PATH binary is refused and tar members are
  checked before extraction.
- **Terminal restoration** on the ratatui frontend, plus a guarded startup
  interrupt; the Rich frontend's `show_warning` signature now matches across
  platforms.
- **Config**: `VT_*` overrides apply unconditionally, a non-mapping config is
  backed up before saving, `reset` restores the live model backend and language,
  and a saved custom dictionary is no longer lost between tests or sessions.
- **Data dir**: the model cache is local (not roaming) on Windows, and an empty
  `XDG_DATA_HOME` means unset rather than the current directory.
- **Post-processor**: sentence boundaries and real question marks preserved,
  `"one"` kept a word after an ordinal, articles not collapsed before
  single-letter code, spoken IPs converted without a CIDR suffix, and list
  markers broadened to Unicode bullets and Markdown.
- **Linux typing sink**: `ydotool`/`xdotool` return codes are verified before
  claiming success, and unmappable characters fall back to clipboard typing
  instead of being dropped.
- **Stats**: UTC timestamps and a monotonic `last_used` progression.
- **Micro-batcher** keeps draining its worker queue on a join timeout; the
  TUI's read loop no longer dies after the first idle second, and time-saved
  totals render when per-utterance savings are zero.
- **WSL**: `wslPath` single-quote escaping, newline sanitization in the sound
  theme bridge, and validated ALSA PulseAudio config creation.
- **Misc**: rotating log file, robust `VT_LOG_LEVEL` parsing, ASCII fallback for
  a falsy/UTF-8 stream encoding, safe terminal notification fallback, atomic
  meeting transcript writes (`mkstemp`), and control-socket endpoint trust
  validation.
- **Model bundle extraction allowlist**: allow `LICENSE`, `NOTICE`, and declared subdirectory members in release tarballs so clean online installs succeed.
- **Keystroke injection newline sanitization**: collapse newlines before synthetic typing and reject formatter candidates with line breaks under prose/inline structure modes so Enter never inadvertently executes in a terminal.
- **Control API robustness**: wrap `sendall`/`recv` in `(OSError, TimeoutError)`, scale client timeout for `wait`, and validate dictionary responses.
- **Linux uinput unmappable character fallback**: delegate to clipboard typing sink when text contains characters outside basic US scancodes rather than silently dropping them.
- **Audio rate tracking & doctor mute check**: fix `ACTUAL_RATE` calculation after secondary device fallback and ensure unknown mute states do not evaluate to healthy.

## [1.4.4] — 2026-10-12

### Changed

- **Every prerequisite now lives in one `PREREQUISITES` release** instead of one
  release per model revision (`model-cohere-<rev12>`, `model-formatter-<rev12>`,
  `model-diarization-<rev12>`, `tool-llama-server-<pin>`). The releases page
  carries a single entry for all of them, and publishing a new model revision
  adds assets to it rather than minting a tag. Safety is unchanged in the part
  that matters: assets are still named for the revision or upstream pin they were
  built from, and each bundle still has its own manifest, so a bundle for another
  revision 404s on its manifest instead of being served in its place. What was
  given up is per-revision isolation — superseded revisions' assets must stay in
  that release for the app versions that ask for them, so it grows where the tag
  list used to. The tag itself lives in `src/voice_transcriber/releases.py`, a
  leaf module, because the formatter's pin module must stay importable without
  dragging in the network stack.
- **The formatter backend's manifest is now named after its archive**
  (`llama-b11429-bin-win-cpu-x64.zip.SHA256SUMS`) rather than `SHA256SUMS`: in a
  shared release, a bare `SHA256SUMS` reads as covering everything in it.

### Removed

- **The four per-revision prerequisite tags were deleted** once this version had
  shipped: `model-cohere-499888924f5f`, `model-formatter-34add00a48a2`,
  `model-diarization-24615ee884c8` and `tool-llama-server-b11429`. **This is the
  one breaking change here:** an installed version *older* than this one fetches
  prerequisites from those tags and can no longer download them. The app keeps
  working — weights already installed are untouched — but a fresh install of an
  older version, or its on-demand formatter backend, will fail to fetch. Update
  to this version to read prerequisites from the new release. The assets were
  verified byte-identical to the published digests before the old tags went, and
  the local copies under `dist/` are the only other copy.

## [1.4.3] — 2026-10-12

### Fixed

- **A hotkey rebind from the control API (or the settings modal) no longer reaches
  nothing on a running engine.** `t2.set_hotkey_binds` — and the middle-click and
  sound-theme setters — propagate through the `hotkeys` shim's registered
  manager, but only `hotkeys.create_global_hotkeys` ever registered one. The
  engine builds its manager straight from the HAL, so the registration stayed
  empty and every one of those setters silently did nothing on that path.
  `hotkeys.register_manager()` / `release_manager()` are now the one named home
  for that, called by `init_hotkeys()` and teardown, and the release is
  identity-scoped — an older manager's teardown can no longer clear the live
  one's registration (which is how restarting hotkeys disabled propagation for
  the rest of the session).
- **Turning mouse mode off now stops monitoring the mice, not just the grab.**
  The pointing devices stayed in the watch list, so their events kept flowing
  through the mouse path with the feature disabled.
- **A replayed middle click no longer stalls every other device for 25 ms.** The
  gap between the press and release halves of a replayed click — some toolkits
  ignore a click whose halves land in the same millisecond — was a
  `time.sleep()` on the reader thread, which is the thread that reads every other
  device *and* detects `Alt+Shift` and middle-click. Each replayed click delayed
  all of them. The release half is now deferred to a deadline the event loop
  already wakes for, on the same thread, so forwards stay ordered (a press that
  would overtake a pending release flushes it first) and nothing blocks.
- **The left+right chord's swallow is now tracked per device.** One pointer's
  button release cleared a flag another pointer was still relying on.

## [1.4.2] — 2026-10-12

### Added

- **Windows gets a single-file installer.** Every release now attaches
  `VoiceTranscriber-windows-x86_64-setup.exe` next to the portable zip: one file
  to download and run, installing per-user into `%LOCALAPPDATA%\VoiceTranscriber`
  with a Start Menu shortcut, no UAC prompt and no admin rights. It wraps the same
  PyInstaller bundle the zip carries, so the two behave identically once running.
  Uninstalling removes the program only — the downloaded weights (~4 GB) and your
  settings under `%APPDATA%\vt` are left alone, as is a `models\` directory you
  placed in the install folder by hand. It is unsigned, so SmartScreen shows
  "unknown publisher" until *More info → Run anyway*.
- **Every app release states what it needs.** A generated `REQUIREMENTS.txt`
  names the exact bundles that build resolves — each model bundle's tag, base URL,
  `SHA256SUMS` manifest, revision and per-file digest, plus the pinned
  `llama-server` — so mirroring a release or installing it airgapped no longer
  means reading the source to find out which tags to fetch. It is rendered from
  the same declarations the client fetches with, so it cannot disagree with them.

### Changed

- **The releases page now carries one row per app version plus the bundle tags.**
  App releases are the disposable ones and the pre-releases hosting weights and
  the formatter backend are not: a bundle tag *is* the runtime download URL for
  every shipped app, so deleting one breaks first-run installation on installs
  already out there. Superseded app releases (`v1.2.1`, `v1.3.0`, `v1.3.1`) were
  pruned under that rule, with their git tags kept so this file's compare links
  still resolve. `docs/releasing.md` records the rule and the digests of what was
  removed.
- **The Windows release job fails loudly if the installer cannot be built**,
  rather than publishing a release whose primary Windows download is missing.

### Fixed

- **The `[1.4.1]` link in this file was never defined**, so that section rendered
  as a broken reference.
- **A stale `docs/releasing.md` claim about `v1.1.0` is corrected.** It stated
  that the `v1.1.0` weight assets were still published and must not be deleted;
  `v1.1.0`, `v1.1.1` and `v1.2.0` have in fact been gone for some time, so any
  surviving install of those versions can no longer fetch weights and has to be
  pointed at `model-cohere-499888924f5f` or given the files via `VT_MODEL_DIR`.

## [1.4.1] — 2026-10-11

### Added

- **The formatter backend can be fetched on demand instead of dead-ending.** With
  the formatter enabled and no `llama-server` present, the app previously had
  nothing to offer. The first-use prompt and the `formatter-download` verb now
  install a pinned, SHA-256-verified build from our own pre-release
  (`tool-llama-server-b11429`) into the app's data directory, stating the size
  (18.5 MiB) before anything downloads. `VT_FORMATTER_BINARY` remains the
  bring-your-own escape hatch and is still searched first; `PATH` is still last.
  A build is accepted only as a *set* — the executable plus the DLLs it imports —
  because the upstream Windows `llama-server.exe` is a ~9 KB stub that resolves
  without its siblings and then fails to start. `doctor` reports what resolved,
  from where, and which members are missing; so does the error message.
  This fetch is **Windows x64 only**, matching the pinned artifact: on Linux and
  macOS nothing is downloaded, and the message and `doctor` point at the package
  manager (`pkgs.llama-cpp`) or `VT_FORMATTER_BINARY` instead.
- **A meeting capture can be given an opt-in ceiling, `VT_MEETING_MAX_SECONDS`**
  (seconds, ≥60). Unset is unchanged: no timer, no log line. When set, a
  control-API-started meeting is stopped at the deadline with the reason logged,
  cancelled by a normal `meeting-stop`, and generation-guarded so a timer from one
  meeting can never stop the next.
- **`speakers` and `hotkey` values are capped at 4096 characters** by the control
  API, rejected with the limit in the message rather than truncated, so a same-user
  client cannot make the engine store or parse a ~1 MiB string.

### Fixed

- **Config and dictionary writes are atomic, durable, backed up and owner-only.**
  Both writers use a same-directory `mkstemp` temp (0600, pid+random), `fsync`
  before `os.replace`, and create their directories 0700 — so a crash or a second
  engine instance can no longer truncate the user's config or race the old fixed
  `config.yaml.tmp`. An unparseable dictionary is preserved as `.corrupt-*` and
  reported instead of making every later CLI `add`/`remove` raise, and a zero-byte
  config is treated as damaged rather than silently overwritten with defaults.
- **The Windows build no longer takes `llama-server.exe` from `PATH`.** The
  artifact was decided by the build machine's environment — and on Windows an
  empty or `.` `PATH` entry means the current directory — so it is now resolved
  only from `VT_LLAMA_SERVER_ASSET` or a fixed path, with `VT_LLAMA_SERVER_SHA256`
  verified when supplied, a hard failure on a set-but-unusable override, and a
  loud warning instead of a silent skip when nothing is pinned.
- **The eval scorers redact machine paths in the generator**, rather than the
  committed JSON/HTML being hand-edited, and `_safe_relpath`'s fallback is a
  placeholder instead of the absolute path it used to return — which was exactly
  the Windows cross-drive case where the redaction silently failed.
- **The first dictation after a cold start is no longer silently unformatted.**
  The elapsed-time backstop in `formatter.format_text` counted the backend's
  startup — process spawn and weights load, seconds for a 462 MiB GGUF — against
  the 3 s request budget, so it threw away a correct rewrite and returned the
  original text. It now warms the backend *outside* that clock and re-checks
  availability first, so a warm that failed cannot cost a second full spawn
  attempt. Pinned by
  `tests/shared/test_formatter.py::test_guardrail_6_a_cold_backend_is_not_charged_for_its_own_startup`,
  which failed against the previous code.
- **The formatter no longer calls a healthy server dead when the response body
  arrives in its own TCP segment** — the reader stopped at the end of the
  headers, so `/health` looked unhealthy and the formatter silently never came
  up. `timeout_s` is also a whole-request budget now instead of an idle timeout
  (a peer that kept sending reset it forever), responses are capped at 4 MiB, and
  a chunked response says so instead of surfacing as a JSON parse error.
- **IPv6 works in attach mode.** `http://[::1]:port` was unreachable — the
  transport was IPv4-only and the `Host:` header unbracketed. An IP literal is
  still dialled without a resolver; a *name* now resolves across both families
  instead of IPv4 only.

### Security

> A full audit of the 2026-10-10/11 security work — what was verified, what was
> pre-existing that it missed, and what is deliberately left open — is in
> the 2026-10-11 audit.

- **The optional LLM polish pass can no longer POST your transcript to another
  host by default.** `VT_VLLM_URL` was used as-is, so a copied config or a typo
  aimed at a remote box sent the dictation there over the network — in the clear
  for `http://`. It now refuses anything that is not `http(s)://` on this machine
  unless `VT_VLLM_ALLOW_REMOTE=1` is set, decided without a resolver, and *before*
  any connection (the `/v1/models` discovery probe included); the refusal names the
  flag and the pipeline still falls back to the ASR text. Loopback needs no
  configuration. A remote `https://` endpoint is allowed, because `urllib` speaks
  TLS — unlike the formatter's hand-rolled transport, which stays `http://` only.
  Pinned by `tests/shared/test_slm_loopback.py`.
- **The optional LLM polish pass can no longer hand your transcript to a proxy.**
  `urllib.request` reads `http_proxy` / `HTTPS_PROXY` / macOS `_scproxy`, none of
  which can tell `localhost:8000` from the open internet, so on a machine with a
  proxy configured the dictation was forwarded to it — while the app went on
  reporting that it talks only to `127.0.0.1`. It now uses a proxy-free opener.
  Pinned by `tests/shared/test_slm_loopback.py`, which stands up both a local
  endpoint and a proxy and asserts only the endpoint is used. Its model-name
  discovery also queried a hardcoded port 8000, so it silently ignored
  `VT_VLLM_URL`; it now derives the models URL from it.
- **Attaching to an `https://` formatter URL is refused rather than silently
  posted in cleartext to port 80** — there is no TLS in this transport, and
  `urlparse` leaves the port unset for `https`. `available()` reports such a URL
  as unavailable too.
- **The formatter now talks to loopback and nothing else.** A
  `VT_FORMATTER_SERVER_URL` naming another machine is refused unless
  `VT_FORMATTER_ALLOW_REMOTE=1` is set, so a copied config or a typo cannot
  stream your transcripts to another host in the clear. Turning it on is plain
  `http://`, so tunnel it.
- **A local process that takes the formatter's port is caught, *if* it takes it
  exclusively.** The port is now picked at random instead of sequentially, and a
  healthy answer is not trusted until the child has had time to attempt its own
  bind and is still running — which catches a squatter whose bind made
  `llama-server` exit. It does **not** catch one that sets `SO_REUSEPORT` and
  shares the port: cpp-httplib sets that option itself, so the child's bind
  succeeds and the child stays alive. This is a local trust boundary rather than
  authentication, and a process on the same machine can intercept the
  transcript; [`docs/TODO.md`](docs/TODO.md) records the verified extent of it
  and the AF_UNIX fix.
- **The ASR model loader no longer searches the launch directory.** `load_model`
  accepted `<cwd>/models/cohere` as a local snapshot on the strength of a
  `model.safetensors` alone and then loaded it with `trust_remote_code=True`, so a
  `config.json` plus a `modeling_*.py` dropped next to wherever the app was
  started from executed as the user. The search is anchored to the frozen bundle,
  the checkout and the per-user data dir now; `transcribe_cohere._candidate_model_dirs()`
  is pinned by `tests/shared/test_audit_regressions.py`.
- **The Cohere `config.json` and processor configs are in the digest map.** The
  four `.py` modules were pinned but the JSON that *names* them was not, and
  `config.json` carries the `auto_map` that `trust_remote_code=True` resolves — a
  rewritten `config.json` could point at any module without changing a pinned
  hash. All three are now pinned, verified byte-identical to the HF snapshot the
  pinned revision names.
- **Model-bundle tar extraction refuses symlink and hardlink members.** The
  no-`data_filter` fallback (Python 3.10.0–3.11.3) validated only `member.name`,
  so a symlink member pointing outside the destination followed by a regular
  member written through it escaped the guard entirely (CVE-2007-4559). Only
  plain files and directories are extracted now; the same check covers both the
  local-bundle and the split-part installers.
- **The dictionary loader no longer reads dictionary files from the working
  directory.** `post_processor.load_merged_dictionaries` began its candidate
  lists with CWD-relative paths, so a `config/dictionary.yaml` in the directory
  the app was launched from silently overrode the user's substitutions — and, in a
  checkout, shadowed the file the dictionary CLI writes. Every candidate is
  anchored to the checkout root or the per-user data dir, matching what
  `t2.get_config_file` already did.
- **The control API's TCP endpoint file is written by rename, not truncation.**
  It lives in the shared temp dir, so `os.open(..., O_CREAT | O_TRUNC)` followed
  whatever a local attacker had put at that name: a symlink meant an arbitrary
  victim file was truncated and overwritten, and a pre-created world-readable
  file exposed the 256-bit token until the `chmod`. A private `mkstemp` plus
  `os.replace` swaps the name instead. The reader also rejects a JSON `true` port
  and a non-string host.

## [1.4.0] — 2026-10-11

### Added

- **The on-device formatter's first-use prompt states the model size before it
  downloads.** Enabling the formatter (`formatter: on`) and dictating once is
  wired to fetch the ~462 MiB S1-mini Q4 GGUF through the same verified split-xz
  path the ASR uses, on a background thread, so dictation is never blocked. The
  prompt names the model exactly as its licence requires - **"S1-mini" by
  "Superwhisper"** (Apache-2.0 plus an additional naming term; the full text and
  provenance are in `config/licenses/`). Both the formatter (`model-formatter-34add00a48a2`)
  and meeting-mode diarization (`model-diarization-24615ee884c8`, with the VoxCeleb
  English ERes2Net embedding) are published as verified GitHub Release bundles.
- **List formatting (`structure_mode`).** Spoken enumerations become real
  lists: "I can list them like: Thing one. Thing two. Thing three." now comes out
  as a bulleted list, and spoken "new line" / "new paragraph" / "bullet point"
  become the layout they name. Three modes — `off` (default), `inline` (markers
  only, never a newline) and `blocks` (real bullets, for pasting) — set from the
  settings modal in either frontend, the `structure` control verb, or the config
  file. Typed output is automatically downgraded from `blocks` to `inline`,
  because a newline is an Enter keypress in whatever window has focus.
- **Microphone pauses are no longer thrown away.** The micro-batcher cuts a chunk
  in silence (a real pause) or at an energy trough (a weaker one) and used to
  lose that boundary when stitching. The boundary now travels with the text as an
  in-band control character: in `blocks` mode a clean silence cut is a paragraph
  break and a forced cut is a line break, while `off` and `inline` flatten both to
  a space, so the default output is byte-identical to before.
- **`cleanup_mode`: three levels of cleaning.** `off` keeps every word (no
  hallucination stripping, no filler removal, no correction rewriting — verbatim),
  `artifacts` removes noise only (a `"Thank you."` hallucinated from a one-second
  clip, filler, stutters, trailing mutterings) while leaving anything you corrected
  verbatim, and `full` — the default, and what shipped before — also resolves
  self-corrections. Settable from the settings modal in either frontend, the
  `cleanup` control verb, or the config file. Number/date formatting, the
  dictionary, casing and the punctuation preset are separate settings and are not
  gated by it. See [`docs/cleanup_modes.md`](docs/cleanup_modes.md).
- **Meeting mode: who spoke, and where the transcript goes.** Meeting capture
  (off by default) is a long, non-injecting recording transcribed in the
  background when you stop it. Three diarization settings label the speakers
  (`diarization: on`; `off` never loads the model and transcribes as one
  speaker), hint the expected count (`diarization_speakers: auto` or `2`–`8`),
  and choose the model bundle (`diarization_model`). All three are on the settings
  modal in both Python frontends, the control API and the config file. The
  finished transcript is written to a repo-local, gitignored `<repo>/meetings/`
  by default (`meeting_output_dir`; `VT_MEETING_OUTPUT_DIR` wins) as plain text,
  one JSON object per turn, or a Markdown document (`meeting_output_format`).
  Speaker names are an ordered, editable list on the meeting screen — per-meeting
  transcript metadata rather than app configuration — and the same map is
  scriptable through the `speakers` control verb.

### Changed

- **sherpa-onnx is pinned to ≥ 1.13.3 so Cohere Transcribe's ONNX path can load.**
  The devshell shipped 1.12.25, which has no Cohere support at all. A second,
  narrow nixpkgs input supplies only `sherpa-onnx` 1.13.3 (the newest build against
  the locked glibc 2.42), so a full nixpkgs bump — which would move `torch` — is
  not needed: `torch` stays 2.10.0. This makes the toolchain *capable* of the int8
  ONNX path; the ASR backend that would use it is **not** implemented. The
  override also takes `sherpa-onnx`'s own bundled `onnxruntime` from that input
  (1.26.0, replacing the 1.24.4 the older `sherpa-onnx` used) — one library, one
  owner, shared by the ONNX path and diarization, so the two cannot diverge.
- **Parakeet TDT 0.6B v3 is selectable, but Cohere stays the default.** The
  bake-off is recorded in [`docs/asr-bakeoff.md`](docs/asr-bakeoff.md): Parakeet is
  ~5× faster and ~3× smaller in memory, but loses every accuracy slice (2.65 % vs
  4.93 % whole-clip WER; 3.35 % vs 9.52 % through the shipped pipeline). Set
  `model_backend: parakeet` in the config file to try it.

### Fixed

- **"Reset to Defaults" now takes effect immediately.** It re-published only some
  of the settings the post-processor keeps its own copy of, so the punctuation
  preset kept the old value until the next launch even though the config file had
  already been written. Reset now re-publishes every runtime copy (punctuation,
  serial, spell, number, structure, cleanup, formatter) in the same order a config
  load does.
- **A clipboard tool can no longer hang a transcription.** The Linux sink ran
  `wl-copy` (or `xclip`) through `subprocess.run` with no timeout, and `wl-copy`
  keeps *serving the selection* instead of forking away on some setups
  (wl-clipboard 2.3.0 blocks indefinitely in a headless-ish Wayland session). The
  copy path now gives the tool a short leash and treats "still holding the
  selection" as a successful copy, because the payload has been handed over. The
  same unbounded call lived in the e2e suite's own sink, where it hung
  `pytest tests/e2e` on this machine.

- **Verbal self-corrections no longer corrupt the sentence.** The demo the README
  and blog advertise — "remind me tuesday no wait make that wednesday …" — came
  out as "remind make that wednesday …", losing "me tuesday" and leaving the
  marker "make that" in the text. Chained markers now resolve as one retraction,
  the words around a retracted value are preserved, and a bare "no" ("Tuesday,
  no, Wednesday") is supported but only when both values are the same kind of
  thing, so "please make that happen" and "there is no Wednesday meeting" are
  left alone.
- **Enumerations survive.** "Thing one. Thing two. Thing three." was rewritten to
  "Thing one. Thing two thing three." because the cardinals `two/three/four/five`
  were listed as dangling prepositions; "One. Two. Three." became "One. 23.".
- **A list cue keeps its capital.** The colon in "I can list them like: Thing
  one" no longer lowercases the first item.
- **Spoken quotation marks are rewrapped.** "he said quote hello unquote" becomes
  `he said "hello"`; a lone "quote" is never touched.

## [1.3.1] — 2026-10-08

### Changed

- **Repository layout / developer experience.** The five verb entry points moved
  out of the repo root into `scripts/`: `./scripts/setup.sh`, `run.sh`, `test.sh`,
  `build.sh`, `clean.sh`, plus the Windows `.bat`/`.ps1` equivalents (including
  `run_wsl.bat` / `setup_wsl.bat`). `TODO.md` moved to `docs/TODO.md` and
  `icon.ico` to `packaging/icon.ico`. The repo root now opens on the README
  instead of ~40 loose files.
- **Dependencies consolidated into `pyproject.toml`.** The root
  `requirements.txt`, `requirements-dev.txt` and `pytest.ini` were removed; the
  dependency list already lived in `pyproject.toml`. POSIX setups now install the
  project (`pip install -e ".[dev]"`), while Windows keeps its offline
  `platforms/windows/requirements*.txt` for the bundle build.

### Fixed

- **Hero demo GIF regenerated from the real UI.** The previous `vt-demo.gif` had
  drifted into a hand-drawn mock (badge chips, a fictitious title bar) that
  matched nothing in the app. It is now rendered from the actual ratatui layout in
  `tui-rs/src/ui.rs`, with a build-time assertion that no line is clipped.

## [1.3.0] — 2026-10-07

### Added

- **User-configurable push-to-talk binds.** The record trigger is no longer
  hardcoded to `Alt+Shift`: bind any number of chords from one OS-neutral,
  single-source-of-truth key table, across Linux, native Windows, WSL and macOS.
  Manage them with the new `hotkey` control verb
  (`hotkey add ctrl+shift`, `hotkey remove alt+shift`, `hotkey keys`, `hotkey
  reset`) or the new **Settings → Push-to-Talk Keys** picker in the ratatui
  frontend. A backend that cannot honour a change reports so rather than
  silently keeping the old chord.
- **Standalone Windows release.** `VoiceTranscriber-windows-x86_64.zip` is
  attached to releases — a self-contained bundle needing no Python install. It
  prompts to download the model on first launch, or reads a local
  `models\cohere\` folder.
- **The control API now works on native Windows.** Windows 10+ supports `AF_UNIX`,
  but stock CPython never exposes `socket.AF_UNIX` (bpo-33408), so the engine now falls
  back to a loopback TCP transport: `127.0.0.1` only, an OS-assigned port, a per-run token
  required on every request, and host/port/token published to a `0600` per-user endpoint
  file. The verbs and reply shapes are unchanged. The ratatui frontend remains Unix-only,
  so Windows keeps the Rich TUI.
- **Pluggable backend registry.** The `model_backend` config option is now read,
  validated against a single backend registry, persisted, and reported clearly if you name a
  backend that does not exist. `transcribe2.set_backend()` now properly switches backends
  with zero overhead on startup.
- **Launch visual assets & interactive showcase.** Added a hero demo GIF, terminal-UI and
  settings renders, a system-architecture diagram, and a 1280x640 social card.
  The README now showcases a 30-second quickstart, quantitative benchmarks, and formatting mode presets.

### Fixed

- **The Rich TUI crashed on startup.** `_sync_tui_state` always passed `hotkeys=` to the
  frontend, but only the ratatui TUI accepted it — so every launch that used the Rich TUI
  died with `TypeError: unexpected keyword argument 'hotkeys'` before the model began
  loading. That is the default frontend on native Windows, and it is also the no-TTY
  fallback. Found by running a built AppImage, not by a test: every CI job that reaches the
  call site picks the ratatui frontend. There is now a test asserting the two frontends
  stay interchangeable, plus one that runs the real call site against the Rich TUI.
- **macOS: `doctor` crashed when checking Accessibility permissions.**
  `check_hotkeys_and_permissions` did `from platform.macos.hotkeys import ...`,
  an absolute import that resolves to the *stdlib* `platform` module ("'platform'
  is not a package"). It is now loaded through the HAL, like every other backend
  access. Linux never hit it because the branch is `darwin`-only.
- **Three settings in the config file were silently ignored.** `language`,
  `wait_for_model_on_startup` and `enable_slm` are module globals, but the
  config loader assigned to them without declaring them `global`, so it wrote to
  throwaway locals. `language: fr` did nothing, and saving the config then wrote
  `language: en` back over the file.
- **`reset_terminal()` raised `UnboundLocalError` on every call** and was
  swallowed by its enclosing `except`, so the terminal/clipboard reset did
  nothing. It used `sys.platform` before a later `import sys` made `sys` local.
- **The TUI's output-mode cycle invented modes the engine does not have**
  (`paste`, `paste_terminal`), showing a setting that did not exist and then
  snapping back.
- **A transcription could be lost while a settings/mic/theme modal was open** in
  the ratatui frontend, and the block counter could advance for a block that was
  never shown. Modals now buffer pending output.
- **The notification overlay could break or be injected into.** It built a
  Python script by string interpolation and ran it with `python -c`; a `"` in
  the text broke it. Values are now emitted as `repr()` literals. Its list of
  child processes was also shared between threads without a lock.
- `AGENTS.md` claimed a specific verb count for the control API while the same
  paragraph said not to hardcode it. The count is gone.

### Changed

- **The platform table now says what is actually proven.** Linux is marked
  *Verified* (run end-to-end on real hardware, daily); Windows, WSL2 and macOS are
  marked *Supported, unit-tested*. A short "what verified means here" section
  states per platform what is and is not exercised — including that the WSL
  PowerShell bridge has never executed, because CI has no `powershell.exe` — and
  the same note sits at the top of the Windows, WSL and macOS guides. It also says
  what to send in an issue, so a first-run failure is treated as a bug in the claim
  rather than as user error.
- **A linter now runs in CI.** `ruff` (configured in `pyproject.toml`) and
  `shellcheck` gate the Linux job and ship in the dev shell, and the dev-shell
  banner moved to `stderr` so `nix develop --command ... --json` produces clean
  output. `ruff format` is deliberately not enforced.
- Internal planning documents moved to `docs/archive/` (including the launch
  and readiness plan, which is a record of how this was validated rather than a
  user-facing document).
- CI now builds the Rust frontend (`nix build .#vt-tui`) in the Linux job. The
  crate is Unix-only and nothing else compiled it, so a broken frontend build or
  a failed `vu` parse previously stayed invisible until release.
- Documentation: added `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`,
  this changelog, issue/PR templates, and a companion blog post
  (the launch blog post).

## [1.2.1] — 2026-10-05

Platform unification, package namespacing, and audio resilience.

### Added

- **Reset Microphones** — recover a microphone that was plugged in later or was
  held by another application at startup, without restarting the app
  (settings modal, or the `rescan-mics` control verb).
- **Muted-microphone guard** — a muted PipeWire source opens cleanly, reports
  sane channels and then records pure silence (the *"no audio input detected"*
  symptom). `doctor` now detects it, `doctor --fix` repairs it, and the app warns
  on startup.
- **Live multi-microphone VU metering** — the mic picker meters every visible
  device at once, so you can see which one is actually hearing you.
- **Multi-tier personal dictionary** — a shipped `config/dictionary.yaml` plus a
  gitignored `config/dictionary.local.yaml`, with hot reloading.
- **Time-saved statistics** — persistent all-time totals, typing-WPM estimation
  and TUI badges.
- **Interactive preset switcher** — a dedicated modal for dictation styles.
- **WPM configuration** in the settings modal.

### Changed

- **Package namespacing:** the codebase now lives under
  `src/voice_transcriber/`, which eliminates the stdlib `platform` shadowing for
  good; the previous flat module paths remain as backward-compatible shims.
- **One verb = one script:** `./scripts/setup.sh`, `./scripts/run.sh`, `./scripts/test.sh`, `./scripts/build.sh`
  and `./scripts/clean.sh` (plus Windows `.bat`/`.ps1` equivalents) dispatch to a single
  shared runner, `tools/vt_dev.py`.
- Live kernel modifier resolution on Linux, and spoken-date formatting.

### Fixed

- Bluetooth headsets: the WirePlumber hands-free autoswitch setting is now
  snapshotted and restored on exit instead of being permanently edited.
- Spoken dates now format as ordinals (`"October twentieth"` → `"October 20th"`).

### Security

- Hardened IPC socket and log-file permissions, sanitized PowerShell bridge
  invocation, and removed a blind `pkill` from the tooling.

## [1.2.0] — 2026-09-28

### Added

- **Out-of-process Control API** — drive the engine over a UNIX socket
  (`start`, `stop`, `toggle`, `wait`, `status`, `mics`, `set-mic`, settings
  verbs), with `main.py` itself as the client. Settings deliberately remain
  terminal-only.
- **Cross-platform mouse mode** — middle-click push-to-talk, and (Linux)
  left+right → `Enter` plus tap-through middle click.
- **Post-processor:** three number modes (`auto`/`digits`/`words`), serial
  numbers / NATO / spell-command formatting, and zero synonyms.
- **Context-aware homophone disambiguation** with triggers and guards.
- **Dictionary CLI** (`src/dictionary.py`) for add/remove/list/test/path.
- **Reset to Defaults**, and preset-style previews in the settings modal.
- Per-platform requirements docs, a Control API reference, and an agent guide.

### Changed

- The settings modal is now the single configuration entry point.
- Mouse push-to-talk is off by default.

### Fixed

- Windows: execution-policy and `MAX_PATH` errors in the setup scripts.
- Windows CRLF double-enter in keystroke injection.

## [1.1.1] — 2026-09-26

### Fixed

- Reduced post-release latency by ~320 ms (fast tokenizer decode, responsive mic
  stop, FPU flush).
- Added a model-asset download fallback.

## [1.1.0] — 2026-09-26

### Added

- Windows, WSL and Linux parity, with a 1:1 TUI across platforms.
- Interactive microphone picker with a live VU meter, plus settings and theme
  pickers.
- Tiered tests (`shared` / platform / `e2e`) and a cross-platform CI matrix.
- Fast auto-type mode via Win32 `SendInput`.

### Changed

- Removed the Hugging Face token requirement from the runtime.

### Fixed

- Windows: recording startup delay, a recording crash, clipped push-to-talk
  starts, and unreliable auto-typing.

## [1.0.3] — 2026-09-09

### Added

- Repo-first model installation with `SOURCE.json` provenance.

## [1.0.2] — 2026-09-08

### Added

- Secret-free release workflow; the model is fetched from GitHub release assets
  so no Hugging Face account is needed.
- Non-blocking model load — recording starts immediately.

## [1.0.1] — 2026-09-08

First tagged release: offline Cohere ASR, global `Alt+Shift` push-to-talk with a
hands-free latch, streaming VAD, the English post-processor, and text injection
on Linux.

[Unreleased]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.7.4...HEAD
[1.7.4]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.7.3...v1.7.4
[1.7.3]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.7.2...v1.7.3
[1.7.2]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.7.1...v1.7.2
[1.7.1]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.7.0...v1.7.1
[1.7.0]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.6.0...v1.7.0
[1.6.0]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.5.0...v1.6.0
[1.5.0]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.4.4...v1.5.0
[1.4.4]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.4.3...v1.4.4
[1.4.3]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.4.2...v1.4.3
[1.4.2]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.4.1...v1.4.2
[1.4.1]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.1.1...v1.2.0
[1.1.1]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.0.3...v1.1.0
[1.0.3]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.0.2...v1.0.3
[1.0.2]: https://github.com/jjamesmartiin/voice-transcriber/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/jjamesmartiin/voice-transcriber/releases/tag/v1.0.1
