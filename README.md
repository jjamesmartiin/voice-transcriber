# Voice Transcriber

[![Release](https://img.shields.io/github/v/release/jjamesmartiin/voice-transcriber?color=blue&style=flat-square)](https://github.com/jjamesmartiin/voice-transcriber/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/jjamesmartiin/voice-transcriber/ci.yml?branch=main&label=CI&style=flat-square)](https://github.com/jjamesmartiin/voice-transcriber/actions)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg?style=flat-square)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20Windows%20%7C%20macOS-lightgrey.svg?style=flat-square)](#platform-support)

**Voice Transcriber** is a private, ultra-low-latency voice dictation engine with system-wide push-to-talk hotkeys and instant text injection. Hold a global shortcut anywhere on your desktop, speak naturally, and clean formatted text types directly into your focused window — browser, IDE, terminal, or chat.

![Voice Transcriber Demo](docs/assets/vt-demo.gif)

*The real app on CPU, with the live preview on. Recorded in a sandbox with a
synthetic voice; recording is started by command rather than the hotkey, and
the typing is done by a stand-in tool
([how](tools/demo/record.sh)).*

### Why Voice Transcriber?

- **100% Offline & Private**: Powered by local Cohere Transcribe weights (`cohere-transcribe-03-2026`). Zero API keys, zero cloud subscriptions, zero telemetry.
- **Fast local cleanup**: A rule-based post-processor (tens of microseconds) removes verbal retractions (*"no wait, make that Wednesday"* in full cleanup mode), parses spoken ordinals/dates (*"October 20th"*), converts numbers to digits, and applies personal developer dictionaries with homophone guards (*"push to Gitea"* vs *"cup of tea"*). You can [add your own words](docs/configuration.md#add-your-own-words) while the app is running.
- **Push-to-Talk + Hands-Free Space Latch**: Hold `Alt+Shift` (or middle mouse button) anywhere on the desktop to talk. Tap `Space` while holding to latch hands-free. `Alt+Shift` is just the default — the settings modal (or `vt hotkey add`) binds as many chords as you like.
- **Voice visualizer** (Linux, optional): a waveform, bars or pulsing beam behind the recording box.
- **Live Preview** (Linux, optional): see your words in the recording box while you are still speaking.
- **Direct OS Keystroke Injection**: Types natively into any focused window across Linux (a `uinput` virtual keyboard on Wayland and X11), Windows (Win32 `SendInput`), and macOS.
- **Ratatui Terminal REPL**: High-performance inline Rust TUI with live status, all-time time-saved tracking, and simultaneous multi-device microphone VU metering.

## Download

| You have | Get |
| :--- | :--- |
| Windows 10/11 | [**Installer**](https://github.com/jjamesmartiin/voice-transcriber/releases/latest/download/VoiceTranscriber-windows-x86_64-setup.exe) (or the [portable zip](https://github.com/jjamesmartiin/voice-transcriber/releases/latest/download/VoiceTranscriber-windows-x86_64.zip)) |
| Linux x86_64 | [**AppImage**](https://github.com/jjamesmartiin/voice-transcriber/releases/latest/download/vt-x86_64.AppImage), or `nix run` (below) |
| macOS | No download yet: `nix run` or a source checkout (below) |

The app fetches its model files itself on first launch, so there is nothing to
download from the *Model files* entry on the releases page.

## ⚡ 30-Second Quickstart

**Nix is the primary tier.** One command builds and runs the whole stack —
Python, PyTorch, PortAudio, the clipboard tools, and the Rust `vt-tui`
frontend. To have text typed for you on Linux, your user needs write access to
`/dev/uinput` (see [Linux permissions](platforms/linux/README.md#prerequisites));
without it the text is left on the clipboard. Native **Windows** is the second tier,
shipped as a self-contained PyInstaller `.exe`. The AppImage and venv
`setup.sh`/`run.sh` paths are convenience alternatives.

| Tier | Platform | Quick Start Command | Artifact / Details |
| :--- | :--- | :--- | :--- |
| **1. Primary — Nix** | Linux, macOS | `nix run github:jjamesmartiin/voice-transcriber` | Reproducible build + launch in one command. From a checkout: `nix run .`; dev shell: `nix develop` |
| **2. Windows (native)** | Windows 10/11 | Download `VoiceTranscriber-windows-x86_64-setup.exe` and run it | [Download Windows installer](https://github.com/jjamesmartiin/voice-transcriber/releases/latest) — single file, installs per-user (no admin), Start Menu entry, own Python + PyTorch. Prefer no installer? The `.zip` is still attached for a portable extract-anywhere install |
| **Alternative** | Linux | `chmod +x vt-x86_64.AppImage && ./vt-x86_64.AppImage` | [Download AppImage](https://github.com/jjamesmartiin/voice-transcriber/releases/latest) — standalone, no Nix or Python |
| **Alternative** | macOS / Linux | `git clone https://github.com/jjamesmartiin/voice-transcriber.git && cd voice-transcriber`<br>`./scripts/setup.sh && ./scripts/run.sh` | venv + dependencies + weights; under Nix use `nix run`/`nix develop` instead |

### New to Nix or Linux permissions?

- **Flakes not enabled?** Add `--extra-experimental-features "nix-command flakes"`
  after `nix`. The first build and the ~2.8 GB model both take a while, once.
- **Want a `vt` command?** `nix profile install github:jjamesmartiin/voice-transcriber`.
  Without it, read `vt` in these docs as
  `nix run github:jjamesmartiin/voice-transcriber --`.
- **Check the machine first:** `vt doctor`, after setting up the
  [Linux permissions](platforms/linux/README.md#prerequisites).
- **Keep it running:** the app lives in its terminal, and closing that window
  quits it. Use a spare window or a `tmux` session. On Linux there is no
  built-in start-at-login.
- **See words as you speak (Linux):** turn on *Display: Live Preview* in
  settings (`s`), or `vt live-preview on`.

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
| Recording works, nothing is typed | No permission to type | Linux: get write access to `/dev/uinput` ([how](platforms/linux/README.md#prerequisites)). macOS: allow **Accessibility**. The text is still on the clipboard, so `Ctrl`/`Cmd+V` works meanwhile. |
| Records silence | The default microphone is muted | `vt doctor --fix` (from a clone: `./scripts/run.sh doctor --fix`; Windows: `scripts\run.bat doctor --fix`). |
| `vt …` says *no running Voice Transcriber* | Every verb except `help` and `doctor` talks to a **running** engine | Start the app first, or point `VT_CONTROL_SOCKET` at the instance you mean. |
| First launch appears stuck | It is downloading the weights | Watch the progress line; `VT_AUTO_DOWNLOAD_MODEL=0` plus a local copy of the model (`models/cohere/` for a source run, `~/.local/share/vt/models/cohere/` for `nix run`) skips it. |
| Garbled glyphs in the terminal | The console cannot encode the emoji/box drawing | It degrades to ASCII on its own; `VT_ASCII=1` forces it. |

`doctor` on its own (no `--fix`) checks microphones, permissions, hardware
acceleration and the weight cache, and is the right thing to paste into an issue.

## Controls

| Gesture | Action |
| :--- | :--- |
| Hold **`Alt+Shift`** (rebindable) | Push-to-talk: speak, then release to insert the text |
| Tap **`Space`** while holding | Hands-free latch; tap the chord again to finish |
| **`Space`** / **`Enter`** in the app's terminal | Start / stop recording |
| **`s`** in the terminal | Settings, the single configuration entry point |
| **`q`** / **`Esc`** in the terminal | Quit |

Scripts and other programs can drive a running instance through the
[control API](docs/control_api.md). Mouse push-to-talk, key bindings, formatting
presets and meeting mode are in the [usage guide](docs/usage.md).

## 📊 Benchmark & Accuracy

Voice Transcriber is evaluated with a reproducible test suite in `eval/` across 154 speech and silence clips, scoring the real streaming pipeline on CPU. These figures were recorded with dynamic INT8 quantization (`VT_INT8_DYNAMIC=1`), which is **off by default**. The technical-vocabulary slices are synthetic (text-to-speech) audio, not a human speaker. The recorded configuration is written into `eval/results.json` itself — backend, int8, number digits, block size, git revision, and a single copy-pasteable `reproduce` command — so these numbers can be re-derived rather than taken on trust. The current run used 4 CPU threads; the thread count moves overall WER by about 0.1 points:

| Dataset Slice | Sample Count (N) | Word Error Rate (WER) | Character Error Rate (CER) | Exact Match Rate | Silence Hallucination |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **Clean read speech** | 44 | **2.07%** | 0.79% | 79.5% | — |
| **Noisy speech (5–20 dB SNR)** | 24 | **3.01%** | 1.64% | 75.0% | — |
| **Long-form speech (15–40s)** | 12 | **1.92%** | 0.66% | 33.3% | — |
| **Technical vocabulary** | 28 | **5.59%** | 3.41% | 75.0% | — |
| **Technical + background noise** | 12 | 0.64% | 0.25% | 91.7% | — |
| **Accented meeting speech** | 22 | 8.21% | 3.05% | 36.4% | — |
| **Overall Speech Pipeline** | **142** | **3.49%** | **1.55%** | **68.3%** | — |
| **Silence / Quiet Room Gate** | **12** | — | — | — | **0 / 12 (0.0%)** |

One technical clip is scored against spelled-out words ("tilde slash dot ssh")
while the app now types the path (`~/.ssh/config`). That one clip accounts for
the difference between 3.49% and 3.35% overall.

The same 154-clip harness was used to evaluate **Parakeet TDT 0.6B v3** as an
alternative ASR backend. It is faster and much lighter, but loses every accuracy
slice, so **Cohere remains the default**; set `model_backend: parakeet` to opt
in. The measurement and verdict are in [`docs/asr-bakeoff.md`](docs/asr-bakeoff.md).

## Platform Support

| Platform | Status | Hotkeys | Output injection | Audio capture | Guide | Quick run |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Linux (Wayland / X11)** | **Verified** — used daily | `evdev` + `uinput` | `wl-copy`/`xclip` (copy) · `uinput` (type) | PulseAudio / PipeWire | [Linux guide](platforms/linux/README.md) | `vt-x86_64.AppImage`, or `nix run .` |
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
| **Linux** | Daily use: capture, hotkeys, typing, clipboard. Unit and end-to-end tiers | Not every feature is re-checked by hand on each release |
| **Windows (native)** | The suite runs green on a `windows-latest` CI runner; the code path is exercised with fakes | Never launched on a Windows machine by the maintainer. No real global hotkey, `SendInput`, or microphone has been exercised |
| **macOS** | The suite runs green on a `macos-latest` CI runner | Never launched on a Mac by the maintainer. No real Accessibility permission or CoreAudio device has been exercised |

That means the platform code is written, reviewed and pinned structurally, but a
first-run problem on Windows or macOS is plausible.
Known limitations are logged in [`docs/TODO.md`](docs/TODO.md). If you hit a
problem, an issue with the output of `./scripts/run.sh doctor` (or `scripts\run.bat doctor`) is the
most useful thing you can send, and it will be treated as a bug in the claim
above rather than as user error.

> **Native Windows has no ratatui frontend.** Stock CPython on Windows never
> exposes `socket.AF_UNIX` ([bpo-33408](https://bugs.python.org/issue33408)), and
> the `tui-rs` crate imports `std::os::unix`, so the Rich TUI is used there
> instead of the Rust one. The **control API** is unaffected: it falls back to
> token-authenticated loopback TCP. Linux and macOS are unaffected. See
> [`docs/control_api.md`](docs/control_api.md).

## Privacy

Speech is transcribed on your own machine. There are no accounts, telemetry or
update checks. The network is used for the one-time model download and for
optional downloads you ask for. Details: [models and privacy](docs/privacy.md).

## Architecture

One shared core owns audio capture, speech recognition, post-processing and the
frontends; a Hardware/OS Abstraction Layer supplies the Linux, Windows and macOS
specifics. See [`docs/architecture.md`](docs/architecture.md).

![Voice Transcriber system architecture](docs/assets/vt-architecture.svg)

## Documentation

These pages describe `main`, which can be ahead of the
[latest release](https://github.com/jjamesmartiin/voice-transcriber/releases/latest).

| Guide | Contents |
| :--- | :--- |
| [Installation](docs/installation.md) | Requirements, per-platform setup, self-check, building |
| [Usage](docs/usage.md) | Controls, key bindings, formatting presets, meeting mode, accessibility |
| [Configuration](docs/configuration.md) | Settings, file locations, custom dictionary and [private backup](docs/configuration.md#keep-your-dictionary-in-a-private-git-repository) |
| [Models and privacy](docs/privacy.md) | Weights, offline install, what is stored, uninstall |
| [Control API](docs/control_api.md) | Scripting a running instance |
| [Architecture](docs/architecture.md) | How the engine and platform layer fit together |
| [Comparison](docs/comparison.md) | The engines other open-source dictation tools use, measured on the same audio, and where this app loses |
| [Testing](docs/testing.md) and [Contributing](CONTRIBUTING.md) | Test tiers, CI and how to send a change |

## License

MIT License. See [LICENSE](LICENSE). The bundled Cohere Transcribe model is
distributed under Apache-2.0. The optional on-device formatter model,
"S1-mini" by "Superwhisper", is Apache-2.0 plus an additional naming term, and
the diarization graphs are MIT (segmentation) and Apache-2.0 (embedding); full
texts and provenance are in [`config/licenses/`](config/licenses/).
