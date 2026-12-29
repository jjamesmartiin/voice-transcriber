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


# -- D1: short replies survive when somebody clearly spoke ---------------

@pytest.mark.parametrize("said", ["Thank you.", "Thanks.", "Bye.", "you"])
def test_short_reply_is_kept_only_with_clear_speech(said):
    import post_processor
    clean = post_processor.clean_speech_transcription
    assert clean(said, cleanup_mode="artifacts") == ""
    assert clean(said, cleanup_mode="artifacts", clear_speech=True) != ""


def test_clear_speech_is_not_noise_or_a_click():
    import numpy as np
    from micro_batcher import has_clear_speech
    click = np.zeros(16000, dtype=np.float32)
    click[8000:8100] = 0.5
    hiss = np.full(16000, 0.004, dtype=np.float32)
    wave = np.where(np.arange(16000) % 40 < 20, 1.0, -1.0).astype(np.float32)
    spoken = np.zeros(16000, dtype=np.float32)
    spoken[4000:8000] = 0.05 * wave[4000:8000]
    assert not has_clear_speech(click)
    assert not has_clear_speech(hiss)
    assert not has_clear_speech(0.05 * wave)  # loud, steady
    assert has_clear_speech(spoken)
    assert has_clear_speech([spoken[:8000], spoken[8000:]])


@pytest.mark.parametrize("level,expected", [(0.05, "Thank you."), (0.005, "")])
def test_batcher_passes_loudness_to_the_cleanup(monkeypatch, level, expected):
    import numpy as np
    import micro_batcher
    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio",
                        lambda **kw: "Thank you.")
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.start()
    audio = np.zeros(16000, dtype=np.float32)
    audio[4000:12000] = level
    audio[1::2] *= -1  # sound swings around zero
    batcher.feed_audio(audio)
    assert batcher.finish_and_get_text() == expected


# -- D3: no input group costs the hotkeys, not the app -------------------

def test_missing_input_group_does_not_stop_the_launch(monkeypatch):
    grp = pytest.importorskip("grp")  # POSIX only
    from voice_transcriber import main
    monkeypatch.setattr(main.hal, "detect_platform", lambda: main.hal.LINUX)
    monkeypatch.setattr(main.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(main.os, "getgroups", lambda: [], raising=False)
    monkeypatch.setattr(grp, "getgrnam", lambda name: type("G", (), {"gr_gid": 4242})())
    assert main.check_permissions() is True


@pytest.mark.parametrize("manager", [None, "no devices"])
def test_run_without_hotkeys_keeps_the_app_up(monkeypatch, manager):
    from unittest.mock import MagicMock
    from voice_transcriber import main
    monkeypatch.setattr(main.hal, "detect_platform", lambda: main.hal.LINUX)
    monkeypatch.setattr(main.t2, "prewarm_input_stream", lambda: None)
    app = MagicMock()
    ran = []
    if manager is None:
        app.hotkey_system = None
        monkeypatch.setattr(main.time, "sleep",
                            lambda s: (ran.append(1), setattr(app, "running", False)))
    else:
        app.hotkey_system.devices = []
        app.hotkey_system.run.side_effect = lambda: ran.append(1) or True
    assert main.SimpleVoiceTranscriber.run(app) is True
    assert ran
    app.tui.print_warning.assert_called_once()


def test_short_phrase_after_other_text_is_still_dropped(monkeypatch):
    import numpy as np
    import micro_batcher
    replies = iter(["Run the backup script.", "Thank you."])
    monkeypatch.setattr(micro_batcher.transcribe2, "transcribe_audio",
                        lambda **kw: next(replies))
    batcher = micro_batcher.StreamingMicroBatcher(sample_rate=16000)
    batcher.start()
    speech = np.zeros(16000, dtype=np.float32)
    speech[4000:12000] = 0.05
    for _ in range(50):
        batcher.feed_audio(np.full(1600, 0.05, dtype=np.float32))
    batcher.feed_audio(np.zeros(8000, dtype=np.float32))
    batcher.feed_audio(speech)
    assert batcher.finish_and_get_text() == "Run the backup script."


# -- the suite must not hook the developer's real input devices ----------

def test_pynput_listeners_are_stubbed_in_tests():
    from unittest.mock import MagicMock
    keyboard = pytest.importorskip("pynput.keyboard", exc_type=ImportError)
    mouse = pytest.importorskip("pynput.mouse", exc_type=ImportError)
    assert isinstance(keyboard.Listener, MagicMock)
    assert isinstance(mouse.Listener, MagicMock)
