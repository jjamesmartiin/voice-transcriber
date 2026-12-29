# AGENTS.md

Guidance for coding agents and LLM tools working in this repository.

## What this is

A voice-dictation engine: global push-to-talk hotkeys, streaming VAD, a Cohere
ASR backend, an English post-processor, and real-time text injection. One shared
core (`src/`) behind a Hardware/OS Abstraction Layer, three hosts: **Linux**,
**native Windows**, and **macOS**. (Windows-via-WSL2 support was removed — the
`wsl` platform, its PowerShell bridge and `tests/wsl/` are gone; do not re-add
them without a real host to verify on. The *Linux* build does run inside WSL,
with no Windows-side helper: see `docs/wsl.md`, `platform/linux/wsl.py` and the
`tools/wsl_sim/` look-alike.)

**Start with `docs/PLAN.md`: it is the only active work list.** Anything in
`docs/TODO.md` is reference, not a task list. Old plans and audits that code
comments mention by name are in git history, not in the tree.

`README.md` is the user-facing guide. `docs/architecture.md` covers internals.
`docs/control_api.md` is the programmatic interface — read it before scripting
the app. `docs/releasing.md` is the release runbook — read it before cutting a
release or touching `.github/workflows/release.yml`.

## Driving the app (do this instead of faking hotkeys)

Start recording, change settings and read results back through the control API:

```bash
python src/main.py help --json       # machine-readable verb catalogue (works offline)
python src/main.py start             # with an instance running
python src/main.py stop
python src/main.py wait --json       # includes last_transcription
```

> `help` and `doctor` are the only verbs answered locally. Every other verb —
> including `status` — is a pure transport client (`send_command` / `cmd_cli`
> in `src/voice_transcriber/control.py`) and returns
> `ok: false, "no running Voice Transcriber at <sock>"` when no engine is up.
> There is no offline fallback: verified with
> per-user state present but no engine. Start an instance first (or set
> `VT_CONTROL_SOCKET`). `doctor --fix` runs locally too, so it can repair a muted
> default microphone with no engine running.

`help --json` is the source of truth for the verb surface, carrying `choices` /
`required` / `toggles` per verb. It is served locally from
`src/voice_transcriber/control.py`, so it
works with no engine running. Do not hardcode the verb list or its length in docs
— read the catalogue.

> **Windows uses a different transport, not a different API.** Stock CPython on
> Windows never exposes `socket.AF_UNIX` (bpo-33408), so the engine binds
> loopback TCP instead (token-authenticated, `127.0.0.1` only, port and token
> published to a per-user endpoint file) and the verbs are identical. The
> **ratatui frontend** remains Unix-only — the `tui-rs` crate imports
> `std::os::unix` — so a Windows instance uses the Rich TUI. See
> `docs/control_api.md` and `docs/TODO.md`.

Use this for tests too. `tests/shared/test_control.py` shows the pattern.

## Running tests

Tiers: `tests/shared/` (all platforms, model-free), `tests/{linux,windows,macos}/`
(one platform each), `tests/e2e/` (needs model weights + audio, local only).

```bash
./scripts/test.sh                      # shared + this platform (auto-detects Linux/macOS)
./scripts/test.sh shared
./scripts/test.sh e2e
nix develop --command env VT_PLATFORM=linux python -m pytest tests/shared tests/linux tests/windows tests/macos -q
nix develop --command python -m pytest tests/shared/test_control.py -q   # fastest loop
```

There is no `python` on the host PATH — use `nix develop --command python`.

The Rust frontend builds and is checked with:

```bash
nix build .#vt-tui --no-link --print-out-paths
```

## Gotchas that have actually bitten

- **Prerequisites live in ONE release, keyed by content not by tag.** `release.yml`
  attaches only the app assets; the ASR weights, the formatter's weights and the
  pinned `llama-server` all live in the shared `PREREQUISITES` release
  (`PREREQUISITES_TAG` in `src/voice_transcriber/releases.py`, so the releases
  list has one entry for all of them instead of one per model revision). Assets
  are named for the revision or upstream pin they carry and each bundle has its
  own manifest, so a bundle for another revision 404s on its manifest rather than
  being served in its place. Publish with `scripts/publish_model_bundle.sh`
  (weights) and `scripts/publish_llama_server_bundle.sh` (the backend), which read
  their constants out of the modules — so they cannot drift from the client — and
  upload parts first, the manifest last. **Never delete a bundle's assets** to
  tidy the release: they are the runtime download path for every app built
  against that revision. Do not hand-upload weights to a version tag: the client
  never reads them there. See `docs/releasing.md`.

