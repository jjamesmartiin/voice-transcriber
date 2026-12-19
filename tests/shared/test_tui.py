#!/usr/bin/env python3
"""
Unit tests for VoiceTranscriberTUI module with color theme customization
"""

import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../src')))

from tui import VoiceTranscriberTUI, COLOR_PALETTES

def test_tui_initialization():
    tui = VoiceTranscriberTUI(app_version="1.0.0")
    assert tui.state == "READY"
    assert tui.model_backend == "cohere"
    assert tui.is_muted is True
    assert tui.auto_type is False
    assert tui.transcription_count == 0
    assert tui.ui_theme == "auto"

def test_tui_state_updates():
    tui = VoiceTranscriberTUI()
    tui.set_active_device("Test Mic")
    assert tui.active_device == "Test Mic"

    tui.set_config_state(backend="cohere", muted=False, auto_type=True, sound_theme="proximity", ui_theme="cyan")
    assert tui.model_backend == "cohere"
    assert tui.is_muted is False
    assert tui.auto_type is True
    assert tui.ui_theme == "cyan"

    tui.update_state("RECORDING", "Testing")
    assert tui.state == "RECORDING"
    assert tui.sub_state_text == "Testing"

    tui.update_vu_level(0.85)
    assert tui.vu_level == 0.85

def test_tui_theme_color_customization():
    tui = VoiceTranscriberTUI(ui_theme="auto")
    eff_auto = tui.get_effective_color()
    assert eff_auto in COLOR_PALETTES

    tui.set_ui_theme("magenta")
    assert tui.ui_theme == "magenta"
    assert tui.get_effective_color() == "magenta"

    tui.set_ui_theme("blue")
    assert tui.get_effective_color() == "blue"

    cycled = tui.cycle_ui_theme()
    assert cycled in COLOR_PALETTES

def test_tui_render_single_line_status_bar():
    tui = VoiceTranscriberTUI(ui_theme="cyan")
    tui.set_active_device("Mock USB Microphone")
    tui.update_state("READY")
    bar_ready = tui._render_status_bar()
    assert bar_ready is not None

    tui.update_state("RECORDING")
    tui.update_vu_level(0.6)
    bar_rec = tui._render_status_bar()
    assert bar_rec is not None

    tui.update_state("PROCESSING")
    bar_proc = tui._render_status_bar()
    assert bar_proc is not None

def test_tui_print_transcription():
    tui = VoiceTranscriberTUI(ui_theme="yellow")
    # Test printing transcription to console scrollback with incremental counter
    tui.print_transcription(
        text="This is test transcription #1 for unit tests.",
        elapsed_sec=0.75,
        copy_success=True,
        typed_success=True,
        device_name="Mock Mic"
    )
    assert tui.transcription_count == 1

    tui.print_transcription(
        text="This is test transcription #2 for unit tests.",
        elapsed_sec=1.10,
        copy_success=True,
        typed_success=False,
        device_name="Mock Mic",
        rec_duration=4.20
    )
    assert tui.transcription_count == 2

    # Capture output to ensure rec:, proc:, and ready: are present in top_rule
    tui.console.record = True
    tui.print_transcription(
        text="Testing three timing output.",
        elapsed_sec=0.45,
        rec_duration=3.20,
        proc_time=0.38
    )
    output = tui.console.export_text()
    assert "rec: 3.20s" in output
    assert "proc: 0.38s" in output
    assert "ready: 0.45s" in output

    tui.print_event("Test Event", "Settings updated cleanly", level="info")
    tui.print_warning("Test Warning", "Microphone level low")
    tui.print_error("Test Error", "Audio stream interrupted")

def test_tui_handle_keypress():
    tui = VoiceTranscriberTUI()
    called = []
    tui.on_open_mic_picker = lambda: called.append("mic_picker")
    tui.on_open_settings_picker = lambda: called.append("settings")
    tui.on_reset_terminal = lambda: called.append("reset_terminal")

    # Settings is the single configuration entry point: s / S / , open it.
    for key in ('s', 'S', ','):
        tui._handle_keypress(key)
    assert called == ["settings", "settings", "settings"]

    called.clear()
    tui._handle_keypress('r')
    assert called == ["reset_terminal"]

    # The documented quit keys are q / Esc / Ctrl+C (AGENTS.md pins the list).
    # Esc was missing here, so it did nothing in this frontend while the ratatui
    # one honoured it.
    tui.on_quit = lambda: called.append("quit")
    called.clear()
    for key in ('q', 'Q', '\x1b', '\x03'):
        tui._handle_keypress(key)
    assert called == ["quit", "quit", "quit", "quit"]
    called.clear()
    # The one-off toggles are gone, and so is every non-settings picker key:
    # the microphone/theme pickers are reached from inside the settings modal.
    # `i` and `M` were removed outright (they meant different things in the
    # ratatui and Rich frontends), and there is no global config hotkey.
    called.clear()
    for key in ('M', 'i', 'I', 'm', 'c', 'p', 'g', 't', 'n', 'o'):
        tui._handle_keypress(key)
    assert called == []


