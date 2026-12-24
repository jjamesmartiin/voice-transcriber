# Voice Transcriber: Technical Architecture & Execution Flow

This document details the end-to-end architecture, mathematical decision trees, and component execution flows of **Voice Transcriber**—from kernel key-press detection to cross-platform clipboard delivery and screen typing.

---

## 1. High-Level System Architecture

```mermaid
graph TD
    subgraph Input & Hotkey Subsystem
        evdev["evdev Kernel Listener (/dev/input/event*)"] -->|Key State Event| HotkeyEngine["hotkeys.py (GlobalHotkeys)"]
        HotkeyEngine -->|uinput Filter| SelfLoopFilter{"Is Virtual uinput Event?"}
        SelfLoopFilter -->|Yes| IgnoreEvent["Ignore (Prevent Self-Loops)"]
        SelfLoopFilter -->|No| TriggerCallback["Trigger start_recording / stop_recording"]
    end

    subgraph Audio Recording & Hardware Subsystem
        TriggerCallback -->|Start Keydown| MainApp["main.py (SimpleVoiceTranscriber)"]
        MainApp -->|Initialize| SoundDevice["t2.py (PortAudio / sounddevice)"]
        SoundDevice -->|Select Device| ConfigLoader{"Config Hierarchy (config.yaml)"}
        ConfigLoader -->|Primary/Secondary| AudioStream["16kHz PCM Stream (float32)"]
    end

    subgraph Streaming Micro-Batching Subsystem
        AudioStream -->|PCM Buffer Chunks| MicroBatcher["micro_batcher.py (StreamingMicroBatcher)"]
        MicroBatcher -->|RMS & Peak Calc| EnergyGate{"Energy Gate (Peak >= 0.015, RMS >= 0.0035)"}
        EnergyGate -->|Silence| DiscardSilence["Discard / Reset Buffer"]
        EnergyGate -->|Speech Signal| DispatchChunk["Dispatch Audio Chunk (3.0s - 7.0s)"]
        DispatchChunk -->|Trailing Tail| SilenceTrimmer["trim_trailing_silence (150ms Cushion)"]
    end

    subgraph Dual-Path ASR Subsystem
        SilenceTrimmer -->|Normalized Audio| ASRBackend{"ASR Engine (transcribe2.py)"}
        ASRBackend -->|Primary| Cohere["Cohere Transcribe2 (03-2026)"]
        Cohere -->|Raw Transcript| ChunkQueue["Background Transcribed Chunks"]
    end

    subgraph Post-Processing Subsystem
        ChunkQueue -->|Key Release| TextStitcher["deduplicate_text_overlap (Word N-Gram Join)"]
        TextStitcher -->|Stitched Text| PostProcessor["post_processor.py"]
        
        PostProcessor -->|Pass 0a| HomophoneRepair["Zero-Overhead Homophone Repair (<0.02ms)"]
        HomophoneRepair -->|Pass 0b| RetractionParser["Verbal Edit Self-Correction ('actually', 'scratch that')"]
        RetractionParser -->|Pass 0c| SLMPass{"VT_ENABLE_SLM == 1?"}
        
        SLMPass -->|Yes| vLLM["vLLM REST API (Qwen2.5-1.5B)"]
        vLLM -->|Jaccard Guardrail| CleanedSLM["Guardrail Verified SLM Output"]
        SLMPass -->|No / Timeout| ASRClean["Rule-based Cleaned ASR Output"]
        
        CleanedSLM & ASRClean -->|Pass 1-10| DisfluencyRules["Disfluency, Stutter, & Punctuation Cleanup"]
        DisfluencyRules -->|Pass 11-12| CasingNormalizer["normalize_mid_sentence_casing + Acronym Whitelist"]
    end

    subgraph Output & Delivery Subsystem
        CasingNormalizer -->|Final Text| DeliveryEngine["main.py Output Engine"]
        DeliveryEngine -->|Clipboard| CrossClipboard["copy_to_clipboard_crossplatform (wl-copy / Win32)"]
        DeliveryEngine -->|Notification| TkinterUI["notifications.py (Floating Status Pill & Latency Timer)"]
        DeliveryEngine -->|Auto-Type| AutoTypeCheck{"AUTO_TYPE == True?"}
        AutoTypeCheck -->|Yes| UinputTyper["hotkeys.py (type_text via uinput / ydotool)"]
        AutoTypeCheck -->|No| ClipboardOnly["Copied to Clipboard Only"]
    end
```

---

## 2. End-to-End Decision & Execution Flowchart

The step-by-step decision tree followed for every key press and transcription cycle:

