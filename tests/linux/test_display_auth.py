"""An app started from a shell that outlived a logout can still open windows."""

import os
import subprocess

from voice_transcriber.platform.linux import display


def _session(monkeypatch, key):
    monkeypatch.setattr(display.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=f"XAUTHORITY={key}\nDISPLAY=:1\n"))


def test_a_deleted_key_is_replaced(monkeypatch, tmp_path):
    fresh = tmp_path / "new"
    fresh.touch()
    monkeypatch.setenv("XAUTHORITY", str(tmp_path / "gone"))
    monkeypatch.setenv("DISPLAY", ":0")
    _session(monkeypatch, fresh)
    display.refresh_display_auth()
    assert os.environ["XAUTHORITY"] == str(fresh)
    assert os.environ["DISPLAY"] == ":1"


def test_a_working_key_is_left_alone(monkeypatch, tmp_path):
    current = tmp_path / "current"
    current.touch()
    monkeypatch.setenv("XAUTHORITY", str(current))
    monkeypatch.setattr(display.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked")))
    display.refresh_display_auth()
    assert os.environ["XAUTHORITY"] == str(current)
