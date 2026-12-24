"""Regressions for the K5 and V2 items in docs/PLAN.md."""
import subprocess

import pytest


@pytest.mark.parametrize("spoken", ["api.example.com", "~/.ssh", "/etc/nix.conf"])
def test_hosts_and_paths_are_not_split_into_sentences(spoken):
    from voice_transcriber import post_processor

    assert spoken in post_processor.clean_speech_transcription(f"open {spoken} now")


def test_run_together_sentences_are_still_separated():
    from voice_transcriber import post_processor

    assert post_processor.clean_speech_transcription("done.then we left") == "done. Then we left."


def test_a_typing_timeout_never_retypes_with_the_other_tool(monkeypatch):
    from voice_transcriber.platform.linux import clipboard

    ran = []

    def fake_run(cmd, **kwargs):
        ran.append(cmd[0])
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(clipboard.shutil, "which", lambda name: name)
    monkeypatch.setattr(clipboard.subprocess, "run", fake_run)
    sink = clipboard.LinuxClipboardSink()
    monkeypatch.setattr(sink, "copy_text", lambda text: True)

    assert sink.type_text("hello") is True
    assert ran == ["ydotool"]
