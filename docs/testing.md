# Testing and CI

[← Back to the README](../README.md)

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
[`docs/agent_testing_workflow.md`](agent_testing_workflow.md) for the
release-quality protocol.

The [Control API](control_api.md) lets a test drive a **real running instance** as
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
