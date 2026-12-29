"""What the Linux backend needs to know when it runs inside WSL.

WSL is not a separate platform here: the engine is the ordinary Linux one, with
no global hotkeys. Only the microphone route, the clipboard and the control
socket's location differ. Nothing in this module listens to the Windows keyboard.
"""
import logging
import os
import shutil
import subprocess

logger = logging.getLogger(__name__)

WSLG_PULSE_SOCKETS = ("/mnt/wslg/PulseServer", "/mnt/wslg/runtime-dir/pulse/native")
CLIP_EXE = "/mnt/c/Windows/System32/clip.exe"
OSRELEASE = "/proc/sys/kernel/osrelease"

#: Starting a Windows program from WSL can take a second or more when cold, and
#: stopping clip.exe early would lose the text.
CLIP_TIMEOUT_SEC = 10.0

_ALSA_CONF = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data", "alsa-pulse.conf")


def on_wsl() -> bool:
    try:
        with open(OSRELEASE, encoding="utf-8") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


def prepare_audio() -> None:
    """Route audio to WSLg. Must run before PortAudio is loaded.

    Values the user already set are kept.
    """
    if not on_wsl():
        return
    if not os.environ.get("PULSE_SERVER"):
        sock = next((p for p in WSLG_PULSE_SOCKETS if os.path.exists(p)), None)
        if sock is None:
            logger.warning("No WSLg audio socket found; run 'wsl --update' on Windows")
            return
        os.environ["PULSE_SERVER"] = f"unix:{sock}"
    os.environ.setdefault("ALSA_CONFIG_PATH", _ALSA_CONF)


def clip_exe():
    """Path of the Windows clipboard tool, or None outside WSL."""
    if not on_wsl():
        return None
    return shutil.which("clip.exe") or (CLIP_EXE if os.path.exists(CLIP_EXE) else None)


def copy_to_windows(text: str) -> bool:
    """Copy through clip.exe. False means the caller should try another way."""
    tool = clip_exe()
    if tool is None:
        return False
    try:
        result = subprocess.run(
            [tool], input=text.encode("utf-16-le"), check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=CLIP_TIMEOUT_SEC)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("clip.exe failed: %s", exc)
        return False
    return result.returncode == 0
