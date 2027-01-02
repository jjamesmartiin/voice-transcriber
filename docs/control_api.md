# Control API

Voice Transcriber can be driven from outside the terminal: start and stop
recording, change any setting, read back state and the last transcript. This
lets another program trigger dictation, and lets tests drive a **real running
engine** instead of reaching into internals.

Two halves, one vocabulary:

- the **engine** binds a Unix socket and serves commands (see
  [`src/voice_transcriber/control.py`](../src/voice_transcriber/control.py));
- **`main.py` itself is the client** — `python src/main.py <verb>`.

The same verbs also arrive from the ratatui frontend over its own socket, so the
two surfaces cannot drift apart.

If a dictation chunk fails or the worker does not finish within its existing
join budget, `last_capture_outcome` is `error`; the incomplete result is not
typed or copied. `last_transcription` continues to hold the last nonempty
successful result. Consumers must check the capture sequence/outcome to avoid
reusing that older result. Opt-in history tags the failed capture as an error.

---

## Quick start

`middle-click-latch` (`on`/`off`, or toggle when omitted) enables Linux stationary
middle-button hands-free dictation. It is off by default and mutually exclusive
with the existing `middle-click` hold-to-talk mode. Hold at least 100 ms without
moving, release, then speak; a stationary click while recording stops it. Any
motion/wheel event during the press preserves scrolling, including motion after
100 ms. Requires exclusive pointer access and uinput; passive monitoring never
activates this mode. `status` reports `middle_click_latch` and
`middle_click_latch_ready` (at least one grabbed pointer). Other platforms reject
enabling this mode and retain their existing hold-to-talk behavior.

`python src/main.py history on` enables per-user local dictation audio/transcript
history; `history off` disables new saves. The `history` setting is off by default.
The value is required (`on` or `off`). `status` reports `dictation_history` and `history_error`
(the latest background-save error, or null). No disk scan or audio encoding runs
in these control replies. See [privacy](privacy.md) for the storage cap
and correction workflow. Meeting artifacts remain a separate feature.

`python src/main.py live-preview on|off` turns on the live preview (Linux, off by
default). Once you speak, the recording box grows to show the words heard so far, re-reading the
sentence in progress about once a second. It follows the newest words unless you
scroll up; **Latest** jumps back. It changes only the display, not the typed
text, and uses more CPU while you record.

`python src/main.py final-pass auto|on|off` sets whether the whole recording is
transcribed again when you release the key. The live chunks are each punctuated
on their own, which can leave full stops at pauses; one pass over everything
avoids that but makes you wait longer. `auto` (the default) does it only with a
GPU; without one it re-transcribes just a few seconds around each pause that
left a full stop. In every mode without the second pass, a capital that follows
a split with no full stop is also re-checked this way. Recordings over five minutes keep the live transcript, and so
does a recording whose second pass is missing eight or more words in a row that
the live chunks heard. `status` reports `final_pass`.

```bash
# with the app already running in another terminal:
python src/main.py status      # what is it doing right now?
python src/main.py toggle      # start recording (or stop, if recording)
python src/main.py stop        # stop and transcribe
python src/main.py wait        # block until the transcript is ready
python src/main.py mute        # flip the audio cues
python src/main.py help        # every verb
```

Under Nix the verbs pass through the wrapper: `nix run . -- status`.

Running `python src/main.py` with **no verb** still launches the app. That is
deliberate: a bare invocation is the normal case. `--help`/`-h` and
`--version`/`-V` are answered locally without launching the engine; other
leading-`-` arguments remain available for future app flags.

### CLI options

| Option | Meaning |
| :--- | :--- |
| `--json` | Print the raw JSON reply instead of the human summary |
| `--socket PATH` | Target a specific instance (default: the per-user socket) |
| `-h`, `--help` | Print the CLI help plus the verb catalogue |
| `-V`, `--version` | Print the app version and exit (local, no engine needed) |

### Exit codes

| Code | Meaning |
| :--- | :--- |
| `0` | The engine accepted the command (`ok: true`) |
| `1` | The engine rejected it, or no instance was listening |
| `2` | Unknown verb (local usage error, nothing was sent) |

---

## Transport

