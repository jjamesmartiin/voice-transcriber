# Configuration

[← Back to the README](../README.md)

## Configuration

Settings live in one of two places, depending on how the app was installed:

* **Running the source from a git checkout** (`python src/main.py`, or the
  native venv `./scripts/run.sh`) — `<repo>/config/config.yaml`. Copy the annotated
  template first: without that file the app saves settings to the per-user data
  directory instead.
  ```bash
  cp config/example-config/config.yaml.example config/config.yaml
  ```
* **From a packaged install** (`nix run`, AppImage, Windows `.exe`) —
  `audio_device_config.json` in the per-user data directory (same keys, JSON).
  On a Nix machine this includes `nix run .` and `./scripts/run.sh`, even inside
  a clone. See [Where Your Files Live](#where-your-files-live-user-editable-assets).

Both formats carry the same keys and the same `VT_*` per-session overrides.

Supported options:
- `vocabulary`: field word lists applied over the general dictionary: `tech`
  (default), `medical`, `government`, comma-separated, or `none`. Your personal
  dictionary wins over all of them. Settings: *Menu: Vocabulary*.
- `visualizer`: `wave` (scrolling waveform), `bars` (equaliser) or `pulse` (a
  beam that swells) behind "RECORDING" while you speak; `off` by default.
  Linux only. Settings: *Display: Visualizer*.
- `live_preview`: `on` shows the words in the recording box while you speak
  (Linux; default `off`).
- `final_pass`: transcribe the whole recording again on release — `auto`
  (default: with a GPU, else only around pauses and cuts), `on` or `off`.
- `is_muted`: `true` (default) silences the audio cues, not the microphone; set
  `false` to hear them.
- `output_mode`: `clipboard`, `type` (slow/safe), or `type_fast` (optimized).
- `auto_type`: `true` (direct keystroke injection) or `false` (clipboard only).
- `auto_type_trailing_space`: append a space after auto-typed text.
- `auto_type_auto_punctuate`: enforce terminal punctuation on auto-typed text.
- `number_digits`: `auto` (default: only consecutive spoken digit chains such as phone/serial numbers become digits, while ordinals and small isolated counts read as words — `"the 5th item"` → `"the fifth item"`, `"I have 2 dogs"` → `"I have two dogs"`), `digits` (always convert), or `words` (never convert). Legacy `true`/`false` are accepted as aliases for `digits`/`words`. Spoken dates are the one exception in `auto`/`digits`: the day is always written as an ordinal numeral (`"October twentieth"` → `"October 20th"`, `"the twentieth of October"` → `"the 20th of October"`, `"October twentieth twenty twenty five"` → `"October 20th, 2025"`); `words` mode leaves them spelled out. In `digits` mode a **neighbouring word decides the reading of a spoken time or amount**, because the bare number is ambiguous — `"at one forty nine"` → `"at 1:49"`, `"one forty nine dollars"` → `"$1.49"`, `"a dollar forty nine"` → `"$1.49"`, `"twenty five dollars fifty"` → `"$25.50"`, `"three hundred and fifty bucks"` → `"$350"`, while an untriggered `"he owes me one forty nine today"` is left as spoken rather than guessed.
- `serial_collapse`: `true` (default) writes serial numbers, model/part codes and NATO phonetic dictation as a single token (`"A B C 1 2 3"` → `ABC123`, `"Alpha Bravo 4"` → `AB4`); `false` keeps single-space separators. Prose is never touched: a quantity followed by the indefinite article (`"170 a month"`, `"20 a year"`) stays as spoken, so only trigger-anchored or unambiguous runs collapse.
- `spell_command`: `true` (default) enables the verbal spell command (`"spell C A T"` → `CAT`); `false` leaves `"spell ..."` phrases untouched.
- `keep_bluetooth_handsfree`: `true` keeps Bluetooth devices in hands-free mode so media does not pause when recording ends.
- `punctuation_mode`: `full`, `no_terminal_period`, `no_punctuation`, `aesthetic_lowercase`, or `gen_z` — the five
  [formatting presets](usage.md#-formatting-mode-presets) above. Friendly aliases resolve to the
  same preset (`casual`, `autocorrect`, `aesthetic`, `pure_gen_z`, `lowercase_no_punctuation`, legacy
  `semi-formal`), so what the TUI shows and what the file stores never disagree.
- `structure_mode`: spoken-list formatting — `off` (default), `inline` (markers only: `"- one. - two."`), or `blocks` (real bullets and paragraph breaks). Typed output is automatically downgraded to `inline`, because a newline is an Enter keypress in whatever window has focus; `blocks` is for the clipboard/paste path. See [`docs/formatting.md`](formatting.md).
- `cleanup_mode`: how much the post-processing pass may change the words — `off` (keeps every word, deletes nothing), `artifacts` (default: removes noise: silence hallucinations, filler, stutters, trailing mutterings — but leaves your corrections verbatim), or `full` (also resolves self-corrections such as `"Tuesday no sorry Wednesday"` → `"Wednesday"`). Number/date formatting, the dictionary, casing and the punctuation preset are separate settings and are not gated by it. See [`docs/cleanup_modes.md`](cleanup_modes.md).
- `enable_slm`: `true` to enable the optional local vLLM grammar-polish pass (default `false`).
- `formatter`: `on` to enable the optional on-device rewrite (default `off`; it needs the
  separate ~462 MiB model, see [Model Weights](privacy.md#model-weights--offline-operation)). `formatter_style`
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
> `vt status` on any platform.

Options can also be changed live from the settings modal (`s`/`S`/`,` in the
terminal), or programmatically via the [Control API](control_api.md).

## Where Your Files Live (User-Editable Assets)

**Nothing is ever written into a read-only location** — not the Nix store, not an
AppImage mount, not the PyInstaller bundle interior. Models, settings,
dictionaries, stats and meeting transcripts all resolve to a **user-writable
directory** you can edit, back up or delete. Which directory depends only on how
the app was installed:

| Asset | Source run from a git checkout | Packaged install (`nix run`, AppImage, Windows `.exe`) |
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

**Using `nix run`?** The app reads the files under `<data-dir>/config/`, not the
ones in your clone. Edit `<data-dir>/config/dictionary.local.yaml`; no restart
is needed. The `python src/dictionary.py` commands below apply to a source run; on
NixOS prefix them with `nix develop --command`.

Every location has an override, so you are never stuck with the default:

| Asset | Override |
| :--- | :--- |
| Cohere ASR weights | `VT_MODEL_DIR` (optional models reuse it only if already complete there) |
| Diarization / Parakeet weights | `VT_DIARIZATION_MODELS`, `VT_PARAKEET_MODELS` |
| Offline model bundle | `VT_MODEL_SOURCE_DIR` |
| Meeting transcripts | `VT_MEETING_OUTPUT_DIR` |
| Settings file | `VT_CONFIG_FILE` (also how the test suite keeps off your live settings) |
| Formatter request budget | `VT_FORMATTER_TIMEOUT_S` (default `3`; past it the rewrite is discarded) |
| Quicker final pass (experimental) | `VT_FINAL_DRAFT=1`: use the live text as a draft. `VT_FINAL_SKIP_TAIL=1`: leave the last live chunk to the final pass, unless the pass seems to miss it. `VT_FINAL_ROLL=10`: work in stretches of about that many seconds while you talk, each heard again with `VT_FINAL_ROLL_CONTEXT` seconds (default `4`) before it |
| Stats file | `VT_STATS_FILE` |
| Log file | `VT_LOG_FILE` |
| External dictionary | `dictionary_file` in the config |
| Any single setting | its `VT_*` variable (e.g. `VT_OUTPUT_MODE`, `VT_UI_THEME`) |

> **Read-only installs never need write access to themselves.** A Nix store
> path, an AppImage and an extracted `.exe` folder can all sit on a read-only
> filesystem: on first run the app creates whatever it needs under the per-user
> data dir (or the folder next to a portable EXE) and keeps using it from then
> on.

## Custom Word & Phrase Dictionary

Voice Transcriber includes a high-speed Trie-compacted custom dictionary replacer (~0.005 ms execution time) that matches spoken words and technical phrases case-insensitively, respects word boundaries, and applies exact replacement casing and formatting.

### Add your own words

1. Create or open your personal dictionary. For an installed app (`nix run`,
   AppImage, Windows `.exe`) that is:
   - Linux and macOS: `~/.local/share/vt/config/dictionary.local.yaml`
   - Windows: `%LOCALAPPDATA%\vt\config\dictionary.local.yaml`

   From a git checkout it is `config/dictionary.local.yaml`.
2. Add one line per fix, written as *what the app typed*: *what you wanted*,
   indented under `dictionary:`.

   ```yaml
   dictionary:
     cube ctl: kubectl
     jon smyth: Jon Smythe
   ```

3. Save and dictate. The change applies from your next dictation, with no
   restart and no rebuild.

An entry here replaces every match. If the phrase is also normal speech, use a
[contextual rule](#contextual-disambiguation-rules) instead, which only fires
beside words you name. A rule of yours with the same `target` as a built-in one
replaces the built-in rule rather than adding to it.

If an entry does nothing, check the indentation: a file that is not valid YAML
is skipped without an error.

To version these words and back them up without publishing them, see
[Keep your dictionary in a private git repository](#keep-your-dictionary-in-a-private-git-repository).

### Two-Tier Dictionary Architecture

Voice Transcriber automatically layers two dictionaries at runtime with zero latency penalty:

1. **Common Dictionary (`config/dictionary.yaml`)**:
   - **Committed to git**.
   - Shipped with the repository for shared developer tools, cloud infrastructure, and open-source packages (`kubectl`, `NixOS`, `systemctl`, `GitHub`, `0xDEADBEEF`, `UART`, etc.).
2. **Personal / Local Dictionary (`config/dictionary.local.yaml`)**:
   - **Gitignored** (`.gitignore`).
   - Private to your machine. Used for personal system hostnames (`workstation-1`), family/coworker names, client names, private project codenames, or personal addresses.
   - Simply copy `config/dictionary.local.yaml` to transfer your personal vocabulary between computers!
   - If you keep it in [its own private repository](#keep-your-dictionary-in-a-private-git-repository), `config/personal/dictionary.yaml` is read instead.

Local definitions take precedence over common definitions if there is an overlap.

### Keep your dictionary in a private git repository

This gives you history and undo without publishing your words. The repository
has no remote unless you add one. The commands are for Linux and macOS; see
[Windows](#private-dictionary-on-windows) below.

**1. Pick a folder.** Run this in the terminal you will use for the next steps.

```bash
# In a git checkout, from its root (the main repository ignores this folder):
DICT="$PWD/config/personal"
mkdir -p "$DICT"
```

With no checkout (AppImage, or `nix run` from a URL), use any folder of your own
instead:

```bash
DICT="$HOME/vt-dictionary"
mkdir -p "$DICT"
```

`DICT` lasts only as long as the terminal. In a new one, run this step again.

**2. Move in any words you already have.** Your file may be in the checkout
(`config/dictionary.local.yaml`) or in the app's data folder:

```bash
APP="${XDG_DATA_HOME:-$HOME/.local/share}/vt/config"
ls -l config/dictionary.local.yaml "$APP/dictionary.local.yaml" "$DICT/dictionary.yaml" 2>/dev/null
```

Move your file to `$DICT/dictionary.yaml` with `mv`. If there is more than one,
copy the entries into that one file and delete the others. If there are none,
create it:

```yaml
dictionary:
  jon smyth: Jon Smythe
```

**3. Commit it.**

```bash
git -C "${DICT:?see step 1}" init -b main
git -C "${DICT:?see step 1}" add dictionary.yaml
git -C "${DICT:?see step 1}" commit -m "my dictionary"
```

If the commit stops with `Author identity unknown`, set your name and email for
this repository, then commit again:

```bash
git -C "${DICT:?see step 1}" config user.name "Your Name"
git -C "${DICT:?see step 1}" config user.email "you@example.com"
```

**4. Link it for the installed app** (`nix run`, `./scripts/run.sh` on a Nix
machine, AppImage). These do not read your checkout. Skip this step if you only
run the source with `python src/main.py`.

```bash
mkdir -p "$APP"
ln -s "${DICT:?see step 1}/dictionary.yaml" "$APP/dictionary.local.yaml"
ls -l "$APP/dictionary.local.yaml"  # must show  -> your dictionary.yaml
cat "$APP/dictionary.local.yaml"    # must print your words
```

If `ln` says `File exists`, the app already has a dictionary there. Copy any
words you want into `$DICT/dictionary.yaml`, delete the old file and run `ln`
again. `cat` failing means the link points nowhere: delete it, set `DICT` again and
repeat. Do the same if you move the folder. A broken link loads no words, and
`dictionary.py add` would replace it with an ordinary file that git does not
track.

A checkout reads `$DICT/dictionary.yaml` directly, ahead of
`config/dictionary.local.yaml`. So where this page names
`dictionary.local.yaml`, edit your `$DICT/dictionary.yaml` instead.

**After a change:**

```bash
git -C "${DICT:?see step 1}" diff                      # what changed
git -C "${DICT:?see step 1}" commit -am "add words"
git -C "${DICT:?see step 1}" log -p                    # history
git -C "${DICT:?see step 1}" restore dictionary.yaml   # drop changes since the last commit
git -C "${DICT:?see step 1}" restore --source=HEAD~1 dictionary.yaml   # the version before that
```

`python src/dictionary.py add` and `remove` rewrite the whole file, so your
comments and layout are lost. If the file is not valid YAML, they move it aside
as `dictionary.yaml.corrupt-<time>` and start an empty one; `restore` brings
back your last commit.

**Back it up to a USB drive.** The backup is plain, unencrypted text, so anyone
with the drive can read the names and addresses in it. Mount the drive and
replace `/path/to/usb`:

```bash
git init --bare -b main /path/to/usb/vt-dictionary.git
git -C "${DICT:?see step 1}" remote add usb /path/to/usb/vt-dictionary.git
git -C "${DICT:?see step 1}" push -u usb main
```

After later commits, run `git -C "${DICT:?see step 1}" push` with the drive mounted. On another
machine, set `DICT` as in step 1, then restore with
`git clone /path/to/usb/vt-dictionary.git "$DICT"` (the folder must be empty or
absent) and repeat step 4 if you use the installed app. Set your git name and
email there too if the next commit asks for them.

#### Private dictionary on Windows

The git commands are the same; in PowerShell, set the folder with
`$DICT = "$PWD\config\personal"` (or any folder of your own) and create it with
`New-Item -ItemType Directory -Force $DICT`. A source run from a checkout needs
nothing else.

The installed `.exe` needs a copy. If you already added words to the app's file,
move it into `$DICT` first, because the copy overwrites it without asking:

```powershell
$app = "$env:LOCALAPPDATA\vt\config\dictionary.local.yaml"
if ((Test-Path $app) -and -not (Test-Path "$DICT\dictionary.yaml")) {
    Move-Item $app "$DICT\dictionary.yaml"
}
```

If both files exist, merge them by hand. Then:

```powershell
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\vt\config"
Copy-Item "$DICT\dictionary.yaml" "$env:LOCALAPPDATA\vt\config\dictionary.local.yaml"
```

The copy is one-way. Edit only `$DICT\dictionary.yaml` and copy again after each
change, or the next copy overwrites what you added elsewhere.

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
  nix os: NixOS
```

- **Case-Insensitive Matching**: `github`, `GitHub`, and `GIT HUB` all match the rule.
- **Word-Boundary Protection**: Shorter words will not corrupt longer words (e.g., `pr` will not match the "pr" inside "program" or "spring").
- **Paths Stay Put**: An entry that only changes casing is skipped inside paths, URLs, filenames and command flags (`github.com`, `~/.ssh`, `--url`).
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
