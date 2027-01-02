# Offline & airgapped installs

The app and the model weights are distributed separately, on purpose:

| Piece | Size | OS-specific? |
| :--- | :--- | :--- |
| **App bundle** | ~1 GB (model-free) or ~6.8 GB (weights bundled) | **Yes** — one per OS |
| **Model bundle** | ~2.9 GB (split-xz) | **No** — identical on every OS |

The weights are plain files (`model.safetensors` + tokenizer + modeling code)
addressed by *model revision*, never by app release. The same model bundle boots
the Windows, Linux and macOS apps, so an airgapped deployment carries **one**
model bundle plus one app bundle per OS.

Everything the installer needs (`urllib`, `lzma`, `tarfile`, `zipfile`) ships
inside the app bundle, so an airgapped host needs **no extra tooling** — no
Python install, no `xz`, no `7z`, no `unzip`.

Every app release carries a `REQUIREMENTS.txt` naming the exact bundle tags that
build resolves (tag, base URL, manifest name, revision, per-file SHA-256) — for
the model bundles *and* the pinned `llama-server`. That file is the complete list
of what to mirror for a release.

---

## Normal first run (online)

Start the app. If no local copy of the weights exists, it downloads
`cohere-transcribe-<revision>.partN.xz` from the shared `PREREQUISITES` release
(the revision is in the asset name and manifest),
verifies each part's SHA-256, `lzma`-decompresses and concatenates them, extracts
the tar, checks `model.safetensors` against the pinned `SAFETENSORS_SHA256`, and
writes a `SOURCE.json` provenance file. After that it loads fully offline.

**On Windows that download is offered in a window first** (`setup_window.py`,
shown only when the weights are missing): *Download now* runs the steps above
with a progress bar, *I already have the files…* instead installs from a folder
you pick — the same verified `lzma`/`tarfile` path as the airgapped flow below,
so a USB stick works with no network at all. Either way the app then starts in
the same session; closing the window quits without starting the engine.
`VT_SETUP_WINDOW=0` disables the window, and with no tkinter available it is
skipped silently — startup then follows the paragraph above unchanged.

Location, in priority order:

1. `$VT_MODEL_DIR` (explicit override)
2. bundled `models/cohere` next to the app (only in a weights-bundled build)
3. `<repo>/models/cohere` when running from a git checkout
4. per-user data dir — `%LOCALAPPDATA%\vt\models\cohere` (Windows),
   `~/.local/share/vt/models/cohere` (Linux/macOS)

---

## What is local after the first install

After the required ASR weights are installed, every stage runs on the local
machine. Optional bundles (formatter weights, `llama-server`, diarization graphs)
are fetched only when you explicitly request/install them (`formatter-download`,
`diarization-download`, or an offline bundle):

| Stage | How it stays local |
| :--- | :--- |
| **ASR** | Loads the installed snapshot with `local_files_only=True`; no `huggingface.co` call, no HF token. |
| **Diarization** | `sherpa-onnx` reads the local ONNX graphs; VAD is energy-based, not a model. |
| **Post-processing** | Local regex/rule engine (retractions, fillers, numbers, dates, casing, custom dictionary). Both optional model-backed passes stay local by default: POSIX formatter spawn uses a private `AF_UNIX` socket in an owner-only `0700` directory (Windows spawn / attach use `127.0.0.1`), and the LLM polish pass (off by default) requires loopback for `VT_VLLM_URL`. Remote endpoints require `VT_VLLM_ALLOW_REMOTE` / `VT_FORMATTER_ALLOW_REMOTE`. |
| **Control API** | `AF_UNIX` socket, or a token-authenticated `127.0.0.1` TCP socket on native Windows — never a network listener. |
| **Settings / stats / logs / dictionaries** | Written under the per-user data dir, never into the read-only app bundle. |

There is **no telemetry, analytics, crash reporting, phone-home or update
check**. GitHub Releases is contacted only when you let it acquire the ASR
weights or explicitly install an optional bundle (and never automatically once
`VT_AUTO_DOWNLOAD_MODEL=0`).

---

## Airgapped deployment

### 1. Produce the model bundle (once, on a connected machine)

```bash
python scripts/prepare_model_release.py --model-dir <flat model dir> \
    --out dist/model --zip dist/model/cohere-transcribe-bundle.zip
```

Outputs the split parts, `SHA256SUMS`, and (with `--zip`) a single transportable
archive. See [`docs/releasing.md`](releasing.md) for the publish workflow.

### 2. Produce the app bundle for each target OS

Build the app **without** the weights — the model bundle supplies them.

```bash
# Windows
scripts\build.bat --no-model                        # -> dist/VoiceTranscriber/  (~1.1 GB)

# Linux
nix build .                                  # -> result/bin/vt (AppImage via nix bundle)

# macOS: run from source (platforms/macos/README.md)
```

### 3. Carry to the airgapped host

Copy the OS app bundle and the model bundle onto USB. On the target machine,
place the model bundle either:

* **directly**, as `model-bundle/` next to the executable (auto-detected) —
  for an **AppImage**, next to the `.AppImage` file itself (the runtime exports
  `$APPIMAGE`/`$APPDIR`, which the installer checks), or
* anywhere, and point at it with `VT_MODEL_SOURCE_DIR=<path>`.

`model-bundle/` may be:

* a **directory** holding `cohere-transcribe-<rev>.partN.xz` + `SHA256SUMS`, or
* a **`.zip`** (or `.tar[.gz|.xz|.bz2]`) containing them — the archive produced
  by `--zip` above.

### 4. Install

Launch the app. It sees the bundle before it ever touches the network, verifies
and assembles it exactly as the online path does, and installs to the per-user
model dir. Later runs load from disk with no removable media attached.

For a source checkout, the same code path is available directly. `src/` is not on
`PYTHONPATH` in the dev shell, and `python -m model_download` hits the re-export
shim — which never runs this module's `__main__`, so it exits 0 having done
nothing:

```bash
PYTHONPATH=src python -m voice_transcriber.model_download --from /media/usb/cohere-transcribe-bundle.zip
PYTHONPATH=src python -m voice_transcriber.model_download --verify-only   # hash-verify the local copy
```

### 5. Verify (optional but recommended)

* `SHA256SUMS` lists a digest per part; a mismatch aborts with **no partial
  install**.
* The extracted `model.safetensors` is checked against the pinned
  `SAFETENSORS_SHA256` in `src/voice_transcriber/model_download.py`.
* `SOURCE.json` records where the weights came from (`source_kind: "local"` for
  a bundle install), the revision, and the install time.

---

## Keeping a completely network-free host

* Set `VT_AUTO_DOWNLOAD_MODEL=0` to forbid any automatic network access.
* Setting `VT_MODEL_SOURCE_DIR` is **fail-closed**: if the bundle is missing or
  corrupt the install fails rather than silently falling back to the network
  (which would both defeat the airgap and reveal connectivity).
* `VT_MODEL_RELEASE_BASE` relocates the online source (e.g. an internal mirror).

---

## Building a weights-bundled (fully self-contained) app

If you would rather not carry a separate model bundle at all, bake the weights
into the app for that OS:

```cmd
scripts\build.bat            # Windows, bundles models/cohere (~6.8 GB)
```

The trade-off is size and per-OS duplication: the weights are re-copied into
every OS build, and the ~6.8 GB result exceeds GitHub's 2 GiB per-asset limit,
so it is a USB/physical-media artifact rather than a release asset.
