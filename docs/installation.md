# Installation and requirements

[← Back to the README](../README.md)

## Requirements

Read the **Common** table first — it applies to every platform — then the table
for the platform you are targeting.

### Common (all platforms)

| Requirement | Detail |
| :--- | :--- |
| **CPU** | `x86_64` or `arm64`. No GPU is required. An NVIDIA GPU is used when the installed PyTorch has CUDA support; the AppImage is CPU-only. |
| **RAM / Memory** | **8 GB minimum (16 GB recommended)**. Default model consumes ~4.7 GiB resident memory (RSS). |
| **Disk (running from source)** | ~4 GB for the Cohere weights (`model.safetensors` is 3.9 GB) plus ~1.5 GB for the Python environment. Budget ~10–12 GB during first-time archive decompression and extraction. |
| **Disk (standalone Windows release)** | ~1.1 GB for the model-free app bundle, plus ~4 GB after the first-run weights download (~6 GB total). A locally built weights-bundled EXE is ~6–7 GB. |
| **Network** | ~2.8 GB download on **first launch only**, for the compressed model weights. Fully offline afterwards. Set `VT_AUTO_DOWNLOAD_MODEL=0` to skip the download and supply weights yourself. |
| **Model weights** | Auto-installed on first run, or provided via `VT_MODEL_DIR` / a local `models/cohere/`. The download is split-xz and needs ~2.8 GB down / ~4 GB on disk. |
| **Optional on-device formatter** | Off by default. Needs a `llama-server` binary and ~462 MiB for the S1-mini Q4 GGUF. Under a full-screen TUI the first use reports the model/size and waits for the explicit `formatter-download` verb (a standalone CLI invocation may prompt); the fetch installs the pinned, SHA-256-verified backend (Windows x64) and weights from the shared `PREREQUISITES` release. The Nix/AppImage build bundles `llama-server`; elsewhere bring your own with `VT_FORMATTER_BINARY`, attach with `VT_FORMATTER_SERVER_URL`, or supply weights locally via `models/formatter/`. The Windows backend needs its DLLs plus the Microsoft VC++ Redistributable. |
| **Optional meeting mode (diarization)** | Off by default. Needs ~40 MB for the two sherpa-onnx graphs (pyannote segmentation + 3D-Speaker VoxCeleb English). Run `diarization-download` once (explicit consent, non-blocking) to fetch and SHA-256-verify them; `status.diarization_ready` reports readiness. You can still install offline from a bundle (`PYTHONPATH=src python -m voice_transcriber.model_download --model diarization --from <bundle>`) or set `VT_DIARIZATION_MODELS`. Without the graphs, `diarization: on` still records, warns, and writes a one-speaker transcript. |
| **Audio** | A working microphone exposed as the system default input device. |
| **Python** | **3.10+** — only needed to run from source or to build. The Nix package and the Windows EXE bundle their own interpreter. |

### Linux (Wayland / X11)

