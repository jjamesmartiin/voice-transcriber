# Linux Setup and Usage

Voice Transcriber runs on Linux under both Wayland and X11.

Optional **Data: Dictation History** saves local compressed FLAC audio and
transcript/correction pairs. It is off by default; `history on` enables it for
this user. See [privacy](../../docs/privacy.md) for the 1 GiB limit and correction workflow.

The floating recording/status indicator is centered horizontally near the top
of the primary monitor, rather than across the combined desktop. If no primary
monitor is marked, it uses the first active monitor. Tk uses X11/XWayland monitor
bounds; if those are unavailable, it falls back to Tk's screen bounds. A Wayland
compositor may override window placement.

## Prerequisites

1. **Input Group Membership** (required for global hotkeys without root):
   ```bash
   sudo usermod -a -G input $USER
   ```
   Log out and log back in for this change to take effect. Without it the app
   still starts, with global hotkeys off.

   *NixOS configuration equivalent:*
   ```nix
   users.users.<username>.extraGroups = [ "input" ];
   ```

2. **Write access to `/dev/uinput`** (needed to type into other windows, and
   for the middle-click and mouse features). Check with `vt doctor`.

   *NixOS:*
   ```nix
   hardware.uinput.enable = true;
   users.users.<username>.extraGroups = [ "input" "uinput" ];
   ```
   *Other distros* (then add yourself to `input` as above and reboot):
   ```bash
   echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/99-uinput.rules
   ```

   The typed keys assume a **US QWERTY** layout. On another layout, if the text
   comes out wrong, switch the output mode to clipboard in settings.

3. **Audio Stack**:
   - PipeWire or PulseAudio running.
   - Microphone configured as default source.

## Running