- **Nix flakes only see git-tracked files.** A new file in `src/` that is left
  untracked is **excluded** from `nix build` / `nix run` even though the working
  tree has it. That ships a build where `main.py` imports a module that does not
  exist (`ModuleNotFoundError`). Always `git add` new source files before
  building or claiming a Nix build works.
- **`result/` is stale until rebuilt.** It is a symlink to the last `nix build`;
  a binary there can predate the current source. Rebuild, don't trust it.
- **`models/` and `dist/` are gitignored.** No weights in a fresh clone; they are
  auto-downloaded on first launch (~2.8 GB down, ~4 GB on disk). Release assets
  include `VoiceTranscriber-windows-x86_64.zip` built in CI (`windows-latest`);
  locally on Linux/POSIX, PyInstaller cannot cross-compile Windows EXEs.
- **`config/config.yaml` is a real user config** (untracked). Tests must
  monkeypatch `t2.CONFIG_FILE`; never let a test or a manual command write the
  user's live settings. If you drive the app by hand, restore what you changed.
- **Don't `pkill -f "src/main.py"`.** The pattern also matches the shell running
  your command. Use `ps -ef | grep -F` and kill by PID.
- The user may have their own instance running. Check `ps -ef | grep -F main.py`
  before launching another engine, and prefer `VT_CONTROL_SOCKET` to isolate.

## Invariants to preserve

- **The settings modal is the only configuration entry point.** There is
  deliberately **no global hotkey** for it (a system-wide settings shortcut fires
  while the user types elsewhere). Terminal keys are exactly: `Space`/`Enter`
  record, `s`/`S`/`,` settings, `r` reset, `q`/`Esc`/`Ctrl+C` quit. `i` and `M`
  were removed on purpose — do not re-add per-frontend aliases.
- **Global hotkeys are only** the configured push-to-talk **binds** (default
  `Alt+Shift`), `Space` while holding (hands-free latch), and the middle mouse
  button. The latch semantics live in `BaseHotkeyManager.latch_release`. Binds
  are user data, not code: the vocabulary and the per-platform code tables live
  in one place (`voice_transcriber/keybinds.py`) so the backends cannot drift,
  and a backend that cannot honour a change returns `False` from `set_binds`
  rather than silently keeping the old chord.
- **The HAL is the only place that branches on OS.**
  `src/voice_transcriber/platform/__init__.py` detects;
  `src/voice_transcriber/hal.py` is the façade (`src/hal.py` is a compat shim).
  Never branch on `sys.platform` elsewhere.
  An unknown `VT_PLATFORM` is a hard error by design.
- **`platform` shadows the stdlib module.**
  `src/voice_transcriber/platform/__init__.py` has a
  shadow guard; import the façade (`hal`), not the package directly.
- **The engine is authoritative.** The ratatui frontend is a pure view + input
  device; it must not own state. Python owns hotkeys, audio, ASR, config.
- **Replies to the control API must never block the engine** and a malformed
  request must never raise into the app — `ControlServer` guarantees this.
- **Nothing may block the hotkey or UI threads** on model loading; recording
  starts immediately and transcription waits on `_model_ready_event`.

## Conventions

- **One verb = one script.** The five verbs (`setup`, `run`, `test`, `build`,
  `clean`) each have one entry point under `scripts/`: `scripts/<verb>.sh` (POSIX)
  and `scripts/<verb>.bat` (Windows). The `.sh` detects the toolchain
  (`nix` | `linux` | `macos`) and execs `platforms/<toolchain>/<verb>.sh`. The verb
  **body** lives once in `tools/vt_dev.py` (stdlib-only, shared by
  Linux/macOS/Windows); the Nix toolchain
  uses the flake (`nix run` / `nix develop` / `nix build`). Windows `.ps1` scripts
  bootstrap only (find Python, long paths, UTF-8) and call the same runner. Do not
  add venv/pip/model logic to a platform script. Structural pins:
  `tests/shared/test_posix_tooling.py`, `tests/windows/test_setup_tooling.py`,
  `tests/shared/test_vt_dev.py`.
- `src/` has no `__init__.py` (namespace package); tests add `src/` to
  `sys.path` via `tests/conftest.py`.
- Prefer reusing the existing setters in `t2.py` (they keep the post-processor
  in sync and persist config) over assigning globals directly.
- Docs are part of the change: `README.md`, the relevant
  `platforms/<os>/README.md`, `tui-rs/README.md` and `docs/` all describe
  behaviour that tests may pin. Stale docs are treated as bugs here.
- A backend that CI cannot execute (e.g. the Windows `SendInput`/`pynput` path)
  is pinned structurally instead, and untested host behaviour is noted in
  `docs/TODO.md`.