| | |
| :--- | :--- |
| **Transport** | `AF_UNIX` where it exists; loopback **TCP** on native Windows |
| **Socket (AF_UNIX)** | `$XDG_RUNTIME_DIR/vt-control-<uid>.sock` |
| **Override (AF_UNIX)** | `VT_CONTROL_SOCKET=/path/to.sock` |
| **Fallback dir** | `tempfile.gettempdir()` when `XDG_RUNTIME_DIR` is unset |
| **Endpoint (TCP)** | `%TEMP%\vt-control-<user>.json` — host, port and token |
| **Override (TCP)** | `VT_CONTROL_ENDPOINT_FILE=/path/to.json` |
| **Force a transport** | `VT_CONTROL_TRANSPORT=unix` or `tcp` |
| **Framing** | One newline-delimited JSON request, one newline-delimited JSON reply, per connection |
| **Concurrency** | Many clients; each connection is served on its own daemon thread |
| **Request limit** | 1 MiB, then the connection is dropped |
| **Timeouts** | 5 s read/write per connection |

### Concurrency: one engine per user

Only one engine instance should run per user session. The per-user control socket,
audio capture devices, hotkey hooks, and configuration file are shared resources owned
by a single active engine. Running multiple instances concurrently can race on configuration
persistence. The launcher enforces this on Windows with a named mutex and on
POSIX with an advisory lock beside the control socket, so a second launch exits
cleanly instead of duplicating global hotkeys or audio capture. Set
`VT_SINGLE_INSTANCE_DISABLED=1` only when deliberately running isolated
instances with different `VT_CONTROL_SOCKET` paths.

The engine prefers `AF_UNIX`: the socket is addressed by a path, so filesystem
permissions (`0600`) are the whole access-control story and nothing is exposed
over the network stack.