```mermaid
flowchart TD
    A["User Holds Alt+Shift"] --> B["evdev intercept (/dev/input/event*)"]
    B --> C{"Is Modifier Hotkey Triggered?"}
    C -- No --> A
    C -- Yes --> D["SimpleVoiceTranscriber.start_recording()"]
    
    D --> E["Load Config (config.yaml / audio_device_config.json)"]
    E --> F["Start StreamingMicroBatcher worker thread"]
    F --> G["Open 16kHz Mono PortAudio Input Stream"]
    G --> H["Show Floating Pill Notification: 'RECORDING'"]

    H --> I["User Speaks into Microphone"]
    I --> J["PortAudio feeds float32 PCM frames to MicroBatcher"]
    
    J --> K{"MicroBatcher: Audio Duration >= min_chunk_len?"}
    K -- No --> J
    K -- Yes --> L{"Energy Gate: RMS >= 0.0035 & Peak >= 0.015?"}
    L -- No (Silence) --> J
    L -- Yes (Speech) --> M["Dispatch Chunk to Background ASR Queue"]

    M --> N["User Releases Alt+Shift"]
    N --> O["SimpleVoiceTranscriber.stop_recording()"]
    O --> P["Join Worker Threads & Stop Audio Stream"]
    P --> Q["trim_trailing_silence (150ms Cushion)"]

    Q --> R["Stitch Audio Chunks via deduplicate_text_overlap()"]
    R --> S["Post-Processing Pipeline"]

    S --> T{"Quick-Tap SLM On-Demand Triggered? (<0.45s rec & <15s since last)"}
    T -- Yes --> U["Execute vLLM SLM Polish on Last Transcription"]
    T -- No --> V["Execute Standard Post-Processor Pass"]

    V --> W["1. Zero-Overhead Homophone Repair (<0.02ms)"]
    W --> X["2. Verbal Edit Self-Correction ('actually', 'I mean')"]
    X --> Y["3. Disfluency & Stutter Deduplication ('the the' -> 'the')"]
    Y --> Z["4. Dangling Preposition & Clause Linking ('different. I' -> 'different, I')"]
    Z --> AA["5. Mid-Sentence Casing Normalizer + Technical Acronym Whitelist"]

    AA --> AB["Copy Text to System Clipboard (wl-copy / Win32 API)"]
    AB --> AC["Display Floating Pill Notification: 'COMPLETED' + Post-Release Latency"]

    AC --> AD{"Is AUTO_TYPE == True in config.yaml?"}
    AD -- Yes --> AE["Simulate Keypresses via uinput / ydotool"]
    AD -- No --> AF["Clipboard Copy Only (No Auto-Typing)"]
    AE & AF --> AG["Reset Unload Timer & Return to Idle State"]
```

---

## 3. Detailed Component Breakdown