def test_tui_event_dividing_lines_follow_theme():
    tui = VoiceTranscriberTUI(ui_theme="cyan")
    assert tui.get_effective_color() == "cyan"

    printed_items = []
    original_print = tui.console.print
    tui.console.print = lambda item: printed_items.append(item)

    try:
        # 1. Model Ready (Success) must follow chosen theme (cyan)
        printed_items.clear()
        tui.print_event("✅ Model Ready", "Loaded in 1.2s", level="success")
        top, msg, bot = printed_items
        assert "bold cyan" in str(top.spans[0].style)
        assert "cyan" in str(bot.spans[0].style)

        # 2. Trailing Space (Info) must follow chosen theme (cyan)
        printed_items.clear()
        tui.print_event("␣ Trailing Space", "Auto-type trailing space enabled", level="info")
        top, msg, bot = printed_items
        assert "bold cyan" in str(top.spans[0].style)
        assert "cyan" in str(bot.spans[0].style)

        # 3. No Speech Detected (Warning) must follow chosen theme (cyan)
        printed_items.clear()
        tui.print_warning("No Speech Detected", "No audio detected")
        top, msg, bot = printed_items
        assert "bold cyan" in str(top.spans[0].style)
        assert "cyan" in str(bot.spans[0].style)

        # 4. Error stays red
        printed_items.clear()
        tui.print_error("Model Load Failed", "Could not connect")
        top, msg, bot = printed_items
        assert "bold red" in str(top.spans[0].style)
        assert "red" in str(bot.spans[0].style)

        # 5. Switch to Magenta theme and verify Model Ready and Warning follow Magenta
        tui.set_ui_theme("magenta")
        assert tui.get_effective_color() == "magenta"

        printed_items.clear()
        tui.print_event("✅ Model Ready", "Model loaded", level="success")
        top, msg, bot = printed_items
        assert "bold magenta" in str(top.spans[0].style)
        assert "magenta" in str(bot.spans[0].style)

        printed_items.clear()
        tui.print_warning("No Speech Detected", "No audio detected")
        top, msg, bot = printed_items
        assert "bold magenta" in str(top.spans[0].style)
        assert "magenta" in str(bot.spans[0].style)
    finally:
        tui.console.print = original_print


def test_theme_picker_no_longer_has_a_quick_key():
    tui = VoiceTranscriberTUI()
    called = []
    tui.on_open_theme_picker = lambda: called.append("picker")
    tui._handle_keypress('t')
    tui._handle_keypress('T')
    # The theme is now picked from inside the settings modal.
    assert called == []

    import t2
    assert hasattr(t2, 'select_theme_picker')


def test_settings_and_mic_picker_key_dispatch():
    tui = VoiceTranscriberTUI()
    called = []
    tui.on_open_settings_picker = lambda: called.append("settings")
    tui.on_open_mic_picker = lambda: called.append("mic_picker")

    # Settings is the only configuration entry point: s, S, ,.
    for key in ('s', 'S', ','):
        tui._handle_keypress(key)
        assert called[-1] == "settings", key

    # `i`/`I` were removed outright, and `M` no longer opens the mic picker
    # directly -- the microphone lives inside the settings modal now.
    called.clear()
    for key in ('i', 'I', 'M'):
        tui._handle_keypress(key)
    assert called == []

    import t2
    assert hasattr(t2, 'select_settings_picker')
    assert hasattr(t2, 'select_microphone_picker')
    assert hasattr(t2, 'select_audio_device')


def test_score_setting_fuzzy_matching():
    import t2
    # Exact match
    assert t2._score_setting("trailing space", "Trailing Space", "auto type") == 1000
    # Prefix match
    assert t2._score_setting("trail", "Trailing Space", "auto type") > 700
    # Keyword match
    assert t2._score_setting("auto type", "Trailing Space", "trailing space auto type") is not None
    # Fuzzy subsequence match
    assert t2._score_setting("trsp", "Trailing Space") is not None
    # No match
    assert t2._score_setting("nonexistentqueryxyz", "Trailing Space", "kw") is None


def test_microphone_search_ranks_audio_above_reset():
    """Searching for microphone/mic must rank the Audio device row above Reset: Microphones."""
    import t2

    mic_title = "Audio: Microphone"
    mic_kw = "mic mics microphone microphones audio device input hardware primary secondary"
    reset_title = "Reset: Microphones"
    reset_kw = "reset rescan refresh microphones mics devices audio input list enumerate plugged busy stale missing"

    for q in ("microphone", "mic", "micro", "microphones"):
        mic_score = t2._score_setting(q, mic_title, mic_kw)
        reset_score = t2._score_setting(q, reset_title, reset_kw)
        assert mic_score is not None
        assert reset_score is not None
        assert mic_score >= reset_score, (
            f"Query '{q}': mic score {mic_score} < reset score {reset_score}"
        )


