"""Library errors written to fd 2 must not land on the ratatui screen."""

import os
import sys

import pytest

import logging_setup
import tui_ratatui

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="ratatui is Unix-only")


def test_fd_2_goes_to_a_file_while_the_tui_is_up(monkeypatch, tmp_path):
    monkeypatch.setattr(logging_setup, "default_log_path", lambda: tmp_path / "vt.log")
    read_end, write_end = os.pipe()
    original = os.dup(2)
    try:
        os.dup2(write_end, 2)  # stands in for the terminal
        tui = tui_ratatui.RatatuiTui.__new__(tui_ratatui.RatatuiTui)
        tui._capture_native_stderr()
        os.write(2, b"Expression 'AlsaOpen' failed\n")
        tui._restore_native_stderr()
        os.write(2, b"after\n")
        assert os.read(read_end, 100) == b"after\n"
        assert "AlsaOpen" in (tmp_path / "native-stderr.log").read_text()
    finally:
        os.dup2(original, 2)
        for fd in (original, read_end, write_end):
            os.close(fd)
