# Using Voice Transcriber

[← Back to the README](../README.md)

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

Settings are grouped: `→` or `Enter` opens a group, `←` or `Esc` goes back, and\ntyping searches every group at once.

The settings modal is the only place settings are changed. There is deliberately
**no global hotkey for it** — a system-wide settings shortcut would fire while you
were typing in another application. Everything else (microphone, theme, mode
presets) is a sub-picker inside that modal. From outside the terminal, drive the
same actions with the [Control API](control_api.md).

> **Two ways to record, one of them hands-free.** Hold a bound chord — or the
> middle mouse button — for push-to-talk anywhere on the desktop, and release to
> finish. Or tap `Space` in the terminal to start and tap it again to stop. While
> holding your chord, tapping `Space` *latches* the recording: let go of both
> keys and keep talking, then tap your chord again to finish.

While a **meeting capture** is active, the meeting screen owns a scoped key map:
`Space`/`Enter` start/stop the meeting, `s`/`S` opens the speaker-name editor,
and `q`/`Esc`/`Ctrl+C` quit (which cancels an in-progress finalize). `,` and
`r` are intentionally unbound there; see
[`docs/meeting_mode.md`](meeting_mode.md).

### Push-to-talk bindings

In these commands `vt` means your way of launching the app (install the command
with `nix profile install github:jjamesmartiin/voice-transcriber`): `nix run . --`,
`./scripts/run.sh`, `scripts\run.bat` or `./vt-x86_64.AppImage`. They talk to
an instance that is already running.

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

## Terminal UI

The default frontend is a [ratatui](https://ratatui.rs) (Rust) TUI, launched
automatically by the Python engine over a local socket — see
[`tui-rs/README.md`](../tui-rs/README.md). `nix run` builds it via the flake; no
separate build step is needed.

Set `VT_TUI=rich` to force the original Rich frontend, or `VT_TUI_BIN=/path` to
point at a specific `vt-tui` binary (e.g. a local `cargo` build during frontend
development). If no binary is found, the app falls back to Rich automatically —
this is the default on native Windows.

![Voice Transcriber ratatui terminal UI](assets/vt-tui-demo.svg)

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

![Settings and configuration modal](assets/vt-settings-modal.svg)

<sub>Settings &amp; configuration — the single configuration entry point, with
fuzzy filtering, in-place toggle badges, and sub-pickers for the microphone,
theme and push-to-talk keys.</sub>

## 📝 Formatting Mode Presets

Voice Transcriber supports 5 instant punctuation & formatting styles (switchable via `s` in the TUI or `vt punctuation <mode>`):

| Preset | Switcher ID | Sample Output (`"Hey, how are you? I'm good."`) | Best For |
| :--- | :--- | :--- | :--- |
| **Default (Standard)** | `full` | `"Hey, how are you? I'm good."` | Professional documents, code comments, emails |
| **Casual (No Period)** | `no_terminal_period` | `"Hey, how are you? I'm good"` | Slack, Discord, chat messages without trailing period |
| **Autocorrect (Phone)** | `no_punctuation` | `"Hey how are you I'm good"` | Search queries, fast notes, terminal commands |
| **Aesthetic Lowercase** | `aesthetic_lowercase` | `"hey, how are you? i'm good"` | Aesthetic notes, lowercase prose |
| **Pure Gen Z** | `gen_z` | `"hey how are you i'm good"` | Unpunctuated casual chat |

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
| `meeting_output_dir` | path | `meetings` (repo-local for a source run; `<data-dir>/meetings/` under `nix run` or a packaged install) |
| `meeting_output_format` | `text`, `json`, `markdown` | `text` |
| `diarization` | `off`, `on` | `off` |
| `diarization_speakers` | `auto`, `2`–`8` | `auto` |
| `diarization_model` | registry name | `diarization` |

Start and stop a capture with `vt meeting-start` / `meeting-stop`;
`meeting-format`, `meeting-output` and `meeting-spill` set the rest. With
`diarization: on`, the pass labels each turn with its speaker (`Speaker 1`,
`Speaker 2`, …); `off` never loads the model and produces a single-speaker
transcript. `diarization_speakers` is only a hint. All three diarization keys are
on the settings modal in both frontends and in the config file.

**Speaker names** are transcript metadata, not configuration: they are an ordered
list you edit live on the meeting screen, or set without a TUI with
`vt speakers "Alex, Priya, Sam"` (blank slots and speakers past
the end of the list fall back to the readable `Speaker N` label). The map is read
when the document is written, so a rename applies to the finished transcript;
`status` reports it as `speakers`.

Meeting transcripts land in a repo-local, gitignored `<repo>/meetings/` in a
source run (and `<data-dir>/meetings/` under `nix run` or a packaged install) by default; an
absolute `meeting_output_dir` is used as-is, and
`VT_MEETING_OUTPUT_DIR` always wins. See
[`docs/meeting_mode.md`](meeting_mode.md).

> **Diarization needs the two sherpa-onnx graphs** (~40 MB). Run
> `vt diarization-download` to fetch and verify them; it is non-blocking and
> is the explicit-consent path. `vt status --json` reports `diarization_ready`.
> If `VT_DIARIZATION_MODELS` is set, install the graphs there instead — the
> control verb refuses rather than downloading somewhere the backend will not
> read. Without the graphs, `diarization: on` still records and writes a
> one-speaker transcript, warns at meeting start, and reports
> `meeting_warning` / a warning when the transcript is ready.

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