### End users: the AppImage (recommended)
Download `vt-x86_64.AppImage` from the releases page, `chmod +x` it, and run it.
No Nix, no Python, no setup — the closure (Python, PyTorch, clipboard tools) is
bundled. The weights download on first run, or put a `model-bundle/` directory
next to the `.AppImage` for a fully offline install. See the
[installation guide](../../docs/installation.md#-linux-wayland--x11) for the FUSE / hotkey / GPU
prerequisites (all host-level, none Nix-related).

### Running from a git checkout
One verb = one script: `./scripts/setup.sh`, `./scripts/run.sh`, `./scripts/test.sh`, `./scripts/build.sh`,
`./scripts/clean.sh`. Each root script detects the toolchain and dispatches to
`platforms/<toolchain>/`:

- **Nix** (recommended): `nix run .` builds and launches with no venv.
- **Native** (apt + venv): `./scripts/setup.sh` then `./scripts/run.sh`.

Force one over auto-detection with `VT_USE_VENV=1` (native venv) or
`VT_TOOLCHAIN=nix|linux`.

```bash
./scripts/setup.sh        # venv + dependencies + model (~2.8 GB, one time)
./scripts/run.sh          # launch
./scripts/run.sh doctor   # system diagnostics
```

### With Nix directly
```bash
nix run .                         # launch
nix run .#setup                   # acquire the model
nix develop                       # dev shell (python -m pytest tests/shared)
```

## Hotkeys

**Optional one-button hands-free dictation:** Settings → **Hotkey: Mouse
(Hands-free)**, or `./scripts/run.sh middle-click-latch on`. Hold the middle
button still for at least **100 ms**, release, then speak. Click it again to stop
and transcribe. A short idle tap remains a normal middle click; moving/scrolling
at any time while holding keeps scrolling and does not start/stop dictation.
It decides on release, not on a timer. This mode is off by default and replaces
the optional mouse hold-to-talk mode when enabled. Keyboard binds stay available.

This mode requires a grabbed relative pointer and `/dev/uinput`; it never falls
back to passive detection that would leak clicks/pastes. The TrackPoint clone
preserves pointing-stick input properties so libinput can retain button scrolling,
including input-remapper's forwarded TrackPoint. No left+right → Enter chord is
added in hands-free mode. `status` reports `middle_click_latch_ready`; a false
value means the pointer is not available yet. `VT_GRAB_MOUSE=0` disables grabs.
Pointer events pass through VT while this mode is on, so native scrolling feel
and cursor responsiveness still require a check on the actual desktop.

- `Alt+Shift` (hold): Push-to-Talk — record while held; transcribe and paste/type on release.
- `Space` (tap while holding `Alt+Shift`): Hands-free latch mode. Release the keys and continue speaking; tap `Alt+Shift` again to stop.
- Middle-click (hold ~0.25 s): Mouse Push-to-Talk. A tap under ~100 ms is replayed as a normal middle click; a longer hold is swallowed (no primary-selection paste) and starts recording. Swallowing the click means *grabbing* the pointer, which routes raw mouse motion through this process — so on a high-polling-rate mouse the cursor can stutter while the app is busy. Set `VT_GRAB_MOUSE=0` to monitor the pointer passively instead, at the cost of the hold also clicking (and the left+right → Enter chord's clicks reaching the focused app). A grab is skipped while a button on that device is held down — the compositor counts buttons seat-wide, so taking the device away mid-press would leave it believing the button never came back up — and retried on the next device scan.
- `Ctrl` (held at release): Force clipboard output for this utterance even when auto-type is enabled.
- `Space` or `Enter` (in the terminal): Start/stop recording. Tap to start, tap again to stop, so you never hold a key while dictating.
- `s`, `S`, or `,` (in the terminal): Open the interactive settings modal — the only configuration entry point. The microphone, theme and mode-preset pickers live inside it.
- `r` (in the terminal): Reset the terminal and clipboard bridge.
- `q`, `Esc`, or `Ctrl+C` (in the terminal): Quit.

There is no global hotkey for settings; use the [Control API](../../docs/control_api.md)
to drive it from outside the terminal.

## Verification

Run the shared + Linux tiers (no audio devices or model weights required),
from the repo root:
```bash
./scripts/test.sh
```

Targeted tiers:
```bash
./scripts/test.sh shared     # cross-platform, model-free
./scripts/test.sh platform   # tests/linux
./scripts/test.sh e2e        # model/audio end-to-end (local only)
```

The live speaker→microphone acoustic suite needs real audio hardware:
```bash
nix develop --command python tests/e2e/test_live_speaker_mic_loopback.py all
```

---

## Troubleshooting

### 1. Microphone Captures Silence While in Discord, Browser, or WebRTC Calls
**Symptom:** Voice Transcriber records silence or reports "No audio recorded", even though Discord or your browser call hears you fine.  
**Causes & Fixes:**
- **The input is muted (PipeWire level):** the most invisible cause, because a muted source still opens cleanly, still reports the right channel count and sample rate, and then hands back an *exact-zero* signal. Discord says *"No audio input detected"*, Voice Transcriber records silence, and every device list looks perfectly healthy.
  ```bash
  wpctl get-volume @DEFAULT_AUDIO_SOURCE@     # prints [MUTED] when muted
  wpctl set-mute @DEFAULT_AUDIO_SOURCE@ 0     # unmute it
  ```
  `./scripts/run.sh doctor` reports this explicitly (it is the one check that can see it), and `./scripts/run.sh doctor --fix` unmutes it for you.
  - **Why it keeps coming back:** WirePlumber *persists* per-route mute state in `~/.local/state/wireplumber/default-routes`, so the mute is re-applied every time the device re-enumerates — replug, reboot, resume from sleep. It never clears itself. If your USB mic flaps, expect a previously muted mic to return muted:
    ```bash
    journalctl -k | grep -i "Product:"            # device arrivals
    journalctl | grep "spa.alsa.*No such device"   # the drop that precedes them
    ```
- **Multiple Microphones (e.g. Headset vs. Desk USB Mic):** Discord explicitly selected your headset mic, while PipeWire/GNOME's system default was set to another input. Voice Transcriber listens to the system `default` input.
  - To route your headset mic to both:
    ```bash
    wpctl status               # Look under "Sources:" for your headset microphone ID
    wpctl set-default <ID>     # e.g. wpctl set-default 101
    ```
    Or change it in desktop settings (**GNOME Settings → Sound → Input**). PipeWire will fan out audio to both apps simultaneously.
- **Direct ALSA Hardware Device (`hw:X,Y`):** Raw ALSA hardware devices enforce exclusive single-app access. If Discord or PipeWire opens `hw:X,Y`, Voice Transcriber will fail with `EBUSY`.
  - In Voice Transcriber's settings (`s`), always select **`default`** or **`pipewire`** instead of raw `hw:X,Y` devices.
- **A plugged-in mic is missing from the device list entirely:** PortAudio builds its device list *once*, at startup, and **omits** any device it cannot open at that moment rather than listing it as unavailable. A mic that something was holding when the engine started — a `hw:X,Y` in Discord, the GNOME Sound panel's level meter, a browser — therefore never appears in the list, no matter how often you reconnect it. The mic and cable are fine.
  - Fix it from the app: **`s` → Reset Microphones** re-enumerates the devices and re-resolves your selection (device indices shift whenever the list changes). Scriptable form: `./scripts/run.sh rescan-mics`.
  - If a mic is *still* absent, the app names whatever is holding it, and `./scripts/run.sh rescan-mics --json` reports it as `missing[].holder`. Close that app and re-scan.
  - Re-scanning re-initialises PortAudio, which closes open capture streams, so it is refused while recording.
  - Selecting `default`/`pipewire` up front avoids the whole problem: the PipeWire PCM is shareable, so it is never held exclusively and never missing.
- **Find out which mic is actually live:** open the microphone picker (`s` → **Microphone**) and speak. In the ratatui picker (the default on Linux), every visible row carries its own live level meter, so you can see at a glance which device is hearing you — typically the `default`/`pipewire` row is silent while a specific `hw:` device is the one picking up sound, which means the system default input is routed elsewhere (fix with `wpctl set-default`, above). If you forced the Rich UI with `VT_TUI=rich`, the picker does not meter levels.
  - The picker opens one capture stream per visible row, so the desktop's microphone-in-use indicator stays lit while it is open. Streams close when the picker does. Filtering the list narrows what gets opened, and a device another app holds exclusively (a raw `hw:X,Y` in Discord) is skipped — its row simply stays at 0%.

### 2. Global Hotkeys Not Detected
**Symptom:** Pressing `Alt+Shift` or the middle mouse button does nothing.  
**Fix:**
- Ensure your user is in the `input` group:
  ```bash
  sudo usermod -a -G input $USER
  ```
  Then log out and log back in.
- Run diagnostics to check device permissions:
  ```bash
  ./scripts/run.sh doctor
  ```

### 3. Keystrokes Not Appearing in Wayland Applications
**Symptom:** The notification shows "COMPLETED", but no text is typed into the focused window.  
**Fix:**
- Ensure `/dev/uinput` is writable (verified by `./scripts/run.sh doctor`).
- If using an application that rejects synthetic keystrokes, switch to clipboard mode (`./scripts/run.sh output clipboard`), which pastes via `wl-copy`.
