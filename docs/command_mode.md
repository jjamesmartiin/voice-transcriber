# Voice command mode & the command controller

Voice Transcriber's engine can capture speech **without injecting it**. The
`command-mode` control verb puts a running engine into that session-only mode,
and `src/command_controller.py` is a small, deliberately strict client that
turns those transcripts into configured actions on your computer.

This is the safe foundation for voice-driven computer control — not a
natural-language shell. It does not use an LLM to guess intent, and it cannot
run arbitrary text as a command.

## Quickstart

```bash
# 1. See where your per-user allowlist belongs (or use --commands / VT_COMMAND_CONFIG).
python src/command_controller.py path

# 2. Copy the example and edit it for your apps/commands.
mkdir -p "$(dirname "$(python src/command_controller.py path)")"
cp config/example-config/commands.yaml.example "$(python src/command_controller.py path)"

# 3. Test matching without touching the engine.
python src/command_controller.py match "open browser"

# 4. Start the controller with the engine running (dry run by default).
python src/command_controller.py run

# 5. Actually execute matched actions. Actions ask on a TTY by default
#    (confirm: true); set confirm: false to opt out. --yes approves all
#    configured confirm:true actions non-interactively.
python src/command_controller.py run --execute

# Useful flags: --once (exit after one capture), --socket PATH, --poll SECONDS,
# --commands PATH.
```

Example allowlist (`config/example-config/commands.yaml.example`):

```yaml
version: 1
commands:
  - phrase: "open browser"
    description: "Open the default browser"
    argv: ["xdg-open", "https://example.com"]
    confirm: true

  - phrases: ["open terminal", "new terminal"]
    argv: ["x-terminal-emulator"]
    confirm: true
```

## Safety model

| Rule | Behaviour |
| :--- | :--- |
| **Exact allowlist match** | Transcripts are normalised (lowercase, punctuation to spaces, whitespace collapsed) and must equal a configured `phrase`/`phrases` entry exactly. No fuzzy matching, substring matching, regex, or transcript interpolation. |
| **No shell** | Each action is an `argv` list (never a string) run with `shell=False`. Shell metacharacters stay literal arguments. |
| **Dry run by default** | `run` only reports the action unless `--execute` is passed. |
| **Confirmation** | Every action defaults to `confirm: true`, requiring a TTY `y`/`yes` answer or explicit `--yes`; otherwise it is refused rather than hanging. Set `confirm: false` only for actions you trust unattended. |
| **Bounded** | Each action has a timeout (default 30s) and optional `cwd` (relative paths resolve from the config file's directory). Failures are reported, never raised as crashes. |
| **Engine stays non-injecting** | The controller turns `command-mode on` before listening and restores the previous setting on exit. It ignores any capture already in flight when it starts, and exits if command mode is turned off externally. |
| **No hidden config** | Missing/malformed allowlists fail loudly (exit 2) with a message naming the file; no defaults execute anything. |

## Config schema

Top level: `version: 1` (optional) and `commands:` (list). Each entry:

| Key | Required | Meaning |
| :--- | :--- | :--- |
| `phrase` | one of | Exact spoken phrase to match |
| `phrases` | one of | Non-empty list of phrases that share one action |
| `argv` | yes | Non-empty list of non-empty strings; executed without a shell |
| `description` | no | Human-readable note shown with the action |
| `confirm` | no | `true` (default) or `false` |
| `timeout` | no | Positive seconds; default `30` |
| `cwd` | no | Working directory; relative paths resolve from the config file's directory |

Unknown keys, duplicate normalised phrases, non-string arguments and NUL bytes
are rejected.

## Matching and lifecycle

The engine enters `RECORDING` → `PROCESSING` → `READY` for each capture while
command mode is on; the controller polls `status` (default every 0.2s) and acts
only on a transition from an active state into `READY`. The transcript is
`last_transcription` from the same status reply. A capture completed while the
controller is still waiting for the engine to return to `READY` at startup is
ignored.

Exit codes: `0` success, `1` no match for `match` / engine error, `2` config
error, `130` interrupted.

## Deliberately not included yet

* natural-language intent parsing or an LLM planner (add later only with an
  explicit approval flow and an allowlist guardrail);
* typing arbitrary text or synthetic keystrokes beyond what a configured
  `argv` action itself does;
* automatic discovery/execution of unmatched commands — unmatched transcripts
  are reported and ignored.

For the engine-side non-injecting capture contract, see
[`control_api.md`](control_api.md) (`command-mode`, `start`/`stop`/`wait`).
