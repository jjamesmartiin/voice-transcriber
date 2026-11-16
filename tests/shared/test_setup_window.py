#!/usr/bin/env python3
"""Pins for the first-run setup window (src/voice_transcriber/setup_window.py).

No tkinter here: the window itself is Windows-only and cannot be drawn in CI, so
its *decisions* are tested instead — when it appears, what folder a picked
directory resolves to, and that a disabled/absent toolkit degrades to normal
startup rather than blocking the engine.
"""
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import model_download
import setup_window


class TestBundleFolder:
    def test_a_usb_layout_resolves_to_the_nested_bundle(self, tmp_path):
        nested = tmp_path / "model-bundle"
        nested.mkdir()
        assert setup_window.bundle_dir(str(tmp_path)) == str(nested)

    def test_a_flat_bundle_directory_is_used_as_is(self, tmp_path):
        assert setup_window.bundle_dir(str(tmp_path)) == str(tmp_path)


class TestWhenItAppears:
    def test_env_opt_out_disables_the_window(self, monkeypatch, tmp_path):
        monkeypatch.setenv("VT_SETUP_WINDOW", "0")
        monkeypatch.setenv("VT_MODEL_DIR", str(tmp_path / "missing"))
        assert setup_window.window_enabled() is False
        assert setup_window.should_prompt() is False
        assert setup_window.run() == "skipped"

    def test_no_window_once_the_weights_are_installed(self, monkeypatch):
        monkeypatch.delenv("VT_SETUP_WINDOW", raising=False)
        monkeypatch.setattr(setup_window, "window_enabled", lambda: True)
        monkeypatch.setattr(model_download, "is_model_complete", lambda *a, **k: True)
        assert setup_window.should_prompt() is False

    def test_a_missing_model_asks(self, monkeypatch):
        monkeypatch.delenv("VT_SETUP_WINDOW", raising=False)
        monkeypatch.setattr(setup_window, "window_enabled", lambda: True)
        monkeypatch.setattr(model_download, "is_model_complete", lambda *a, **k: False)
        assert setup_window.should_prompt() is True

    def test_an_unreadable_model_dir_does_not_block_startup(self, monkeypatch):
        monkeypatch.setattr(setup_window, "window_enabled", lambda: True)

        def boom(*args, **kwargs):
            raise OSError("no such directory")

        monkeypatch.setattr(model_download, "is_model_complete", boom)
        assert setup_window.should_prompt() is False

    def test_a_missing_toolkit_skips_the_window(self, monkeypatch):
        monkeypatch.delenv("VT_SETUP_WINDOW", raising=False)
        monkeypatch.setitem(sys.modules, "tkinter", None)
        assert setup_window.window_enabled() is False
        assert setup_window.run() == "skipped"


def test_the_windows_build_bundles_the_lazily_imported_window():
    """A lazy import PyInstaller cannot see is a silently dead feature in the EXE."""
    text = (REPO_ROOT / "platforms" / "windows" / "build_offline.py").read_text(
        encoding="utf-8")
    assert "--hidden-import=voice_transcriber.setup_window" in text
    assert "--hidden-import=tkinter" in text
