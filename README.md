# Voice Transcriber

[![Release](https://img.shields.io/github/v/release/jjamesmartiin/voice-transcriber?color=blue&style=flat-square)](https://github.com/jjamesmartiin/voice-transcriber/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/jjamesmartiin/voice-transcriber/ci.yml?branch=main&label=CI&style=flat-square)](https://github.com/jjamesmartiin/voice-transcriber/actions)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg?style=flat-square)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20Windows%20%7C%20macOS-lightgrey.svg?style=flat-square)](#platform-support)

**Voice Transcriber** is a private, ultra-low-latency voice dictation engine with system-wide push-to-talk hotkeys and instant text injection. Hold a global shortcut anywhere on your desktop, speak naturally, and clean formatted text types directly into your focused window — browser, IDE, terminal, or chat.

![Voice Transcriber Demo](docs/assets/vt-demo.gif)

### Why Voice Transcriber?

- **100% Offline & Private**: Powered by local Cohere Transcribe weights (`cohere-transcribe-03-2026`). Zero API keys, zero cloud subscriptions, zero telemetry.
- **Microsecond Post-Processing (~16 µs)**: Removes verbal retractions (*"no wait, make that Wednesday"* in full cleanup mode), parses spoken ordinals/dates (*"October 20th"*), converts numbers to digits, and applies personal developer dictionaries with homophone guards (*"push to Gitea"* vs *"cup of tea"*).
- **Push-to-Talk + Hands-Free Space Latch**: Hold `Alt+Shift` (or middle mouse button) anywhere on the desktop to talk. Tap `Space` while holding to latch hands-free. `Alt+Shift` is just the default — the settings modal (or `vt hotkey add`) binds as many chords as you like.
- **Direct OS Keystroke Injection**: Types natively into any focused window across Linux (Wayland `uinput`/`ydotool`, X11), Windows (Win32 `SendInput`), and macOS.
- **Ratatui Terminal REPL**: High-performance inline Rust TUI with live status, all-time time-saved tracking, and simultaneous multi-device microphone VU metering.

---

## ⚡ 30-Second Quickstart

**Nix is the primary tier.** One command builds and runs the whole stack —
Python, PyTorch, PortAudio, the clipboard/typing tools, and the Rust `vt-tui`
frontend — with nothing else to install. Native **Windows** is the second tier,
shipped as a self-contained PyInstaller `.exe`. The AppImage and venv
`setup.sh`/`run.sh` paths are convenience alternatives.

| Tier | Platform | Quick Start Command | Artifact / Details |
| :--- | :--- | :--- | :--- |
| **1. Primary — Nix** | Linux, macOS | `nix run github:jjamesmartiin/voice-transcriber` | Reproducible build + launch in one command. From a checkout: `nix run .`; dev shell: `nix develop` |
| **2. Windows (native)** | Windows 10/11 | Download `VoiceTranscriber-windows-x86_64-setup.exe` and run it | [Download Windows installer](https://github.com/jjamesmartiin/voice-transcriber/releases/latest) — single file, installs per-user (no admin), Start Menu entry, own Python + PyTorch. Prefer no installer? The `.zip` is still attached for a portable extract-anywhere install |
| **Alternative** | Linux | `chmod +x vt-x86_64.AppImage && ./vt-x86_64.AppImage` | [Download AppImage](https://github.com/jjamesmartiin/voice-transcriber/releases/latest) — standalone, no Nix or Python |
| **Alternative** | macOS / any OS | `git clone https://github.com/jjamesmartiin/voice-transcriber.git && cd voice-transcriber`<br>`./scripts/setup.sh && ./scripts/run.sh` | venv + dependencies + weights; under Nix use `nix run`/`nix develop` instead |

---

## 🚦 Your First Run, and When Something Doesn't Work

1. Launch it. On Windows a small window asks first: **Download now** (the
   ~2.9 GB of weights, once — minutes on a fast line), or **I already have the
   files…** to install from a folder you already have. Linux/macOS show the
   download as a progress line in the terminal instead. Everything after that
   is offline.
2. Hold **`Alt+Shift`** (macOS: **`Option+Shift`** also works) and say a sentence.
   Release, and the cleaned-up text appears in whatever window has focus.
3. Tap `s` in the terminal for every other setting.

If it does not do that, it is almost always one of these — each has a one-line fix:

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| Nothing happens on the hotkey | No access to the input device | Linux: `sudo usermod -aG input $USER`, then log out and back in (until then `Space` in the app's terminal still records). macOS: allow **Accessibility** for your terminal. |
| Recording works, nothing is typed | No typing tool on `PATH` | Install `ydotool` (Wayland), `xdotool` (X11), or allow Accessibility on macOS. The text is still on the clipboard, so `Ctrl`/`Cmd+V` works meanwhile. |
| Records silence | The default microphone is muted | `./scripts/run.sh doctor --fix` (Windows: `scripts\run.bat doctor --fix`). |
| `vt …` says *no running Voice Transcriber* | Every verb except `help` and `doctor` talks to a **running** engine | Start the app first, or point `VT_CONTROL_SOCKET` at the instance you mean. |
| First launch appears stuck | It is downloading the weights | Watch the progress line; `VT_AUTO_DOWNLOAD_MODEL=0` plus a local `models/cohere/` skips it. |
| Garbled glyphs in the terminal | The console cannot encode the emoji/box drawing | It degrades to ASCII on its own; `VT_ASCII=1` forces it. |

`doctor` on its own (no `--fix`) checks microphones, permissions, hardware
acceleration and the weight cache, and is the right thing to paste into an issue.

---

## 📊 Benchmark & Accuracy

Voice Transcriber is evaluated with a reproducible test suite in `eval/` across 154 speech and silence clips, scoring the real streaming pipeline with dynamic INT8 quantization on CPU. The recorded configuration is written into `eval/results.json` itself — backend, int8, number digits, block size, git revision, and a single copy-pasteable `reproduce` command — so these numbers can be re-derived rather than taken on trust. The current run used 4 CPU threads; the thread count moves overall WER by about 0.1 points:

| Dataset Slice | Sample Count (N) | Word Error Rate (WER) | Character Error Rate (CER) | Exact Match Rate | Silence Hallucination |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **Clean read speech** | 44 | **2.07%** | 0.79% | 79.5% | — |
| **Noisy speech (5–20 dB SNR)** | 24 | **3.01%** | 1.64% | 75.0% | — |
| **Long-form speech (15–40s)** | 12 | **1.92%** | 0.66% | 33.3% | — |
| **Technical vocabulary** | 28 | **4.52%** | 2.40% | 78.6% | — |
| **Technical + background noise** | 12 | 0.64% | 0.25% | 91.7% | — |
| **Accented meeting speech** | 22 | 8.21% | 3.05% | 36.4% | — |
| **Overall Speech Pipeline** | **142** | **3.35%** | **1.39%** | **69.0%** | — |
| **Silence / Quiet Room Gate** | **12** | — | — | — | **0 / 12 (0.0%)** |

> **Latency Breakdown**: Streaming VAD: `< 1 ms` · Post-Processor: `15–40 µs` · Cohere CPU Inference: `~0.15–0.25x RTF` (~0.7–1.2s on 5s audio) · Typical Delivery: `~0.8–1.4 s`.  
> *Read the engineering deep dive in the [Technical Blog Post](docs/archive/blog_post.md).*

The same 154-clip harness was used to evaluate **Parakeet TDT 0.6B v3** as an
alternative ASR backend. It is faster and much lighter, but loses every accuracy
slice, so **Cohere remains the default**; set `model_backend: parakeet` to opt
in. The measurement and verdict are in [`docs/asr-bakeoff.md`](docs/asr-bakeoff.md).

### Comparison: Voice Transcriber vs. Whisper / whisper.cpp

| Dimension | Voice Transcriber | Whisper / whisper.cpp |
| :--- | :--- | :--- |
| **Silence Hallucinations** | **0.0%** (12/12 silence clips returned empty string) | Frequent hallucinations (*"Thank you for watching"*, subtitle credits, repetition loops) on natural speech pauses |
| **Spoken Retractions & Fillers** | **Native microsecond post-processing** (`~16 µs`): resolves mid-sentence corrections (*"Tuesday no wait Wednesday"* → *"Wednesday"* in full mode), collapses stutters, formats dates & numbers | Verbatim output only; spoken false starts and hesitation markers must be manually edited |
| **Desktop Integration** | **Turnkey global engine**: push-to-talk (`Alt+Shift`), hands-free space latch, Wayland `uinput`/`ydotool`, Win32 `SendInput`, macOS `pbcopy` | Raw inference engine / CLI tool; desktop hotkeys and focus-aware keystroke injection require custom glue scripts |
| **Terminal UI** | High-performance Rust **Ratatui** TUI with live status, multi-device VU meters, and instant configuration picker | None (CLI stdout or third-party wrappers) |
| **Privacy & Cost** | **100% offline & open-source (MIT)**; zero cloud APIs, subscriptions, or telemetry | whisper.cpp is open-source; proprietary dictation GUIs (Superwhisper, MacWhisper Pro) are macOS-only and require paid tiers |

---

## 📝 Formatting Mode Presets

Voice Transcriber supports 5 instant punctuation & formatting styles (switchable via `s` in the TUI or `python src/main.py punctuation <mode>`):

| Preset | Switcher ID | Sample Output (`"Hey, how are you? I'm good."`) | Best For |
| :--- | :--- | :--- | :--- |
| **Default (Standard)** | `full` | `"Hey, how are you? I'm good."` | Professional documents, code comments, emails |
| **Casual (No Period)** | `no_terminal_period` | `"Hey, how are you? I'm good"` | Slack, Discord, chat messages without trailing period |
| **Autocorrect (Phone)** | `no_punctuation` | `"Hey how are you I'm good"` | Search queries, fast notes, terminal commands |
| **Aesthetic Lowercase** | `aesthetic_lowercase` | `"hey, how are you? i'm good"` | Aesthetic notes, lowercase prose |
| **Pure Gen Z** | `gen_z` | `"hey how are you i'm good"` | Unpunctuated casual chat |

---

## Platform Support

| Platform | Status | Hotkeys | Output injection | Audio capture | Guide | Quick run |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Linux (Wayland / X11)** | **Verified** — used daily | `evdev` + `uinput` | `wl-copy`/`xclip` (copy) · `ydotool`/`xdotool` (type) | PulseAudio / PipeWire | [Linux guide](platforms/linux/README.md) | `vt-x86_64.AppImage`, or `nix run .` |
| **Windows (native)** | Supported, unit-tested | `pynput` + `keyboard` | Win32 `SendInput` (Unicode/emoji) | WASAPI / DirectSound | [Windows guide](platforms/windows/README.md) | EXE folder, or `scripts\run.bat` from source |
| **macOS (Apple Silicon / Intel)** | Supported, unit-tested | `pynput` (Accessibility) | `pbcopy` (copy) · AppleScript / Quartz (type) | CoreAudio | [macOS guide](platforms/macos/README.md) | `nix run .`, or `./scripts/setup.sh` + `./scripts/run.sh` |

All three share the same engine, ASR backend, post-processor, and config format.
Only the HAL backends differ: **hotkeys**, **clipboard/typing**,
**audio cues**, and **notifications** (`src/voice_transcriber/platform/<os>/`).

### What "verified" means here — please read this

This is a one-maintainer project, and only **Linux** has been run end-to-end on
real hardware (a daily driver, with a real microphone and real dictation).

**Windows and macOS are unit-tested, not end-to-end verified.** Concretely:

| | What is proven | What is *not* |
| :--- | :--- | :--- |
| **Linux** | Everything: capture, hotkeys, injection, the packaged AppImage | — |
| **Windows (native)** | The suite runs green on a `windows-latest` CI runner; the code path is exercised with fakes | Never launched on a Windows machine by the maintainer. No real global hotkey, `SendInput`, or microphone has been exercised |
| **macOS** | The suite runs green on a `macos-latest` CI runner | Never launched on a Mac by the maintainer. No real Accessibility permission or CoreAudio device has been exercised |

That means the platform code is written, reviewed and pinned structurally, but a
first-run problem on Windows or macOS is plausible.
[`docs/TODO.md`](docs/TODO.md) lists exactly what needs confirming on each platform, with the
steps to do it — it is a real checklist, not a formality. If you hit something
there, an issue with the output of `./scripts/run.sh doctor` (or `scripts\run.bat doctor`) is the
most useful thing you can send, and it will be treated as a bug in the claim
above rather than as user error.

> **Native Windows has no ratatui frontend.** Stock CPython on Windows never
> exposes `socket.AF_UNIX` ([bpo-33408](https://bugs.python.org/issue33408)), and
> the `tui-rs` crate imports `std::os::unix`, so the Rich TUI is used there
> instead of the Rust one. The **control API** is unaffected: it falls back to
> token-authenticated loopback TCP. Linux and macOS are unaffected. See
> [`docs/control_api.md`](docs/control_api.md).

---

## Requirements

Read the **Common** table first — it applies to every platform — then the table
for the platform you are targeting.

### Common (all platforms)

| Requirement | Detail |
| :--- | :--- |
| **CPU** | `x86_64` or `arm64`. Inference is **CPU-only** — no GPU is required or used. |
| **RAM / Memory** | **8 GB minimum (16 GB recommended)**. Default model consumes ~4.7 GiB resident memory (RSS). |
| **Disk (running from source)** | ~4 GB for the Cohere weights (`model.safetensors` is 3.9 GB) plus ~1.5 GB for the Python environment. Budget ~10–12 GB during first-time archive decompression and extraction. |
| **Disk (standalone Windows release)** | ~1.1 GB for the model-free app bundle, plus ~4 GB after the first-run weights download (~6 GB total). A locally built weights-bundled EXE is ~6–7 GB. |
| **Network** | ~2.8 GB download on **first launch only**, for the compressed model weights. Fully offline afterwards. Set `VT_AUTO_DOWNLOAD_MODEL=0` to skip the download and supply weights yourself. |
| **Model weights** | Auto-installed on first run, or provided via `VT_MODEL_DIR` / a local `models/cohere/`. The download is split-xz and needs ~2.8 GB down / ~4 GB on disk. |
| **Optional on-device formatter** | Off by default. Needs a `llama-server` binary and ~462 MiB for the S1-mini Q4 GGUF. Under a full-screen TUI the first use reports the model/size and waits for the explicit `formatter-download` verb (a standalone CLI invocation may prompt); the fetch installs the pinned, SHA-256-verified backend (Windows x64) and weights from the shared `PREREQUISITES` release. The Nix/AppImage build bundles `llama-server`; elsewhere bring your own with `VT_FORMATTER_BINARY`, attach with `VT_FORMATTER_SERVER_URL`, or supply weights locally via `models/formatter/`. The Windows backend needs its DLLs plus the Microsoft VC++ Redistributable. |
| **Optional meeting mode (diarization)** | Off by default. Needs ~40 MB for the two sherpa-onnx graphs (pyannote segmentation + 3D-Speaker VoxCeleb English). The registry declares the bundle, but there is **no in-app download verb yet**: install it offline with `python src/voice_transcriber/model_download.py --model diarization --from <bundle> --dest <dir>` (or place the files under `models/diarization/`). Without the graphs, `diarization: on` safely produces one speaker. |
| **Audio** | A working microphone exposed as the system default input device. |
| **Python** | **3.10+** — only needed to run from source or to build. The Nix package and the Windows EXE bundle their own interpreter. |

### Linux (Wayland / X11)

| Requirement | Detail |
| :--- | :--- |
| **Architecture** | `x86_64-linux` or `aarch64-linux` (both are flake outputs). |
| **Nix (recommended)** | Nix with flakes enabled. `nix run .` supplies Python, PyTorch, PortAudio, `wl-clipboard`, `evdev`, and `uinput` — nothing else to install. |
| **Python (alternative)** | Python 3.10+ with the dependencies from `flake.nix` / `platforms/windows/requirements.txt`. |
| **Audio server** | PipeWire or PulseAudio running, with your microphone as the default source. |
| **`input` group** | Required for global hotkeys without root: `sudo usermod -a -G input $USER`, then re-login. Without it the app still starts, with hotkeys off. |
| **evdev + uinput** | Read access to `/dev/input/event*` and the `uinput` kernel module. Powers push-to-talk, the mouse chord, and synthetic keystrokes. |
| **Clipboard sink** | Wayland: `wl-clipboard`. X11: `xclip` to copy. |
| **Auto-type** | `ydotool` (Wayland or X11) or `xdotool` (X11). Without them the app degrades to clipboard-only output. |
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
| **Hardware Performance** | Apple Silicon CPU vector acceleration (NEON / Accelerate SIMD) with dynamic INT8 quantization (~0.15x RTF). |

---

## Detailed Platform Setup & Guides

#### 🐧 Linux (Wayland / X11)

**Recommended: Nix.** With flakes enabled, one command builds and runs
everything (Python, PyTorch, PortAudio, `wl-clipboard`, `evdev`/`uinput`, and the
Rust `vt-tui` frontend) — nothing else to install:

```bash
nix run .                 # launch (or: nix run github:jjamesmartiin/voice-transcriber)
nix run .#setup           # acquire the model
nix develop               # dev shell: python -m pytest tests/shared
```

On NixOS this is the only path with working ALSA out of the box (the AppImage's
bundled ALSA has no `/usr/share/alsa/alsa.conf`).

**Alternative: the AppImage — no Nix, no Python, no setup.** Grab
`vt-x86_64.AppImage` from the [releases page](https://github.com/jjamesmartiin/voice-transcriber/releases),
`chmod +x` it, and run it. It bundles Python, PyTorch and the clipboard tools,
so it works on glibc **x86_64** distros where unprivileged user namespaces are
allowed (some Ubuntu 24.04+ hosts restrict them via AppArmor; see the AppImage
note below). The weights are **not** bundled: it
downloads them on first run, or reads a `model-bundle/` directory placed next to
the `.AppImage` (or set `VT_MODEL_SOURCE_DIR`) for a fully offline install.

```bash
chmod +x vt-x86_64.AppImage
./vt-x86_64.AppImage            # or --appimage-extract-and-run without FUSE 2
```

> **AppImage prerequisites (host-level, cannot be bundled):**
> - **FUSE 2:** if your distro ships only FUSE 3, install `libfuse2` or run
>   `./vt-x86_64.AppImage --appimage-extract-and-run` (equivalently
>   `APPIMAGE_EXTRACT_AND_RUN=1`).
> - **Global hotkeys:** `input` group membership and a writable `/dev/uinput`
>   (udev rule). **Typing:** `ydotool` on Wayland or `xdotool` on X11.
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

---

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
scripts\run.bat doctor --fix      # Windows (no PipeWire: reported as unchecked, not failed)
```

---

## Controls

| Gesture | Action |
| :--- | :--- |
| **Your bound chords** (hold) — default **`Alt+Shift`** | **Push-to-Talk.** Hold while speaking; release to transcribe and paste/type into the active window. Any number of chords can be bound, including remapped and single keys (`f13`); see [Push-to-talk bindings](#push-to-talk-bindings). |
| **`Space`** (tap while holding a bound chord) | **Hands-Free Latch.** Release the keys and keep speaking; tap your chord again when finished. |
| **Middle-click** (hold) | **Mouse Push-to-Talk (opt-in; default off).** A press is buffered for a ~250 ms hold delay: releasing before it leaves the click a normal middle click, holding past it starts recording and the release stops it. On Linux a tap under ~100 ms is replayed untouched; a longer hold is swallowed so no primary-selection paste leaks. Enable it in Settings → Hotkey: Mouse (PTT). |
| **Left+right click** (within ~50 ms) | **Enter.** While mouse mode is on, a near-simultaneous left+right click is swallowed and replayed as one `Enter` keystroke. |
| **`Ctrl`** (held at release) | **Clipboard override.** Forces clipboard output for this utterance even when auto-type is enabled. |
| **`Space`** / **`Enter`** (in terminal) | **Start / stop recording.** Tap to start, tap again to stop — hands-free once started. |
| **`s`** / **`S`** / **`,`** (in terminal) | **Settings modal — the single configuration entry point.** Fuzzy search, in-place toggle badges, output modes, formatting, plus the microphone and theme sub-pickers and **Reset to Defaults**. |
| **`r`** (in terminal) | **Reset terminal & clipboard bridge.** |
| **`q`** / **`Esc`** / **`Ctrl+C`** (in terminal) | **Quit.** |

The settings modal is the only place settings are changed. There is deliberately
**no global hotkey for it** — a system-wide settings shortcut would fire while you
were typing in another application. Everything else (microphone, theme, mode
presets) is a sub-picker inside that modal. From outside the terminal, drive the
same actions with the [Control API](#control-api).

> **Two ways to record, one of them hands-free.** Hold a bound chord — or the
> middle mouse button — for push-to-talk anywhere on the desktop, and release to
> finish. Or tap `Space` in the terminal to start and tap it again to stop. While
> holding your chord, tapping `Space` *latches* the recording: let go of both
> keys and keep talking, then tap your chord again to finish.

While a **meeting capture** is active, the meeting screen owns a scoped key map:
`Space`/`Enter` start/stop the meeting, `s`/`S` opens the speaker-name editor,
and `q`/`Esc`/`Ctrl+C` quit (which cancels an in-progress finalize). `,` and
`r` are intentionally unbound there; see
[`docs/meeting_mode.md`](docs/meeting_mode.md).

### Push-to-talk bindings

`Alt+Shift` is only the shipped default. Binds are a list, edited three ways:

```bash
vt hotkey                          # list what is bound
vt hotkey add ctrl+shift           # add a chord (as many as you like)
vt hotkey add f13                  # a single key works too
vt hotkey remove alt+shift         # drop one
vt hotkey reset                    # back to Alt+Shift
```

…or with `a` / `d` inside **Settings → Push-to-Talk Keys**, or by hand:

```yaml
hotkeys:
  - keys: [alt, shift]
    action: dictate
  - keys: [f13]
    action: dictate
```

Key names are OS-neutral. **`vt hotkey keys`** is the authoritative list (it is
served straight from the one table the backends resolve through, so it cannot
drift), grouped and with aliases:

```bash
vt hotkey keys            # human-readable
vt hotkey keys --json     # [{name, group, aliases}, ...]
```

In short: modifiers (`ctrl` / `leftctrl` / `rightctrl`, `alt`, `shift`, `meta` —
also spelled `super` / `win` / `cmd`), `f1`–`f24`, letters, digits,
`space`/`tab`/`esc`/`enter`, `backspace`/`delete`/`insert`, the arrows plus
`home`/`end`/`pageup`/`pagedown`, and `capslock`/`printscreen`/`scrolllock`/
`pause`/`menu`. A bare modifier matches **either** side; `rightctrl+shift`
matches only the right one. Aliases resolve to the same chord, so `option+shift`
and `alt+shift` are one bind, not two.

Chords are evaluated against the *remapped* key stream, so a keyboard remapper
(`kanata`, `input-remapper`) can be the thing that produces your chord — hold
`s`+`f` and bind `alt+shift` to match what kanata emits, not the physical keys
underneath it.

The middle mouse button is deliberately *not* bindable: it already has its own
toggle with tap-vs-hold semantics.

Push-to-talk, the hands-free latch, and the ~250 ms middle-click hold delay are
portable across all three platforms. The only platform extra is the sub-100 ms
tap-replay decision window, which is Linux-only — see below.

The left+right → `Enter` chord is Linux-only: it needs `EVIOCGRAB` plus a
virtual mouse to suppress the underlying clicks. The backend mirrors each
grabbed mouse through `uinput`, so clicks gain at most a ~50 ms decision delay
and are otherwise replayed untouched — except middle click, where a sub-100 ms
tap is replayed normally and a longer hold is consumed for push-to-talk.
Absolute pointers (touchpads/tablets) are left alone so gesture support is
preserved. If grabbing or `uinput` is unavailable, the chord is skipped and
the mouse behaves normally.

---

## Control API

Any program can drive the engine — start and stop recording, change a setting,
read back the last transcript — without simulating keystrokes. The engine listens
on a Unix socket, and `main.py` itself is the client:

```bash
python src/main.py toggle        # start recording, or stop if already recording
python src/main.py start
python src/main.py stop
python src/main.py wait          # block until the transcript is ready
python src/main.py status        # state, device, model, output mode, ...
python src/main.py mics
python src/main.py set-mic "usb"
python src/main.py output type_fast
python src/main.py mute
python src/main.py help          # every verb
python src/main.py help --json   # machine-readable verb catalogue
python src/main.py --version     # app version (also -V)
python src/main.py --help        # usage and verb summary
```

Running `python src/main.py` with no verb still launches the app. Add `--json`
for machine-readable output, or `--socket PATH` to target a specific instance.
Under Nix the same verbs pass through the wrapper: `nix run . -- status`.

> **Windows works too, over loopback TCP.** Stock CPython on Windows never exposes
> `socket.AF_UNIX` (bpo-33408), so the engine falls back to a token-authenticated
> socket on `127.0.0.1` and publishes its port and token to a per-user file — the
> verbs are the same. The **ratatui frontend** is still Unix-only (the Rust crate
> imports `std::os::unix`), so native Windows uses the Rich TUI. See
> [`docs/control_api.md`](docs/control_api.md#transport).

| | |
| :--- | :--- |
| **Socket** | `$XDG_RUNTIME_DIR/vt-control-<uid>.sock` — override with `VT_CONTROL_SOCKET` |
| **Protocol** | One newline-delimited JSON request and one reply per connection |
| **Concurrency** | Many clients at once; each is served on its own daemon thread |
| **Isolation** | A malformed or hostile request can never take the engine down |
| **Exit codes** | `0` ok, `1` rejected/no instance, `2` unknown verb |

| Group | Verbs |
| :--- | :--- |
| **Recording** | `start`, `stop`, `toggle`, `wait`, `status`, `command-mode` |
| **Devices** | `mics`, `set-mic`, `rescan-mics` |
| **Settings** | `output`, `numbers`, `punctuation`, `theme`, `trailing-space`, `auto-punctuate`, `serial`, `spell`, `middle-click`, `mute`, `wpm`, `hotkey` |
| **Formatting** | `structure`, `cleanup`, `formatter`, `formatter-style`, `formatter-context`, `formatter-model`, `formatter-download` |
| **Meeting** | `meeting`, `meeting-start`, `meeting-stop`, `meeting-spill`, `meeting-format`, `meeting-output`, `speakers`, `diarization`, `diarization-speakers`, `diarization-model` |
| **Modals** | `settings`, `mic` (interactive — take over the terminal) |
| **Lifecycle** | `reset-defaults`, `reset-terminal`, `ping`, `doctor`, `help`, `quit` |

Hand-typed clients work too, because a bare verb is accepted:

```bash
printf 'toggle\n' | socat - "UNIX-CONNECT:$XDG_RUNTIME_DIR/vt-control-$(id -u).sock"
```

**Full reference:** [`docs/control_api.md`](docs/control_api.md) — protocol and
reply shapes, every verb with its accepted values, scripting recipes, and a
section written for LLM agents (discover the surface with `help --json` rather
than guessing).

**Voice command controller.** For hands-free control, the engine's
`command-mode on` capture never types or copies; the bundled controller client
matches exact allowlisted phrases from a YAML file to `argv` actions (no shell,
dry-run by default, confirmation by default — set `confirm: false` to opt an
action out):

```bash
python src/command_controller.py path
python src/command_controller.py match "open browser"
python src/command_controller.py run --execute
```

See [`docs/command_mode.md`](docs/command_mode.md) and
[`config/example-config/commands.yaml.example`](config/example-config/commands.yaml.example).

The engine and the control API share one command vocabulary, so tests can drive
a real running instance instead of reaching into internals — see
[`tests/shared/test_control.py`](tests/shared/test_control.py).

---

## Terminal UI

The default frontend is a [ratatui](https://ratatui.rs) (Rust) TUI, launched
automatically by the Python engine over a local socket — see
[`tui-rs/README.md`](tui-rs/README.md). `nix run` builds it via the flake; no
separate build step is needed.

Set `VT_TUI=rich` to force the original Rich frontend, or `VT_TUI_BIN=/path` to
point at a specific `vt-tui` binary (e.g. a local `cargo` build during frontend
development). If no binary is found, the app falls back to Rich automatically —
this is the default on native Windows.

![Voice Transcriber ratatui terminal UI](docs/assets/vt-tui-demo.svg)

<sub>The ratatui frontend: inline scrollback, a live status line, and a timing
divider per transcription.</sub>

Both frontends share the same visual layout and keyboard model — `s`/`S`/`,`
for settings, `Space`/`Enter` to record — with the microphone and theme
sub-pickers reached from inside the settings modal:
- **Interactive Modal Pickers**: `⚙️ Settings & Configuration`, `🎤 Microphone Input Device`, and `🎨 Select UI Color Theme` overlays with real-time search filtering, arrow/Tab navigation, and in-place toggling. In the ratatui picker (the default on Linux/macOS), the microphone list shows a **live level for every visible device at once** — one capture stream per row — so you can see which mic is actually hearing you instead of selecting one and hoping. Streams follow the visible rows, so the search box also narrows what is monitored. The Rich picker (used on native Windows or with `VT_TUI=rich`) lists/search/rescans devices without level meters.
- **Inline CLI Prompt Stream**: Responsive status prompt line with active mic, model, sound, output mode, trailing space, punctuation, numbers, and mouse hold badges.
- **Clean Word-Wrapped Transcriptions**: Direct terminal scrollback with timing metadata dividers and zero border interference for 100% clean copy-paste.
- **Persistent Time-Saved Counter**: every transcription divider carries a `⚡ saved: +14s (session: 2m 15s · total: 1h 20m)` badge — the time dictation saved versus typing, the running session total, and an **all-time total that survives restarts**. The estimate uses the `typing_wpm` setting.
- **Encoding-safe output**: on a console or pipe that cannot encode the emoji and box-drawing glyphs (a legacy Windows code page, `LANG=C`, `PYTHONIOENCODING=ascii`), they degrade to ASCII stand-ins — `⚡`→`*`, `│`→`|`, `·`→`|` — instead of raising `UnicodeEncodeError` and losing the divider. Nothing is ever dropped silently. Set `VT_ASCII=1` to force the ASCII rendering everywhere.

![Settings and configuration modal](docs/assets/vt-settings-modal.svg)

<sub>Settings &amp; configuration — the single configuration entry point, with
fuzzy filtering, in-place toggle badges, and sub-pickers for the microphone,
theme and push-to-talk keys.</sub>

---

## Architecture

Voice Transcriber unifies all supported platforms over a single shared core
engine behind a Hardware/OS Abstraction Layer (HAL). The core owns the audio
pipeline, the ASR backend, the post-processor and the frontends; `hal.py` is
the loader and `src/voice_transcriber/platform/` holds the three per-OS backends
(Linux, Windows and macOS).

![Voice Transcriber system architecture](docs/assets/vt-architecture.svg)

<sub>The pipeline end to end — audio capture and VAD, the ASR backend, the
post-processor, the frontends, and the HAL that maps each per-OS concern onto
Linux, Windows and macOS.</sub>

Platform detection lives in `src/voice_transcriber/platform/__init__.py`; override it with
`VT_PLATFORM=linux|windows|macos` (an unknown value is a hard error by design).

> **Planning a port to another language?** Read
> [`docs/archive/java-fork-plan.md`](docs/archive/java-fork-plan.md). It maps what is reusable
> as-is (the `vt-tui` protocol, the control API, the content-keyed
> prerequisites release) and why the ASR re-host, not the port, is the critical path.

---

## Testing & CI

GitHub Actions runs a three-job matrix on every push and PR
(`.github/workflows/ci.yml`). Each job runs the **shared** tier plus its own
platform tier:

| CI job | Runner | Command |
| :--- | :--- | :--- |
| **Unit tests (Linux)** | `ubuntu-latest` | `pytest tests/shared tests/linux` (Nix dev shell) |
| **Unit tests (macOS)** | `macos-latest` | `pytest tests/shared tests/macos` |
| **Unit tests (Windows)** | `windows-latest` | `pytest tests/shared tests/windows` (no PyTorch needed) |

The Linux job also lints (`ruff check`, `shellcheck`) and builds the Rust
frontend (`nix build .#vt-tui`, which runs the crate's `cargo test`).

### Test tiers

| Tier | Directory | Needs model? | Runs where |
| :--- | :--- | :--- | :--- |
| **Shared** | `tests/shared/` | No | Every OS, every push |
| **Platform** | `tests/linux/`, `tests/macos/`, `tests/windows/` | No | That OS only, every push |
| **End-to-end** | `tests/e2e/` | Yes | Local only (never CI) |

### Running the tests locally

One command per tier, from the repo root:

| Tier | Linux / macOS | Windows |
| :--- | :--- | :--- |
| **All (shared + platform)** | `./scripts/test.sh` | `.\scripts\test.ps1` |
| **Shared only** | `./scripts/test.sh shared` | `.\scripts\test.ps1 shared` |
| **Platform only** | `./scripts/test.sh platform` | `.\scripts\test.ps1 windows` |
| **End-to-end (model)** | `./scripts/test.sh e2e` | `.\scripts\test.ps1 e2e` |

`./scripts/test.sh` auto-detects Linux vs macOS and runs the matching platform tier. Both
scripts forward extra args to pytest, e.g. `.\scripts\test.ps1 shared -k tui -v`. On
Windows the same thing is `scripts\test.bat` (or
`powershell -ExecutionPolicy Bypass -File .\platforms\windows\test.ps1`).
`scripts\setup.bat` installs pytest (from `platforms\windows\requirements-dev.txt`), and
`scripts\test.bat` / `scripts\test.ps1` install it on demand if it is missing.

### Mouse-mode coverage

Middle-click push-to-talk is pinned by
`tests/shared/test_mouse_mode_contract.py`, which runs in all three CI jobs and
drives each backend through its own event seam (skipping cleanly where a native
listener is unavailable). Windows-specific toggling lives in
`tests/windows/test_middle_click_hotkey.py`. The Linux-only extras —
tap-passthrough, left+right → Enter, and suppressed X11 middle-click paste — live
in `tests/linux/test_middle_click_hotkey.py`.

The **end-to-end** tier needs the downloaded ASR model and (for the loopback
suite) a real speaker + mic, so it is intentionally **not** part of CI. See
[`docs/agent_testing_workflow.md`](docs/agent_testing_workflow.md) for the
release-quality protocol.

The [Control API](#control-api) lets a test drive a **real running instance** as
a black box (`toggle`, `status`, `output …`) instead of reaching into internals
or faking hotkeys. `tests/shared/test_control.py` pins the wire protocol, the
"a bad client cannot kill the engine" guarantees, and that every documented verb
is either handled or explicitly rejected.

### Quality gates

| Metric gate | Target SLA | Ceiling | Description |
| :--- | :--- | :--- | :--- |
| **Post-release latency** | $\le 1.00\text{ s}$ | $\le 1.50\text{ s}$ | Elapsed time from key release (`stop_recording`) to clipboard paste/typing. |
| **Accuracy match** | $\ge 90.0\%$ | $\ge 80.0\%$ | Match ratio against ground-truth benchmarks across words, phrases, and 30 s speech. |
| **Hallucination rejection** | $0$ noise tokens | $0$ noise tokens | Ambient room noise or silence must return the empty string `""`. |
| **Punctuation coverage** | $100\%$ | $100\%$ | Multi-word sentences must terminate with valid punctuation (`.`, `!`, `?`). |

The **Ceiling** column is the enforced value: `tests/e2e/test_end_to_end_crossplatform.py`
asserts `POST_RELEASE_LATENCY_BUDGET_SEC = 1.5` and `ACCURACY_FLOOR = 0.80`, so a
run that breaches the ceiling fails rather than merely regresses. The Target SLA
is the goal the implementation is tuned for.

---

## Model Weights & Offline Operation

The default ASR backend is **Cohere Transcribe**
(`CohereLabs/cohere-transcribe-03-2026`, Apache-2.0, ~4 GB on disk / ~2.8 GB
download). An opt-in **Parakeet** backend is also registered (select it with
`model_backend: parakeet`; see [`docs/asr-bakeoff.md`](docs/asr-bakeoff.md) for
the trade-off). Acquisition order for Cohere:

1. A local copy under `models/cohere/` (repo checkout) or `VT_MODEL_DIR`.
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
  [`config/licenses/S1-mini-Apache-2.0.txt`](config/licenses/S1-mini-Apache-2.0.txt).
  The redistributed backend carries its own notices — see
  [`config/licenses/LlamaServer-NOTICE.txt`](config/licenses/LlamaServer-NOTICE.txt).
* **Meeting-mode diarization** - the ~40 MB pyannote segmentation + 3D-Speaker
  graphs (`k2-fsa/sherpa-onnx`, MIT + Apache-2.0); see
  [`config/licenses/`](config/licenses/).

The bundles are published in one GitHub **pre-release** — the shared
`PREREQUISITES` release, so the releases list has a single entry for all of them
— and the
formatter's first-use prompt can fetch them: it states the size and asks before
anything downloads. Weights can still be installed by hand under the model
directory (`VT_MODEL_DIR`, or the per-user install dir). The app degrades to
unformatted text / a single speaker rather than failing when they are absent. Every install writes a `SOURCE.json`
next to the weights recording the upstream repo, revision and sha256.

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
> a network, tunnel it (`ssh -L`, `stunnel`). See [`docs/TODO.md`](docs/TODO.md)
> for the trust boundary this creates on a shared machine.
>
> The optional LLM polish pass follows the same rule through
> `VT_VLLM_ALLOW_REMOTE=1`. Unlike the formatter it speaks TLS, so a remote
> `https://` endpoint is allowed and encrypted; a remote `http://` one is not.

Set `VT_AUTO_DOWNLOAD_MODEL=0` to forbid even that first download, and point
`VT_MODEL_SOURCE_DIR` at a local bundle for a fully offline install. See
[`docs/offline_install.md`](docs/offline_install.md).

### Language Support & Disclaimer

- **Primary / Officially Supported**: **English (`en`)**
- **Model Architecture**: The underlying acoustic weights (`CohereLabs/cohere-transcribe-03-2026`) support 14 languages: English (`en`), French (`fr`), German (`de`), Spanish (`es`), Italian (`it`), Portuguese (`pt`), Dutch (`nl`), Polish (`pl`), Greek (`el`), Arabic (`ar`), Japanese (`ja`), Chinese (`zh`), Vietnamese (`vi`), and Korean (`ko`).
- **English Pipeline Disclaimer**: Voice Transcriber is designed and optimized specifically for **English dictation**. The post-processor (verbal retraction parser like *"scratch that"*, filler-word removal, stutter collapse, number-to-digit conversion, homophone disambiguation, and casing) is written exclusively for English. Other languages can be specified via `VT_LANGUAGE` or `config.yaml` (`language: "<code\>"`), but English is the primary officially supported language.

> **Note for Windows testers:** `models/` is gitignored, so a fresh clone has
> no weights. First launch auto-installs them from the GitHub release asset
> (~2.8 GB down, ~4 GB on disk), which is the one slow step (a few minutes on a
> fast connection, longer on a slow one) before dictation starts.

---

## Meeting Mode (diarization)

Meeting mode is a long, **non-injecting** capture: it records a meeting,
transcribes it in the background when you stop, and writes a transcript document
instead of typing into the focused window. It is **off by default**; with
`meeting: off` the dictation path is byte-identical to a build without the
feature.

| Setting | Values | Default |
| :--- | :--- | :--- |
| `meeting` | `off`, `on` | `off` |
| `meeting_spill_minutes` | 1–240 | `10` |
| `meeting_output_dir` | path | `meetings` (repo-local in a checkout; `<data-dir>/meetings/` in a packaged install) |
| `meeting_output_format` | `text`, `json`, `markdown` | `text` |
| `diarization` | `off`, `on` | `off` |
| `diarization_speakers` | `auto`, `2`–`8` | `auto` |
| `diarization_model` | registry name | `diarization` |

Start and stop a capture with `python src/main.py meeting-start` / `meeting-stop`;
`meeting-format`, `meeting-output` and `meeting-spill` set the rest. With
`diarization: on`, the pass labels each turn with its speaker (`Speaker 1`,
`Speaker 2`, …); `off` never loads the model and produces a single-speaker
transcript. `diarization_speakers` is only a hint. All three diarization keys are
on the settings modal in both frontends and in the config file.

**Speaker names** are transcript metadata, not configuration: they are an ordered
list you edit live on the meeting screen, or set without a TUI with
`python src/main.py speakers "Alex, Priya, Sam"` (blank slots and speakers past
the end of the list fall back to the readable `Speaker N` label). The map is read
when the document is written, so a rename applies to the finished transcript;
`status` reports it as `speakers`.

Meeting transcripts land in a repo-local, gitignored `<repo>/meetings/` in a
checkout (and `<data-dir>/meetings/` in a packaged install) by default; an
absolute `meeting_output_dir` is used as-is, and
`VT_MEETING_OUTPUT_DIR` always wins. See
[`docs/meeting_mode.md`](docs/meeting_mode.md).

> **Diarization needs the two sherpa-onnx graphs**, which are a registered
> bundle but have no in-app download verb yet — install them offline or place
> them under the model directory (see
> [Model Weights](#model-weights--offline-operation)). Without them,
> `diarization: on` degrades to one speaker rather than failing.

---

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
[`platforms/windows/plan-to-compile.md`](platforms/windows/plan-to-compile.md).

> **Airgapped / offline installs (any OS).** The app and the weights ship
> separately: a small model-free app bundle per OS, plus **one OS-agnostic split
> model bundle**. The app verifies and assembles the weights itself (`urllib` +
> `lzma` + `tarfile`, all bundled) — no external `xz`/`7z`/`unzip`, no Python on
> the target. Put the bundle in a `model-bundle/` directory next to the
> executable, or point `VT_MODEL_SOURCE_DIR` at it. See
> [`docs/offline_install.md`](docs/offline_install.md).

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

> **Cutting a release?** See [`docs/releasing.md`](docs/releasing.md). CI builds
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

---

## Configuration

Settings live in one of two places, depending on how the app was installed:

* **From a git checkout** — `<repo>/config/config.yaml`. There is no config file
  until the settings modal writes one (the settings modal is the only
  configuration entry point); start from the annotated template:
  ```bash
  cp config/example-config/config.yaml.example config/config.yaml
  ```
* **From a packaged install** (Nix, AppImage, Windows `.exe`) — there is no repo
  to write to, so the app uses `audio_device_config.json` in the per-user data
  directory (same keys, JSON) instead. See
  [Where Your Files Live](#where-your-files-live-user-editable-assets).

Both formats carry the same keys and the same `VT_*` per-session overrides.

Supported options:
- `is_muted`: `true` or `false`.
- `output_mode`: `clipboard`, `type` (slow/safe), or `type_fast` (optimized).
- `auto_type`: `true` (direct keystroke injection) or `false` (clipboard only).
- `auto_type_trailing_space`: append a space after auto-typed text.
- `auto_type_auto_punctuate`: enforce terminal punctuation on auto-typed text.
- `number_digits`: `auto` (default: only consecutive spoken digit chains such as phone/serial numbers become digits, while ordinals and small isolated counts read as words — `"the 5th item"` → `"the fifth item"`, `"I have 2 dogs"` → `"I have two dogs"`), `digits` (always convert), or `words` (never convert). Legacy `true`/`false` are accepted as aliases for `digits`/`words`. Spoken dates are the one exception in `auto`/`digits`: the day is always written as an ordinal numeral (`"October twentieth"` → `"October 20th"`, `"the twentieth of October"` → `"the 20th of October"`, `"October twentieth twenty twenty five"` → `"October 20th, 2025"`); `words` mode leaves them spelled out. In `digits` mode a **neighbouring word decides the reading of a spoken time or amount**, because the bare number is ambiguous — `"at one forty nine"` → `"at 1:49"`, `"one forty nine dollars"` → `"$1.49"`, `"a dollar forty nine"` → `"$1.49"`, `"twenty five dollars fifty"` → `"$25.50"`, `"three hundred and fifty bucks"` → `"$350"`, while an untriggered `"he owes me one forty nine today"` is left as spoken rather than guessed.
- `serial_collapse`: `true` (default) writes serial numbers, model/part codes and NATO phonetic dictation as a single token (`"A B C 1 2 3"` → `ABC123`, `"Alpha Bravo 4"` → `AB4`); `false` keeps single-space separators. Prose is never touched: a quantity followed by the indefinite article (`"170 a month"`, `"20 a year"`) stays as spoken, so only trigger-anchored or unambiguous runs collapse.
- `spell_command`: `true` (default) enables the verbal spell command (`"spell C A T"` → `CAT`); `false` leaves `"spell ..."` phrases untouched.
- `keep_bluetooth_handsfree`: `true` keeps Bluetooth devices in hands-free mode so media does not pause when recording ends.
- `punctuation_mode`: `full`, `no_terminal_period`, `no_punctuation`, `aesthetic_lowercase`, or `gen_z` — the five
  [formatting presets](#-formatting-mode-presets) above. Friendly aliases resolve to the
  same preset (`casual`, `autocorrect`, `aesthetic`, `pure_gen_z`, `lowercase_no_punctuation`, legacy
  `semi-formal`), so what the TUI shows and what the file stores never disagree.
- `structure_mode`: spoken-list formatting — `off` (default), `inline` (markers only: `"- one. - two."`), or `blocks` (real bullets and paragraph breaks). Typed output is automatically downgraded to `inline`, because a newline is an Enter keypress in whatever window has focus; `blocks` is for the clipboard/paste path. See [`docs/formatting.md`](docs/formatting.md).
- `cleanup_mode`: how much the post-processing pass may change the words — `off` (keeps every word, deletes nothing), `artifacts` (default: removes noise: silence hallucinations, filler, stutters, trailing mutterings — but leaves your corrections verbatim), or `full` (also resolves self-corrections such as `"Tuesday no sorry Wednesday"` → `"Wednesday"`). Number/date formatting, the dictionary, casing and the punctuation preset are separate settings and are not gated by it. See [`docs/cleanup_modes.md`](docs/cleanup_modes.md).
- `enable_slm`: `true` to enable the optional local vLLM grammar-polish pass (default `false`).
- `formatter`: `on` to enable the optional on-device rewrite (default `off`; it needs the
  separate ~462 MiB model, see [Model Weights](#model-weights--offline-operation)). `formatter_style`
  picks the register (`casual`, `semi-casual`, `semi-formal`, `formal`).
- `formatter_context`: `general` (default) or `email`. `email` adds the greeting / body / sign-off
  layout, and the blank lines are applied on the clipboard path — with auto-type on the text
  stays one paragraph, because a newline is an Enter keypress in whatever window has focus.
- `sound_theme`: audio cue pack — `proximity` (default), `pop`, `chime`, or `silent`.
- `ui_theme`: `auto` (default: follow your desktop's accent color — GNOME 47+'s `accent-color` or KDE Plasma's `kdeglobals` `AccentColor` — falling back to the terminal heuristic and then green) or one of `green`, `cyan`, `blue`, `magenta`, `yellow`, `red`, `white`. `VT_UI_THEME` overrides it per session.
- `typing_wpm`: words-per-minute typing baseline used for the `⚡ saved` estimate (default `40`; preset cycling lives in the `wpm` control verb).
- `dictionary`: key-value map of custom phrase replacements (see `config/dictionary.yaml`).
- `dictionary_file`: path to an external YAML/JSON dictionary; takes precedence over the inline `dictionary` map.

`config/example-config/config.yaml.example` is the annotated reference for every
key, including the ones not listed above (`primary_device_name`,
`middle_click_enabled`, …). Any option can be overridden per-session with its
`VT_*` environment variable, e.g. `VT_OUTPUT_MODE=clipboard`, `VT_UI_THEME=cyan`.

> **Your settings are saved atomically.** Every settings change is written to a
> temp file and moved into place, so a crash, a `Ctrl+C` or a full disk mid-save
> cannot truncate `config.yaml`. If a config file *does* become unreadable (a
> YAML typo from a hand-edit, a disk error), the app starts from the shipped
> defaults for that run, preserves the file as `config.yaml.corrupt-<timestamp>`
> beside it, logs an error naming the file, and only then writes a new one — an
> unreadable config is never silently replaced with defaults.

> **Not everything is config.** The all-time time-saved totals live in
> `stats.json` in the platform data directory (`$XDG_DATA_HOME/vt/`,
> `~/.local/share/vt/`, or `%LOCALAPPDATA%\vt\`), **not** in `config.yaml` —
> `reset-defaults` and config edits never touch them. The file (and its
> directory) is created automatically on the first launch, and `stats.json` is
> gitignored wherever it lands. Point `VT_STATS_FILE` somewhere else, or delete
> the file to start counting from zero. Read the totals with
> `python src/main.py status` on any platform.

Options can also be changed live from the settings modal (`s`/`S`/`,` in the
terminal), or programmatically via the [Control API](#control-api).

---

## Where Your Files Live (User-Editable Assets)

**Nothing is ever written into a read-only location** — not the Nix store, not an
AppImage mount, not the PyInstaller bundle interior. Models, settings,
dictionaries, stats and meeting transcripts all resolve to a **user-writable
directory** you can edit, back up or delete. Which directory depends only on how
the app was installed:

| Asset | Git checkout | Packaged install (Nix, AppImage, Windows `.exe`) |
| :--- | :--- | :--- |
| **Model weights** | `<repo>/models/<name>/` | `~/.local/share/vt/models/<name>/` (Linux/macOS), `%LOCALAPPDATA%\vt\models\<name>\` (Windows), or `<exe-dir>\models\<name>\` beside a portable EXE |
| **Settings** | `<repo>/config/config.yaml` | `audio_device_config.json` in the per-user data dir |
| **Common dictionary** | `<repo>/config/dictionary.yaml` (tracked in git) | `<data-dir>/config/dictionary.yaml` |
| **Personal dictionary** (gitignored) | `<repo>/config/dictionary.local.yaml` | `<data-dir>/config/dictionary.local.yaml` |
| **All-time stats** | `<data-dir>/stats.json` | `<data-dir>/stats.json` |
| **Meeting transcripts** | `<repo>/meetings/` | `<data-dir>/meetings/` |
| **Log** | `<data-dir>/vt.log` | `<data-dir>/vt.log` |

`<data-dir>` is `$XDG_DATA_HOME/vt` or `~/.local/share/vt` on Linux/macOS, and
`%LOCALAPPDATA%\vt\` on Windows (weights, dictionaries, settings, stats and the
log all share that one root). Older Windows installs may still have a stale
`%APPDATA%\vt\` copy of the weights from before this moved to Local; it is no
longer read and can be deleted to reclaim the space.

The dictionary CLI and the runtime loader resolve the **same** paths, so the
`config/dictionary*.yaml` files under `<data-dir>/` are exactly what the engine
loads — a packaged (read-only) install included. From a checkout,
`python src/dictionary.py path` prints the active files and
`python src/dictionary.py add …` writes them.

Every location has an override, so you are never stuck with the default:

| Asset | Override |
| :--- | :--- |
| Model weights (all) | `VT_MODEL_DIR` |
| Diarization / Parakeet weights | `VT_DIARIZATION_MODELS`, `VT_PARAKEET_MODELS` |
| Offline model bundle | `VT_MODEL_SOURCE_DIR` |
| Meeting transcripts | `VT_MEETING_OUTPUT_DIR` |
| Settings file | `VT_CONFIG_FILE` (also how the test suite keeps off your live settings) |
| Formatter request budget | `VT_FORMATTER_TIMEOUT_S` (default `3`; past it the rewrite is discarded) |
| Stats file | `VT_STATS_FILE` |
| Log file | `VT_LOG_FILE` |
| External dictionary | `dictionary_file` in the config |
| Any single setting | its `VT_*` variable (e.g. `VT_OUTPUT_MODE`, `VT_UI_THEME`) |

> **Read-only installs never need write access to themselves.** A Nix store
> path, an AppImage and an extracted `.exe` folder can all sit on a read-only
> filesystem: on first run the app creates whatever it needs under the per-user
> data dir (or the folder next to a portable EXE) and keeps using it from then
> on.

---

## Custom Word & Phrase Dictionary

Voice Transcriber includes a high-speed Trie-compacted custom dictionary replacer (~0.005 ms execution time) that matches spoken words and technical phrases case-insensitively, respects word boundaries, and applies exact replacement casing and formatting.

### Two-Tier Dictionary Architecture

Voice Transcriber automatically layers two dictionaries at runtime with zero latency penalty:

1. **Common Dictionary (`config/dictionary.yaml`)**:
   - **Committed to git**.
   - Shipped with the repository for shared developer tools, cloud infrastructure, and open-source packages (`kubectl`, `NixOS`, `systemctl`, `GitHub`, `0xDEADBEEF`, `UART`, etc.).
2. **Personal / Local Dictionary (`config/dictionary.local.yaml`)**:
   - **Gitignored** (`.gitignore`).
   - Private to your machine. Used for personal system hostnames (`workstation-1`), family/coworker names, client names, private project codenames, or personal addresses.
   - Simply copy `config/dictionary.local.yaml` to transfer your personal vocabulary between computers!

Local definitions take precedence over common definitions if there is an overlap.

### Quick-Add via CLI

You can add, list, remove, or test dictionary entries directly from the terminal without manually editing YAML files:

```bash
# Add to your personal dictionary (default, gitignored)
python src/dictionary.py add "work station one" "workstation-1"
python src/dictionary.py add "john doe" "John Doe"

# Add to the common dictionary (tracked in git)
python src/dictionary.py add --common "cube ctl" "kubectl"
python src/dictionary.py add --common "deep seq" "Deepseek"

# Test how a sentence is transformed by the combined dictionaries
python src/dictionary.py test "i deployed on work station one using cube ctl"
# Output: "I deployed on workstation-1 using kubectl."

# List current dictionary entries (shows [common] vs [local] tags)
python src/dictionary.py list
python src/dictionary.py list james
python src/dictionary.py list --local

# Check dictionary file paths and status
python src/dictionary.py path

# Remove an entry
python src/dictionary.py remove "work station one"
```

### Manual YAML Editing

You can edit `config/dictionary.local.yaml` (personal) or `config/dictionary.yaml` (common) directly:

```yaml
dictionary:
  # Spoken phrase: Desired Output
  cube ctl: kubectl
  k eight s: Kubernetes
  git hub: GitHub
  pull request: PR
  pull request review: PR review
  c pipeline: CI pipeline
```

- **Case-Insensitive Matching**: `github`, `GitHub`, and `GIT HUB` all match the rule.
- **Word-Boundary Protection**: Shorter words will not corrupt longer words (e.g., `pr` will not match the "pr" inside "program" or "spring").
- **Acronym Preservation**: Target words with capital letters (e.g., `GitHub`, `PR`, `Kubernetes`, `CI`) are automatically protected from mid-sentence lowercasing.

### Contextual Disambiguation Rules

Some technical terms sound identical to everyday English words (homophones). For example:
- *"push to **get tea**"* should become *"push to **Gitea**"*, but *"would you like to **get tea** with me?"* must remain untouched.
- *"connect over **you art** port"* should become *"connect over **UART** port"*, but *"are you an **art** student?"* must remain untouched.

Contextual rules solve this by requiring surrounding trigger words (before or after) and guarding against everyday English vocabulary:

```yaml
contextual_rules:
  - target: Gitea
    spoken: ["get tea", "git tea", "git ea"]
    triggers_before: ["push to", "pull from", "clone from", "commit to", "repo on", "hosted on", "our"]
    triggers_after: ["server", "instance", "repo", "repository", "remote", "url"]
    guards: ["cup of", "drink", "hot", "iced", "with", "would you like to", "order"]
```

#### Managing Contextual Rules via CLI
```bash
# Add a contextual rule
python src/dictionary.py add-contextual \
  --target "Gitea" \
  --spoken "get tea, git tea" \
  --before "push to, pull from, clone from, hosted on" \
  --after "server, repo, instance" \
  --guards "cup of, drink, iced, green, with, like to"

# List configured contextual rules
python src/dictionary.py list-contextual

# Remove a contextual rule
python src/dictionary.py remove-contextual "Gitea"
```

#### Prompting an LLM to Generate Rules
If you ask an AI assistant to add a technical term, you can simply give it examples:
> *"Whenever I say 'you art', I mean 'UART' when talking about serial ports or pins, but keep it 'art' if I talk about museums or drawing."*

The LLM can directly emit the clean YAML entry:
```yaml
  - target: UART
    spoken: ["you art", "u art"]
    triggers_after: ["port", "bus", "pins", "interface", "baud"]
    guards: ["museum", "gallery", "drawing", "class", "student"]
```

#### What a trigger can and cannot express

`triggers_before` matches only when the spoken form follows the trigger
immediately, or with exactly one filler taken from a fixed built-in set
(`it`, `changes`, `code`, `branch`):

| text | fires? |
|---|---|
| `update nix packages` | yes |
| `update it nix packages` | yes |
| `update the nix packages` | **no** — `the` is not in the filler set |
| `update all of the nix packages` | **no** |

`triggers_after` is stricter: the trigger must follow immediately, no gap. A
`guards` entry cancels the rule if it appears *anywhere* in the text, so a guard
must be a word that never occurs in the sentence you do want rewritten. There is
no "within N words" or "same sentence only" support — if a phrase needs either,
widen `triggers_before` instead.

#### Seeing every dictionary fire

`VT_LOG_LEVEL=DEBUG` logs one line per fire — `contextual rule 'nixpkgs' ->
(before, after)` or `dictionary -> (before, after)` — from post-processing steps
13d/13e. It is off by default (the root level is `WARNING`), so a misfire leaves
no trace in a normal log; turn it on for a session while you add or tune a rule.

---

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
| `stats.json` | lifetime words/time totals | all-time badge totals |
| `vt.log` (+ up to 3 rotated logs) | diagnostics, `0600` on POSIX | logs |
| `meetings/` | meeting transcript artifacts | saved meeting transcripts |
| `dictation-history/` | opt-in FLAC audio and transcript/correction pairs | saved dictation dataset |

**Dictation history is off by default.** Enable **Data: Dictation History** in
Settings, or run `python src/main.py history on` with the engine running.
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
on Linux, `%LOCALAPPDATA%\\vt\\dictation-history` on Windows), with owner-only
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
features* on Windows, or delete the checkout/venv), then delete the data
directory above if you also want to remove weights, settings, stats, logs and
transcripts. On Windows the uninstaller intentionally leaves
`%LOCALAPPDATA%\vt` and any hand-placed `models\` directory untouched.

## Accessibility

On Linux, **Hotkey: Mouse (Hands-free)** offers one-button dictation: hold the
middle button still for 100 ms, release to start, then click to stop. Moving the
pointer during the hold preserves scrolling. Enable it in Settings or with
`middle-click-latch on`; it is off by default. See the Linux guide for pointer
access requirements and limitations. This gesture is separate from the existing
middle-button hold-to-talk mode.

The app is categorized as an accessibility utility and is designed to be usable
without a mouse:

- **Terminal operation:** `Space`/`Enter` start and stop dictation, `s`/`S`/`,`
  opens settings (there is deliberately no global settings hotkey), `r` resets
  the terminal/bridge, and `q`/`Esc`/`Ctrl+C` quits. While holding a
  push-to-talk chord, tapping `Space` latches hands-free recording.
- **Mouse push-to-talk is opt-in** (off by default), so keyboard-only users are
  not forced into a pointer gesture.
- **Color is never the only cue:** state badges and labels carry text (`[ON]`,
  `[OFF]`, `[ACTIVE]`, `[HELD]`), and `ui_theme` supports a high-contrast choice
  of green/cyan/blue/magenta/yellow/red/white or `auto`.
- **Known gaps:** the Rust/Rich TUIs use an alternate screen/full-screen modals
  whose behavior depends on the terminal's screen-reader support; there are no
  spoken state announcements yet. On Wayland, global hotkeys and synthetic
  typing require kernel input access (`input` group, `/dev/uinput`) or
  `ydotool`; document these requirements in your deployment.

## License

MIT License. See [LICENSE](LICENSE). The bundled Cohere Transcribe model is
distributed under Apache-2.0. The optional on-device formatter model,
"S1-mini" by "Superwhisper", is Apache-2.0 plus an additional naming term, and
the diarization graphs are MIT (segmentation) and Apache-2.0 (embedding); full
texts and provenance are in [`config/licenses/`](config/licenses/).