def test_read_key_windows_simulation(monkeypatch):
    import t2
    # Simulate Windows platform
    monkeypatch.setattr(t2, "_is_windows", lambda: True)

    class FakeMsvcrt:
        def __init__(self, key_seq):
            self.seq = list(key_seq)

        def getwch(self):
            if self.seq:
                return self.seq.pop(0)
            return ''

    # Test arrow keys
    monkeypatch.setattr(t2, "sys", t2.sys)
    import sys
    fake_mod = FakeMsvcrt(['\xe0', 'H'])
    monkeypatch.setitem(sys.modules, "msvcrt", fake_mod)
    assert t2._read_key() == 'UP'

    fake_mod = FakeMsvcrt(['\xe0', 'P'])
    monkeypatch.setitem(sys.modules, "msvcrt", fake_mod)
    assert t2._read_key() == 'DOWN'

    fake_mod = FakeMsvcrt(['\r'])
    monkeypatch.setitem(sys.modules, "msvcrt", fake_mod)
    assert t2._read_key() == 'ENTER'

    fake_mod = FakeMsvcrt(['\x1b'])
    monkeypatch.setitem(sys.modules, "msvcrt", fake_mod)
    assert t2._read_key() == 'ESC'


def test_ratatui_state_wire_only_includes_phase_when_given():
    from tui_ratatui import RatatuiTui

    tui = RatatuiTui.__new__(RatatuiTui)
    sent = []
    tui._send = sent.append

    tui.update_state("MEETING", "reading · 40%", phase="processing")
    tui.update_state("READY")

    assert sent[0] == {
        "t": "state", "state": "MEETING", "sub": "reading · 40%", "phase": "processing",
    }
    assert sent[1] == {"t": "state", "state": "READY", "sub": ""}






# ---------------------------------------------------------------------------
# The Rich fallback must not take the process down with it.
# ---------------------------------------------------------------------------
class TestTuiStartFallbackIsGuarded:
    """``_safe_tui_start`` used to guard the ratatui attempt but not the Rich
    fallback, so a console that could not encode the UI's glyphs (a stock
    ``cmd.exe`` on cp437/cp1252) raised ``UnicodeEncodeError`` straight out of
    the engine's constructor: exit 1, no window, a traceback the user cannot act
    on. See the "Rich TUI crashes on a non-UTF-8 Windows console" note in
    docs/TODO.md.
    """

    @staticmethod
    def _engine_with(tui_obj):
        import main as main_mod

        engine = main_mod.SimpleVoiceTranscriber.__new__(main_mod.SimpleVoiceTranscriber)
        engine.tui = tui_obj
        engine._wire_tui_callbacks = lambda: None
        engine._sync_tui_state = lambda: None
        return engine

    def test_a_ratatui_failure_falls_back_to_rich(self, monkeypatch):
        import tui as tui_mod

        started = []

        class BrokenRatatui:
            def start(self):
                raise RuntimeError("no vt-tui binary")

            def stop(self):
                pass

        class RecordingRich(tui_mod.VoiceTranscriberTUI):
            def start(self):
                started.append(True)

        monkeypatch.setattr(tui_mod, "VoiceTranscriberTUI", RecordingRich)

        self._engine_with(BrokenRatatui())._safe_tui_start()

        assert started == [True]

    def test_a_failing_rich_fallback_reports_instead_of_raising(self, monkeypatch, capsys):
        import tui as tui_mod

        class BrokenRatatui:
            def start(self):
                raise RuntimeError("no vt-tui binary")

            def stop(self):
                pass

        class UnencodableTui:
            def start(self):
                raise UnicodeEncodeError(
                    "cp1252", "❯", 0, 1, "character maps to <undefined>"
                )

            def stop(self):
                pass

        monkeypatch.setattr(tui_mod, "VoiceTranscriberTUI", UnencodableTui)

        # Must not raise: this is the regression.
        self._engine_with(BrokenRatatui())._safe_tui_start()

        printed = capsys.readouterr()
        combined = printed.out + printed.err
        assert "could not start its terminal UI" in combined
        # The message has to be actionable, not just a traceback.
        assert "VT_ASCII=1" in combined or "chcp 65001" in combined

    def test_the_rich_console_does_not_use_the_legacy_win32_renderer(self):
        """The legacy renderer writes through the console handle, bypassing the
        encoding-safe stream that is supposed to make this impossible."""
        assert VoiceTranscriberTUI().console.legacy_windows is False