**Native Windows cannot use it.** Windows 10 1803+ supports `AF_UNIX` at the OS
level, but **stock CPython never exposes `socket.AF_UNIX`**
([bpo-33408](https://bugs.python.org/issue33408); the upstream PR is still
unmerged). Windows therefore uses **loopback TCP**:

- bound to `127.0.0.1` only, on a port the OS assigns (never guessed);
- every request must carry the engine's **token**, compared in constant time, and
  a mismatch answers only `{"ok": false, "error": "unauthorized"}`;
- the host, port and token are published to a per-user endpoint file written
  `0600`, which the client reads to find the engine and which is removed on clean
  shutdown;
- the client falls back to TCP automatically when there is no `AF_UNIX` socket on
  disk but a published endpoint exists, so a client on another host or in a VM
  can drive a Windows engine: point `VT_CONTROL_ENDPOINT_FILE` at the
  Windows-side file (its path is given in the error the client prints), because
  the default location is computed per-host and the paths differ.

Loopback is not a security boundary on a shared machine — any process can
connect to `127.0.0.1` — which is exactly why the token exists: it stands in for
the file permissions the `AF_UNIX` socket would have used.

> **Still Unix-only: the ratatui frontend.** `tui_ratatui.tui_available()`
> requires `socket.AF_UNIX`, and the `tui-rs` crate imports `std::os::unix`, so
> native Windows gets the Rich TUI and is driven with terminal keys. That is a
> separate gate from the control API, which now works everywhere. See
> [`TODO.md`](TODO.md).

The socket is created by the engine at startup and removed on clean shutdown. It
is bound after every attribute a verb can touch exists, so commands work from the
moment it appears — including while the model is still loading.

### Isolation

A malformed, truncated, oversized or hostile request **cannot take the engine
down**. Bad input becomes an error reply:

```json
{"ok": false, "error": "missing 'cmd'"}
```

Unknown verbs, bad values and missing values are raised, logged and returned the
same way. The app itself never sees the failure.

---

## Protocol

Write one JSON object, optionally terminated by a newline. A **bare verb** is
also accepted, so hand-typed clients work:

```bash
# JSON form
printf '{"cmd":"output","value":"type_fast"}\n' | socat - "UNIX-CONNECT:$XDG_RUNTIME_DIR/vt-control-$(id -u).sock"

# bare form
printf 'toggle\n' | socat - "UNIX-CONNECT:$XDG_RUNTIME_DIR/vt-control-$(id -u).sock"
```

### Request fields

| Field | Required | Meaning |
| :--- | :--- | :--- |
| `cmd` | yes | The verb. `command` is accepted as an alias. Case-insensitive; `_` and `-` are interchangeable (`set_mic` == `set-mic`) |
| `value` | per verb | The verb's argument. `name` and `mode` are accepted as aliases |
| `copy` | no | `stop` only: whether to force clipboard output (default `true`) |

### Reply shape

Every reply is a JSON object with at least `ok`:

```json
{
  "ok": true,
  "cmd": "status",
  "state": "READY",
  "recording": false,
  "device": "Primary: default",
  "model": "cohere",
  "muted": true,
  "output_mode": "type_fast",
  "number_mode": "auto",
  "punctuation_mode": "full",
  "structure_mode": "inline",
  "structure_setting": "blocks",
  "cleanup_mode": "full",
  "ui_theme": "auto",
  "middle_click": false,
  "last_transcription": "I deployed on NixOS using kubectl.",
  "session_words": 30,
  "session_time_saved_sec": 41.2,
  "lifetime_words": 4210,
  "lifetime_time_saved_sec": 4802.3,
  "lifetime_time_saved": "1h 20m",
  "lifetime_transcriptions": 512,
  "lifetime_sessions": 37,
  "typing_wpm": 40
}
```

Volume metrics (`last_transcription`, `session_*`, `lifetime_*`) are descriptive —
see [Dictation stats](#dictation-stats).

Failures carry `error` instead of state:

```json
{"ok": false, "cmd": "output", "error": "output needs a value"}
```

`state` is one of `READY`, `RECORDING`, `PROCESSING`, `REWRITING`, `MEETING`,
`CONFIG` (and `UNKNOWN` before the frontend reports in). `PROCESSING` covers
both "transcribing" and the initial model load.

### Dictation stats

`status` and `wait` also report how much typing dictation has saved, computed at
`typing_wpm` (see the `wpm` verb):

| Field | Meaning |
| :--- | :--- |
| `session_words`, `session_time_saved_sec` | This engine process only; resets on restart |
| `lifetime_words`, `lifetime_time_saved_sec` | All-time, persisted across restarts |
| `lifetime_time_saved` | The same total pre-formatted (`"1h 20m"`) for humans |
| `lifetime_transcriptions` | Number of dictations folded into the totals |
| `lifetime_sessions` | Engine launches counted |

Totals live in a small JSON file (`stats.json`) in the platform data directory,
written after **every** dictation so a crash loses at most the in-flight one. The
file is created automatically on first launch (engine startup counts a session),
and the directory is created with it if it does not exist. Override the location
with `VT_STATS_FILE` (git ignores any `stats.json`, so an override into the repo
is still safe). They are *not* part of `config.yaml`, so `reset-defaults` leaves
them alone — delete the file to clear them:

```bash
python src/main.py status                              # ...ends with a one-line summary
rm "${XDG_DATA_HOME:-$HOME/.local/share}/vt/stats.json" # wipe the all-time totals
```

> **Native Windows:** the file and the `⚡ saved` badge work exactly as on
> Linux/macOS. The `rm` above is a POSIX shell command rather than a control-API
> verb, so use your own path: `%LOCALAPPDATA%\vt\stats.json`. Reading the totals
> works there too — the control API has a Windows transport (loopback TCP, see
> the note at the top of this document).

Human-readable CLI output is encoding-safe: on a stream that cannot encode the
`·` separator or the `✓`/`✗` markers they become `|`, `+` and `x` rather than
raising `UnicodeEncodeError`. Use `--json` when you want to parse the reply
regardless of the console's encoding.

---

## Verbs

`start`, `stop`, `toggle`, `status`, `wait`, `mics`, `set-mic`, `rescan-mics`,
`settings`, `mic`, `theme`, `output`, `command-mode`, `numbers`, `punctuation`,
`structure`, `cleanup`, `meeting`, `meeting-spill`, `diarization`,
`diarization-speakers`, `diarization-model`, `diarization-download`,
`meeting-output`, `meeting-format`, `speakers`, `meeting-start`,
`meeting-stop`, `formatter`, `formatter-model`, `formatter-style`,
`formatter-context`, `formatter-download`,
`trailing-space`, `auto-punctuate`, `serial`, `spell`, `wpm`, `middle-click`,
`hotkey`, `mute`, `reset-defaults`, `reset-terminal`, `ping`, `help`, `doctor`,
`quit`.

Get this catalogue programmatically — it is the machine-readable source of truth
(see [For LLM agents](#for-llm-agents)). `help --json` is served locally, so it
works even when no instance is running; a running engine returns the same spec
from its own `help` verb.

```bash
python src/main.py help --json
```

`doctor` is answered locally as well, so diagnostics work with no engine up —
`python src/main.py doctor --json` for machines, `--fix` to let it repair what it
safely can (currently: **unmute a muted default microphone**). Every other verb
is a plain socket client and fails when no instance is running.

### Recording

| Verb | Value | Notes |
| :--- | :--- | :--- |
| `start` | — | Recording starts immediately. If the model is still loading, recording proceeds and transcription waits — same as pressing the hotkey |
| `stop` | — | Schedules transcription. Pass `copy: false` to respect the configured output mode |
| `toggle` | — | `start` if idle, `stop` if recording |
| `wait` | `seconds` (default 30, capped at 3600) | Blocks until `state != PROCESSING`, then returns status plus `timed_out`. The cap keeps one request from pinning a control thread indefinitely |
| `command-mode` | `on`/`off` | Session-only non-injecting mode: captures started while on never type into a window or touch the clipboard. Omit the value to toggle. `status` reports `command_mode` |

`start`, `stop` and `toggle` wait (up to 1 s) for the UI state to settle before
replying, so `stop` reports `PROCESSING`/`READY` rather than a stale `RECORDING`.

Transcript text is never returned by `stop` itself — output goes to the clipboard
or is typed as usual. Read it from `last_transcription` on `status`/`wait`.

**Voice-command mode (non-injecting).** Ordinary dictation output always ends in
clipboard or typing, and `copy: false` only respects the configured output mode.
A voice-command controller should therefore switch the engine with
`command-mode on` before listening. Captures started while command mode is on
(push-to-talk, `start`, or `toggle`) transcribe normally but suppress typing,
clipboard writes, and the normal completion card; the transcript appears only
in `last_transcription` on `status`/`wait`, and `state` returns to `READY`.
`command-mode` is session-only and never written to the config file, so
`command-mode off` or an engine restart restores the user's normal dictation
output.

A ready-made, allowlist-only client for this loop is
`src/command_controller.py` (`match` and `run`, dry-run by default, exact
phrase matching, `argv` actions with no shell). See
[`command_mode.md`](command_mode.md).

### Meeting capture

| Verb | Value | Notes |
| :--- | :--- | :--- |
| `meeting` | `on`, `off` (omit to toggle) | Enables long, non-injecting meeting capture |
| `meeting-start` | — | Starts a capture; requires meeting mode on, and does not inject text. Returns `meeting_state`, `meeting_elapsed_s`, `meeting_progress` |
| `meeting-stop` | — | Stops the capture and reads its audio back for the batch pipeline |
| `meeting-spill` | `minutes` (1–240) | In-memory spill threshold |
| `meeting-format` | `text`, `json`, `markdown` (omit to cycle) | Transcript form |
| `meeting-output` | `folder` | Where transcripts are written |
| `speakers` | ordered names (comma-separated string or list) | Speaker-name metadata applied to the next rendered transcript (not saved to config) |
| `diarization-download` | — | Downloads the speaker-diarization graphs (~40 MB) with explicit consent. Non-blocking; returns `diarization_download` (`true` when an install started, `false` when ready already or `VT_DIARIZATION_MODELS` is set) and `diarization_download_reason` (why nothing started, or `null`) |

`meeting-start` is deliberately unbounded by default — a multi-hour workshop is
what the mode is for, and a default ceiling would silently truncate exactly that
case. Set `VT_MEETING_MAX_SECONDS` (seconds, ≥60) to have any capture stopped at
a deadline — whether it was started with `meeting-start` or from the settings
modal. The reason is logged, the timer is cancelled when the capture stops, and
it can never stop a later meeting. Unset is unchanged: no timer, no log line.

`speakers` and `hotkey` values are capped at 4096 characters. An over-long value
is rejected with the limit in the message — never truncated.

When `diarization` is on but the speaker model is unavailable, `meeting-start`
still starts the capture and returns a non-null `meeting_warning`; the finished
transcript is written as one speaker and keeps that warning in
`status.meeting_warning`. `status.diarization_ready` says whether the graphs and
runtime are available now. `diarization-download` refuses with a reason when
`VT_DIARIZATION_MODELS` is set — place the graphs at that override instead.

### Devices

| Verb | Value | Notes |
| :--- | :--- | :--- |
| `mics` | — | Returns `devices`: a list of input device names |
| `set-mic` | name substring | First case-insensitive substring match wins; errors if nothing matches |
| `rescan-mics` | — | Re-enumerates input devices and re-resolves the selected mic. Returns `devices`, `device` and `missing` (inputs the engine still cannot see, each with the `holder` app when known). Refused while recording |

> **Why `rescan-mics` exists.** PortAudio builds its device list once, at
> startup, and *omits* any device it cannot open at that moment instead of
> marking it unavailable. A microphone another app is holding then — PipeWire
> routing the system default, a level meter, a browser — is therefore missing
> from `mics` for the life of the process, even though it is plugged in. This is
> the only verb that repairs that without a restart; it is also the settings
> modal's **Reset Microphones** item.

### Settings

Every one of these persists to the active config file — `config/config.yaml` in
a git checkout, or `audio_device_config.json` in the per-user data dir for a
packaged install (Nix/AppImage/`.exe`) — exactly as a change made in the
settings modal would. See
[Where Your Files Live](configuration.md#where-your-files-live-user-editable-assets).

| Verb | Value | Accepted values |
| :--- | :--- | :--- |
| `output` | mode | `clipboard`, `type`, `type_fast` |
| `numbers` | mode | `auto`, `digits`, `words` |
| `punctuation` | mode | `full`, `no_terminal_period`, `no_punctuation`, `aesthetic_lowercase`, `gen_z` |
| `structure` | mode | `off`, `inline`, `blocks` — turns spoken lists into bullets. `blocks` emits real line breaks, so **typing downgrades it to `inline`**: read `structure_setting` for what the user chose and `structure_mode` for what is in force |
| `cleanup` | mode | `off`, `artifacts`, `full` — how much the cleanup pass may change the words: `off` keeps everything, `artifacts` removes noise only, `full` also resolves self-corrections. See `docs/cleanup_modes.md` |
| `diarization` | state | `on`, `off` (omit to toggle) — label speakers in meeting transcripts. `off` (the shipped default) never loads the diarization model. Reports `diarization` (effective) and `diarization_setting` (configured); `status` also reports `diarization_ready`, reflecting whether the graphs/runtime are available now |
| `diarization-speakers` | count | `auto`, or `2`–`8` — optional expected speaker count (omit to cycle `auto 2 … 8`) |
| `diarization-model` | model | `diarization` — registry name of the model bundle; startup-loaded, so a change needs a restart |
| `theme` | theme | `auto`, `green`, `cyan`, `blue`, `magenta`, `yellow`, `red`, `white` |
| `trailing-space` | state | `on`, `off` (omit to toggle) |
| `auto-punctuate` | state | `on`, `off` (omit to toggle) |
| `serial` | state | `on`, `off` (omit to toggle) |
| `spell` | state | `on`, `off` (omit to toggle) |
| `middle-click` | state | `on`, `off` (omit to toggle) |
| `hotkey` | command | `list` (default), `keys`, `add <chord>`, `remove <chord>`, `reset` |
| `mute` | state | `on`, `off` (omit to toggle) |
| `wpm` | words-per-minute | Integer WPM, e.g. `40`, `60`, `80` (omit to cycle presets) |
| `vocabulary` | `tech,medical,government` or `none` | Field word lists to apply. Returns `vocabulary` |
| `visualizer` | `off`, `wave`, `bars`, `pulse` | Animates the recording box with your voice (Linux). Returns `visualizer` |
| `live-preview` | `off`, `on` | Shows words in the recording box while you speak (Linux). Returns `live_preview` |
| `final-pass` | `auto`, `on`, `off` | Transcribes the whole recording again on release. Returns `final_pass` |
| `formatter` | `off`, `on` | Enables the on-device formatter. Returns `formatter` and `formatter_setting` |
| `formatter-model` | `s1-mini` | Which formatter model to load. Returns `formatter_model` |
| `formatter-style` | `casual`, `semi-casual`, `semi-formal`, `formal` | The formatter's writing style. Returns `formatter_style` |
| `formatter-context` | `general`, `email` | What the text is for. Returns `formatter_context` |

`on`/`off` also accept `true`/`false`, `1`/`0`, `yes`/`no`, `enable`/`disable`.

### Optional model downloads

Required weights (the ASR) install themselves on first run. The optional
on-device formatter model does **not** download on its own under a terminal UI: a
full-screen TUI owns the terminal in raw mode, so a consent prompt on stdin from
a background download thread would be drawn underneath the TUI and would block
on keystrokes the TUI is consuming. Instead, the first use of an enabled
formatter reports the model and its size through the status line and waits.

| Verb | Notes |
| :--- | :--- |
| `formatter-download` | Explicitly fetch the formatter model (e.g. `"S1-mini" by "Superwhisper"`, ~462 MiB). Runs on a daemon thread; progress arrives through the same status handler as the ASR download. Returns `formatter_download: true` when an install was started, `false` when the weights are already present or `llama-server` is unavailable |

`VT_AUTO_DOWNLOAD_MODEL=1` is standing consent and skips the gate; `0` disables
model downloads entirely. Standalone use (`python -m
voice_transcriber.model_download --model formatter`) still prompts on a real
terminal, where `input()` actually works.

### Push-to-talk binds

`hotkey` (aliases `hotkeys`, `binds`) manages the chords that start dictation.
`Alt+Shift` is only the shipped default — a user can hold any number of chords,
including a remapped one or a single key. Every reply carries the resulting list
as `hotkeys`, so no follow-up call is needed:

```bash
python src/main.py hotkey --json                          # ["alt+shift"]
python src/main.py hotkey keys --json                     # every valid key name
python src/main.py hotkey "add ctrl+shift" --json         # add one
python src/main.py hotkey "add f13" --json                # single key
python src/main.py hotkey "remove alt+shift" --json       # drop one
python src/main.py hotkey reset --json                    # back to Alt+Shift
```

`hotkey keys` returns `[{name, group, aliases}, ...]` for every bindable key,
derived from the single declaration table the backends resolve through
(`src/voice_transcriber/keybinds.py`), so the list a caller sees cannot drift
from what the matcher accepts. Every reply also carries the resulting
`hotkeys` list, so no follow-up call is needed.

Chords are `+`-joined names from that table: modifiers
(`ctrl`/`leftctrl`/`rightctrl`, `alt`, `shift`, `meta` — also `super`/`win`/`cmd`),
`f1`–`f24`, letters, digits, `space`, `tab`, `esc`, `enter`,
backspace/delete/insert, arrows, `home`/`end`/`pageup`/`pagedown`, `capslock`,
`printscreen`, `scrolllock`, `pause`, `menu`. A bare modifier matches either
side; `rightctrl+shift` matches only the right one; aliases (`option`, `pgup`,
`return`, `escape`, …) resolve to the same chord. Removing the final bind is
refused (push-to-talk has to stay reachable from the keyboard), and so is adding
a chord that is already bound. Changes are persisted to `hotkeys:` in the config
file and pushed at the live hotkey backend immediately.

### Interactive modals

| Verb | Notes |
| :--- | :--- |
| `settings` | Opens the settings modal — the only configuration entry point |
| `mic` | Opens the microphone picker modal |
| `theme` (no value) | Opens the theme picker modal |

These draw on the real terminal and read keystrokes, so they are **interactive** —
they suspend the ratatui frontend while Python owns the screen, then resume.
Do not call them from a non-interactive script expecting an immediate return.
They are refused while recording.

### Lifecycle

| Verb | Notes |
| :--- | :--- |
| `reset-defaults` | Restores shipped defaults; keeps the microphone choice and the dictionary |
| `reset-terminal` | Resets terminal state and the clipboard bridge |
| `doctor` | Runs diagnostics **locally** (no engine needed): audio devices, default-microphone **mute state**, permissions, acceleration, model weights. `--fix` unmutes a muted default microphone. Exits non-zero when a check fails |
| `ping` | Returns `pid`; cheap liveness check |
| `quit` | Replies first, then shuts the engine down (~0.25 s later) |

---

## Scripting recipes

### Record, transcribe, read the text

```bash
python src/main.py start
sleep 3                                   # speak
python src/main.py stop
python src/main.py wait --json | python -c 'import json,sys; print(json.load(sys.stdin)["last_transcription"])'
```

### Wait for an instance to come up

The socket appears as soon as the engine can serve commands (before the model
finishes loading):

```bash
for _ in $(seq 1 60); do
  python src/main.py ping >/dev/null 2>&1 && break
  sleep 1
done
python src/main.py status --json
```

### Python client

```python
import sys
sys.path.insert(0, "src")
import control

reply = control.send_command("toggle")
if not reply["ok"]:
    raise SystemExit(reply["error"])

reply = control.send_command("output", value="type_fast")
print(reply["output_mode"])
```

`send_command` never raises: transport problems come back as
`{"ok": False, "error": ...}` so callers branch on `ok`.

### Query without the CLI

```bash
printf 'ping\n'   | socat - "UNIX-CONNECT:$XDG_RUNTIME_DIR/vt-control-$(id -u).sock"
printf 'status\n' | nc -U "$XDG_RUNTIME_DIR/vt-control-$(id -u).sock"
```

---

## Testing with the control API

Because the vocabulary matches the frontend, tests can exercise the whole stack
as a black box:

```python
import control, time

def test_dictation_round_trip(engine_fixture):
    assert control.send_command("start")["ok"]
    time.sleep(2)                      # feed audio
    control.send_command("stop")
    status = control.send_command("wait", value="20")
    assert status["ok"] and not status["timed_out"]
```

`tests/shared/test_control.py` pins the protocol, the isolation guarantees, the
CLI exit codes, and that every documented verb is either handled or explicitly
rejected.

---

## For LLM agents

The API is designed to be driven without reading the source.

1. **Discover the surface** — do not guess. This works with or without a
   running instance, because the catalogue is served from the local code:

   ```bash
   python src/main.py help --json
   ```

   Each verb maps to a spec:

   ```json
   {
     "output": {
       "summary": "Set how transcriptions are delivered",
       "value": "mode",
       "choices": ["clipboard", "type", "type_fast"],
       "required": true
     },
     "middle-click": {
       "summary": "Middle-mouse-button push-to-talk",
       "value": "state",
       "choices": ["on", "off"],
       "toggles": true
     }
   }
   ```

   `choices` is the closed set of accepted values, `required` means the value
   must be supplied, `toggles` means omitting it flips the current state, and
   `returns` lists extra reply keys.

2. **Always use `--json`** so you parse structured output instead of prose.

3. **Check `ok` before anything else.** On failure read `error`; do not retry
   blind. Unknown verbs never reach the engine (exit code `2`).

4. **Prefer one connection per command.** The protocol is request/response; do
   not hold a connection open between commands.

5. **Read the transcript from `status`/`wait`**, not from `stop`:

   ```bash
   python src/main.py wait --json     # includes last_transcription
   ```

6. **`stop` is asynchronous.** `state` becomes `PROCESSING` and later `READY`.
   Use `wait` rather than sleeping a fixed amount.

7. **Avoid modal verbs in automation.** `settings`, `mic` and valueless `theme`
   take over the terminal and wait for a human. Use the granular setting verbs
   instead — they do the same thing without needing a keyboard.

8. **Never write to the socket with a partial line and no newline** if you reuse
   a connection; each connection expects exactly one request.

9. **`quit` terminates the app.** Only use it to shut down an instance you
   started.

### Safe defaults for an agent

| Goal | Command |
| :--- | :--- |
| Is it running? | `python src/main.py ping --json` |
| What is it doing? | `python src/main.py status --json` |
| How much time have I saved? | `python src/main.py status` (the `lifetime_time_saved` field, on every platform) |
| Dictate something | `start` → wait → `stop` → `wait --json` |
| Change output | `python src/main.py output clipboard` |
| Silence the cues | `python src/main.py mute off` |
| Pick a mic | `python src/main.py mics` then `set-mic "<substring>"` |
