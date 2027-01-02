# Models, offline use and privacy

[← Back to the README](../README.md)

## Model Weights & Offline Operation

The default ASR backend is **Cohere Transcribe**
(`CohereLabs/cohere-transcribe-03-2026`, Apache-2.0, ~4 GB on disk / ~2.8 GB
download). An opt-in **Parakeet** backend is also registered (select it with
`model_backend: parakeet`; see [`docs/asr-bakeoff.md`](asr-bakeoff.md) for
the trade-off). Before loading, the app checks the model's code files against
known hashes and refuses changed ones (`VT_ALLOW_UNVERIFIED_MODEL=1` overrides).
Acquisition order for Cohere:

1. A local copy under `VT_MODEL_DIR`, `models/cohere/` (source run from a checkout) or the per-user data dir (`nix run`, packaged installs).
2. A per-user install dir (`%LOCALAPPDATA%\vt\models\cohere` on Windows,
   `~/.local/share/vt/models/cohere` elsewhere, or `$XDG_DATA_HOME/vt`).
3. **Auto-download of the Apache-2.0 GitHub release asset** — no Hugging Face
   account or token required.

Two optional models are registered bundles:

* **On-device formatter** - `"S1-mini" by "Superwhisper"`, a ~462 MiB Q4 GGUF
  (`superwhisper/s1-mini-GGUF`) run by a local `llama-server`. It is off by
  default for faster dictation. Enabling it can delay text delivery by several
  seconds while it formats the transcript locally. Enabling the
  formatter states that size and asks before anything downloads, and the backend
  itself is fetched the same way: `formatter-download` (or the first-use prompt)
  installs the pinned, SHA-256-verified `llama-server` into the app's data dir.
  That fetch is **Windows x64 only**, matching the artifact: on Linux and macOS
  install `llama-server` from your package manager (the Nix dev shell provides
  `pkgs.llama-cpp`) or point `VT_FORMATTER_BINARY` at an existing build — the app
  never downloads the Windows archive there. A `llama-server` on `PATH` is only
  picked up with `VT_ALLOW_PATH_LLAMA_SERVER=1` (a packaged app must not run
  whichever binary happens to be first on `PATH`; the Nix dev shell sets it for
  you), so on a distro install either export that or use `VT_FORMATTER_BINARY`.
  Bring your own build with `VT_FORMATTER_BINARY`, or attach to a server that is
  already running with `VT_FORMATTER_SERVER_URL`. Licensed Apache-2.0 **plus an
  additional naming term**; see
  [`config/licenses/S1-mini-Apache-2.0.txt`](../config/licenses/S1-mini-Apache-2.0.txt).
  The redistributed backend carries its own notices — see
  [`config/licenses/LlamaServer-NOTICE.txt`](../config/licenses/LlamaServer-NOTICE.txt).
* **Meeting-mode diarization** - the ~40 MB pyannote segmentation + 3D-Speaker
  graphs (`k2-fsa/sherpa-onnx`, MIT + Apache-2.0); see
  [`config/licenses/`](../config/licenses/). Run `diarization-download` (explicit
  consent, non-blocking) to fetch and SHA-256-verify them, or install offline /
  set `VT_DIARIZATION_MODELS`.