| Subsystem | Primary Module | Core Functionality & Responsibilities |
| :--- | :--- | :--- |
| **Hotkey System** | [`src/voice_transcriber/hotkeys.py`](../src/voice_transcriber/hotkeys.py) | Monitored via Linux `evdev` raw kernel events (`/dev/input/event*`). Filters virtual `uinput` self-loops to prevent infinite key-trigger loops. A modifier counts only when a device's **event stream** and its **live kernel key state** (`EVIOCGKEY`, via `active_keys()`) agree, tracked per device path (an fd is reused the moment it is closed). Both halves are load-bearing: the event stream is the only place a remapper's decision is visible — a grabbed keyboard's bitmap still reports the pre-remap key, so `kanata` mapping the Right-Alt *position* to Right-Ctrl left `KEY_RIGHTALT` held and a naive live-state read invented an Alt the user had removed — while the kernel bitmap is the only place a key-up we never received (grab, disconnect, reused fd) has already happened, so a lost key-up cannot latch a modifier forever. |
| **Audio Hardware** | [`src/voice_transcriber/t2.py`](../src/voice_transcriber/t2.py) | Configures PortAudio / sounddevice streams at 16kHz 16-bit PCM. Manages primary and secondary audio device failover (`override_mode`). Loads `config.yaml`. |
| **Streaming Micro-Batcher** | [`src/voice_transcriber/micro_batcher.py`](../src/voice_transcriber/micro_batcher.py) | Slices audio streams into micro-batches based on speech energy gating (`peak >= 0.015`, `rms >= 0.0035`). Trims trailing silence (`trim_trailing_silence`). Performs N-gram overlap deduplication (`deduplicate_text_overlap`) and marks each clean-silence cut with a segment sentinel (`\x1e`, soft cut `\x1f`) so the post-processor can turn a pause into a paragraph break instead of losing it. |
| **ASR Engine** | [`src/voice_transcriber/transcribe2.py`](../src/voice_transcriber/transcribe2.py) | Runs the Cohere Transcribe2 model. Uses HuggingFace local snapshot resolution for sub-1.5s cold starts. |
| **Model Registry & Install** | [`src/voice_transcriber/model_download.py`](../src/voice_transcriber/model_download.py) | One frozen `ModelSpec` per redistributable artifact - the Cohere ASR, the S1-mini formatter GGUF, and the diarization ONNX graphs - declaring its repo, revision, per-file sha256, licence and install target. `ensure_model(name)` prefers a local bundle (airgap), else streams the split-xz GitHub release, verifies every digest, and writes `SOURCE.json`; verification is format-agnostic and handles nested paths. Optional models install on a daemon thread (`ensure_model_async`), so a download never blocks dictation. See [`docs/releasing.md`](releasing.md). |
| **On-device Formatter** | [`src/voice_transcriber/formatter.py`](../src/voice_transcriber/formatter.py) | Optional LLM rewrite of a cleaned transcript, off by default. The shipped backend, [`formatters/llama_server.py`](../src/voice_transcriber/formatters/llama_server.py), runs `llama-server` as a subprocess (greedy sampling, `enable_thinking=False`); every failure or rejected output returns the input unchanged, and a missing model is fetched in the background after the size is stated. Design: [`docs/archive/plan-on-device-formatter.md`](archive/plan-on-device-formatter.md). |
| **Diarization** | [`src/voice_transcriber/diarizers/sherpa_onnx.py`](../src/voice_transcriber/diarizers/sherpa_onnx.py) | Optional speaker-turn detection for meeting mode, off by default; its two graphs come from the `diarization` registry entry. Importing it does not import `sherpa_onnx`. Design: [`docs/archive/plan-diarization.md`](archive/plan-diarization.md). |
| **Post-Processor** | [`src/voice_transcriber/post_processor.py`](../src/voice_transcriber/post_processor.py) | Multi-stage text cleanup pipeline: verbal retraction parsing, stutter removal, dangling clause linking, mid-sentence casing normalization, acronym preservation (`TECHNICAL_ACRONYMS_AND_PROPER_NOUNS`), and optional `vLLM` SLM polish. How much of it may change the words is a setting: `cleanup_mode` is `off` (keeps everything), `artifacts` (default; removes noise only) or `full` (also resolves self-corrections) — see [`docs/cleanup_modes.md`](cleanup_modes.md). |
| **Notifications & UI** | [`src/voice_transcriber/notifications.py`](../src/voice_transcriber/notifications.py) | Floating Tkinter status pill overlay displaying real-time pipeline state (`RECORDING`, `PROCESSING`, `COMPLETED`) and total post-release latency timers. |
| **Lifetime Stats** | [`src/voice_transcriber/stats.py`](../src/voice_transcriber/stats.py) | Persistent all-time dictation totals (`time_saved_sec`, `words`, `transcriptions`, `sessions`) for the `⚡ saved` badge. Atomic read-modify-write JSON in the data dir, updated after every dictation; fail-soft so a bad file can never break recording. |
| **Console Encoding Safety** | [`src/voice_transcriber/console_text.py`](../src/voice_transcriber/console_text.py) | Keeps every output path from raising `UnicodeEncodeError` on a stream that cannot encode the UI's glyphs (legacy Windows code page, `LANG=C`, `PYTHONIOENCODING=ascii`). Installs `errors="replace"` on stdout/stderr, and downgrades `⚡ │ · ✓` to ASCII stand-ins per encoding (`EncodingSafeStream` wraps the Rich console). `VT_ASCII=1` forces ASCII. |
| **UI Theme & Auto Accent** | [`src/voice_transcriber/accent.py`](../src/voice_transcriber/accent.py) | The one owner of the theme vocabulary and of what `auto` means: `VT_UI_THEME`, else `ACCENT_COLOR`, else the desktop's accent colour (GNOME's `accent-color` via `gsettings`, or KDE Plasma's `kdeglobals` `AccentColor` mapped to the nearest palette entry), else the `TERM_PROGRAM` heuristic, else green. The Rich TUI and the settings modals resolve through it, and the ratatui binary -- which cannot run the probe -- is spawned with the resolved colour as `ACCENT_COLOR`. |

The Linux Tk indicator asks the HAL for primary-monitor bounds using RandR in
the overlay child process. It uses the first active monitor if none is primary,
or Tk screen bounds if monitor discovery is unavailable. Monitor discovery does
not run on the engine's hotkey/UI threads. Wayland placement remains subject to
the compositor's XWayland policy.

Dictation history (`voice_transcriber/dictation_history.py`) is an off-by-default
engine setting exposed in both Settings interfaces and the control API. Consent
is sampled at capture start and rechecked before queuing. One lazy background
encoder atomically publishes local FLAC/JSON pairs after transcription; no audio
encoding or storage scans run on hotkey, UI or control threads. Limits and error
behavior are documented in the README.

