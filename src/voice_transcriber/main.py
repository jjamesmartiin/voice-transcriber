#!/usr/bin/env python3
"""
Voice Transcriber main entry point and runtime orchestrator.
Cross-platform voice dictation with global hotkeys, streaming VAD, and instant text injection.
"""
import logging
import re
import threading
import time
import os
import sys

# Put the ``src/`` directory on sys.path so the compatibility shims there resolve
# bare imports like ``import t2``. Deliberately the *shim* directory, not this
# package's own directory: adding ``src/voice_transcriber`` let a bare
# ``import hal`` load ``voice_transcriber/hal.py`` a second time under the plain
# name ``hal``, so one file became two module objects whose ``isinstance`` and
# ``except`` checks silently missed across the pair. See docs/TODO.md.
_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

# Configure logging before importing the app modules so that their import-time
# messages are captured as well. Writes a per-user log file in addition to the
# console (see src/logging_setup.py); LOG_FILE is None if the file is disabled.
import logging_setup
LOG_FILE = logging_setup.configure_logging()

# Import core modules
import hal
import control
import meeting
import meeting_pipeline
import stats
import console_text
from micro_batcher import TranscriptionIncompleteError
from tui import VoiceTranscriberTUI

# Import transcription functionality.
#
# Deliberately no ``sys.path`` mutation here. This file's own directory is
# already on the path: Python puts a script's directory at ``sys.path[0]``, and
# the Nix wrapper puts ``share/vt`` on ``PYTHONPATH``. Appending
# ``voice_transcriber/`` as well let a later bare ``import hal`` load
# ``voice_transcriber/hal.py`` a *second* time under the plain name ``hal``, so
# one file became two module objects and ``isinstance``/``except`` checks
# silently missed across the pair. See the note in docs/TODO.md.
import t2
from t2 import (
    preload_model, record_audio_stream, process_audio_stream,
    stop_recording, load_audio_config, get_active_device_name
)

logger = logging.getLogger(__name__)


def create_tui():
    """Pick a TUI frontend.

    Prefer the ratatui (Rust) frontend when the binary is available, otherwise
    fall back to the built-in Rich TUI. Force Rich with ``VT_TUI=rich``.
    """
    prefer = os.environ.get("VT_TUI", "").strip().lower()
    if prefer != "rich":
        binary = os.environ.get("VT_TUI_BIN", "")
        try:
            from tui_ratatui import RatatuiTui, tui_available
            if tui_available(binary):
                logger.info("Using ratatui frontend: %s", binary)
                return RatatuiTui(binary)
            logger.info("ratatui frontend unavailable (VT_TUI_BIN=%r)", binary)
        except Exception as e:
            logger.warning("ratatui frontend unavailable, using Rich TUI: %s", e)
    return VoiceTranscriberTUI()

def copy_to_clipboard_crossplatform(text, sink=None):
    """Copy text to the platform clipboard via the HAL.

    Falls back to ``pyperclip`` if the platform sink is unavailable. Note: on
    Wayland, ``wl-copy`` may block until a window receives focus.
    """
    try:
        if (sink or hal.get_clipboard_sink()).copy_text(text):
            return True
    except Exception as e:
        logger.debug(f"HAL clipboard copy failed, falling back to pyperclip: {e}")

    try:
        import pyperclip

        pyperclip.copy(text)
        return True
    except Exception:
        return False

MODEL_READY_TIMEOUT_S = 30.0
RECORD_THREAD_JOIN_TIMEOUT_S = 10.0


#: How long to wait for the hotkey to be let go before giving up on typing.
MODIFIER_RELEASE_TIMEOUT_SEC = 3.0