| Requirement | Detail |
| :--- | :--- |
| **Architecture** | `x86_64-linux` or `aarch64-linux` (both are flake outputs). |
| **Nix (recommended)** | Nix with flakes enabled. `nix run .` supplies Python, PyTorch, PortAudio, `wl-clipboard`, `evdev`, and `uinput`. Typing also needs write access to `/dev/uinput` (see **Auto-type** below). |
| **Python (alternative)** | Python 3.10+ with the dependencies listed in `pyproject.toml`. |
| **Audio server** | PipeWire or PulseAudio running, with your microphone as the default source. |
| **`input` group** | Required for global hotkeys without root: `sudo usermod -a -G input $USER`, then re-login. Without it the app still starts, with hotkeys off. |
| **evdev + uinput** | Read access to `/dev/input/event*` and the `uinput` kernel module. Powers push-to-talk, the mouse chord, and synthetic keystrokes. |
| **Clipboard sink** | Wayland: `wl-clipboard`. X11: `xclip` to copy. |
| **Auto-type** | Built in: a virtual keyboard on `/dev/uinput`, which your user must be able to write ([how](../platforms/linux/README.md#prerequisites)); otherwise text stays on the clipboard. `ydotool`/`xdotool` are optional fallbacks for characters that keyboard cannot type, such as accents and emoji. |
| **Optional** | `libnotify` (desktop notifications), `mpg123` / `lame` / `alsa-utils` (audio cues), `zenity` (GUI prompts). |

### Windows (native)

| Requirement | Detail |
| :--- | :--- |
| **OS** | Windows 10 or 11, 64-bit. |
| **Running from source** | Python 3.10+ installed from python.org with **"Add python.exe to PATH"** checked. |
| **Running the prebuilt EXE** | None of the above — the bundle is fully self-contained. |
| **Shell** | PowerShell 5.1+ (or PowerShell 7+). `scripts\setup.bat` / `scripts\run.bat` bypass the execution policy for you; invoking a raw `.ps1` needs `-ExecutionPolicy Bypass`. |
| **Microphone** | Windows Settings → Privacy & security → Microphone → allow **microphone access** and **let desktop apps access your microphone**. |
| **Path length** | Keep the checkout at a short path (e.g. `C:\voice-transcriber`) or enable `LongPathsEnabled`, otherwise `pip` fails with `[WinError 206]`. `scripts\setup.bat` offers to enable it via one UAC prompt. |
| **Admin** | Not normally required. Only the optional long-path registry change prompts for elevation. |
| **Frontend** | The Rich (Python) frontend is the only frontend on stock native Windows CPython (no `socket.AF_UNIX`; the Rust crate is Unix-only). |

### macOS (Darwin)

| Requirement | Detail |
| :--- | :--- |
| **Architecture** | Apple Silicon (`aarch64-darwin`) or Intel (`x86_64-darwin`). |
| **Running from source** | Python 3.10+ and PortAudio (`brew install portaudio`). |
| **Nix** | Nix with flakes enabled (`nix run .`). |
| **Audio server** | macOS CoreAudio default input microphone. |
| **Accessibility permissions** | Required for global hotkeys and synthetic typing: *System Settings → Privacy & Security → Accessibility* (enable your Terminal / app). |
| **Microphone permissions** | Allow microphone access when prompted on first recording. |
| **Hardware Performance** | Apple Silicon CPU vector acceleration (NEON / Accelerate SIMD). Dynamic INT8 quantization is optional and off by default. |

## Detailed Platform Setup & Guides

#### 🐧 Linux (Wayland / X11)

**Recommended: Nix.** With flakes enabled, one command builds and runs
everything (Python, PyTorch, PortAudio, `wl-clipboard`, `evdev`/`uinput`, and the
Rust `vt-tui` frontend). For typing, set up the
[Linux permissions](../platforms/linux/README.md#prerequisites):

```bash
nix run .                 # launch (or: nix run github:jjamesmartiin/voice-transcriber)
nix run .#setup           # acquire the model
nix develop               # dev shell: python -m pytest tests/shared
```

On NixOS this is the only path with working ALSA out of the box (the AppImage's
bundled ALSA has no `/usr/share/alsa/alsa.conf`).

**Alternative: the AppImage — no Nix, no Python, no setup.** Grab
`vt-x86_64.AppImage` from the [latest release](https://github.com/jjamesmartiin/voice-transcriber/releases/latest),
`chmod +x` it, and run it. It bundles Python, PyTorch and the clipboard tools,
so it works on glibc **x86_64** distros where unprivileged user namespaces are
allowed (some Ubuntu 24.04+ hosts restrict them via AppArmor; see the AppImage
note below). The weights are **not** bundled: it
downloads them on first run, or reads a `model-bundle/` directory placed next to
the `.AppImage` (or set `VT_MODEL_SOURCE_DIR`) for a fully offline install.

```bash
chmod +x vt-x86_64.AppImage
./vt-x86_64.AppImage            # or --appimage-extract-and-run without FUSE 2
./vt-x86_64.AppImage doctor     # check microphones and permissions
```

> **AppImage prerequisites (host-level, cannot be bundled):**
> - **FUSE 2:** if your distro ships only FUSE 3, install `libfuse2` or run
>   `./vt-x86_64.AppImage --appimage-extract-and-run` (equivalently
>   `APPIMAGE_EXTRACT_AND_RUN=1`).
> - **Global hotkeys:** `input` group membership and a writable `/dev/uinput`
>   (udev rule), which also covers typing. `ydotool`/`xdotool` are only needed
>   for accents and emoji.
> - **GPU:** the bundle is **CPU-only**; CUDA needs host drivers and a
>   CUDA-enabled build (run from source / Nix).
> - **Ubuntu 24.04+ / AppArmor user namespaces:** the pinned AppImage runtime
>   creates a user namespace; where `kernel.apparmor_restrict_unprivileged_userns=1`
>   blocks that, launch fails before the app starts. Use `nix run .` or the
>   source install on those hosts until the bundler is replaced.
> - **NixOS:** the bundled ALSA cannot find a config file (there is no
>   `/usr/share/alsa/alsa.conf`), so PortAudio fails to initialise. Point it at
>   the host copy — `ALSA_CONFIG_PATH=/nix/store/...-alsa-lib-*/share/alsa/alsa.conf`,
>   or just use `nix run .` on NixOS, which is the better fit anyway.
>
> Only **x86_64-linux** is built today (see `docs/TODO.md`).

**Running from a git checkout** (contributors / no AppImage):
```bash
# 1. One-time setup (venv + dependencies + model):
./scripts/setup.sh

# 2. Launch every time:
./scripts/run.sh
```
> **Note:** If you are not yet in the `input` group for global hotkeys, run `sudo usermod -aG input $USER` and log back in. Run `./scripts/run.sh doctor` to test permissions and audio devices anytime. With Nix installed, `nix run .` is the recommended path (it needs no venv).

#### 🪟 Windows (Native)
**Option A: Prebuilt Standalone EXE (no Python or build tools required)**
1. Download **`VoiceTranscriber-windows-x86_64.zip`** (or `VoiceTranscriber-windows-x86_64-setup.exe`) from [Latest Release](https://github.com/jjamesmartiin/voice-transcriber/releases/latest) and extract/install it.
2. Run **`VoiceTranscriber.exe`**.
3. On first launch, it will offer to download the Cohere model weights (~2.8 GB) automatically. If offline or preferred, drop the unpacked model files into `models\cohere\` next to `VoiceTranscriber.exe`.

**Option B: Cloned Git Checkout (with or without Python)**
From File Explorer or Command Prompt in the repo root:
```cmd
scripts\setup.bat     :: One-time setup: downloads prebuilt bundle if Python is absent, or builds .venv
scripts\run.bat       :: Launch (or: scripts\run.bat doctor)
```
> Running `scripts\setup.bat --prebuilt` explicitly downloads the standalone Windows bundle into `dist\VoiceTranscriber` without requiring Python on the system. `scripts\run.bat` automatically launches the standalone binary when no Python `.venv` is present. `scripts\setup.bat` also works offline: drop weights in `models\` and it uses them.

#### 🍎 macOS (Apple Silicon / Intel)
```bash
./scripts/setup.sh    # one-time: venv + deps + model (checks brew portaudio)
./scripts/run.sh      # launch
```
> **Permissions note:** When prompted or in *System Settings → Privacy & Security*, allow **Accessibility** and **Microphone** access for your terminal app. Run `./scripts/run.sh doctor` to verify status.

## 🩺 System Self-Check (Doctor)

Voice Transcriber includes a built-in diagnostic tool to verify microphones, system permissions, hardware acceleration (CUDA/MPS/CPU), and model weight cache status:

```bash
# Linux / macOS:
./scripts/run.sh doctor

# Windows:
scripts\run.bat doctor
```

It also reports whether your **default microphone is muted**, which no other check can see: a muted source opens fine, reports sane channels and sample rate, and then records pure silence (Discord calls it *"no audio input detected"*). `doctor` fails loudly on it, and `--fix` unmutes it for you:

```bash
./scripts/run.sh doctor --fix     # Linux / macOS
nix run github:jjamesmartiin/voice-transcriber -- doctor --fix   # Nix, no clone
scripts\run.bat doctor --fix      # Windows (no PipeWire: reported as unchecked, not failed)
```

## Building Distributables

| Target | Command | Output |
| :--- | :--- | :--- |
| **Linux (Nix)** | `nix build .` (or `./scripts/build.sh`) | `result/bin/vt` |
| **Windows (offline EXE)** | `scripts\build.bat` (or `powershell -ExecutionPolicy Bypass -File .\platforms\windows\build.ps1`) | `dist/VoiceTranscriber/` (PyInstaller `--onedir`, bundles the model) |
| **Windows (model-free)** | `scripts\build.bat --no-model` | `dist/VoiceTranscriber/` (~1.1 GB; weights installed on first run) |

The release Windows installer/ZIP ships a model-free self-contained app (~1.1 GB;
the Cohere weights download on first run), while a local build can bundle the
~3.9 GB model for a ~6–7 GB offline bundle. Neither needs Python on the target
machine. See
[`platforms/windows/plan-to-compile.md`](../platforms/windows/plan-to-compile.md).

> **Airgapped / offline installs (any OS).** The app and the weights ship
> separately: a small model-free app bundle per OS, plus **one OS-agnostic split
> model bundle**. The app verifies and assembles the weights itself (`urllib` +
> `lzma` + `tarfile`, all bundled) — no external `xz`/`7z`/`unzip`, no Python on
> the target. Put the bundle in a `model-bundle/` directory next to the
> executable, or point `VT_MODEL_SOURCE_DIR` at it. See
> [`docs/offline_install.md`](offline_install.md).

> **Prebuilt Windows binary:** `VoiceTranscriber-windows-x86_64.zip` is attached
> to every release on GitHub. It contains a self-contained Python runtime, PyTorch,
> and `VoiceTranscriber.exe`. Model weights are either auto-downloaded on first run
> or loaded from a `models\cohere\` folder placed next to the executable. You can
> also build a standalone bundle locally on Windows using `scripts\build.bat` (or
> `scripts\build.bat --no-model`). Once built, the whole `dist/VoiceTranscriber/` folder is
> portable to any compatible x64 Windows machine.

> **Stale `result/` symlink:** the `result/` symlink in a checkout points at the
> last `nix build`, which may predate recent frontend changes. Re-run `nix build .`
> (and re-launch) after pulling to pick up a rebuilt `vt-tui`.

> **Cutting a release?** See [`docs/releasing.md`](releasing.md). CI builds
> and attaches the AppImage. Model weights and the pinned formatter backend live
> in the shared **`PREREQUISITES`** GitHub release, addressed by content
> (revision / upstream pin) rather than by app release tag — a new app version
> reuses them and uploads nothing; only a model `REVISION` bump (or upstream
> pin bump) needs a publish:
>
> ```bash
> nix develop --command ./scripts/publish_model_bundle.sh --build --dry-run  # show the plan
> nix develop --command ./scripts/publish_model_bundle.sh --build            # ~2.9 GB, once per revision
> ```