Each dictation capture owns its stop event, batcher and returned frame list;
capture/processing workers use that bound context rather than rereading a newer
recording's shared frames. The batch dispatcher carries incoming speech overlap
to the chunk that receives it, separately from its outgoing forced-cut flag.
Failed chunks and exhausted join budgets raise `TranscriptionIncompleteError`
instead of delivering a partial success. Opt-in history retains original ASR
chunks separately from pre-final-cleanup stitched text, including error outcomes.

Linux's optional stationary middle-button gesture uses kernel event timestamps
to classify holds of at least 100 ms on release. A per-pointer pending press is
swallowed for dictation or replayed before the first motion for native scrolling.
Its evdev clone preserves device IDs and input properties (including pointing
stick). The HAL reads engine recording state through a getter when the button
is released; it does not maintain another authoritative recording/latch state.
Ungrabbed pointers cannot activate the gesture. The existing hold-to-talk mouse
mode is separate; native Windows/macOS retain that existing mode only.

---

## 4. Mathematical & Algorithmic Decision Rules

### A. Speech Energy Gate (VAD)
For any incoming PCM audio block $x[n]$ of length $N$:
$$\text{RMS} = \sqrt{\frac{1}{N} \sum_{n=1}^{N} x[n]^2}, \quad \text{Peak} = \max_{1 \le n \le N} |x[n]|$$

$$\text{Speech Signal Active} = (\text{Peak} \ge 0.015) \land (\text{RMS} \ge 0.0035)$$

If false, the block is treated as background room silence and skipped.

---

### B. Micro-Batch Overlap Deduplication
Given consecutive micro-batch transcripts $T_{\text{prev}}$ and $T_{\text{new}}$ split into token arrays $W_{\text{prev}}$ and $W_{\text{new}}$, the overlap length $k^* \le 8$ is computed as:
$$k^* = \max \left\{ k \in [1, \min(8, |W_{\text{prev}}|, |W_{\text{new}}|)] \;\Big|\; \text{clean}(W_{\text{prev}}[-k:]) = \text{clean}(W_{\text{new}}[:k]) \right\}$$

If $k^* > 0$, the joined text is:
$$T_{\text{joined}} = W_{\text{prev}} \;\concat\; W_{\text{new}}[k^*:]$$

---

### C. Mid-Sentence Casing Normalizer
For any word $w_i$ located at index $i$ in transcript token sequence $W$:
$$\text{Lowercased}(w_i) \iff \Big( \text{is\_upper\_start}(w_i) \land w_{i-1} \notin \text{TerminatingPunctuation}(\{., !, ?\}) \land w_i \notin \text{TECHNICAL\_ACRONYMS} \Big)$$

---

## 5. Configuration & Fallback Hierarchy

```
1. Explicit override      : $VT_CONFIG_FILE
2. Workspace / subdir     : ./config.toml, ./config/, *.yaml, *.yml, *.json
3. User Home Fallback     : ~/.local/share/vt/audio_device_config.json (packaged installs)
4. Hardcoded Defaults     : output_mode=type_fast, is_muted=True, cleanup_mode=artifacts
```

---

## 6. User-Editable Assets by Install Mode

Where the app was installed decides whether it has a repository to write into.
A git checkout has one; the Nix store, an AppImage and a PyInstaller `.exe` do
not (`model_download.find_repo_root()` returns `None` because there is no `.git`
marker). In the second case every mutable asset resolves under the per-user data
directory instead, so a read-only install never needs write access to itself:

| Asset | Git checkout | Read-only install (Nix / AppImage / `.exe`) |
| :--- | :--- | :--- |
| Model weights | `<repo>/models/<name>/` | `<data-dir>/models/<name>/` (`$VT_MODEL_DIR` wins) |
| Settings | `<repo>/config/config.yaml` | `<data-dir>/audio_device_config.json` |
| Common dictionary | `<repo>/config/dictionary.yaml` | `<data-dir>/config/dictionary.yaml` |
| Personal dictionary | `<repo>/config/dictionary.local.yaml` | `<data-dir>/config/dictionary.local.yaml` |

`<data-dir>` is `$XDG_DATA_HOME/vt` / `~/.local/share/vt` (Linux/macOS) or
`%LOCALAPPDATA%\vt` (Windows). The dictionary CLI and the
runtime loader share `dictionary.get_common_dictionary_path()` /
`get_local_dictionary_path()`, so the file the CLI writes is exactly the file the
engine loads (`post_processor.load_merged_dictionaries()`). See the README
section [Where Your Files Live](../README.md#where-your-files-live-user-editable-assets).
