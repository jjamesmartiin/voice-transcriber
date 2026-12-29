# Running inside WSL

> **Status: experimental.** Tested only in a Linux sandbox that imitates WSL
> (`tools/wsl_sim/`). The real WSLg microphone, the real Windows clipboard and
> the shortcuts below have not been tried on a Windows PC yet.

The engine runs in WSL. A Windows shortcut starts and stops it, and the text
lands on the Windows clipboard for you to paste. Voice Transcriber never listens
to the Windows keyboard and runs no helper on Windows.

For hold-to-talk and typing straight into apps, use the
[native Windows app](../platforms/windows/README.md) instead.

## Set up

You need WSL 2 with WSLg (`wsl --update`), and in *Windows Settings → Privacy &
security → Microphone*, **Let desktop apps access your microphone** turned on.

1. Install in WSL: `nix profile install github:jjamesmartiin/voice-transcriber`.
   To try the unreleased branch, add `/wsl` to the end of that address.
   Without Nix, use a clone as in the [installation guide](installation.md); on
   Ubuntu also run `sudo apt-get install -y libportaudio2 libasound2-plugins`.
2. Run `vt` and leave that terminal open.
3. In a second terminal, run `vt output clipboard`, then `vt doctor`.
4. Press `Space` in the app, speak, press `Space` again, and paste somewhere.

From a clone, use `./scripts/run.sh` wherever this page says `vt`.

## Bring your settings from another machine

Presets, cleanup, vocabulary and your personal dictionary live in two files in
`~/.local/share/vt/` for a packaged install:

- `audio_device_config.json`: every setting, including the formatting preset
- `config/dictionary.yaml`: your own words and replacements

Quit `vt` in WSL, copy both to the same paths there, start `vt`, then run
`vt output clipboard`. In Windows Explorer the WSL files are under
`\\wsl.localhost\`. If the microphone is not found, choose `default` in settings.
A clone keeps its settings elsewhere: see
[Where Your Files Live](configuration.md#where-your-files-live-user-editable-assets).

## Add a Windows shortcut

The shortcut runs this command. Press it once to start and again to stop:

```
C:\Windows\System32\wsl.exe -e bash -lc "vt toggle"
```

Try the command in PowerShell first. Add `-d <name>` after `wsl.exe` if the app
is not in your default distribution.

- **PowerToys:** *Keyboard Manager → Remap a shortcut*, action **Run Program**.
  Program: `C:\Windows\System32\wsl.exe`. Arguments:
  `-e bash -lc "vt toggle"`. Choose hidden visibility, and to start another
  instance if it is already running.
- **Windows alone:** make a desktop shortcut to the command, open its
  *Properties*, and set **Shortcut key** and **Run: Minimized**.

Both are press-to-start, press-to-stop. Neither can do hold-to-talk. On a
managed work PC, check that PowerToys and WSL are allowed.

## If something is wrong

| Symptom | Try |
| :--- | :--- |
| Records silence, often after sleep | `wsl --shutdown` in PowerShell, then start `vt` again |
| "No WSLg audio socket found" | `wsl --update`, then `wsl --shutdown` |
| Nothing on the clipboard | `vt doctor` should list `clip.exe`; if not, turn on `[interop] enabled = true` in `/etc/wsl.conf` |
| "no running Voice Transcriber" | The app is not running, or runs in another distribution or as another user |

## Testing without Windows

`tools/wsl_sim/run.sh` runs the packaged app with a WSL kernel name, a stand-in
WSLg audio socket and a stand-in `clip.exe`, then dictates a clip through
`vt toggle`. Its header has the command.