class SimpleVoiceTranscriber:
    _process_lock = threading.Lock()
    _clipboard_lock = threading.Lock()

    def __init__(self):
        self.recording = False
        self._recording_lock = threading.RLock()
        self.record_thread = None
        self.process_thread = None
        self.hotkey_system = None
        self.running = False
        self.audio_frames = []
        from voice_transcriber.dictation_history import HistoryWriter
        self.history_writer = HistoryWriter(on_error=self._on_history_error)
        self.copy_to_clipboard = False
        # Session-only voice-command mode. While enabled, recordings use a
        # non-injecting capture path: transcripts are exposed through the
        # control API only, never typed into a window or copied to clipboard.
        self.command_mode = False
        self.command_capture = False
        self.start_time = 0
        self.stop_event = threading.Event()
        self._process_lock = threading.Lock()
        self._clipboard_lock = threading.Lock()

        # Meeting mode is a second, non-injecting capture lifecycle (see
        # docs/meeting_mode.md). Constructed here so `status` can report it from
        # the first control request; it opens no device until `meeting-start`.
        self.meeting = meeting.MeetingSession(
            on_change=self._on_meeting_change,
            on_chunk=self._on_meeting_chunk,
        )
        # Live (in-meeting) transcription: a second micro-batcher whose only job
        # is to turn chunks into text while the capture runs, so the meeting
        # screen shows words instead of just a timer. The transcript that gets
        # written is still the diarized batch one, so this is display-only and is
        # released as soon as the capture stops.
        self._meeting_batcher = None
        self.meeting_live_text = ""
        # The speakers map is transcript metadata, not app config: an ordered list
        # of names applied to speaker indices when the transcript is rendered. It
        # is edited live from the meeting screen, so it lives on the engine and is
        # read at render time through a getter (a meeting can be renamed while it
        # is still being processed).
        self.speaker_names = []
        t2.register_speaker_hooks(get=self.get_speaker_names, set=self.set_speaker_names)
        # The batch pipeline that turns a finished capture into a transcript
        # (docs/meeting_pipeline.md). It runs on the session's finalize daemon
        # thread, yields to dictation between turns and is cancelled when the
        # engine quits. Wired after construction because it needs the session's
        # own progress/cancel seams.
        self.meeting_pipeline = meeting_pipeline.MeetingPipeline(
            is_dictating=lambda: bool(getattr(self, "recording", False)),
            progress=self.meeting.set_progress,
            stage_callback=self.meeting.set_stage,
            cancel_event=self.meeting.cancel_event,
            # Live gates for the D6 settings, read at run time so switching
            # speaker labels does not need a restart.
            diarization_gate=lambda: t2.get_diarization() == "on",
            speakers_hint=lambda: t2.get_diarization_speakers(),
            # D5: output location + form are settings read at write time, and the
            # speakers map is live metadata read at render time.
            output_dir_getter=lambda: t2.get_meeting_output_dir(),
            output_format_getter=lambda: t2.get_meeting_output_format(),
            speaker_names_getter=lambda: list(getattr(self, "speaker_names", [])),
            on_done=self._on_meeting_transcript,
        )
        self.meeting.set_audio_consumer(self.meeting_pipeline.process)

        # Cumulative session stats for time saved tracking
        self.session_words = 0
        self.session_time_saved_sec = 0.0
        self.session_transcriptions = 0

        # Lifetime stats (persisted across sessions by src/stats.py).
        # Counted once per engine launch; the transcription totals are folded
        # in as dictations complete.
        self.lifetime_words = 0
        self.lifetime_time_saved_sec = 0.0
        self.lifetime_transcriptions = 0
        self.lifetime_sessions = 0
        self._refresh_lifetime_stats(record_session=True)

        # Initialize the TUI frontend (ratatui if available, else Rich).
        self.tui = create_tui()
        self._wire_tui_callbacks()
        # Surface first-run model-download progress and make sure no background
        # download thread can ever call input() into a full-screen TUI. This must
        # happen before the preload thread starts (preload can trigger a download).
        try:
            import model_download
            model_download.set_status_handler(self._on_model_download_status)
            model_download.set_prompt_allowed(False)
        except Exception:
            pass
        # Let the settings modal start/stop the meeting capture, which the engine
        # owns (it needs the mic and the TUI).
        t2.register_meeting_hooks(
            toggle=self._on_tui_toggle_meeting, status=self.meeting.status
        )

        # Detect the host platform once and select HAL backends from it.
        self.platform = hal.detect_platform()
        self.clipboard_sink = hal.get_clipboard_sink(self.platform)
        self.audio_cues = hal.get_audio_cue_player(self.platform)

        # Load saved audio device configuration FIRST before starting TUI live display
        load_audio_config()
        self._sync_tui_state()
        self._safe_tui_start()

        # Preload model in background with live loading spinner animation
        from t2 import MODEL_BACKEND
        self.tui.update_state("PROCESSING", f"Loading {MODEL_BACKEND.capitalize()} model weights...")
        self.preload_thread = preload_model(device=t2.get_device())

        # Non-blocking model-load tracking: the app must stay fully responsive
        # even when loading the model stalls (e.g. slow/flaky connection to
        # huggingface.co). Recording may start immediately; transcription waits
        # in the background for the load to finish (or fail).
        self._model_ready_event = threading.Event()
        self.model_load_error = None
        self._load_started_at = time.time()

        # Proactively check microphone health on startup. A *muted* default
        # source lands here too: the device is present, opens fine, and records
        # silence, so reporting it as missing hardware would be a lie.
        is_healthy, mic_issues = t2.check_microphone_health()
        if not is_healthy:
            platform_name = self.platform.upper()
            warn_msg = f"⚠️ MICROPHONE PROBLEM DETECTED ({platform_name})!\n" + "\n".join([f" • {issue}" for issue in mic_issues])
            self.tui.print_warning("MICROPHONE WARNING", warn_msg)

        # Initialize visual notification (platform-appropriate backend). The
        # Windows tray is a settings surface, so it is handed the engine's own
        # shutdown and device-change paths rather than exiting the process
        # behind the engine's back.
        self.visual_notification = hal.get_visual_notification(
            app_name="Voice Transcriber",
            tui=self.tui,
            on_quit=self._on_tui_quit,
            on_device_changed=self._on_notification_device_changed,
        )
        self.visual_notification.set_active_device(get_active_device_name())
        if not is_healthy and hasattr(self.visual_notification, "show_warning"):
            self.visual_notification.show_warning("Microphone Warning", "; ".join(mic_issues))

        # State tracking for SLM On-Demand Quick-Tap retro-polishing
        self.last_transcription = ""
        self.last_finish_time = 0.0
        # Completion counter/outcome for every capture, including empty/error
        # ones. `last_transcription` intentionally keeps the last non-empty text,
        # so consumers such as command_controller need a separate freshness
        # signal to avoid replaying an old transcript.
        self.last_capture_seq = 0
        self.last_capture_outcome = None

        # Watch the background model load without ever blocking: the watcher sets
        # _model_ready_event and flips the TUI to READY once loading finishes (or
        # fails). Started at construction so every entry point (interactive app,
        # tests) shares the same non-blocking behavior.
        self._start_model_load_watcher()
        # The optional formatter's backend (llama-server) is warmed here too, for
        # the same reason: the first formatted utterance must not be the one that
        # waits for a process to spawn.
        self._start_formatter_warm()

        # Out-of-process control API (see control.py). Started here -- after
        # every attribute a control verb touches exists, but BEFORE the
        # model-ready join below, so the socket comes up in ~1s instead of
        # waiting out a slow first-run model load. Best-effort: a bind conflict
        # or a platform without AF_UNIX must never stop the app.
        self.control_server = control.ControlServer(self)
        if self.control_server.start():
            logger.debug("Control API listening on %s", self.control_server.socket_path)
        else:
            logger.debug("Control API unavailable (no AF_UNIX or socket bind failed)")

        # If configured to wait on startup (default True), ensure the model is
        # 100% loaded and warmed up BEFORE initializing hotkeys so the user's very
        # first keypress transcribes instantly without waiting.
        try:
            if getattr(t2, 'WAIT_FOR_MODEL_ON_STARTUP', True):
                if self.preload_thread and self.preload_thread.is_alive():
                    self.preload_thread.join(timeout=20.0)
                    if self.preload_thread.is_alive():
                        logger.warning(
                            "Model still loading after 20s; registering hotkeys anyway "
                            "(the first dictation will wait for the model)."
                        )

            # Initialize global hotkey system after model is ready
            self.init_hotkeys()
        except KeyboardInterrupt:
            self.cleanup()
            raise

    def _safe_tui_start(self):
        """Start the selected TUI; if the ratatui frontend fails, fall back to Rich.

        The fallback is guarded too. A TUI that cannot start at all — a console
        whose encoding rejects the UI's glyphs, an unusable stdout — used to
        propagate out of ``__init__`` and exit 1 with a traceback the user could
        not act on. A frontend that cannot start is a problem to report, not a
        reason to crash: the engine and the control API still work.
        """
        try:
            self.tui.start()
            return
        except Exception as e:
            logger.warning("ratatui frontend failed to start (%s); using Rich TUI", e)
            try:
                self.tui.stop()
            except Exception:
                pass

        from tui import VoiceTranscriberTUI

        self.tui = VoiceTranscriberTUI()
        self._wire_tui_callbacks()
        self._sync_tui_state()
        try:
            self.tui.start()
        except Exception as e:
            logger.error("Could not start any terminal UI: %s", e)
            console_text.safe_print(
                f"✗ Voice Transcriber could not start its terminal UI "
                f"({type(e).__name__}: {e}).",
                "  The engine is running and still reachable over the control API.",
                "  To fix the UI, try a UTF-8 terminal: `chcp 65001` on Windows, or",
                "  `VT_ASCII=1` to replace the box-drawing and emoji glyphs with ASCII.",
            )

    def _sync_tui_state(self):
        """Sync t2 configuration state with TUI badges and visual notification"""
        import t2
        from voice_transcriber import keybinds
        self.tui.set_active_device(get_active_device_name(include_model=False))
        self.tui.set_secondary_device(t2.SECONDARY_DEVICE_NAME)
        self.tui.set_config_state(
            backend=t2.MODEL_BACKEND,
            muted=t2.IS_MUTED,
            auto_type=t2.AUTO_TYPE,
            output_mode=getattr(t2, 'OUTPUT_MODE', 'clipboard'),
            sound_theme=t2.SOUND_THEME,
            ui_theme=getattr(t2, 'UI_THEME', 'auto'),
            punctuation_mode=getattr(t2, 'PUNCTUATION_MODE', 'full'),
            structure_mode=getattr(t2, 'get_structure_mode', lambda: 'off')(),
            cleanup_mode=getattr(t2, 'get_cleanup_mode', lambda: 'artifacts')(),
            meeting_mode=getattr(t2, 'get_meeting', lambda: 'off')(),
            meeting_spill_minutes=getattr(t2, 'get_meeting_spill_minutes', lambda: 10)(),
            diarization=getattr(t2, 'get_diarization', lambda: 'off')(),
            diarization_speakers=getattr(t2, 'get_diarization_speakers', lambda: 'auto')(),
            diarization_model=getattr(t2, 'get_diarization_model', lambda: 'diarization')(),
            meeting_output_dir=getattr(t2, 'get_meeting_output_dir', lambda: 'meetings')(),
            meeting_output_format=getattr(t2, 'get_meeting_output_format', lambda: 'text')(),
            # The live speakers map: transcript metadata edited on the meeting
            # screen, pushed so the ratatui editor seeds from the engine's list.
            speakers=self.get_speaker_names(),
            formatter=getattr(t2, 'get_formatter', lambda: 'off')(),
            dictation_history=t2.get_dictation_history(),
            final_pass=t2.get_final_pass(),
            live_preview=t2.get_live_preview(),
            visualizer=t2.get_visualizer(),
            vocabulary=t2.get_vocabulary(),
            formatter_model=getattr(t2, 'get_formatter_model', lambda: 's1-mini')(),
            formatter_style=getattr(t2, 'get_formatter_style', lambda: 'semi-formal')(),
            formatter_context=getattr(t2, 'get_formatter_context', lambda: 'general')(),
            trailing_space=getattr(t2, 'AUTO_TYPE_TRAILING_SPACE', True),
            auto_punctuate=getattr(t2, 'AUTO_TYPE_AUTO_PUNCTUATE', True),
            number_digits=getattr(t2, 'NUMBER_DIGITS', True),
            number_mode=getattr(t2, 'NUMBER_MODE', 'auto'),
            serial_collapse=getattr(t2, 'SERIAL_COLLAPSE', True),
            spell_command=getattr(t2, 'SPELL_COMMAND', True),
            middle_click_enabled=getattr(t2, 'MIDDLE_CLICK_ENABLED', False),
            middle_click_latch=getattr(t2, 'MIDDLE_CLICK_LATCH_ENABLED', False),
            typing_wpm=getattr(t2, 'TYPING_WPM', 40),
            hotkeys=[
                b.chord for b in keybinds.parse_binds(getattr(t2, 'HOTKEY_BINDS', None))
            ],
        )
        if hasattr(self, 'visual_notification') and self.visual_notification:
            self.visual_notification.set_active_device(get_active_device_name(include_model=False))

    def _on_notification_device_changed(self, device_name):
        """A tray/menu surface switched the input device; refresh the UI.

        ``t2`` already holds the new selection (the notification backend owns
        that write so it can be tested without the engine); this keeps the TUI
        badge and the transcription footer in step. Called from the tray's
        message-pump thread, exactly like the control-API verbs.
        """
        try:
            if getattr(self, 'visual_notification', None):
                self.visual_notification.set_active_device(device_name)
            self._sync_tui_state()
        except Exception as e:
            logger.debug("Could not sync UI after tray device change: %s", e)

    def _wire_tui_callbacks(self):
        """Wire direct terminal keyboard shortcuts from TUI"""
        self.tui.on_toggle_record = self._on_tui_toggle_record
        self.tui.on_toggle_mute = self._on_tui_toggle_mute
        self.tui.on_toggle_autotype = self._on_tui_cycle_output_mode
        self.tui.on_cycle_output_mode = self._on_tui_cycle_output_mode
        self.tui.on_toggle_trailing_space = self._on_tui_toggle_trailing_space
        self.tui.on_toggle_auto_punctuate = self._on_tui_toggle_auto_punctuate
        self.tui.on_toggle_numbers = self._on_tui_toggle_numbers
        self.tui.on_toggle_serial_collapse = self._on_tui_toggle_serial_collapse
        self.tui.on_toggle_spell_command = self._on_tui_toggle_spell_command
        self.tui.on_cycle_typing_wpm = self._on_tui_cycle_typing_wpm
        self.tui.on_set_typing_wpm = self._on_tui_set_typing_wpm
        self.tui.on_toggle_middle_click = self._on_tui_toggle_middle_click
        self.tui.on_toggle_middle_click_latch = self._on_tui_toggle_middle_click_latch
        self.tui.on_hotkey_add = self._on_tui_hotkey_add
        self.tui.on_hotkey_remove = self._on_tui_hotkey_remove
        self.tui.on_cycle_punctuation = self._on_tui_cycle_punctuation_mode
        self.tui.on_set_punctuation = self._on_tui_set_punctuation_mode
        self.tui.on_cycle_structure = self._on_tui_cycle_structure_mode
        self.tui.on_cycle_cleanup = self._on_tui_cycle_cleanup_mode
        self.tui.on_toggle_meeting = self._on_tui_toggle_meeting
        self.tui.on_cycle_meeting = self._on_tui_cycle_meeting
        self.tui.on_cycle_meeting_spill = self._on_tui_cycle_meeting_spill
        self.tui.on_cycle_diarization = self._on_tui_cycle_diarization
        self.tui.on_cycle_diarization_speakers = self._on_tui_cycle_diarization_speakers
        self.tui.on_cycle_diarization_model = self._on_tui_cycle_diarization_model
        self.tui.on_cycle_meeting_output_format = self._on_tui_cycle_meeting_output_format
        self.tui.on_set_meeting_output_dir = self._on_tui_set_meeting_output_dir
        self.tui.on_open_speaker_editor = self.open_speaker_editor
        self.tui.on_set_speaker_names = self._on_tui_set_speaker_names
        self.tui.on_cycle_formatter = self._on_tui_cycle_formatter
        self.tui.on_toggle_dictation_history = self._on_tui_toggle_dictation_history
        self.tui.on_cycle_final_pass = self._on_tui_cycle_final_pass
        self.tui.on_toggle_live_preview = self._on_tui_toggle_live_preview
        self.tui.on_cycle_visualizer = self._on_tui_cycle_visualizer
        self.tui.on_toggle_vocabulary = self._on_tui_toggle_vocabulary
        self.tui.on_cycle_formatter_model = self._on_tui_cycle_formatter_model
        self.tui.on_cycle_formatter_style = self._on_tui_cycle_formatter_style
        self.tui.on_cycle_formatter_context = self._on_tui_cycle_formatter_context
        self.tui.on_reset_defaults = self._on_tui_reset_defaults
        self.tui.on_open_preset_picker = self.open_preset_picker
        self.tui.on_cycle_theme = self._on_tui_cycle_theme
        self.tui.on_set_theme = self._on_tui_set_theme
        self.tui.on_open_theme_picker = self.open_theme_picker
        self.tui.on_open_settings_picker = self.open_settings_picker
        self.tui.on_open_mic_picker = self.open_mic_picker
        self.tui.on_reset_terminal = self._on_tui_reset_terminal
        self.tui.on_rescan_mics = self._on_tui_rescan_mics
        self.tui.on_quit = self._on_tui_quit

    def _on_tui_toggle_record(self):
        # While the Alt+Shift hotkey is physically held, Space is the global
        # "hold the recording" (hands-free latch) signal, not a terminal toggle.
        if self.hotkey_system and getattr(self.hotkey_system, 'is_hotkey_pressed', None) and self.hotkey_system.is_hotkey_pressed():
            return
        if self.recording:
            self.stop_recording()
        else:
            self.start_recording()

    def _preload_threads(self):
        """Return every model-preload thread that must finish before transcribing."""
        import t2 as _t2mod
        threads = []
        if getattr(self, 'preload_thread', None) is not None:
            threads.append(self.preload_thread)
        active = getattr(_t2mod, 'active_preload_thread', None)
        if active is not None and active not in threads:
            threads.append(active)
        return threads

    def _start_model_load_watcher(self):
        """Spawn a daemon watcher that updates the UI once the model finishes loading."""
        threading.Thread(target=self._watch_model_load, daemon=True).start()

    def _start_formatter_warm(self):
        """Warm the optional formatter's backend off the dictation path.

        Nothing else does it: `format_text` calls `module.warm()` on the first
        utterance, and that spawns `llama-server` and polls its health endpoint
        for up to 60 s while holding the backend lock, on the thread that is
        trying to type. Warming here means the first formatted sentence is not
        the one that pays for it.
        """
        def _warm():
            try:
                import t2 as _t2mod
                if getattr(_t2mod, "FORMATTER", "off") != "on":
                    return
                import formatter

                formatter.warm()
            except Exception as e:
                logger.debug(f"Formatter warm-up skipped: {e}")

        threading.Thread(target=_warm, daemon=True, name="vt-formatter-warm").start()

    def _on_model_download_status(self, stage, pct, text):
        """Show first-run model-download progress in the TUI prompt line.

        Never clobbers the state of an in-progress recording/processing. The
        consent notice is printed to scrollback, which does not touch state.
        """
        import model_download
        if stage == model_download.CONSENT_STAGE:
            try:
                self.tui.print_warning(stage, text)
            except Exception:
                logger.warning(text)
            return
        if self.recording:
            return
        process = getattr(self, 'process_thread', None)
        if process is not None and process.is_alive():
            return
        # A background download must not replace the meeting screen while a
        # capture or its batch finalize is running.
        session = self._meeting_session()
        if session is not None:
            try:
                if session.status().state != "idle":
                    return
            except Exception:
                pass
        if getattr(getattr(self, "tui", None), "state", None) == "MEETING":
            return
        try:
            self.tui.update_state("PROCESSING", text)
            if hasattr(self, "visual_notification") and self.visual_notification:
                if hasattr(self.visual_notification, "show_processing"):
                    self.visual_notification.show_processing(text)
        except Exception:
            pass

    def _hide_download_notification(self):
        """Dismiss a download progress overlay without changing capture state."""
        notification = getattr(self, "visual_notification", None)
        if notification is None:
            return
        try:
            hide = getattr(notification, "hide_notification", None)
            if callable(hide):
                hide()
        except Exception:
            logger.debug("could not hide download notification", exc_info=True)

    def _restore_state_after_download(self):
        """Return to READY after a background model download, if nothing is active."""
        try:
            if getattr(self, "recording", False):
                return
            process = getattr(self, "process_thread", None)
            if process is not None and process.is_alive():
                return
            session = self._meeting_session()
            if session is not None:
                try:
                    if session.status().state != "idle":
                        return
                except Exception:
                    return
            self._hide_download_notification()
            tui = getattr(self, "tui", None)
            if tui is None:
                return
            ready = getattr(self, "_model_ready_event", None)
            if ready is None or ready.is_set():
                tui.update_state("READY")
        except Exception:
            logger.debug("could not restore TUI state after download", exc_info=True)

    def _on_diarization_download_done(self, ok, reason=None):
        """Show the result of a background diarization-model download."""
        tui = getattr(self, "tui", None)
        try:
            if ok:
                self.meeting_warning = None
                if self._diarization_ready():
                    if tui is not None:
                        tui.print_event(
                            "🗣️ Speaker Labels",
                            "Speaker model installed — meeting transcripts can label speakers.",
                            level="success",
                        )
                elif tui is not None:
                    tui.print_warning(
                        "Speaker Labels",
                        "Speaker model files were installed, but the sherpa-onnx "
                        "runtime is unavailable; speaker labels still cannot run.",
                    )
            elif tui is not None:
                detail = f" {reason}" if reason else " See the log for details."
                tui.print_warning(
                    "Speaker Labels",
                    f"Speaker model download failed.{detail} "
                    "Run 'diarization-download' to retry.",
                )
        except Exception:
            logger.debug("could not show diarization download result", exc_info=True)
        finally:
            self._restore_state_after_download()

    def _watch_model_load(self):
        """Wait for the background model preload to finish, then update the UI.

        Runs on its own daemon thread so the main/hotkey loops never block on a
        slow or failed model load (e.g. a stalled connection to huggingface.co).
        """
        timed_out = False
        try:
            for t in self._preload_threads():
                if t is not None:
                    t.join(timeout=MODEL_READY_TIMEOUT_S)
                    if t.is_alive():
                        timed_out = True
        except Exception as e:
            logger.debug(f"Model-load watcher error: {e}")

        # Only a load that actually produced a model counts as success. A load
        # that is merely *slow* is not a failure: the weights are ~2.8 GB on a
        # first run, and recording the timeout as a terminal error dropped every
        # dictation for the rest of the session -- even after the model arrived.
        try:
            import transcribe2
            backend_mod = transcribe2.get_backend()  # already imported by the preload
            loaded = getattr(backend_mod, '_model', None) is not None
            refusal = getattr(backend_mod, 'load_refusal', None)
        except Exception:
            loaded = False
            refusal = None
        if not loaded and not timed_out:
            self.model_load_error = refusal if isinstance(refusal, str) else (
                "model weights failed to load or download (check the network "
                "connection, or set VT_MODEL_SOURCE_DIR for an offline bundle, "
                "then restart the app to retry)"
            )
        elif not loaded:
            logger.info(
                "Model still loading after %.0fs; dictation will wait for it "
                "instead of failing.", MODEL_READY_TIMEOUT_S,
            )
        self._model_ready_event.set()

        # Don't clobber the UI state of an in-progress recording/processing; the
        # recording path will surface the outcome (success or error) on its own.
        busy = bool(getattr(self, 'recording', False)) or (
            getattr(self, 'process_thread', None) is not None and self.process_thread.is_alive()
        )
        if busy:
            logger.info("Model finished loading while a recording was active.")
            return
        try:
            self.visual_notification.hide_notification()  # also flips TUI state to READY
        except Exception:
            pass
        try:
            import t2 as _t2mod
            elapsed = time.time() - getattr(self, '_load_started_at', time.time())
            if self.model_load_error:
                self.tui.update_state("READY", "Model load failed")
                self.tui.print_error("Model Load Failed", self.model_load_error)
            else:
                self.tui.update_state("READY")
                self.tui.print_event("✅ Model Ready",
                    f"{str(getattr(_t2mod, 'MODEL_BACKEND', 'model')).capitalize()} model loaded in {elapsed:.1f}s — ready to transcribe.")
        except Exception as e:
            logger.debug(f"Model-load watcher UI update error: {e}")

    def _on_tui_toggle_mute(self):
        import t2
        t2.IS_MUTED = not t2.IS_MUTED
        t2.save_audio_config()
        self._sync_tui_state()
        status = "MUTED" if t2.IS_MUTED else "SOUND ENABLED"
        self.tui.print_event("🔊 Sound Toggle", f"Sound effects are now {status}", level="info")

    def _on_tui_cycle_output_mode(self):
        import t2
        new_mode = t2.cycle_output_mode()
        t2.save_audio_config()
        self._sync_tui_state()
        labels = {
            "clipboard": "CLIPBOARD ONLY",
            "type": "AUTO-TYPE (SLOW/SAFE)",
            "type_fast": "AUTO-TYPE (FAST/OPTIMIZED)",
        }
        self.tui.print_event("📋 Output Mode", f"Output mode set to {labels.get(new_mode, new_mode.upper())}", level="info")
        if new_mode in ("type", "type_fast") and getattr(t2, 'AUTO_TYPE_AUTO_PUNCTUATE', True):
            self.tui.print_event("✍️ Formatting Mode", "Punctuation mode automatically set to Full Punctuation", level="info")

    def _on_tui_toggle_trailing_space(self):
        import t2
        new_state = t2.toggle_auto_type_trailing_space()
        self._sync_tui_state()
        status = "ENABLED (Appends ' ')" if new_state else "DISABLED (Exact Text)"
        self.tui.print_event("␣ Trailing Space", f"Auto-type trailing space is now {status}", level="info")

    def _on_tui_toggle_auto_punctuate(self):
        import t2
        new_state = t2.toggle_auto_type_auto_punctuate()
        self._sync_tui_state()
        status = "ENABLED (Full + Period)" if new_state else "DISABLED (Preserve User Punctuation)"
        self.tui.print_event("✍️ Auto-Punctuate", f"Auto-type full punctuation enforcement is now {status}", level="info")

    def _on_tui_toggle_numbers(self):
        import t2
        mode = t2.cycle_number_mode()
        t2.save_audio_config()
        self._sync_tui_state()
        status = {
            "auto": "AUTO (consecutive numbers only)",
            "digits": "ALL DIGITS",
            "words": "WORDS ONLY",
        }.get(mode, mode.upper())
        self.tui.print_event("🔢 Number Conversion", f"Number formatting is now {status}", level="info")

    def _on_tui_toggle_serial_collapse(self):
        import t2
        enabled = t2.toggle_serial_collapse()
        t2.save_audio_config()
        self._sync_tui_state()
        status = "COLLAPSED (ABC123)" if enabled else "SPACED (A B C 1 2 3)"
        self.tui.print_event("🔤 Serial/Codes", f"Serial number & code formatting is now {status}", level="info")

    def _on_tui_toggle_spell_command(self):
        import t2
        enabled = t2.toggle_spell_command()
        t2.save_audio_config()
        self._sync_tui_state()
        status = "ENABLED (say 'spell C A T')" if enabled else "DISABLED"
        self.tui.print_event("✍️ Spell Command", f"Verbal spell command is now {status}", level="info")

    def _on_tui_cycle_typing_wpm(self):
        import t2
        new_wpm = t2.cycle_typing_wpm()
        self._sync_tui_state()
        self.tui.print_event("⚡ Typing Speed", f"Typing speed is now {new_wpm} WPM", level="info")

    def _on_tui_set_typing_wpm(self, wpm):
        import t2
        try:
            val = int(wpm)
            if val > 0:
                t2.set_typing_wpm(val)
                self._sync_tui_state()
                self.tui.print_event("⚡ Typing Speed", f"Typing speed is now {val} WPM", level="info")
        except (ValueError, TypeError):
            pass

    def _on_tui_toggle_middle_click(self):
        import t2
        t2.set_middle_click_enabled(not t2.MIDDLE_CLICK_ENABLED)
        t2.save_audio_config()
        if self.hotkey_system and hasattr(self.hotkey_system, "set_middle_click_enabled"):
            self.hotkey_system.set_middle_click_enabled(t2.MIDDLE_CLICK_ENABLED)
        self._sync_tui_state()
        status = "ENABLED" if t2.MIDDLE_CLICK_ENABLED else "DISABLED"
        self.tui.print_event("🖱️ Mouse Hotkey", f"Middle click hold mode is now {status}", level="info")

    def _on_tui_toggle_middle_click_latch(self):
        if not hal.supports_middle_click_latch():
            self.tui.print_warning("Mouse Hands-free", "Unavailable on this platform")
            return
        t2.set_middle_click_latch(not t2.MIDDLE_CLICK_LATCH_ENABLED)
        t2.save_audio_config()
        self._sync_tui_state()

    def _push_binds_at_hotkeys(self):
        """Hand the current binds to the live manager, not just to ``t2``.

        ``t2.set_hotkey_binds`` reaches a manager created by
        ``hotkeys.create_global_hotkeys`` via the shim; this engine builds its
        manager straight from the HAL, so a rebind has to be pushed explicitly.
        """
        import t2

        if self.hotkey_system and hasattr(self.hotkey_system, "set_binds"):
            self.hotkey_system.set_binds(t2.HOTKEY_BINDS)

    def _on_tui_hotkey_add(self, chord):
        """Bind one more chord to dictation (settings modal -> Hotkeys)."""
        import t2
        from voice_transcriber import keybinds

        try:
            current = keybinds.parse_binds(t2.HOTKEY_BINDS)
            keys = keybinds.parse_chord(chord)
            if any(bind.keys == keys for bind in current):
                self.tui.print_event(
                    "⌨️ Hotkeys",
                    f"{keybinds.format_chord(keys)} is already bound",
                    level="warning",
                )
                return
            t2.set_hotkey_binds(
                current + [keybinds.Bind(keys, keybinds.DEFAULT_ACTION)]
            )
            self._push_binds_at_hotkeys()
            t2.save_audio_config()
            self._sync_tui_state()
            self.tui.print_event(
                "⌨️ Hotkeys",
                f"Bound {keybinds.format_chord(keys)} to dictation",
                level="info",
            )
        except keybinds.KeybindError as e:
            self.tui.print_event("⌨️ Hotkeys", str(e), level="error")

    def _on_tui_hotkey_remove(self, chord):
        """Drop one chord from dictation (settings modal -> Hotkeys)."""
        import t2
        from voice_transcriber import keybinds

        try:
            current = keybinds.parse_binds(t2.HOTKEY_BINDS)
            keys = keybinds.parse_chord(chord)
            remaining = [bind for bind in current if bind.keys != keys]
            if len(remaining) == len(current):
                self.tui.print_event(
                    "⌨️ Hotkeys",
                    f"{keybinds.format_chord(keys)} is not bound",
                    level="warning",
                )
                return
            if not remaining:
                # Keeps push-to-talk reachable from the keyboard: the last bind
                # can only be *changed*, never removed down to nothing.
                self.tui.print_event(
                    "⌨️ Hotkeys",
                    "At least one bind is required; add another first",
                    level="warning",
                )
                return
            t2.set_hotkey_binds(remaining)
            self._push_binds_at_hotkeys()
            t2.save_audio_config()
            self._sync_tui_state()
            self.tui.print_event(
                "⌨️ Hotkeys",
                f"Unbound {keybinds.format_chord(keys)}",
                level="info",
            )
        except keybinds.KeybindError as e:
            self.tui.print_event("⌨️ Hotkeys", str(e), level="error")

    def _on_tui_cycle_punctuation_mode(self):
        import t2
        new_mode = t2.cycle_punctuation_mode()
        t2.save_audio_config()
        self._sync_tui_state()
        disp = t2.get_preset_display_name(new_mode)
        self.tui.print_event("✨ Mode Preset", f"Preset set to {disp}", level="info")

    def _on_tui_set_punctuation_mode(self, new_mode):
        import t2
        t2.set_punctuation_mode(new_mode)
        t2.save_audio_config()
        self._sync_tui_state()
        disp = t2.get_preset_display_name(new_mode)
        self.tui.print_event("✨ Mode Preset", f"Active preset set to {disp}", level="success")

    def _on_tui_cycle_structure_mode(self):
        import t2
        new_mode = t2.toggle_structure_mode()
        self._sync_tui_state()
        effective = t2.get_effective_structure_mode()
        detail = new_mode
        if effective != new_mode:
            # Say why the setting is not what is in force, rather than silently
            # typing something other than what the modal shows.
            detail = f"{new_mode} (typed text uses {effective} — a newline is an Enter keypress)"
        self.tui.print_event("📋 List Formatting", f"Structure mode: {detail}", level="info")

    def _on_tui_cycle_cleanup_mode(self):
        import t2
        new_mode = t2.toggle_cleanup_mode()
        self._sync_tui_state()
        self.tui.print_event("🧹 Cleanup Mode", f"Cleanup set to {new_mode}", level="info")

    # -- meeting mode (a second, non-injecting capture lifecycle) ----------
    def _meeting_session(self):
        """The live meeting session, or ``None`` on a partially-built engine."""
        return getattr(self, "meeting", None)

    # -- the speakers map (live transcript metadata) -----------------------
    def get_speaker_names(self):
        """The live ordered speaker-name list (may be empty)."""
        return list(getattr(self, "speaker_names", []))

    def set_speaker_names(self, names):
        """Replace the live speakers map with a normalised ordered list."""
        import t2
        self.speaker_names = t2.normalize_speaker_names(names)
        batcher = getattr(self, "_meeting_batcher", None)
        if batcher is not None and hasattr(batcher, "refresh_live_text"):
            batcher.refresh_live_text()
        return list(self.speaker_names)

    def open_speaker_editor(self):
        """Open the meeting screen's speaker-name editor.

        Deliberately not routed through the settings modal: a speaker name is
        metadata for one transcript, and this must be usable while a meeting is
        still recording or being processed. The editor writes straight back
        through the hooks, so the map stays live.
        """
        import t2
        if hasattr(self, "tui") and self.tui:
            self.tui._pause_live()
        try:
            changed = t2.select_speaker_editor()
            if changed and hasattr(self, "tui") and self.tui:
                self.tui.print_event(
                    "🗣️ Speakers", "Speaker names updated.", level="success"
                )
            t2.reset_terminal()
        except Exception as exc:
            if hasattr(self, "tui") and self.tui:
                self.tui.print_error("Speakers Error", str(exc))
            import t2 as _t2
            _t2.reset_terminal()
        finally:
            if hasattr(self, "tui") and self.tui:
                self.tui._resume_live()
                # Return to the live meeting view rather than READY if a capture
                # is still running; the session's own ticker refreshes it.
                session = self._meeting_session()
                if session is not None and session.status().state == "recording":
                    self.tui.update_state("MEETING", phase="recording")
                else:
                    self.tui.update_state("READY")

    def _on_meeting_change(self, status):
        """Push a meeting status snapshot into the TUI (elapsed timer + %)."""
        # Any transition out of recording releases the live view, whatever caused
        # it: an explicit stop, a capture that failed, or a forced close. Hooking
        # it here means no stop path can leave the display batcher running.
        if status.state != "recording":
            self._stop_meeting_live_batcher()
        # Arm/cancel the opt-in meeting ceiling on state transitions, so a
        # meeting started from the settings modal is bounded like a
        # control-API start. Ticker callbacks repeat "recording" ~1 Hz, so only
        # the entry into recording arms (re-arming would push the deadline out).
        previous = getattr(self, "_last_meeting_state", None)
        self._last_meeting_state = status.state
        server = getattr(self, "control_server", None)
        if server is not None:
            if status.state == "recording" and previous != "recording":
                server.note_meeting_started()
            elif status.state != "recording" and previous == "recording":
                server.note_meeting_stopped()
        tui = getattr(self, "tui", None)
        if tui is None:
            return
        try:
            if status.state == "recording":
                tui.update_state(
                    "MEETING",
                    f"{t2.meeting_elapsed_label(status.elapsed_s)} · {status.progress_pct}%",
                    phase="recording",
                )
            elif status.state == "processing":
                stage = getattr(status, "stage", "") or "processing"
                tui.update_state(
                    "MEETING",
                    f"{stage} · {status.progress_pct}%",
                    phase="processing",
                )
            elif not getattr(self, "recording", False):
                ready = getattr(self, "_model_ready_event", None)
                if ready is None or ready.is_set():
                    tui.update_state("READY")
        except Exception as exc:  # a TUI that is going away must not break capture
            logger.debug("meeting TUI update failed: %s", exc)

    def _diarization_ready(self) -> bool:
        """Whether the speaker-label model and runtime are available now."""
        try:
            from voice_transcriber import diarize
            return bool(diarize.available())
        except Exception:
            return False

    def _warn_if_diarization_unavailable(self):
        """Warn (and record for status) when labels are on but the model is missing."""
        import t2
        if t2.get_diarization() != "on":
            self.meeting_warning = None
            return
        if self._diarization_ready():
            self.meeting_warning = None
            return
        override = os.environ.get("VT_DIARIZATION_MODELS", "").strip()
        if override:
            self.meeting_warning = (
                "Speaker labels are on, but the diarization model was not found at "
                f"VT_DIARIZATION_MODELS={override!r}. Place the two graphs there "
                "or unset that override. The meeting will be transcribed as one speaker."
            )
        else:
            self.meeting_warning = (
                "Speaker labels are on, but the diarization model is not installed. "
                "The meeting will be transcribed as one speaker. Run "
                "\"diarization-download\" to install the model."
            )
        tui = getattr(self, "tui", None)
        if tui is not None:
            try:
                tui.print_warning("Speaker Labels", self.meeting_warning)
            except Exception:
                logger.debug("could not show missing-diarization warning", exc_info=True)

    def _on_meeting_transcript(self, transcript):
        """Surface the finished meeting document (path, speakers, errors)."""
        self.last_meeting_transcript = transcript
        self.meeting_warning = getattr(transcript, "warning", None)
        tui = getattr(self, "tui", None)
        if tui is None:
            return
        try:
            if getattr(transcript, "cancelled", False):
                tui.print_event("⏹ Meeting", "Processing cancelled.", level="warning")
            elif getattr(transcript, "error", None):
                tui.print_event(
                    "⚠️ Meeting",
                    f"Transcript processing failed: {transcript.error}",
                    level="warning",
                )
            elif getattr(transcript, "path", None):
                speakers = getattr(transcript, "speaker_count", 0)
                tui.print_event(
                    "📝 Meeting",
                    f"Transcript saved ({speakers} speaker(s)): {transcript.path}",
                    level="info",
                )
            if (self.meeting_warning
                    and not getattr(transcript, "cancelled", False)
                    and not getattr(transcript, "error", None)):
                tui.print_warning("Speaker Labels", self.meeting_warning)
        except Exception as exc:
            logger.debug("meeting transcript callback failed: %s", exc)

    def _on_tui_toggle_meeting(self):
        """Start or stop a meeting capture (settings modal / control API)."""
        import t2
        session = self._meeting_session()
        if session is None:
            return
        if t2.get_meeting() != "on":
            self.tui.print_warning(
                "Meeting Mode Off",
                "Turn on Meeting Mode in Settings before starting a capture.",
            )
            return
        if session.recording:
            session.stop()
            # The live view stops with the capture: the batch pipeline owns the
            # transcript from here, and stealing ASR time from it would only slow
            # the thing the user is now waiting for.
            self._stop_meeting_live_batcher()
            self.tui.print_event(
                "⏹ Meeting",
                "Stop requested — reading the recording back.",
                level="info",
            )
            return
        if session.processing:
            self.tui.print_event(
                "⏳ Meeting", "Still finishing the previous capture.", level="warning"
            )
            return
        if getattr(self, "recording", False):
            self.tui.print_warning(
                "Recording",
                "Cannot start a meeting while a dictation recording is active.",
            )
            return
        try:
            session.start(
                spill_minutes=t2.get_meeting_spill_minutes(),
                device=getattr(t2, "INPUT_DEVICE_INDEX", None),
            )
        except meeting.MeetingStateError as exc:
            self.tui.print_warning("Meeting", str(exc))
            return
        self._warn_if_diarization_unavailable()
        self._hide_download_notification()
        self._start_meeting_live_batcher()
        self.tui.update_state("MEETING", "00:00 · 0%", phase="recording")
        self.tui.print_event(
            "⏺ Meeting",
            "Meeting capture started — audio is held, nothing is typed.",
            level="info",
        )

    # -- live (in-meeting) transcription -----------------------------------

    def _start_meeting_live_batcher(self):
        """Start the display-only transcription of a running meeting capture.

        A meeting must not show only a timer. The batch pipeline still produces the
        written transcript, which is why this one is thrown away when the capture
        stops and why a failure here is not allowed to fail the capture: the
        pipeline is the authoritative path, this is a view of the audio.
        """
        self._stop_meeting_live_batcher()
        try:
            import t2
            from micro_batcher import StreamingMicroBatcher
            tracker = None
            if getattr(t2, "get_diarization", lambda: "off")() == "on":
                try:
                    from voice_transcriber.speaker_tracker import LiveSpeakerTracker
                    if LiveSpeakerTracker.available():
                        max_spk_raw = getattr(t2, "get_diarization_speakers", lambda: "auto")()
                        max_spk = int(max_spk_raw) if max_spk_raw not in ("auto", None) else 8
                        tracker = LiveSpeakerTracker(
                            max_speakers=max_spk,
                            speaker_names_getter=self.get_speaker_names,
                        )
                except Exception as exc:
                    logger.debug("live speaker tracker initialization failed: %s", exc)

            self.meeting_live_text = ""
            self._meeting_batcher = StreamingMicroBatcher(
                sample_rate=self.meeting.sample_rate,
                tui=self.tui,
                on_text=self._on_meeting_live_text,
                speaker_tracker=tracker,
            )
            self._meeting_batcher.start()
        except Exception as exc:
            logger.debug("meeting live transcription unavailable: %s", exc)
            self._meeting_batcher = None

    def _stop_meeting_live_batcher(self):
        batcher = getattr(self, "_meeting_batcher", None)
        if batcher is None:
            return
        self._meeting_batcher = None
        try:
            batcher.stop()
        except Exception:
            logger.debug("meeting live batcher stop failed", exc_info=True)

    def _on_meeting_chunk(self, chunk):
        """Feed one captured chunk to the live batcher (called on the capture thread).

        Skipped while a dictation is in flight: the batch pipeline yields to
        dictation between turns for the same reason, and the live view is the one
        thing here that is allowed to be incomplete.
        """
        batcher = getattr(self, "_meeting_batcher", None)
        if batcher is not None and not getattr(self, "recording", False):
            batcher.feed_audio(chunk)

    def _on_meeting_live_text(self, text):
        """Publish the running transcript to the front end (called on the ASR worker)."""
        self.meeting_live_text = text
        tui = getattr(self, "tui", None)
        publish = getattr(tui, "set_meeting_live_text", None)
        if publish is not None:
            publish(text)

    def _on_tui_cycle_meeting(self):
        import t2
        new_mode = t2.toggle_meeting()
        self._sync_tui_state()
        self.tui.print_event(
            "🎙️ Meeting Mode", f"Meeting mode is now {new_mode.upper()}", level="info"
        )

    def _on_tui_cycle_meeting_spill(self):
        import t2
        minutes = t2.cycle_meeting_spill_minutes()
        self._sync_tui_state()
        self.tui.print_event(
            "💾 Meeting Memory",
            f"Capture spills to disk past {minutes} minutes",
            level="info",
        )

    def _on_history_error(self, message):
        if getattr(self, "tui", None):
            self.tui.print_warning("Dictation History", message)

    def _on_tui_toggle_dictation_history(self):
        t2.toggle_dictation_history()
        self._sync_tui_state()

    def _on_tui_toggle_live_preview(self):
        t2.toggle_live_preview()
        self._sync_tui_state()

    def _on_tui_toggle_vocabulary(self, pack):
        t2.toggle_vocabulary_pack(pack)
        self._sync_tui_state()

    def _on_tui_cycle_visualizer(self):
        t2.cycle_visualizer()
        self._sync_tui_state()

    def _on_tui_cycle_final_pass(self):
        t2.cycle_final_pass()
        self._sync_tui_state()

    def _on_tui_cycle_formatter(self):
        import t2
        new_mode = t2.toggle_formatter()
        self._sync_tui_state()
        if new_mode == "on":
            # Turning it on is the one case where the setting can be inert, so say
            # so here rather than letting it look like the feature is broken.
            message = "Rewrites the transcript locally"
            if t2.get_effective_formatter() != "on":
                message += " — inactive while cleanup mode is off"
        else:
            message = "Off: deterministic cleanup only"
        self.tui.print_event("🪄 Formatter", message, level="info")

    def _on_tui_cycle_formatter_model(self):
        import t2
        new_model = t2.cycle_formatter_model()
        self._sync_tui_state()
        self.tui.print_event("🧠 Formatter Backend", f"Using {new_model}", level="info")

    def _on_tui_cycle_formatter_style(self):
        import t2
        new_style = t2.cycle_formatter_style()
        self._sync_tui_state()
        self.tui.print_event("✍️ Formatter Style", f"Writing style: {new_style}", level="info")

    def _on_tui_cycle_formatter_context(self):
        import t2
        new_context = t2.cycle_formatter_context()
        self._sync_tui_state()
        self.tui.print_event("✉️ Formatter Context", f"Context: {new_context}", level="info")

    def _on_tui_cycle_diarization(self):
        import t2
        new_mode = t2.toggle_diarization()
        self._sync_tui_state()
        message = (
            "Speakers will be labelled in meeting transcripts"
            if new_mode == "on"
            else "Off: one speaker per transcript"
        )
        self.tui.print_event("🗣️ Speaker Labels", message, level="info")

    def _on_tui_cycle_diarization_speakers(self):
        import t2
        count = t2.cycle_diarization_speakers()
        self._sync_tui_state()
        detail = "auto-detect" if count == "auto" else f"expecting {count}"
        self.tui.print_event("🔢 Speaker Count", f"Speaker count: {detail}", level="info")

    def _on_tui_cycle_diarization_model(self):
        import t2
        new_model = t2.cycle_diarization_model()
        self._sync_tui_state()
        self.tui.print_event("🧠 Speaker Model", f"Using {new_model}", level="info")

    def _on_tui_cycle_meeting_output_format(self):
        import t2
        fmt = t2.cycle_meeting_output_format()
        self._sync_tui_state()
        self.tui.print_event("📄 Transcript Form", f"Writing {fmt}", level="info")

    def _on_tui_set_meeting_output_dir(self, path):
        import t2
        new_path = t2.set_meeting_output_dir(path)
        self._sync_tui_state()
        self.tui.print_event("📁 Transcript Folder", f"Saved to {new_path}", level="info")

    def _on_tui_set_speaker_names(self, names):
        """Set the live speakers map from the meeting screen / ratatui bridge."""
        import t2
        self.set_speaker_names(names)
        self.tui.print_event(
            "🗣️ Speakers", f"{len(t2.normalize_speaker_names(names))} name(s) set", level="info"
        )

    def _on_tui_reset_defaults(self):
        """Restore every user-tunable setting to its shipped default."""
        import t2
        if getattr(self, 'recording', False):
            self.tui.print_warning("Settings Locked", "Cannot change settings while recording is active.")
            return
        t2.reset_to_defaults()
        # Re-apply the settings that are mirrored into hardware-facing objects.
        hotkeys = getattr(self, 'hotkey_system', None)
        if hotkeys:
            if hasattr(hotkeys, "set_middle_click_latch"):
                hotkeys.set_middle_click_latch(False)
            if hasattr(hotkeys, "set_middle_click_enabled"):
                hotkeys.set_middle_click_enabled(getattr(t2, 'MIDDLE_CLICK_ENABLED', False))
            if hasattr(hotkeys, "set_sound_theme"):
                hotkeys.set_sound_theme(getattr(t2, 'SOUND_THEME', 'proximity'))
        audio_cues = getattr(self, 'audio_cues', None)
        if audio_cues and hasattr(audio_cues, "set_sound_theme"):
            audio_cues.set_sound_theme(getattr(t2, 'SOUND_THEME', 'proximity'))
        self._sync_tui_state()
        self.tui.print_event(
            "↩️ Reset to Defaults",
            "All settings restored to their shipped defaults. Microphone choice and dictionary kept.",
            level="success",
        )

    def open_preset_picker(self):
        """Open interactive mode preset picker modal"""
        if self.recording:
            if hasattr(self, "tui") and self.tui:
                self.tui.print_warning("Settings Locked", "Cannot change settings while recording is active.")
            return

        if hasattr(self, "tui") and self.tui:
            self.tui._pause_live()

        try:
            import t2
            chosen = t2.select_preset_picker(getattr(t2, "PUNCTUATION_MODE", "full"))
            t2.reset_terminal()
            if chosen:
                t2.set_punctuation_mode(chosen)
                t2.save_audio_config()
                self._sync_tui_state()
                disp = t2.get_preset_display_name(chosen)
                self.tui.print_event("✨ Mode Preset", f"Active preset set to {disp}", level="success")
        except Exception as e:
            logger.debug(f"Preset picker error: {e}")
            import t2
            t2.reset_terminal()

        self._sync_tui_state()
        if hasattr(self, "tui") and self.tui:
            self.tui._resume_live()
            self.tui.update_state("READY")

    def _on_tui_cycle_theme(self):
        import t2
        new_theme = self.tui.cycle_ui_theme()
        t2.UI_THEME = new_theme
        t2.save_audio_config()
        self._sync_tui_state()

    def _on_tui_set_theme(self, new_theme):
        import t2
        self.tui.set_ui_theme(new_theme)
        t2.UI_THEME = new_theme
        t2.save_audio_config()
        self._sync_tui_state()

    def open_theme_picker(self):
        """Open interactive theme picker modal"""
        if self.recording:
            if hasattr(self, 'tui') and self.tui:
                self.tui.print_warning("Settings Locked", "Cannot change settings while recording is active.")
            return

        if hasattr(self, 'tui') and self.tui:
            self.tui._pause_live()

        try:
            import t2
            chosen = t2.select_theme_picker(getattr(t2, 'UI_THEME', 'auto'))
            t2.reset_terminal()
            if chosen:
                self.tui.set_ui_theme(chosen)
                t2.UI_THEME = chosen
                t2.save_audio_config()
                self._sync_tui_state()
        except Exception as e:
            logger.debug(f"Theme picker error: {e}")
            import t2
            t2.reset_terminal()

        self._sync_tui_state()
        if hasattr(self, 'tui') and self.tui:
            self.tui._resume_live()
            self.tui.update_state("READY")

    def open_settings_picker(self):
        """Open interactive settings & configuration modal"""
        if self.recording:
            if hasattr(self, 'tui') and self.tui:
                self.tui.print_warning("Settings Locked", "Cannot change settings while recording is active.")
            return

        if hasattr(self, 'tui') and self.tui:
            self.tui._pause_live()

        try:
            import t2
            if t2.select_settings_picker():
                if hasattr(self, 'tui') and self.tui:
                    self.tui.print_event("⚙️ Configuration", "Settings updated successfully!", level="success")
            t2.reset_terminal()
            if hasattr(self, 'visual_notification') and self.visual_notification:
                self.visual_notification.set_active_device(get_active_device_name(include_model=False))
        except Exception as e:
            if hasattr(self, 'tui') and self.tui:
                self.tui.print_error("Configuration Error", str(e))
            _dbg_path = os.environ.get("VT_TUI_DEBUG")
            if _dbg_path:
                try:
                    import traceback
                    with open(_dbg_path, "a", encoding="utf-8") as _f:
                        _f.write("open_settings_picker error: " + repr(e) + "\n")
                        _f.write(traceback.format_exc())
                except OSError:
                    pass
            import t2
            t2.reset_terminal()

        self._sync_tui_state()
        if hasattr(self, 'tui') and self.tui:
            self.tui._resume_live()
            self.tui.update_state("READY")

    def open_mic_picker(self):
        """Open interactive microphone picker modal"""
        if self.recording:
            if hasattr(self, 'tui') and self.tui:
                self.tui.print_warning("Settings Locked", "Cannot change settings while recording is active.")
            return

        if hasattr(self, 'tui') and self.tui:
            self.tui._pause_live()

        try:
            import t2
            chosen = t2.select_microphone_picker()
            if chosen:
                if hasattr(self, 'tui') and self.tui:
                    self.tui.print_event("🎤 Microphone", f"Active microphone set to: {chosen}", level="success")
                if hasattr(self, 'visual_notification') and self.visual_notification:
                    self.visual_notification.set_active_device(chosen)
            t2.reset_terminal()
        except Exception as e:
            if hasattr(self, 'tui') and self.tui:
                self.tui.print_error("Microphone Selection Error", str(e))
            _dbg_path = os.environ.get("VT_TUI_DEBUG")
            if _dbg_path:
                try:
                    import traceback
                    with open(_dbg_path, "a", encoding="utf-8") as _f:
                        _f.write("open_mic_picker error: " + repr(e) + "\n")
                        _f.write(traceback.format_exc())
                except OSError:
                    pass
            import t2
            t2.reset_terminal()

        self._sync_tui_state()
        if hasattr(self, 'tui') and self.tui:
            self.tui._resume_live()
            self.tui.update_state("READY")

    def _on_tui_rescan_mics(self):
        """Re-enumerate audio devices and report what came back.

        PortAudio builds its device list once, at startup, and leaves out any
        device it cannot open at that moment -- so a mic another app was holding
        then is missing from the picker until the engine restarts. This makes
        that recoverable from the settings modal (and from `rescan-mics`)
        instead of by quitting the app.
        """
        import t2
        meeting_state = "idle"
        session = getattr(self, "meeting", None)
        if session is not None:
            try:
                meeting_state = session.status().state
            except Exception:
                meeting_state = "idle"
        if getattr(self, 'recording', False) or meeting_state == "recording":
            active_kind = "recording" if getattr(self, 'recording', False) else "meeting capture"
            self.tui.print_warning(
                "Settings Locked",
                f"Cannot re-scan audio devices while a {active_kind} is active.",
            )
            return {
                "ok": False, "count": 0, "devices": [], "device": None,
                "missing": [], "notice": "", "message": f"{active_kind} in progress",
            }

        summary = t2.rescan_audio_devices()
        self._sync_tui_state()
        if summary.get("notice"):
            self.tui.print_warning(
                "🎙️ Microphones",
                f"{summary['message']}. Close what is using it and re-scan again.",
            )
        else:
            self.tui.print_event(
                "🎙️ Microphones",
                summary.get("message", "Audio devices re-scanned"),
                level="success" if summary.get("ok") else "error",
            )
        return summary

    def _on_tui_reset_terminal(self):
        import t2
        t2.reset_terminal()
        if self.hotkey_system and hasattr(self.hotkey_system, "reset"):
            self.hotkey_system.reset()
        self._sync_tui_state()
        self.tui.print_event("🔄 Terminal Reset", "Terminal state and clipboard bridge reset successfully.", level="info")

    def _on_tui_quit(self):
        self.cleanup()
        # The quit command arrives on the TUI reader thread; sys.exit() there
        # would only end that thread, so terminate the whole process.
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(0)

    def cleanup(self):
        """Clean up all resources, independently guarded per teardown step."""
        try:
            if getattr(self, "history_writer", None) is not None:
                self.history_writer.close()
        except Exception:
            logger.debug("history cleanup failed", exc_info=True)
        # Stop an in-flight dictation without blocking on recording/transcription
        # teardown; the daemon workers exit on their own once stopped.
        try:
            if getattr(self, "recording", False):
                self.recording = False
                stop_event = getattr(self, "stop_event", None)
                if stop_event is not None:
                    stop_event.set()
                import t2
                t2.stop_recording.set()
            batcher = getattr(self, "micro_batcher", None)
            if batcher is not None:
                batcher.stop()
        except Exception:
            logger.debug("dictation cleanup failed", exc_info=True)
        try:
            self._stop_meeting_live_batcher()
        except Exception:
            logger.debug("meeting live batcher cleanup failed", exc_info=True)
        if getattr(self, 'meeting', None) is not None:
            try:
                self.meeting.close()
            except Exception:
                logger.debug("meeting cleanup failed", exc_info=True)
        if getattr(self, 'control_server', None):
            try:
                self.control_server.stop()
            except Exception:
                logger.debug("control server cleanup failed", exc_info=True)
        if hasattr(self, 'tui') and self.tui:
            try:
                self.tui.stop()
            except Exception:
                logger.debug("TUI cleanup failed", exc_info=True)
        if hasattr(self, 'visual_notification'):
            try:
                self.visual_notification.cleanup()
            except Exception:
                logger.debug("notification cleanup failed", exc_info=True)
        if hasattr(self, 'hotkey_system') and self.hotkey_system:
            try:
                self.hotkey_system.cleanup()
                # Publish the teardown through the shim: it clears the
                # registration only if this is still the registered manager.
                import hotkeys
                hotkeys.release_manager(self.hotkey_system)
            except Exception:
                logger.debug("hotkey cleanup failed", exc_info=True)
        # Explicit lifecycle teardown: TUI quit calls os._exit(0), which skips
        # atexit handlers. These must therefore run here, not only in hooks.
        try:
            import formatter
            formatter.shutdown()
        except Exception:
            logger.debug("formatter cleanup failed", exc_info=True)
        try:
            import t2
            t2.restore_bluetooth_autoswitch()
            t2._close_cached_input_streams()
        except Exception:
            logger.debug("system state cleanup failed", exc_info=True)
        try:
            control.release_instance_lock()
        except Exception:
            logger.debug("instance lock cleanup failed", exc_info=True)

    def init_hotkeys(self):
        """Initialize the global hotkey system via the HAL."""
        import t2

        try:
            self.hotkey_system = hal.create_hotkey_manager(
                platform=self.platform,
                callback_start=self.start_recording,
                callback_stop=self.stop_recording,
                binds=getattr(t2, "HOTKEY_BINDS", None),
            )
            self.hotkey_system.recording_getter = lambda: bool(self.recording)
            # The engine builds its manager from the HAL, so the shim has to be
            # told: ``t2.set_hotkey_binds`` and the middle-click/sound-theme
            # setters propagate through it.
            import hotkeys
            hotkeys.register_manager(self.hotkey_system)

            if self.hotkey_system.devices:
                logger.debug("Global hotkey system initialized")
                theme = getattr(t2, 'SOUND_THEME', None)
                if theme:
                    if hasattr(self.hotkey_system, 'set_sound_theme'):
                        self.hotkey_system.set_sound_theme(theme)
                    if hasattr(self.audio_cues, 'set_sound_theme'):
                        self.audio_cues.set_sound_theme(theme)
                if hasattr(self.hotkey_system, 'set_middle_click_enabled'):
                    self.hotkey_system.set_middle_click_latch(t2.MIDDLE_CLICK_LATCH_ENABLED)
                    self.hotkey_system.set_middle_click_enabled(
                        t2.MIDDLE_CLICK_ENABLED or t2.MIDDLE_CLICK_LATCH_ENABLED)
                return True
            else:
                logger.error("Failed to initialize global hotkey system")
                return False

        except Exception as e:
            logger.error(f"Error initializing hotkeys: {e}")
            return False

    def start_recording(self):
        """Start recording audio"""
        lock = getattr(self, "_recording_lock", None)
        if lock is None:
            lock = self._recording_lock = threading.RLock()
        batcher = None
        with lock:
            if self.recording:
                return
            self.command_capture = bool(getattr(self, 'command_mode', False))

            # NEVER block on the model here: audio capture is independent of the
            # ASR weights. If the model is still loading (slow first load, flaky
            # network), recording starts right away and transcription waits for
            # the load in a background thread (_watch_model_load flips the UI to
            # READY when done).
            if not self._model_ready_event.is_set():
                try:
                    self.tui.print_event(
                        "⏳ Model Loading",
                        "Model is still loading — recording now; it will transcribe "
                        "automatically once the model is ready.",
                    )
                except Exception:
                    pass

            preview = False
            self.visual_notification.recording_active = lambda: bool(self.recording)
            self.recording = True
            self.start_time = time.time()
            self.stop_event = threading.Event()
            stop_recording.clear()
            self.audio_frames = []
            try:
                # Start streaming micro-batcher
                from micro_batcher import StreamingMicroBatcher
                batcher = StreamingMicroBatcher(sample_rate=16000, tui=self.tui)
                preview = (t2.get_live_preview() == "on"
                           and hasattr(self.visual_notification, "update_preview"))
                if preview:
                    self.visual_notification.update_preview('')
                    batcher.on_text = self.visual_notification.update_preview
                    batcher.partial_interval = 1.0
                batcher.history_enabled = t2.get_dictation_history() == "on"
                batcher.final_pass = t2.final_pass_active()
                batcher.seam_check = t2.get_final_pass() != "off" and not batcher.final_pass
                batcher.case_check = not batcher.final_pass
                self.micro_batcher = batcher
                batcher.start()

                # Start recording in background thread IMMEDIATELY
                capture = {"stop_event": self.stop_event, "batcher": batcher, "frames": []}
                self._active_capture = capture
                self.record_thread = threading.Thread(
                    target=lambda capture=capture: self.record_audio(capture))
                self.record_thread.daemon = True
                self.record_thread.start()
            except Exception as exc:
                # Roll the engine back to idle: a failed start must not wedge
                # the app in RECORDING or leak a batcher worker.
                self.recording = False
                self.command_capture = False
                self.stop_event.set()
                stop_recording.set()
                if batcher is not None:
                    try:
                        batcher.stop()
                    except Exception:
                        pass
                logger.error("Could not start recording: %s", exc)
                try:
                    self.visual_notification.show_error(f"Could not start recording: {exc}")
                except Exception:
                    pass
                try:
                    self.tui.update_state("READY")
                except Exception:
                    pass
                return

        # Update notification (outside the state lock; a UI hiccup must not
        # leave the recording state held)
        try:
            box = {"preview": True} if preview else {}
            if t2.get_visualizer() != "off" and hasattr(self.visual_notification, "update_level"):
                box["visualizer_style"] = t2.get_visualizer()
            self.visual_notification.show_recording(**box)
        except Exception:
            pass

        # Play the platform start earcon.
        try:
            if not t2.IS_MUTED:
                self.audio_cues.play_cue("start")
        except Exception:
            pass

    def stop_recording(self, copy_to_clipboard=False):
        """Stop recording and start processing"""
        lock = getattr(self, "_recording_lock", None)
        if lock is None:
            lock = self._recording_lock = threading.RLock()
        with lock:
            if not self.recording:
                return

            self.release_time = time.time()
            self.recording = False
            self.copy_to_clipboard = copy_to_clipboard
            self.stop_event.set()
            stop_recording.set()

            active_batcher = getattr(self, 'micro_batcher', None)
            if active_batcher is not None:
                active_batcher.on_text = None  # its tail must not reach the next box
            active_record_thread = self.record_thread
            active_copy_clipboard = self.copy_to_clipboard
            active_start_time = getattr(self, 'start_time', self.release_time)
            active_release_time = self.release_time
            active_command = bool(getattr(self, 'command_capture', False))
            active_capture = getattr(self, '_active_capture', None)
            if active_capture is not None and active_capture['stop_event'] is not self.stop_event:
                active_capture = None
            active_frames = getattr(self, 'audio_frames', None)
            if active_frames is None:
                active_frames = []
            self.command_capture = False

        # Start processing in a separate thread, joining the recording thread
        # there so the hotkey monitoring loop is never blocked.
        def _process_worker():
            if active_record_thread:
                active_record_thread.join(timeout=RECORD_THREAD_JOIN_TIMEOUT_S)
                if active_record_thread.is_alive():
                    # The capture thread is wedged inside PortAudio and still owns
                    # the audio buffer. Dispatching from here would read it while
                    # it is being appended to (the tail can be sent twice or
                    # dropped), so stop the batcher and lose this utterance
                    # loudly rather than transcribe corrupted audio.
                    logger.error(
                        "Recording thread did not stop within %.0fs; dropping this "
                        "utterance's audio",
                        RECORD_THREAD_JOIN_TIMEOUT_S,
                    )
                    if active_batcher is not None:
                        try:
                            active_batcher.stop()
                        except Exception:
                            pass
                    try:
                        self.visual_notification.show_error(
                            "Microphone stalled; that utterance was dropped"
                        )
                    except Exception:
                        pass
                    return
            captured_frames = active_capture['frames'] if active_capture is not None else active_frames
            try:
                with self._process_lock:
                    self.process_recording(
                        micro_batcher=active_batcher,
                        copy_to_clipboard=active_copy_clipboard,
                        start_time=active_start_time,
                        release_time=active_release_time,
                        audio_frames=captured_frames,
                        command=active_command,
                        history_enabled=bool(getattr(active_batcher, 'history_enabled', False)),
                    )
            finally:
                if active_capture is not None:
                    active_capture['frames'] = []  # Drop ownership, not the writer's queued buffers.

        self.process_thread = threading.Thread(target=_process_worker)
        self.process_thread.daemon = True
        self.process_thread.start()

    def record_audio(self, capture=None):
        """Recording worker thread"""
        stop_event = capture['stop_event'] if capture is not None else getattr(self, "stop_event", None)
        batcher = capture['batcher'] if capture is not None else getattr(self, "micro_batcher", None)
        try:
            cb = batcher.feed_audio if batcher and hasattr(batcher, 'feed_audio') else None
            notification = getattr(self, "visual_notification", None)
            if t2.get_visualizer() != "off" and hasattr(notification, "update_level"):
                feed = cb

                def cb(frame):
                    if feed:
                        feed(frame)
                    notification.update_level(frame)
            frames = record_audio_stream(
                stream_callback=cb,
                stop_event=stop_event if stop_event is not None else self.stop_event,
            )
            if capture is not None:
                capture['frames'] = frames if frames is not None else []
            if stop_event is None or getattr(self, "stop_event", None) is stop_event:
                self.audio_frames = frames
        except Exception as e:
            logger.error(f"Recording error: {e}")
            lock = getattr(self, "_recording_lock", None) or threading.RLock()
            self._recording_lock = lock
            with lock:
                if stop_event is not None and getattr(self, "stop_event", None) is not stop_event:
                    return  # a newer recording owns the state now
                self.recording = False
                self.command_capture = False
                current_stop = getattr(self, "stop_event", None)
                if current_stop is not None:
                    current_stop.set()
                stop_recording.set()
            if batcher is not None:
                try:
                    batcher.stop()
                except Exception:
                    pass
            try:
                if hasattr(self, "visual_notification"):
                    self.visual_notification.show_error(f"Recording failed: {e}")
            except Exception:
                pass
            try:
                if hasattr(self, "tui"):
                    self.tui.update_state("READY")
            except Exception:
                pass

    def process_recording(self, micro_batcher=None, copy_to_clipboard=None, start_time=None, release_time=None, audio_frames=None, command=None, history_enabled=False):
        """Process the recorded audio frames"""
        _capture_marked = False

        def _mark_capture(outcome: str) -> None:
            nonlocal _capture_marked
            if _capture_marked:
                return
            self.last_capture_seq = int(getattr(self, "last_capture_seq", 0)) + 1
            self.last_capture_outcome = outcome
            _capture_marked = True

        if start_time is None:
            start_time = getattr(self, 'start_time', time.time())
        if release_time is None:
            release_time = getattr(self, 'release_time', time.time())
        if copy_to_clipboard is None:
            copy_to_clipboard = getattr(self, 'copy_to_clipboard', False)
        if command is None:
            command = bool(getattr(self, 'command_capture', False))
        if micro_batcher is None:
            micro_batcher = getattr(self, 'micro_batcher', None)
        if audio_frames is None:
            audio_frames = getattr(self, 'audio_frames', None)

        rec_duration = time.time() - start_time
        audio_rec_duration = max(0.0, release_time - start_time)
        time_since_last = time.time() - getattr(self, 'last_finish_time', 0.0)
        last_text = getattr(self, 'last_transcription', "").strip()

        # Check for Quick-Tap SLM On-Demand retro-polish trigger (only if SLM is enabled and audio is empty tap)
        import t2
        slm_enabled = bool(getattr(t2, 'ENABLE_SLM', False)) and os.environ.get("VT_ENABLE_SLM", "0") == "1"
        if slm_enabled and not command and rec_duration < 0.35 and time_since_last < 15.0 and last_text and (audio_frames is None or len(audio_frames) == 0):
            logger.info("🤖 Quick-Tap SLM On-Demand retro-polish triggered!")
            if micro_batcher is not None:
                try:
                    micro_batcher.stop()
                except Exception:
                    pass
            self.visual_notification.show_processing()
            from slm_client import process_slm_llm_rewrite
            from post_processor import clean_speech_transcription
            t0_slm = time.time()
            polished = process_slm_llm_rewrite(last_text, timeout_sec=3.0).strip()
            # Final safety pass: strip any punctuation/quote artifacts the SLM may have added
            polished = clean_speech_transcription(polished, skip_slm=True).strip()
            slm_elapsed = (time.time() - t0_slm) * 1000

            if polished and polished != last_text:
                print(f"🤖 [vLLM SLM On-Demand Polish] Executed in {slm_elapsed:.1f}ms: '{last_text}' -> '{polished}'")
                self.last_transcription = polished
                self.last_finish_time = time.time()

                # Hide processing notification immediately before queueing clipboard
                try:
                    self.visual_notification.hide_notification()
                except Exception:
                    pass

                def finalize_slm():
                    with self._clipboard_lock:
                        # Blocks if Wayland strict focus is active (e.g. GNOME top bar)
                        if copy_to_clipboard_crossplatform(polished, self.clipboard_sink):
                            self.visual_notification.show_completed(
                                sub_text=polished,
                                elapsed_sec=(slm_elapsed / 1000.0),
                                rec_duration=audio_rec_duration,
                                proc_time=(slm_elapsed / 1000.0)
                            )

                # Spawn background thread to queue up clipboard copy and notification
                threading.Thread(target=finalize_slm, daemon=True).start()

                _mark_capture("ok")
                return
            else:
                print("⚠️ [vLLM SLM On-Demand Polish] No changes made or guardrail triggered: Clipboard preserved.")
                _mark_capture("ok" if polished else "empty")
                return

        if not micro_batcher and (audio_frames is None or len(audio_frames) == 0):
            # Hide recording notification
            try:
                self.visual_notification.hide_notification()
            except Exception as e:
                logger.warning(f"Visual notification error: {e}")

            if rec_duration < 0.3:
                pass
            else:
                logger.info("No audio recorded")
                self.offer_device_change()
            _mark_capture("empty")
            return

        logger.info("Processing recording...")
        self.visual_notification.show_processing()

        history_audio = audio_frames if history_enabled else None
        history_record = {
            "started_at": start_time,
            "released_at": release_time,
            "model": getattr(t2, "MODEL_BACKEND", "cohere"),
            "language": getattr(t2, "LANGUAGE", "en"),
            "device": getattr(t2, "LAST_USED_DEVICE_NAME", None),
            "cleanup_mode": t2.get_cleanup_mode(),
            "formatter": t2.get_formatter(),
            "formatter_model": t2.get_formatter_model(),
            "formatter_style": t2.get_formatter_style(),
            "formatter_context": t2.get_formatter_context(),
            "number_mode": getattr(t2, "NUMBER_MODE", "auto"),
            "structure_mode": t2.get_structure_mode(),
            "punctuation_mode": getattr(t2, "PUNCTUATION_MODE", "full"),
            "capture_mode": "command" if command else "dictation",
            "raw_text": "", "text": "", "outcome": "error",
            "raw_text_stage": "chunk_cleaned_before_final_cleanup" if micro_batcher else "asr_output",
        } if history_enabled else None
        try:
            # Wait for the model on this background thread ONLY — never on the UI
            # or hotkey threads. If the load ultimately fails, report it clearly
            # and bail out instead of pasting a load-error string to the clipboard.
            if not self._model_ready_event.is_set():
                logger.info("⏳ Audio captured; waiting for the model to finish loading...")
                if not self._model_ready_event.wait(timeout=MODEL_READY_TIMEOUT_S):
                    # The watcher sets this event even when the load is merely
                    # slow, so an event that never arrives means the preload
                    # never reported back. That will not fix itself.
                    self.model_load_error = (
                        "the model never finished loading (restart the app to retry)"
                    )
            load_error = getattr(self, "model_load_error", None)
            if load_error:
                logger.error(f"Model load failed: {load_error}")
                if micro_batcher is not None:
                    micro_batcher.stop()
                try:
                    self.visual_notification.show_error(f"Model load failed: {load_error}")
                except Exception:
                    pass
                _mark_capture("error")
                return

            t0_proc = time.time()
            # Retrieve text from micro-batcher or fallback. The SLM pass remains
            # gated by config (enable_slm + cleanup_mode=full) and runs outside
            # the ASR inference lock once the final text is stitched.
            if micro_batcher:
                transcription = micro_batcher.finish_and_get_text(skip_slm=False).strip()
                if history_record is not None:
                    history_record["raw_text"] = getattr(micro_batcher, 'last_raw_text', "")
            else:
                result, transcribe_time = process_audio_stream(audio_frames)
                if history_record is not None:
                    history_record["raw_text"] = result
                from post_processor import clean_speech_transcription
                from micro_batcher import has_clear_speech
                transcription = clean_speech_transcription(
                    result.strip(), skip_slm=False,
                    clear_speech=has_clear_speech(audio_frames, t2.ACTUAL_RATE))
            proc_time = time.time() - t0_proc

            # Explicitly free the audio data memory after processing
            if getattr(self, 'audio_frames', None) is audio_frames:
                self.audio_frames = []
            del audio_frames

            if transcription:
                _mark_capture("ok")
                import t2
                effective_mode = getattr(t2, 'OUTPUT_MODE', 'clipboard')
                # If Ctrl was held during push-to-talk activation, override to clipboard only
                if copy_to_clipboard:
                    effective_mode = "clipboard"

                if effective_mode in ("type", "type_fast") and not command:
                    canon_preset = getattr(t2, 'get_canonical_preset_name', lambda x: x)(getattr(t2, 'PUNCTUATION_MODE', 'full'))
                    if getattr(t2, 'AUTO_TYPE_AUTO_PUNCTUATE', True) and canon_preset == 'full':
                        # Ensure terminal punctuation (period if missing) on transcription
                        trimmed = transcription.rstrip()
                        if trimmed and not trimmed.endswith(('.', '!', '?', ':', ';', '…')):
                            transcription = trimmed + '.'
                        else:
                            transcription = trimmed

                self.last_transcription = transcription
                if history_record is not None:
                    history_record.update(text=transcription, outcome="ok")
                self.last_finish_time = time.time()

                words = len(transcription.strip().split())
                time_saved = t2.calculate_time_saved(transcription, rec_duration + proc_time)
                self.session_words = getattr(self, 'session_words', 0) + words
                self.session_time_saved_sec = getattr(self, 'session_time_saved_sec', 0.0) + time_saved
                self.session_transcriptions = getattr(self, 'session_transcriptions', 0) + 1

                # Fold this dictation into the persistent all-time totals.
                self._refresh_lifetime_stats(words=words, time_saved_sec=time_saved)

                if command:
                    # Voice-command capture: publish the transcript for the
                    # control API only. Never type into the focused window,
                    # touch the clipboard, or show the normal completion card.
                    try:
                        self.visual_notification.hide_notification()
                    except Exception as e:
                        logger.warning(f"Visual notification error: {e}")
                    logger.info(
                        "Command transcript ready (non-injecting, %d chars)",
                        len(transcription),
                    )
                    return

                typed = False
                if effective_mode in ("type", "type_fast"):
                    try:
                        logger.debug("Waiting for modifier release before typing...")
                        is_fast = (effective_mode == "type_fast")
                        timeout = MODIFIER_RELEASE_TIMEOUT_SEC
                        start_wait = time.time()
                        had_modifiers = bool(self.hotkey_system and self.hotkey_system.are_modifiers_pressed())
                        while self.hotkey_system and self.hotkey_system.are_modifiers_pressed() and (time.time() - start_wait < timeout):
                            time.sleep(0.01 if is_fast else 0.02)

                        if had_modifiers and self.hotkey_system.are_modifiers_pressed():
                            # Typing now would arrive as shortcuts (Alt+letter,
                            # Ctrl+letter). The clipboard copy below still happens.
                            raise Exception("a modifier key is still held; not typing")
                        if had_modifiers:
                            time.sleep(0.01 if is_fast else 0.05)

                        add_space = getattr(t2, 'AUTO_TYPE_TRAILING_SPACE', True)
                        # Safety: Typing into focused windows must never send Enter / newlines
                        # (which could execute shell commands or send partial chat messages).
                        safe_text = re.sub(r'[\r\n]+', ' ', transcription).strip()
                        text_to_type = (safe_text + ' ') if add_space else safe_text
                        if self.hotkey_system and self.hotkey_system.type_text(text_to_type, fast=is_fast):
                            typed = True
                            logger.info("Typed (%s, %d chars)", 'fast' if is_fast else 'slow', len(text_to_type))
                            logger.debug("Typed text: %s", text_to_type)
                        else:
                            raise Exception("uinput typing failed or not available")
                    except Exception as e:
                        logger.error(f"Error typing transcription: {e}")
                        logger.warning("Typing failed, but it's available in your clipboard")

                # Hide processing notification immediately so it doesn't linger while queued
                try:
                    self.visual_notification.hide_notification()
                except Exception as e:
                    logger.warning(f"Visual notification error: {e}")

                def finalize_transcription():
                    with self._clipboard_lock:
                        # This blocking call queues up the copy until GNOME shell releases focus
                        copy_success = copy_to_clipboard_crossplatform(transcription, self.clipboard_sink)

                    if copy_success:
                        logger.info("Copied transcription to clipboard (%d chars)", len(transcription))
                        logger.debug("Copied text: %s", transcription)
                    else:
                        logger.error("Failed to copy transcription to clipboard")

                    # The card is shown either way: a failed copy must not hide
                    # the words.
                    try:
                        post_release_latency = time.time() - release_time
                        self.visual_notification.show_completed(
                            sub_text=transcription,
                            copy_success=copy_success,
                            typed_success=typed,
                            elapsed_sec=post_release_latency,
                            rec_duration=audio_rec_duration,
                            proc_time=proc_time,
                            time_saved=time_saved,
                            session_time_saved=self.session_time_saved_sec,
                            lifetime_time_saved=self.lifetime_time_saved_sec,
                        )
                    except Exception as e:
                        logger.warning(f"Visual notification error: {e}")

                    if copy_success:
                        # Play the platform completion earcon.
                        try:
                            if not getattr(t2, 'IS_MUTED', False):
                                self.audio_cues.play_cue("complete")
                        except Exception:
                            pass

                # Spawn background thread to wait for clipboard access
                threading.Thread(target=finalize_transcription, daemon=True).start()

            else:
                _mark_capture("empty")
                if history_record is not None:
                    history_record["outcome"] = "empty"
                # Hide processing notification
                try:
                    self.visual_notification.hide_notification()
                except Exception as e:
                    logger.warning(f"Visual notification error: {e}")

                logger.info("No speech detected")

                # Offer to change audio device
                self.offer_device_change()

        except Exception as e:
            _mark_capture("error")
            # Hide processing notification on error
            try:
                self.visual_notification.hide_notification()
            except Exception as e2:
                logger.warning(f"Visual notification error: {e2}")

            logger.error(f"Transcription error: {e}")

            if isinstance(e, TranscriptionIncompleteError):
                if history_record is not None:
                    history_record['error'] = str(e)
                try:
                    self.visual_notification.show_error(str(e))
                except Exception:
                    logger.warning("Could not display transcription failure")
            else:
                try:
                    self.visual_notification.show_error(f"Transcription failed: {e}")
                except Exception:
                    logger.warning("Could not display transcription failure")
        finally:
            if history_enabled and t2.get_dictation_history() == "on":
                if micro_batcher is not None:
                    chunks = getattr(micro_batcher, 'asr_chunks', [])
                    failed = getattr(micro_batcher, 'failed_chunks', [])
                    history_record['asr_chunks'] = list(chunks) if isinstance(chunks, list) else []
                    history_record['failed_chunks'] = list(failed) if isinstance(failed, list) else []
                writer = getattr(self, "history_writer", None)
                if writer is not None:
                    writer.submit(history_audio, history_record)

    def offer_device_change(self):
        """Show non-blocking notice for audio device change/retry"""
        if hasattr(self, 'tui') and self.tui:
            self.tui.print_warning("No Speech Detected", "No audio detected in recording. Press [s] for Settings to pick another input device, or [Space] to try again.")
            if not getattr(self, "recording", False):
                self.tui.update_state("READY")
        else:
            logger.info("Ready for next recording")

    # ------------------------------------------------------------------
    # Control API (see src/control.py)
    # ------------------------------------------------------------------
    def _control_status(self, verb: str = "status", **extra) -> dict:
        """Snapshot returned by control-API ``status``-style replies."""
        mouse_devices = getattr(getattr(self, "hotkey_system", None), "middle_click_latch_devices", [])
        if not isinstance(mouse_devices, list):
            mouse_devices = []
        return {
            "ok": True,
            "cmd": verb,
            "state": getattr(self.tui, "state", "UNKNOWN"),
            "recording": bool(getattr(self, "recording", False)),
            "device": get_active_device_name(include_model=False),
            "model": getattr(t2, "MODEL_BACKEND", "cohere"),
            "muted": bool(getattr(t2, "IS_MUTED", False)),
            "output_mode": getattr(t2, "OUTPUT_MODE", "clipboard"),
            "command_mode": bool(getattr(self, "command_mode", False)),
            "dictation_history": t2.get_dictation_history(),
            "final_pass": t2.get_final_pass(),
            "live_preview": t2.get_live_preview(),
            "visualizer": t2.get_visualizer(),
            "vocabulary": t2.get_vocabulary(),
            "history_error": getattr(getattr(self, "history_writer", None), "last_error", None),
            "number_mode": getattr(t2, "NUMBER_MODE", "auto"),
            "punctuation_mode": getattr(t2, "PUNCTUATION_MODE", "full"),
            "structure_mode": getattr(t2, "get_effective_structure_mode", lambda: "off")(),
            "structure_setting": getattr(t2, "get_structure_mode", lambda: "off")(),
            "cleanup_mode": getattr(t2, "get_cleanup_mode", lambda: "artifacts")(),
            # Configured vs effective, like the structure pair above: with
            # cleanup off the formatter cannot run, and `status` should say so
            # rather than report "on" for something that is inert.
            "formatter": getattr(t2, "get_effective_formatter", lambda: "off")(),
            "formatter_setting": getattr(t2, "get_formatter", lambda: "off")(),
            # The stored value stays the machine id; the reply names the model
            # the way its licence requires ("S1-mini" by "Superwhisper").
            "formatter_model": getattr(
                t2, "formatter_model_display_name",
                lambda: t2.get_formatter_model(),
            )(),
            "formatter_style": getattr(t2, "get_formatter_style", lambda: "semi-formal")(),
            "formatter_context": getattr(t2, "get_formatter_context", lambda: "general")(),
            "ui_theme": getattr(t2, "UI_THEME", "auto"),
            "middle_click": bool(getattr(t2, "MIDDLE_CLICK_ENABLED", False)),
            "middle_click_latch": bool(t2.MIDDLE_CLICK_LATCH_ENABLED),
            "middle_click_latch_ready": bool(
                t2.MIDDLE_CLICK_LATCH_ENABLED and mouse_devices),
            "middle_click_latch_devices": mouse_devices,
            "last_transcription": getattr(self, "last_transcription", ""),
            "last_capture_seq": int(getattr(self, "last_capture_seq", 0)),
            "last_capture_outcome": getattr(self, "last_capture_outcome", None),
            "session_words": getattr(self, "session_words", 0),
            "session_time_saved_sec": getattr(self, "session_time_saved_sec", 0.0),
            "lifetime_words": getattr(self, "lifetime_words", 0),
            "lifetime_time_saved_sec": getattr(self, "lifetime_time_saved_sec", 0.0),
            "lifetime_time_saved": t2.format_duration(getattr(self, "lifetime_time_saved_sec", 0.0)),
            "lifetime_transcriptions": getattr(self, "lifetime_transcriptions", 0),
            "lifetime_sessions": getattr(self, "lifetime_sessions", 0),
            "typing_wpm": getattr(t2, "TYPING_WPM", 40),
            **self._meeting_fields(),
            **extra,
        }

    def _meeting_fields(self) -> dict:
        """Meeting-mode keys for every status reply.

        ``meeting`` (effective) and ``meeting_setting`` (configured) are the same
        value today - there is no downgrade path yet - but they are reported as a
        pair so that a future gate (for example diarization being off in D6)
        cannot quietly turn one into the other.
        """
        configured = getattr(t2, "get_meeting", lambda: "off")()
        diarization = getattr(t2, "get_diarization", lambda: "off")()
        session = self._meeting_session()
        status = session.status() if session is not None else None
        pipeline = getattr(self, "meeting_pipeline", None)
        transcript = pipeline.last_transcript if pipeline is not None else None
        return {
            "meeting": configured,
            "meeting_setting": configured,
            # Diarization is a meeting-mode enhancement. ``diarization`` (effective)
            # and ``diarization_setting`` (configured) are the same value today -
            # there is no downgrade path - but reported as a pair so a future gate
            # cannot quietly turn one into the other, like the formatter pair.
            "diarization": diarization,
            "diarization_setting": diarization,
            "diarization_speakers": getattr(
                t2, "get_diarization_speakers", lambda: "auto"
            )(),
            "diarization_model": getattr(
                t2, "get_diarization_model", lambda: "diarization"
            )(),
            "diarization_ready": self._diarization_ready(),
            "meeting_output_dir": getattr(
                t2, "get_meeting_output_dir", lambda: "meetings"
            )(),
            "meeting_output_format": getattr(
                t2, "get_meeting_output_format", lambda: "text"
            )(),
            # The live speakers map (transcript metadata, edited on the meeting
            # screen). An ordered list; index i names speaker i.
            "speakers": self.get_speaker_names(),
            "meeting_state": status.state if status is not None else "idle",
            "meeting_stage": getattr(status, "stage", "idle") if status is not None else "idle",
            "meeting_elapsed_s": status.elapsed_s if status is not None else 0.0,
            "meeting_progress": status.progress_pct if status is not None else 0,
            "meeting_spill_minutes": getattr(
                t2, "get_meeting_spill_minutes", lambda: 10
            )(),
            # The finished document, kept in memory so a caller can read it back
            # over the control API without touching the filesystem.
            "meeting_transcript": getattr(transcript, "text", "") if transcript else "",
            # The live view while a capture runs (empty once it stops). Separate
            # from ``meeting_transcript``, which is the finished, diarized,
            # written artifact: this one is provisional and unfiltered.
            "meeting_live_transcript": getattr(self, "meeting_live_text", ""),
            "meeting_transcript_path": getattr(transcript, "path", None) if transcript else None,
            "meeting_speakers": getattr(transcript, "speaker_count", 0) if transcript else 0,
            "meeting_warning": getattr(self, "meeting_warning", None),
        }

    def _refresh_lifetime_stats(self, words=0, time_saved_sec=0.0, record_session=False):
        """Sync the in-memory lifetime counters with the persisted stats file.

        Called once at startup (``record_session=True``) and after every
        successful dictation. Either way the stats file is created if it does
        not exist yet, so a first launch always leaves one behind.

        Failures are swallowed by :mod:`stats`; the in-memory values then keep
        their previous value so the UI never breaks over a stat.
        """
        try:
            if record_session:
                record = stats.record_session_start()
            elif words or time_saved_sec:
                record = stats.record_transcription(words, time_saved_sec)
            else:
                record = stats.ensure()
        except Exception as e:  # never let bookkeeping break dictation
            logger.warning(f"Could not update lifetime stats: {e}")
            return

        self.lifetime_words = int(record.get("words", 0))
        self.lifetime_time_saved_sec = float(record.get("time_saved_sec", 0.0))
        self.lifetime_transcriptions = int(record.get("transcriptions", 0))
        self.lifetime_sessions = int(record.get("sessions", 0))

    @staticmethod
    def _control_on_off(value):
        """Parse on/off/true/false into True/False, or None meaning "toggle"."""
        if value is None:
            return None
        text = str(value).strip().lower()
        if text in ("on", "true", "1", "yes", "enable", "enabled"):
            return True
        if text in ("off", "false", "0", "no", "disable", "disabled"):
            return False
        if text in ("toggle", "flip", ""):
            return None
        raise ValueError(f"expected on/off, got {value!r}")

    def _control_settle(self, timeout: float = 1.0) -> None:
        """Wait briefly for the UI state to agree with ``self.recording``.

        ``stop_recording`` returns as soon as transcription is *scheduled*, so
        without this a ``stop`` reply would still claim ``RECORDING``. Returns
        as soon as the two agree, so the common case costs nothing.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if bool(self.recording) == (getattr(self.tui, "state", None) == "RECORDING"):
                return
            time.sleep(0.02)

    def _control_hotkey(self, verb, value):
        """List/add/remove/reset the push-to-talk binds (control-API verb).

        One verb carrying a small command keeps the catalogue flat: the value is
        ``list`` (the default), ``add <chord>``, ``remove <chord>`` or
        ``reset``. Every reply carries the resulting bind list, so a caller
        never has to follow up to discover what happened.
        """
        import t2
        from voice_transcriber import keybinds

        current = keybinds.parse_binds(t2.HOTKEY_BINDS)
        action, _, argument = (value or "list").partition(" ")
        action = action.strip().lower()
        argument = argument.strip()

        if action in ("", "list", "ls", "show"):
            pass
        elif action in ("keys", "keynames", "names", "vocabulary"):
            # The names a user may type, straight from the one declaration table
            # (keybinds.KEYS) the backends resolve through -- so what a UI shows
            # cannot drift from what the matcher accepts.
            return self._control_status(
                verb,
                hotkeys=[bind.chord for bind in current],
                keys=keybinds.catalogue(),
            )
        elif action == "add":
            if not argument:
                raise ValueError("hotkey add needs a chord, e.g. 'hotkey add ctrl+shift'")
            keys = keybinds.parse_chord(argument)
            if any(bind.keys == keys for bind in current):
                raise ValueError(f"{keybinds.format_chord(keys)} is already bound")
            current = current + [keybinds.Bind(keys, keybinds.DEFAULT_ACTION)]
        elif action in ("remove", "rm", "delete", "del", "unbind"):
            if not argument:
                raise ValueError("hotkey remove needs a chord, e.g. 'hotkey remove f13'")
            keys = keybinds.parse_chord(argument)
            remaining = [bind for bind in current if bind.keys != keys]
            if len(remaining) == len(current):
                raise ValueError(
                    f"{keybinds.format_chord(keys)} is not bound; "
                    f"bound: {keybinds.describe_binds(current)}"
                )
            if not remaining:
                # Push-to-talk has to stay reachable from the keyboard, so the
                # last bind can be changed but never removed to nothing.
                raise ValueError("at least one bind is required; add another first")
            current = remaining
        elif action in ("reset", "default", "defaults"):
            current = list(keybinds.DEFAULT_BINDS)
        else:
            raise ValueError(
                f"unknown hotkey action {action!r}; "
                "use list, add <chord>, remove <chord> or reset"
            )

        if action not in ("", "list", "ls", "show"):
            t2.set_hotkey_binds(current)
            # ``t2`` propagates through the ``hotkeys`` shim, which reaches this
            # manager because ``init_hotkeys`` registers it. The direct push is
            # kept deliberately: it also covers a manager swapped in without
            # going through ``init_hotkeys`` (and is idempotent), so a rebind can
            # never be silently dropped.
            if self.hotkey_system and hasattr(self.hotkey_system, "set_binds"):
                self.hotkey_system.set_binds(t2.HOTKEY_BINDS)
            t2.save_audio_config()
            self._sync_tui_state()
            current = keybinds.parse_binds(t2.HOTKEY_BINDS)
        return self._control_status(verb, hotkeys=[bind.chord for bind in current])

    def _control_meeting_start(self):
        """The scriptable form of the settings modal's Meeting Capture action."""
        import t2
        if t2.get_meeting() != "on":
            raise ValueError("meeting mode is off; enable it with 'meeting on'")
        session = self._meeting_session()
        if session is None:
            raise ValueError("meeting capture is unavailable")
        if getattr(self, "recording", False):
            raise ValueError("a dictation recording is active")
        try:
            session.start(
                spill_minutes=t2.get_meeting_spill_minutes(),
                device=getattr(t2, "INPUT_DEVICE_INDEX", None),
            )
        except meeting.MeetingStateError as exc:
            raise ValueError(str(exc)) from None
        self._warn_if_diarization_unavailable()
        self._hide_download_notification()
        # Same wiring as the settings-modal toggle: the live meeting screen
        # should show the provisional transcript for a control-started capture
        # too. This is display-only and never fails the capture.
        self._start_meeting_live_batcher()
        self.tui.update_state("MEETING", "00:00 · 0%", phase="recording")

    def _control_meeting_stop(self):
        session = self._meeting_session()
        if session is None:
            raise ValueError("meeting capture is unavailable")
        try:
            session.stop()
        except meeting.MeetingStateError as exc:
            raise ValueError(str(exc)) from None
        self._stop_meeting_live_batcher()

    def _control_formatter_download(self) -> bool:
        """Explicit consent to fetch the optional formatter backend and weights.

        The first-use path reports the size and stops under a TUI, because there
        is no safe way to prompt on stdin from a background thread. This is the
        deliberate way to proceed; the fetch runs on a daemon thread and its
        progress goes through the same status handler as every other download.
        The pinned ``llama-server`` build is fetched first when missing, then the
        weights (``llama_server.request_model`` chains them).

        Returns whether an install was started (False when everything is already
        present).
        """
        try:
            from voice_transcriber.formatters import llama_server
        except Exception:
            return False
        return bool(llama_server.request_model(
            t2.get_formatter_model(), consented=True))

    def _control_diarization_download(self):
        """Explicit consent to fetch the ~40 MB speaker-diarization graphs.

        Non-blocking, like ``formatter-download``. A ``VT_DIARIZATION_MODELS``
        override is respected instead of downloading somewhere the backend will
        not read. Returns ``(started, reason)``; ``reason`` is a user-facing
        explanation when nothing was started.
        """
        try:
            from voice_transcriber import diarize, model_download
        except Exception as exc:
            return False, f"The diarization runtime could not be imported: {exc}"
        if diarize.available():
            return False, "The speaker model is already installed."
        override = os.environ.get("VT_DIARIZATION_MODELS", "").strip()
        if override:
            reason = (
                f"VT_DIARIZATION_MODELS is set to {override!r}; place the graphs "
                "there instead of using the in-app download."
            )
            tui = getattr(self, "tui", None)
            if tui is not None:
                try:
                    tui.print_warning("Speaker Labels", reason)
                except Exception:
                    logger.debug("could not show diarization override notice", exc_info=True)
            return False, reason
        try:
            started = bool(model_download.ensure_model_async(
                "diarization",
                consented=True,
                on_done=self._on_diarization_download_done,
            ))
        except Exception as exc:
            logger.warning("could not start diarization download: %s", exc)
            return False, f"Could not start the speaker-model download: {exc}"
        if started:
            tui = getattr(self, "tui", None)
            if tui is not None:
                try:
                    tui.print_event(
                        "🗣️ Speaker Labels",
                        "Downloading the speaker diarization model (~40 MB)…",
                        level="info",
                    )
                except Exception:
                    logger.debug("could not show diarization download notice", exc_info=True)
            return True, None
        return False, (
            "Could not start the speaker-model download; check the log for details."
        )

    def handle_control(self, cmd, request):
        """Dispatch one control-API request.

        The programmatic equivalent of the terminal UI, so external programs --
        and tests -- can drive a real running engine. Transport and the verb
        list live in :mod:`control`.
        """
        verb = control.normalize_verb(cmd)

        raw_value = request.get("value")
        # `timeout_seconds` is what the verb catalogue names for `wait`, so a
        # caller following `help --json` must not silently get the 30 s default.
        for key in ("name", "mode", "timeout_seconds"):
            if raw_value is None:
                raw_value = request.get(key)
        value = None if raw_value is None else str(raw_value).strip()

        def need_value():
            if not value:
                raise ValueError(f"{verb} needs a value")

        if verb == "help":
            return {"ok": True, "cmd": verb, "verbs": dict(control.VERBS)}

        if verb in ("doctor", "check"):
            import doctor

            return doctor.run_doctor(json_format=True)

        if verb == "ping":
            if request.get("notify") and hasattr(self, "visual_notification") and self.visual_notification:
                try:
                    self.visual_notification.show_warning(
                        "Voice Transcriber",
                        "Already active! Hold Alt+Shift to speak, or check the System Tray.",
                    )
                except Exception:
                    pass
            return {"ok": True, "cmd": verb, "pid": os.getpid()}

        if verb in ("status", "state"):
            return self._control_status(verb)

        if verb == "wait":
            # Block until the engine stops being busy, so callers never have to
            # poll. Note this also covers the initial model load, which reports
            # as PROCESSING while the weights are read in.
            try:
                timeout = float(value) if value else 30.0
            except ValueError:
                raise ValueError(f"wait expects seconds, got {value!r}") from None
            deadline = time.monotonic() + max(0.0, timeout)
            while time.monotonic() < deadline:
                if getattr(self.tui, "state", None) != "PROCESSING":
                    break
                time.sleep(0.05)
            return self._control_status(verb, timed_out=time.monotonic() >= deadline)

        # -- recording -----------------------------------------------------
        if verb in ("start", "start-recording"):
            self.start_recording()
            self._control_settle()
            return self._control_status(verb)

        if verb in ("stop", "stop-recording"):
            self.stop_recording(copy_to_clipboard=bool(request.get("copy", True)))
            self._control_settle()
            return self._control_status(verb)

        if verb in ("toggle", "toggle-recording"):
            self._on_tui_toggle_record()
            self._control_settle()
            return self._control_status(verb)

        # -- modal pickers (the settings modal is the config hub) ----------
        if verb in ("settings", "open-settings"):
            self.open_settings_picker()
            return self._control_status(verb)

        if verb in ("mic", "open-mic", "microphone"):
            self.open_mic_picker()
            return self._control_status(verb)

        # -- microphone ----------------------------------------------------
        if verb in ("mics", "list-mics", "devices"):
            return {
                "ok": True,
                "cmd": verb,
                "devices": [d.get("name") for d in t2.get_input_devices() if d.get("name")],
            }

        if verb in ("rescan-mics", "rescan-microphones"):
            summary = self._on_tui_rescan_mics()
            return {
                "ok": bool(summary.get("ok")),
                "cmd": verb,
                "devices": summary.get("devices", []),
                "device": summary.get("device"),
                "missing": summary.get("missing", []),
                "message": summary.get("message", ""),
            }

        if verb in ("set-mic", "set-microphone"):
            need_value()
            wanted = value.lower()
            for dev in t2.get_input_devices():
                name = str(dev.get("name", ""))
                if wanted in name.lower():
                    t2.PRIMARY_DEVICE_NAME = name
                    t2.INPUT_DEVICE_INDEX = dev.get("index")
                    t2.set_default_input_device(dev.get("index"))
                    t2.save_audio_config()
                    self._sync_tui_state()
                    return self._control_status(verb, device=name)
            raise ValueError(f"no input device matching {value!r}")

        # -- appearance / formatting ---------------------------------------
        if verb == "theme":
            if value:
                self._on_tui_set_theme(value)
                return self._control_status(verb, theme=value)
            self.open_theme_picker()
            return self._control_status(verb)

        if verb in ("output", "output-mode"):
            need_value()
            mode = t2.set_output_mode(value)
            t2.save_audio_config()
            self._sync_tui_state()
            return self._control_status(verb, output_mode=mode)

        if verb in ("command-mode", "command_mode"):
            state = self._control_on_off(value)
            current = bool(getattr(self, "command_mode", False))
            self.command_mode = (not current) if state is None else state
            logger.info("Command mode %s", "ON" if self.command_mode else "OFF")
            try:
                self.tui.print_event(
                    "🎙️ Voice command mode",
                    "ON — transcripts are not typed or copied"
                    if self.command_mode
                    else "OFF — normal dictation output restored",
                    level="info",
                )
            except Exception:
                pass
            return self._control_status(verb, command_mode=self.command_mode)

        if verb in ("numbers", "number-digits"):
            need_value()
            t2.set_number_digits(value)
            t2.save_audio_config()
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("punctuation", "preset", "punctuation-mode"):
            need_value()
            t2.set_punctuation_mode(value)
            t2.save_audio_config()
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("structure", "structure-mode"):
            need_value()
            t2.set_structure_mode(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("cleanup", "cleanup-mode"):
            need_value()
            t2.set_cleanup_mode(value)
            self._sync_tui_state()
            return self._control_status(verb)

        # -- meeting mode: setting + lifecycle -----------------------------
        if verb in ("meeting", "meeting-mode"):
            state = self._control_on_off(value)
            current = t2.get_meeting() == "on"
            t2.set_meeting((not current) if state is None else state)
            self._sync_tui_state()
            return self._control_status(verb, meeting=t2.get_meeting())

        if verb in ("meeting-spill", "meeting_spill"):
            if value:
                try:
                    minutes = int(value)
                except ValueError:
                    raise ValueError(
                        f"meeting-spill expects minutes, got {value!r}"
                    ) from None
                t2.set_meeting_spill_minutes(minutes)
            else:
                t2.cycle_meeting_spill_minutes()
            self._sync_tui_state()
            return self._control_status(
                verb, meeting_spill_minutes=t2.get_meeting_spill_minutes()
            )

        if verb in ("meeting-start", "meeting_start"):
            self._control_meeting_start()
            return self._control_status(verb)

        if verb in ("meeting-stop", "meeting_stop"):
            self._control_meeting_stop()
            return self._control_status(verb)

        # -- diarization: speaker labels for meeting transcripts ------------
        if verb in ("diarization", "diarization-mode"):
            state = self._control_on_off(value)
            current = t2.get_diarization() == "on"
            t2.set_diarization((not current) if state is None else state)
            self._sync_tui_state()
            return self._control_status(verb, diarization=t2.get_diarization())

        if verb in ("diarization-speakers", "diarization_speakers"):
            if value:
                t2.set_diarization_speakers(value)
            else:
                t2.cycle_diarization_speakers()
            self._sync_tui_state()
            return self._control_status(
                verb, diarization_speakers=t2.get_diarization_speakers()
            )

        if verb in ("diarization-model", "diarization_model"):
            need_value()
            t2.set_diarization_model(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("diarization-download", "diarization_download"):
            started, reason = self._control_diarization_download()
            return self._control_status(
                verb,
                diarization_download=started,
                diarization_download_reason=reason,
            )

        # -- meeting artifact: output location, form, and the speakers map --
        if verb in ("meeting-output", "meeting-output-dir", "meeting_output_dir"):
            if value is not None and str(value).strip():
                t2.set_meeting_output_dir(value)
                self._sync_tui_state()
            return self._control_status(
                verb, meeting_output_dir=t2.get_meeting_output_dir()
            )

        if verb in ("meeting-format", "meeting-output-format", "meeting_format"):
            if value is not None and str(value).strip():
                t2.set_meeting_output_format(value)
            else:
                t2.cycle_meeting_output_format()
            self._sync_tui_state()
            return self._control_status(
                verb, meeting_output_format=t2.get_meeting_output_format()
            )

        if verb in ("speakers", "speaker-names", "speaker-map"):
            # The speakers map is transcript metadata, not app config: setting it
            # does not touch the config file.
            if value is not None:
                self.set_speaker_names(value)
            return self._control_status(verb, speakers=self.get_speaker_names())

        if verb == "history":
            need_value()
            t2.set_dictation_history(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb == "live-preview":
            need_value()
            t2.set_live_preview(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb == "visualizer":
            need_value()
            t2.set_visualizer(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb == "vocabulary":
            need_value()
            t2.set_vocabulary(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb == "final-pass":
            need_value()
            t2.set_final_pass(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("formatter", "formatter-mode"):
            need_value()
            t2.set_formatter(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("formatter-model", "formatter_model"):
            need_value()
            t2.set_formatter_model(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("formatter-style", "formatter_style"):
            need_value()
            t2.set_formatter_style(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("formatter-context", "formatter_context"):
            need_value()
            t2.set_formatter_context(value)
            self._sync_tui_state()
            return self._control_status(verb)

        if verb in ("formatter-download", "formatter_download"):
            # An action, not a setting: explicit consent to fetch the optional
            # weights, which the first-use path deliberately will not do under a
            # TUI because it cannot ask.
            return self._control_status(
                verb, formatter_download=self._control_formatter_download())

        if verb == "trailing-space":
            state = self._control_on_off(value)
            toggle = t2.get_auto_type_trailing_space()
            t2.set_auto_type_trailing_space(toggle if state is None else state)
            self._sync_tui_state()
            return self._control_status(verb, trailing_space=t2.get_auto_type_trailing_space())

        if verb == "auto-punctuate":
            state = self._control_on_off(value)
            toggle = t2.get_auto_type_auto_punctuate()
            t2.set_auto_type_auto_punctuate(toggle if state is None else state)
            self._sync_tui_state()
            return self._control_status(verb, auto_punctuate=t2.get_auto_type_auto_punctuate())

        if verb == "serial":
            state = self._control_on_off(value)
            t2.set_serial_collapse(
                (not t2.SERIAL_COLLAPSE) if state is None else state
            )
            t2.save_audio_config()
            self._sync_tui_state()
            return self._control_status(verb, serial_collapse=t2.SERIAL_COLLAPSE)

        if verb == "spell":
            state = self._control_on_off(value)
            t2.set_spell_command(
                (not t2.SPELL_COMMAND) if state is None else state
            )
            t2.save_audio_config()
            self._sync_tui_state()
            return self._control_status(verb, spell_command=t2.SPELL_COMMAND)

        if verb in ("wpm", "typing-wpm", "set-wpm"):
            if value:
                try:
                    val = int(value)
                    if val <= 0:
                        raise ValueError
                except ValueError:
                    raise ValueError(f"WPM must be a positive integer, got {value!r}") from None
                t2.set_typing_wpm(val)
                self._sync_tui_state()
                return self._control_status(verb, typing_wpm=t2.TYPING_WPM)
            else:
                new_wpm = t2.cycle_typing_wpm()
                self._sync_tui_state()
                return self._control_status(verb, typing_wpm=new_wpm)

        if verb == "hotkey":
            return self._control_hotkey(verb, value)

        # -- toggles -------------------------------------------------------
        if verb == "middle-click-latch":
            state = self._control_on_off(value)
            t2.set_middle_click_latch(
                not t2.MIDDLE_CLICK_LATCH_ENABLED if state is None else state)
            t2.save_audio_config()
            self._sync_tui_state()
            return self._control_status(verb)

        if verb == "middle-click":
            state = self._control_on_off(value)
            t2.set_middle_click_enabled(
                (not t2.MIDDLE_CLICK_ENABLED) if state is None else state
            )
            t2.save_audio_config()
            if self.hotkey_system and hasattr(self.hotkey_system, "set_middle_click_enabled"):
                self.hotkey_system.set_middle_click_enabled(t2.MIDDLE_CLICK_ENABLED)
            self._sync_tui_state()
            return self._control_status(verb, middle_click=bool(t2.MIDDLE_CLICK_ENABLED))

        if verb == "mute":
            state = self._control_on_off(value)
            t2.IS_MUTED = (not t2.IS_MUTED) if state is None else state
            t2.save_audio_config()
            self._sync_tui_state()
            return self._control_status(verb)

        # -- lifecycle -----------------------------------------------------
        if verb in ("reset-defaults", "reset"):
            self._on_tui_reset_defaults()
            return self._control_status(verb)

        if verb == "reset-terminal":
            self._on_tui_reset_terminal()
            return self._control_status(verb)

        if verb == "quit":
            # Let this reply reach the client before tearing the process down;
            # the request is being served on a worker thread.
            threading.Timer(0.25, self._on_tui_quit).start()
            return {"ok": True, "cmd": verb, "message": "shutting down"}

        raise ValueError(f"unknown control verb {verb!r} (try 'help')")

    def run(self):
        """Run the voice transcriber with Live TUI"""
        no_hotkeys = not self.hotkey_system or not self.hotkey_system.devices
        # On Linux this is nearly always the missing 'input' group, and the
        # terminal and control API still record, so start without hotkeys.
        degraded = no_hotkeys and hal.detect_platform() == hal.LINUX
        if no_hotkeys and not degraded:
            if hasattr(self, 'tui') and self.tui:
                self.tui.print_error("Hotkey System Error", "No global hotkey system available.\nMake sure you're running as root or in the input group.\nRun: sudo usermod -aG input $USER")
            return False

        # Start TUI live dashboard & input listener
        if hasattr(self, 'tui') and self.tui:
            self.tui.start()
            if degraded:
                self.tui.print_warning(
                    "Global hotkeys are off",
                    "Press Space here to record. For hotkeys run: "
                    "sudo usermod -aG input $USER, then log out and back in.")

        # Enter the hotkey loop IMMEDIATELY, without waiting for the model (the
        # model-load watcher was already started in __init__). A slow or stalled
        # load must never freeze the app; recordings made meanwhile wait for the
        # model in background threads.
        # Warm the input stream so the first push-to-talk press captures
        # instantly instead of paying the PortAudio device-open cost then.
        try:
            threading.Thread(target=t2.prewarm_input_stream, daemon=True).start()
        except Exception:
            pass

        self.running = True

        try:
            # Run the hotkey monitoring system
            if self.hotkey_system is None:
                while self.running:
                    time.sleep(0.5)
                return True
            hotkey_result = self.hotkey_system.run()
            return hotkey_result
        except KeyboardInterrupt:
            return True
        except Exception as e:
            if hasattr(self, 'tui') and self.tui:
                self.tui.print_error("Runtime Error", str(e))
            return False
        finally:
            self.cleanup()
            self.running = False
            if self.hotkey_system:
                self.hotkey_system.stop()

def check_permissions():
    """Report input device access. Lacking the group only costs global hotkeys."""
    # Only native Linux needs the input group: Windows and macOS inject input a
    # different way. Ask the HAL, which is the only place that decides a platform.
    if hal.detect_platform() != hal.LINUX:
        return True

    import grp
    import pwd

    # Check if running as root
    if os.geteuid() == 0:
        logger.debug("Running as root - full input device access available")
        return True

    # Check if user is in input group
    try:
        current_user = pwd.getpwuid(os.getuid()).pw_name

        # Get current groups using os.getgroups() which reflects actual active groups
        current_gids = os.getgroups()

        # Get input group info
        input_group = grp.getgrnam('input')

        # Check if user is in input group (by GID)
        if input_group.gr_gid in current_gids:
            logger.debug("User is in input group - input device access available")
            return True
        else:
            # Get group names for display
            group_names = []
            for gid in current_gids:
                try:
                    group_names.append(grp.getgrgid(gid).gr_name)
                except Exception:
                    group_names.append(str(gid))

            logger.warning(f"User {current_user} is NOT in the 'input' group; global hotkeys will not work.")
            logger.warning(f"Current groups: {', '.join(group_names)}")
            logger.warning(f"Run: sudo usermod -aG input {current_user}")
            logger.warning("Then LOG OUT and LOG BACK IN for changes to take effect.")
            return True
    except Exception as e:
        logger.warning(f"Error checking permissions: {e}")
        return True


def cli():
    """Main CLI entry point for Voice Transcriber."""
    # Never let a stream that cannot encode our glyphs (legacy Windows codepage,
    # LANG=C behind a pipe, PYTHONIOENCODING=ascii) break any output path.
    console_text.harden_standard_streams()

    if LOG_FILE:
        logger.info("Log file: %s", LOG_FILE)

    # `python src/main.py <verb>` drives an already-running instance instead of
    # launching a second one. `--help`/`--version` are local CLI flags answered
    # by the same parser; other leading-`-` arguments are left for the app
    # launch path, so bare and flagged launches keep behaving as before.
    _argv = sys.argv[1:]
    if control.wants_cli(_argv):
        try:
            _control_exit = control.run_cli(_argv)
        except SystemExit as exc:
            # argparse exits for `--help`/`--version`; normalise so the entry
            # point returns the same status whether imported or run directly.
            sys.exit(exc.code if isinstance(exc.code, int) else 0)
        if _control_exit is not None:
            sys.exit(_control_exit)

    _mutex_handle = None
    _instance_lock = False
    if hal.detect_platform() == hal.WINDOWS:
        try:
            from voice_transcriber.platform.windows.single_instance import (
                acquire_single_instance_mutex,
            )
            is_primary, _mutex_handle = acquire_single_instance_mutex()
            if not is_primary:
                logger.info("Another instance of Voice Transcriber is already active.")
                try:
                    control.send_command("ping", notify=True)
                except Exception:
                    pass
                sys.exit(0)
        except Exception as e:
            logger.debug("Single-instance check bypassed: %s", e)
    elif not control.acquire_instance_lock():
        try:
            existing = control.send_command("ping")
            pid = existing.get("pid") if existing.get("ok") else None
        except Exception:
            pid = None
        detail = f" (pid {pid})" if pid else ""
        console_text.safe_print(
            f"Voice Transcriber is already running{detail}. "
            "Use the running instance, or set VT_CONTROL_SOCKET to run an isolated one."
        )
        sys.exit(0)
    else:
        _instance_lock = True

    app = None
    try:
        # First run on Windows: a double-clicked EXE has no terminal to explain
        # a 2.9 GB download in, so offer it (or an existing bundle folder) in a
        # window first. Best-effort -- any failure falls through to normal
        # startup, which downloads or reports as it always did.
        if hal.detect_platform() == hal.WINDOWS:
            try:
                from voice_transcriber import setup_window
                if setup_window.should_prompt() and setup_window.run() == "quit":
                    sys.exit(0)
            except Exception as e:
                logger.debug("First-run setup window skipped: %s", e)

        if check_permissions():
            app = SimpleVoiceTranscriber()
            sys.exit(0 if app.run() else 1)
        else:
            sys.exit(1)
    except KeyboardInterrupt:
        if app is not None:
            try:
                app.cleanup()
            except Exception:
                pass
        sys.exit(0)
    finally:
        if _instance_lock:
            control.release_instance_lock()
        if _mutex_handle is not None:
            try:
                from voice_transcriber.platform.windows.single_instance import (
                    release_single_instance_mutex,
                )
                release_single_instance_mutex(_mutex_handle)
            except Exception:
                pass


if __name__ == "__main__":
    cli()
