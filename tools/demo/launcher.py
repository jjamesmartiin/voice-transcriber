"""Start the real app with these sandbox-only substitutions.

1. Typing: there is no /dev/uinput here, so LinuxHotkeyManager.type_text is
   replaced with xdotool against the private Xvfb.
2. The "Global hotkeys are off" warning and the off-camera warm-up messages are
   hidden from the TUI.
3. Python's stderr goes to a log file so library chatter is not drawn over the TUI.
"""
import os
import runpy
import subprocess
import sys

# Refuse to run anywhere but the sandbox.
assert os.environ.get("DISPLAY") == ":99" and os.environ.get("HOME") == "/home/demo"
assert not os.path.exists("/dev/uinput") and not os.path.exists("/dev/input")

sys.path.insert(0, "/repo/src")
from voice_transcriber import hal  # noqa: E402 (path set above)
from voice_transcriber import tui_ratatui  # noqa: E402

# The HAL loads the platform package under its own name, so patch that copy.
hotkeys = hal.load_backend("linux", "hotkeys")


def type_text(self, text, fast=False):
    return subprocess.run(["xdotool", "type", "--delay", "12", "--", text]).returncode == 0


hotkeys.LinuxHotkeyManager.type_text = type_text

# Hide the sandbox-only hotkey warning and the off-camera warm-up messages.
HIDE = ("Global hotkeys are off", "Voice command mode", "Model Loading")
original = tui_ratatui.RatatuiTui.print_event


def print_event(self, title, message, level="info"):
    if not any(h in str(title) for h in HIDE):
        original(self, title, message, level)


tui_ratatui.RatatuiTui.print_event = print_event

# Library chatter on stderr (download bars, hotkey notes) would otherwise be
# drawn over the TUI in this sandbox; keep it in a log instead.
os.dup2(os.open("/tmp/app-stderr.log", os.O_WRONLY | os.O_CREAT, 0o600), 2)
sys.argv = ["main.py"]
runpy.run_path("/repo/src/main.py", run_name="__main__")
