"""Regressions from the 2026-12-24 new-user audit (docs/PLAN.md, P1-P5)."""
import threading
from unittest.mock import Mock

import numpy as np
import pytest

from voice_transcriber import control


@pytest.mark.parametrize("copied", [True, False])
def test_transcript_card_is_shown_even_when_the_copy_fails(monkeypatch, copied):
    import main
    import t2

    monkeypatch.setattr(t2, "OUTPUT_MODE", "clipboard")
    monkeypatch.setattr(t2, "IS_MUTED", True)
    monkeypatch.setattr(main, "copy_to_clipboard_crossplatform", Mock(return_value=copied))

    class Inline:
        def __init__(self, target, **_):
            self.start = target

    app = main.SimpleVoiceTranscriber.__new__(main.SimpleVoiceTranscriber)
    for name in ("tui", "visual_notification", "history_writer", "audio_cues",
                 "_refresh_lifetime_stats", "offer_device_change"):
        setattr(app, name, Mock())
    app.hotkey_system = None
    app.session_time_saved_sec = app.lifetime_time_saved_sec = 0.0
    app.clipboard_sink = None
    app._clipboard_lock = threading.Lock()
    app._model_ready_event = threading.Event()
    app._model_ready_event.set()
    batcher = Mock()
    batcher.finish_and_get_text.return_value = "Get ignored"
    batcher.last_raw_text = "get ignored"
    monkeypatch.setattr(main.threading, "Thread", Inline)

    app.process_recording(micro_batcher=batcher,
                          audio_frames=[np.ones(1600, dtype=np.float32) * .1],
                          start_time=1, release_time=2)

    card = app.visual_notification.show_completed.call_args.kwargs
    assert card["sub_text"] == "Get ignored"
    assert card["copy_success"] is copied
    assert card["typed_success"] is False


@pytest.mark.parametrize("argv", [
    ["hotkey", "add", "ctrl+shift"],
    ["hotkey", "add ctrl+shift"],
    ["--json", "hotkey", "add", "ctrl+shift"],
    ["hotkey", "--json", "add", "ctrl+shift"],
])
def test_value_words_reach_the_engine_as_one_value(monkeypatch, argv):
    send = Mock(return_value={"ok": True, "cmd": "hotkey"})
    monkeypatch.setattr(control, "send_command", send)
    assert control.wants_cli(argv)
    assert control.run_cli(argv) == 0
    assert send.call_args.kwargs["value"] == "add ctrl+shift"


@pytest.mark.parametrize("argv", [["--json", "status"], ["--socket", "/x", "status"]])
def test_flags_before_the_verb_do_not_launch_the_app(argv):
    assert control.wants_cli(argv)


@pytest.mark.parametrize("argv", [[], ["--fix"], ["--unknown-launch-flag"]])
def test_bare_and_flag_only_launches_still_launch(argv):
    assert not control.wants_cli(argv)


def test_download_consent_notice_is_shown_while_processing():
    import main
    import model_download

    app = main.SimpleVoiceTranscriber.__new__(main.SimpleVoiceTranscriber)
    app.tui = Mock()
    app.recording = False
    app.process_thread = Mock(is_alive=Mock(return_value=True))

    app._on_model_download_status(model_download.CONSENT_STAGE, 0, "run the verb")

    app.tui.print_warning.assert_called_once_with(model_download.CONSENT_STAGE, "run the verb")
    app.tui.update_state.assert_not_called()
