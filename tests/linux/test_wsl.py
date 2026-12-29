"""The Linux build inside WSL: WSLg audio, Windows clipboard, one socket path."""

import os
import subprocess

import pytest

from voice_transcriber import control, hal
from voice_transcriber.platform.linux import clipboard, wsl

# The HAL façade loads its own copy of the backend package.
hal_wsl = hal.load_backend("linux", "wsl")


@pytest.fixture
def in_wsl(monkeypatch, tmp_path):
    release = tmp_path / "osrelease"
    release.write_text("6.6.87.2-microsoft-standard-WSL2\n")
    pulse = tmp_path / "PulseServer"
    pulse.touch()
    for module in (wsl, hal_wsl):
        monkeypatch.setattr(module, "OSRELEASE", str(release))
        monkeypatch.setattr(module, "WSLG_PULSE_SOCKETS", (str(pulse),))
    monkeypatch.setenv("VT_PLATFORM", "linux")
    # setenv first so monkeypatch restores whatever prepare_audio writes.
    for name in ("PULSE_SERVER", "ALSA_CONFIG_PATH"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return pulse


def _not_wsl(monkeypatch, tmp_path):
    release = tmp_path / "plain"
    release.write_text("7.2.9\n")
    monkeypatch.setattr(wsl, "OSRELEASE", str(release))


def test_audio_goes_to_wslg(in_wsl):
    wsl.prepare_audio()
    assert os.environ["PULSE_SERVER"] == f"unix:{in_wsl}"
    assert os.path.isfile(os.environ["ALSA_CONFIG_PATH"])


def test_the_users_audio_server_is_kept(in_wsl, monkeypatch):
    monkeypatch.setenv("PULSE_SERVER", "tcp:elsewhere")
    wsl.prepare_audio()
    assert os.environ["PULSE_SERVER"] == "tcp:elsewhere"


def test_ordinary_linux_audio_is_untouched(in_wsl, monkeypatch, tmp_path):
    _not_wsl(monkeypatch, tmp_path)
    wsl.prepare_audio()
    assert "PULSE_SERVER" not in os.environ
    assert "ALSA_CONFIG_PATH" not in os.environ


def _fake_clip(monkeypatch, tmp_path, code=0):
    out = tmp_path / "clip.txt"
    tool = tmp_path / "clip.exe"
    # Slower than the Linux tools' 0.25 s leash, as a cold Windows start can be.
    tool.write_text(f"#!/bin/sh\nsleep 0.6\ncat > '{out}'\nexit {code}\n")
    tool.chmod(0o755)
    monkeypatch.setattr(wsl, "clip_exe", lambda: str(tool))
    return out


def test_text_reaches_the_windows_clipboard(in_wsl, monkeypatch, tmp_path):
    out = _fake_clip(monkeypatch, tmp_path)
    monkeypatch.setattr(clipboard, "_run_clipboard_tool",
                        lambda *a: pytest.fail("used the Linux clipboard"))
    assert clipboard.LinuxClipboardSink().copy_text("café – ok")
    assert out.read_bytes().decode("utf-16-le") == "café – ok"


def test_a_failed_clip_exe_falls_back(in_wsl, monkeypatch, tmp_path):
    _fake_clip(monkeypatch, tmp_path, code=1)
    used = []
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: name)
    monkeypatch.setattr(clipboard, "_run_clipboard_tool",
                        lambda cmd, payload: used.append(cmd) or True)
    assert clipboard.LinuxClipboardSink().copy_text("hi")
    assert used == [["wl-copy"]]


def test_clip_exe_is_ignored_outside_wsl(in_wsl, monkeypatch, tmp_path):
    _not_wsl(monkeypatch, tmp_path)
    monkeypatch.setattr(wsl.shutil, "which", lambda name: name)
    assert wsl.clip_exe() is None


def test_every_wsl_session_finds_the_same_engine(in_wsl, monkeypatch, tmp_path):
    monkeypatch.delenv(control.CONTROL_SOCKET_ENV, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    terminal = control.default_socket_path()
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert control.default_socket_path() == terminal


def test_no_windows_keyboard_listener():
    """The point of this design: nothing here reads keys or runs PowerShell."""
    tracked = subprocess.run(["git", "ls-files", "src"], capture_output=True, text=True,
                             cwd=os.path.dirname(__file__) + "/../..").stdout
    assert ".ps1" not in tracked