The bundles are published in one GitHub **pre-release** — the shared
`PREREQUISITES` release, so the releases list has a single entry for all of them.
The explicit `formatter-download` / `diarization-download` verbs (and the
formatter's first-use prompt, which states the size and asks first) fetch them;
optional bundles never download without consent. Weights can still be installed by hand under
the model directory (`VT_MODEL_DIR` is the Cohere override and is reused by an
optional model only when that model is already complete there; `VT_DIARIZATION_MODELS`
and `VT_PARAKEET_MODELS` override their own weights). The app degrades to
unformatted text / a single speaker rather than failing when optional weights are
absent. Every install writes a `SOURCE.json` next to the weights recording the
upstream repo, revision and sha256.

### Offline by design

The required ASR weights are the only thing fetched automatically, once, from a
**GitHub release asset** (not the Hugging Face Hub), with every byte verified by
SHA-256. Optional formatter/diarization bundles and the pinned `llama-server`
are fetched only when you explicitly request/install them. After installation,
the whole pipeline is local:

* **ASR** loads the snapshot from disk with `local_files_only=True` — no runtime
  `huggingface.co` call and no HF token.
* **Diarization** loads its `sherpa-onnx` ONNX graphs from the local model dir.
  (VAD is energy-based, not a downloaded model.)
* **Post-processing** — retraction parsing, filler/stutter cleanup, numbers,
  dates, casing, the custom dictionary — is a local rule engine (tens of
  microseconds). The optional LLM polish pass is off by default and, like the
  formatter, refuses to leave this machine: `VT_VLLM_URL` must name loopback
  unless you set `VT_VLLM_ALLOW_REMOTE=1`.
* **Control API** is an `AF_UNIX` socket (Linux/macOS) or a token-authenticated
  `127.0.0.1` TCP socket (native Windows) — never a network service.
* **No telemetry, analytics, crash reporting, phone-home or update check** of any
  kind. Nothing leaves the machine unless you enable a model download.

> The optional formatter talks over a private `AF_UNIX` socket on POSIX spawn
> mode (owner-only `0700` directory) and loopback `127.0.0.1` on Windows spawn
> or attach mode — nothing else. Pointing
> `VT_FORMATTER_SERVER_URL` at another machine is supported only with
> `VT_FORMATTER_ALLOW_REMOTE=1` — deliberately opt-in, because that path is plain
> `http://` and carries no encryption (an `https://` URL is refused rather than
> quietly sent in the clear, and `[::1]` is treated as local). If it has to cross
> a network, tunnel it (`ssh -L`, `stunnel`). See [`docs/TODO.md`](TODO.md)
> for the trust boundary this creates on a shared machine.
>
> The optional LLM polish pass follows the same rule through
> `VT_VLLM_ALLOW_REMOTE=1`. Unlike the formatter it speaks TLS, so a remote
> `https://` endpoint is allowed and encrypted; a remote `http://` one is not.

Set `VT_AUTO_DOWNLOAD_MODEL=0` to forbid even that first download, and point
`VT_MODEL_SOURCE_DIR` at a local bundle for a fully offline install. See
[`docs/offline_install.md`](offline_install.md).

### Language Support & Disclaimer

- **Primary / Officially Supported**: **English (`en`)**
- **Model Architecture**: The underlying acoustic weights (`CohereLabs/cohere-transcribe-03-2026`) support 14 languages: English (`en`), French (`fr`), German (`de`), Spanish (`es`), Italian (`it`), Portuguese (`pt`), Dutch (`nl`), Polish (`pl`), Greek (`el`), Arabic (`ar`), Japanese (`ja`), Chinese (`zh`), Vietnamese (`vi`), and Korean (`ko`).
- **English Pipeline Disclaimer**: Voice Transcriber is designed and optimized specifically for **English dictation**. The post-processor (verbal retraction parser like *"scratch that"*, filler-word removal, stutter collapse, number-to-digit conversion, homophone disambiguation, and casing) is written exclusively for English. Other languages can be specified via `VT_LANGUAGE` or `config.yaml` (`language: "<code\>"`), but English is the primary officially supported language.

> **Note for Windows testers:** `models/` is gitignored, so a fresh clone has
> no weights. First launch auto-installs them from the GitHub release asset
> (~2.8 GB down, ~4 GB on disk), which is the one slow step (a few minutes on a
> fast connection, longer on a slow one) before dictation starts.

## Privacy, Files & Uninstall

Voice Transcriber has no accounts, telemetry, analytics, crash reporting or
update check. Network access happens only for (a) the one-time required ASR
weights download on first run, unless `VT_AUTO_DOWNLOAD_MODEL=0`, and (b)
explicit optional downloads such as `formatter-download` or a manually invoked
diarization bundle install. `VT_FORMATTER_ALLOW_REMOTE` and
`VT_VLLM_ALLOW_REMOTE` are deliberate opt-ins for remote endpoints; by default
local services stay on loopback or a private `AF_UNIX` socket.

Everything created on disk lives under the per-user data directory
(`$XDG_DATA_HOME/vt`, `~/.local/share/vt`, or `%LOCALAPPDATA%\vt`) unless you
run from a checkout or override a path:

| File / directory | Contents | Remove to reset |
| :--- | :--- | :--- |
| `models/` | ASR weights plus optional formatter/diarization models and `SOURCE.json` | re-downloads on next launch |
| `audio_device_config.json` or `<repo>/config/config.yaml` | settings | settings reset to shipped defaults |
| `config/dictionary*.yaml` (or `<repo>/config/`) | personal/common dictionaries | personal vocabulary |
| `<repo>/config/personal/` | your private dictionary repository, if you [made one](configuration.md#keep-your-dictionary-in-a-private-git-repository) | that dictionary and its history |
| `stats.json` | lifetime words/time totals | all-time badge totals |
| `vt.log` (+ up to 3 rotated logs) | diagnostics, `0600` on POSIX | logs |
| `meetings/` | meeting transcript artifacts | saved meeting transcripts |
| `dictation-history/` | opt-in FLAC audio and transcript/correction pairs | saved dictation dataset |

**Dictation history is off by default.** Enable **Data: Dictation History** in
Settings, or run `vt history on` with the engine running.
`history off` stops saving future captures; it does not erase existing records.
The setting is saved per user. It is separate from diagnostic debug logging.

Each record contains `audio.flac` (mono 16 kHz, 16-bit PCM, lossless FLAC
compression) and `record.json` with final cleaned text, capture times, settings,
and a `corrected_text` field initially set to `null`. New records also contain
`asr_chunks`: original per-chunk recognition before product cleanup. The older
`raw_text` field is stitched, chunk-cleaned text before final cleanup; its stage
is identified by `raw_text_stage`. Older records do not contain the original
per-chunk recognition, and are not rewritten to invent it.
To label an error, listen to the audio and edit only `corrected_text`, for
example replacing `"Get ignored."` with `"Git ignored."`. Preserve the original
fields so model and cleanup errors can be compared. This does not monitor edits
in other apps, record outside dictation, train a model, or upload anything.

Failed or unfinished ASR chunks stop final text delivery and report an error.
With history enabled, the captured audio and available decoder chunks are kept
in an error-tagged record with failed chunk indices. Successful partial text is
not substituted for a complete dictation. Recording-owned audio/timestamps stay
attached to that capture even when another recording starts immediately.

Saving runs in a bounded background queue. Captures over five minutes, a full
queue, encoding failures, or the 1 GiB storage limit produce a warning and skip
the save; existing records are never automatically deleted. The limit includes
corrections. Move records elsewhere to free space. Forced exit may lose queued
records. Float samples are rounded/clipped to PCM16 before lossless compression;
audio is not further resampled, silence-trimmed, or encoded with a lossy codec.
Uncompressed PCM16 uses 1.92 MB/minute; actual FLAC size depends on the audio.

Files stay under the per-user data directory (`~/.local/share/vt/dictation-history`
on Linux, `%LOCALAPPDATA%\vt\dictation-history` on Windows), with owner-only
permissions on POSIX. `VT_HISTORY_DIR` can override the location. Tests use a
temporary location. `dictation-history/`, `dictation-history-exports/`, and log
files are Git ignored; use those directory names for datasets inside a checkout.

**Log privacy:** the default log level is `WARNING`, which does not record
transcripts. Setting `VT_LOG_LEVEL=DEBUG` *does* log dictated text (and copied
text) into `vt.log` for troubleshooting; turn it back off afterward and delete
the log if it contains sensitive speech. Clipboard contents are managed by the
committed desktop tools (`wl-copy`, `xclip`, `pbcopy`, Win32 clipboard); meeting
captures spill to a temporary file only above the configured threshold and the
temporary file is deleted on every finish/failure path.

**Uninstall:** remove the app itself with your install method
(`nix profile remove`, delete `vt-x86_64.AppImage`, uninstall from *Apps &
features* on Windows, or delete the checkout/venv; deleting a checkout also
deletes `config/personal/`, so back that up first), then delete the data
directory above if you also want to remove weights, settings, stats, logs and
transcripts. On Windows the uninstaller intentionally leaves
`%LOCALAPPDATA%\vt` and any hand-placed `models\` directory untouched.
