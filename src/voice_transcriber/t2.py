#!/usr/bin/env python3
# Optimized script to record audio and transcribe it with minimal latency
# Updated with sounddevice for robust audio capture

import os
import sys
import tempfile
from pathlib import Path

from voice_transcriber import accent
from voice_transcriber import keybinds

_current_t2 = sys.modules.get(__name__)
if _current_t2 is not None:
    sys.modules.setdefault("t2", _current_t2)
    sys.modules.setdefault("voice_transcriber.t2", _current_t2)

import queue
import threading
import atexit
import locale
import math
import time
import numpy as np
import logging


class NoAudioBackend:
    """Stands in for sounddevice when PortAudio cannot initialise.

    ``import sounddevice`` calls ``Pa_Initialize()``, which raises on a box with
    no reachable audio stack (a container, a headless session, an AppImage whose
    namespace hides /dev/snd). That used to kill the whole process at import, so
    even ``help``/``doctor`` - neither of which needs audio - died with a
    traceback. Attribute access now fails where audio is actually used.
    """

    def __init__(self, error):
        self.error = error

    def __getattr__(self, name):
        raise RuntimeError(
            f"no audio backend: PortAudio failed to initialise ({self.error})"
        ) from self.error


from voice_transcriber import hal as _audio_hal

_audio_hal.prepare_audio()
try:
    import sounddevice as sd
except Exception as _audio_exc:  # PortAudioError is not an OSError
    logging.getLogger(__name__).warning(
        "no audio backend: PortAudio failed to initialise: %s", _audio_exc
    )
    sd = NoAudioBackend(_audio_exc)

logger = logging.getLogger(__name__)


def _is_windows() -> bool:
    """Whether the HAL target is Windows (no direct sys.platform branch here)."""
    from voice_transcriber import hal
    return hal.detect_platform() == hal.WINDOWS


from transcribe2 import transcribe_audio, get_model
import transcribe2
import json
import re
import contextlib
import subprocess

# Tracking the most recent model preload thread
# This allows the main app to wait for it before recording
active_preload_thread = None

def preload_model(device="cpu"):
    """Wrapper for preloading models that tracks the thread"""
    global active_preload_thread
    active_preload_thread = transcribe2.preload_model(device=device)
    return active_preload_thread

# Suppress ALSA/PortAudio error spam
@contextlib.contextmanager
def silence_stderr():
    """Silence stderr at the OS level (hides C library errors). Best effort.

    Every caller uses this around a *query* whose result it then interprets, so
    a silencer that cannot do its job must not be allowed to look like a failed
    query. It used to raise whenever `sys.stderr` had no real fd - a test
    harness, a GUI host, some launchers - and the callers' `except Exception`
    read that as "this device is invalid", which silently dropped the user's
    saved microphone on macOS CI. Silencing is a nicety; failing to silence is
    a no-op.
    """
    try:
        new_target = os.open(os.devnull, os.O_WRONLY)
        old_target = os.dup(sys.stderr.fileno())
    except (AttributeError, OSError, ValueError):
        yield  # no real fd to redirect; the query still runs, just noisily
        return
    try:
        os.dup2(new_target, sys.stderr.fileno())
        yield
    finally:
        try:
            os.dup2(old_target, sys.stderr.fileno())
        finally:
            os.close(new_target)
            os.close(old_target)

# Get appropriate directories for file storage
def get_data_dir():
    """Get appropriate data directory for config and temporary files"""
    # An *empty* XDG_DATA_HOME means "not set" (the XDG basedir spec), so this
    # must not be read as a value: `Path("") / "vt"` is relative, which put the
    # data dir under whatever directory the app was launched from.
    if os.environ.get('XDG_DATA_HOME'):
        data_dir = Path(os.environ['XDG_DATA_HOME']) / 'vt'
    elif os.name == 'posix':
        data_dir = Path.home() / '.local' / 'share' / 'vt'
    else:
        # Honor a redirected LOCALAPPDATA (managed Windows accounts, profile
        # moves); Path.home()/AppData/Local is only the fallback.
        local_appdata = (os.environ.get('LOCALAPPDATA') or '').strip()
        base = Path(local_appdata) if local_appdata else Path.home() / 'AppData' / 'Local'
        data_dir = base / 'vt'

    try:
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        pass
    return data_dir

# Audio configuration
CHANNELS = 1
RATE = 16000
RECORD_SECONDS = 20
INPUT_DEVICE_INDEX = None
PRIMARY_DEVICE_NAME = None
SECONDARY_DEVICE_NAME = None
LAST_USED_DEVICE_NAME = "Unknown"
ACTUAL_RATE = RATE
OVERRIDE_MODE = 'auto' # 'auto', 'primary', or 'secondary'
MODEL_BACKEND = "cohere"  # Cohere Transcribe is the only ASR backend
AUTO_TYPE = True
OUTPUT_MODES = ["clipboard", "type", "type_fast"]
OUTPUT_MODE = "type_fast"
AUTO_TYPE_TRAILING_SPACE = True
AUTO_TYPE_AUTO_PUNCTUATE = False
IS_MUTED = True
NUMBER_MODE = "auto"  # Spoken-number formatting: "auto" | "digits" | "words"
NUMBER_DIGITS = True  # Back-compat mirror: False only when NUMBER_MODE == "words"
SERIAL_COLLAPSE = True  # Serial numbers / codes / NATO strings collapse to one token ("A B C 1 2 3" -> "ABC123")
SPELL_COMMAND = True  # Verbal "spell C A T" -> "CAT" command processing
MIDDLE_CLICK_ENABLED = False  # Push-to-talk by holding middle mouse button (>= 0.25s)
HOTKEY_BINDS = keybinds.parse_binds(None)  # Push-to-talk chords; default is hold Alt+Shift
KEEP_BLUETOOTH_HANDSFREE = True  # Prevent WirePlumber/PipeWire from auto-reverting to headphone profile (pausing media)
SOUND_THEME = "proximity"
UI_THEME = "auto"
#: The shipped punctuation preset — the ONE owner for this default.
#: ``PUNCTUATION_MODE`` (the runtime/config fallback), ``DEFAULT_SETTINGS`` (the
#: "Reset to Defaults" target) and the config-file fallback in
#: ``load_audio_config`` all read this constant, so the first-run default and
#: the reset target cannot drift apart again. They did until A6: the module
#: global said ``full`` while ``DEFAULT_SETTINGS`` said ``no_punctuation``, and
#: the reset therefore disagreed with a fresh install (and with the value a
#: config file with no ``preset`` key produced).
#:
#: Chosen value: ``full``. It is the most useful deterministic correction (it
#: produces standard, complete sentences rather than stripping punctuation),
#: it costs nothing on a weak machine because the post-processor is pure Python,
#: and it is what a fresh install already did. The heavier, opt-in features
#: (formatter, meeting/diarization) stay off; only the cheap corrections are on.
DEFAULT_PUNCTUATION_MODE = "full"
PUNCTUATION_MODE = DEFAULT_PUNCTUATION_MODE
PUNCTUATION_MODES = ["full", "no_terminal_period", "no_punctuation", "aesthetic_lowercase", "gen_z"]
#: Structured output (spoken lists -> bullets). "off" is the shipped default.
STRUCTURE_MODE = "off"
STRUCTURE_MODES = ["off", "inline", "blocks"]
#: Cleanup modes: how much of the post-processing pass may change the words.
#: "artifacts" is the shipped default (removes noise only), "full" resolves corrections,
#: "off" keeps every word. See docs/cleanup_modes.md.
CLEANUP_MODE = "artifacts"
CLEANUP_MODES = ["off", "artifacts", "full"]
#: Meeting mode (the diarization design plan sec 5.2): a second, non-injecting
#: capture lifecycle for minutes-to-hours recordings. "off" is the shipped
#: default, so the dictation path is byte-identical to a build without it.
MEETING = "off"
MEETING_MODES = ["off", "on"]
#: Temp-file spill threshold for a long meeting capture, in minutes. Default 10.
MEETING_SPILL_MINUTES = 10
MEETING_SPILL_CHOICES = [5, 10, 20, 30, 60]
#: Speaker diarization for meeting mode (the diarization design plan sec 6). "off"
#: is the shipped default, so a meeting capture without the pass is
#: byte-identical to a build without the feature and the dictation path is never
#: touched. Unknown values fail safe to "off" because the pass loads a model: a
#: typo must not switch it on by accident.
DIARIZATION = "off"
DIARIZATION_MODES = ["off", "on"]
#: Speaker-count hint: "auto" or an exact 2-8. A known count makes clustering
#: cheaper and more accurate, so it is offered but never required.
DIARIZATION_SPEAKERS = "auto"
DIARIZATION_SPEAKER_CHOICES = ["auto", 2, 3, 4, 5, 6, 7, 8]
#: Registry name of the diarization model bundle
#: (``model_download.MODELS["diarization"]``). The bundle is startup-loaded like
#: ``model_backend``, so changing it needs a restart; the *mode* is hot.
DIARIZATION_MODEL = "diarization"
DIARIZATION_MODELS = ["diarization"]
#: Shipped default model id (mirrors the registry spec name).
DIARIZATION_DEFAULT_MODEL = DIARIZATION_MODELS[0]
#: Where meeting transcripts are written. Repo-relative by default so a
#: checkout's transcripts live in the project (and are gitignored); an absolute
#: path, or ``$VT_MEETING_OUTPUT_DIR``, overrides it.
MEETING_OUTPUT_DIR = "meetings"
#: Output form for the transcript artifact. "text" is the shipped default and is
#: byte-identical to the pre-D5 artifact; ``json`` is one object per turn and
#: ``markdown`` is a headed Markdown document.
MEETING_OUTPUT_FORMATS = ["text", "json", "markdown"]
MEETING_OUTPUT_FORMAT = "text"
#: Canonical row titles for the meeting/diarization settings. They live here,
#: rather than only in the modal's local defs, so the ratatui modal can be held
#: to the exact same strings by a source-level parity guard
#: (tests/shared/test_config_sync.py).
MEETING_SETTINGS_TITLES = {
    "diarization": "Speaker Labels",
    "diarization_speakers": "Speaker Count",
    "diarization_model": "Speaker Model",
    "meeting_output_dir": "Transcript Folder",
    "meeting_output_format": "Transcript Form",
}
#: Optional on-device formatter (the formatter design plan). "off" is the
#: shipped default and means the dictation path is byte-identical to a build
#: without the feature.
FORMATTER = "off"
DICTATION_HISTORY = "off"
FINAL_PASS = "auto"
LIVE_PREVIEW = "off"
VISUALIZER = "off"
VOCABULARY = "tech"
FINAL_PASS_MODES = ["auto", "on", "off"]
MIDDLE_CLICK_LATCH_ENABLED = False
FORMATTER_MODES = ["off", "on"]
#: Which **model** the formatter loads. Not a backend: the runtime is an
#: implementation detail (`formatter.DEFAULT_BACKEND`), and conflating the two is
#: what once left this default pointing at a runtime that did not exist.
FORMATTER_MODEL = "s1-mini"
#: Selectable models. A literal rather than `formatter.MODELS` because `t2` imports
#: that module lazily by convention (see the post_processor imports below), and a
#: module-level import here would make `t2` depend on the import order. A test pins
#: the two lists together instead, so they cannot drift silently.
FORMATTER_MODELS = ["s1-mini"]
#: The default model id, mirroring `formatter.DEFAULT_MODEL` (pinned by a test).
#: A module-level constant rather than reaching into `formatter`, which `t2` does
#: not import at module scope - and getting that wrong here silently aborted the
#: whole of `load_audio_config` past this point, so every later key kept its old
#: value and the symptom showed up as unrelated tests failing.
FORMATTER_DEFAULT_MODEL = FORMATTER_MODELS[0]
FORMATTER_STYLE = "semi-formal"
FORMATTER_STYLES = ["casual", "semi-casual", "semi-formal", "formal"]
FORMATTER_CONTEXT = "general"
FORMATTER_CONTEXTS = ["general", "email"]
LANGUAGE = "en"
WAIT_FOR_MODEL_ON_STARTUP = True
ENABLE_SLM = False
TYPING_WPM = 40

# Shipped defaults for every user-tunable setting. Applied by
# reset_to_defaults() (settings modal -> "Reset to Defaults"), and the target
# new installs converge on. Chosen to be the most intuitive out-of-the-box
# setup rather than an arbitrary factory state: phone-style formatting, numbers
# as written, fast auto-type, muted until asked, middle-click PTT opt-in.
# Microphone selection and the custom dictionary are deliberately absent: a
# reset must never lose the chosen device or the user's own vocabulary.
DEFAULT_SETTINGS = {
    'MODEL_BACKEND': "cohere",
    'OVERRIDE_MODE': 'auto',
    'OUTPUT_MODE': "type_fast",
    'AUTO_TYPE': True,
    'AUTO_TYPE_TRAILING_SPACE': True,
    'AUTO_TYPE_AUTO_PUNCTUATE': False,
    'IS_MUTED': True,
    'NUMBER_MODE': "auto",
    'NUMBER_DIGITS': True,
    'SERIAL_COLLAPSE': True,
    'SPELL_COMMAND': True,
    'MIDDLE_CLICK_ENABLED': False,
    'KEEP_BLUETOOTH_HANDSFREE': True,
    'SOUND_THEME': "proximity",
    'UI_THEME': "auto",
    # The shipped preset is one value in one place (DEFAULT_PUNCTUATION_MODE),
    # so the reset target and the first-run default are the same by construction.
    # See the comment on that constant for why `full` and not `no_punctuation`.
    'PUNCTUATION_MODE': DEFAULT_PUNCTUATION_MODE,
    'STRUCTURE_MODE': "off",
    'CLEANUP_MODE': "artifacts",
    'MEETING': "off",
    'MEETING_SPILL_MINUTES': 10,
    'DIARIZATION': "off",
    'DIARIZATION_SPEAKERS': "auto",
    'DIARIZATION_MODEL': DIARIZATION_DEFAULT_MODEL,
    'MEETING_OUTPUT_DIR': "meetings",
    'MEETING_OUTPUT_FORMAT': "text",
    'FORMATTER': "off",
    'DICTATION_HISTORY': "off",
    'FINAL_PASS': "auto",
    'LIVE_PREVIEW': "off",
    'VISUALIZER': "off",
    'VOCABULARY': "tech",
    'MIDDLE_CLICK_LATCH_ENABLED': False,
    'FORMATTER_MODEL': "s1-mini",
    'FORMATTER_STYLE': "semi-formal",
    'FORMATTER_CONTEXT': "general",
    'LANGUAGE': "en",
    'WAIT_FOR_MODEL_ON_STARTUP': True,
    'ENABLE_SLM': False,
    'TYPING_WPM': 40,
    # Binds, not config-shaped mappings: reset_to_defaults assigns this value
    # straight onto the HOTKEY_BINDS global, and test_settings_menu asserts the
    # global equals the default, so the two must be the same kind of object.
    'HOTKEY_BINDS': list(keybinds.DEFAULT_BINDS),
}


def _load_hotkey_binds(raw):
    """Parse the configured push-to-talk binds, falling back to the default.

    A hand-edited config with a typo must not take the app down, so an unusable
    entry logs and keeps the shipped chord -- and, because falling back
    silently could leave someone pressing a hotkey that no longer exists, the
    warning names both the error and the chord that is in force.
    """
    try:
        return keybinds.parse_binds(raw)
    except keybinds.KeybindError as e:
        logger.warning(
            f"⚠️  Ignoring invalid hotkeys config ({e}); "
            f"using {keybinds.format_chord(keybinds.DEFAULT_CHORD)}"
        )
        return list(keybinds.DEFAULT_BINDS)


def _load_model_backend(raw):
    """Resolve the configured ASR backend, falling back to the shipped one.

    A hand-edited config with a typo must not take the app down, so an unknown
    name logs and keeps the default -- and, because falling back silently could
    leave someone believing they had switched models, the warning names both the
    error and the backend that is actually in force.
    """
    try:
        return transcribe2.set_backend(raw)
    except transcribe2.UnknownBackendError as e:
        logger.warning(
            f"⚠️  Ignoring invalid model_backend config ({e}); "
            f"using {transcribe2.DEFAULT_BACKEND}"
        )
        return transcribe2.set_backend(transcribe2.DEFAULT_BACKEND)


GLOBAL_CONFIG_FILE = get_data_dir() / 'audio_device_config.json'

_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_string(value: str) -> str:
    """Serialize a Python string as a TOML basic string (always quoted)."""
    out = ['"']
    for ch in value:
        if ch == '\\':
            out.append('\\\\')
        elif ch == '"':
            out.append('\\"')
        elif ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            out.append('\\r')
        elif ch == '\t':
            out.append('\\t')
        elif ch == '\b':
            out.append('\\b')
        elif ch == '\f':
            out.append('\\f')
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append('\\u%04X' % ord(ch))
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _toml_key(key) -> str:
    """Serialize a key: bare when TOML allows it, quoted otherwise (e.g. 'deep seq')."""
    text = str(key)
    if text and _TOML_BARE_KEY_RE.match(text):
        return text
    return _toml_string(text)


def _toml_value(value):
    """Serialize a scalar/list value; returns None for values TOML cannot express."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        import math
        if math.isnan(value) or math.isinf(value):
            return None
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, (list, tuple)):
        parts = [_toml_value(v) for v in value]
        if any(p is None for p in parts):
            return None
        return "[" + ", ".join(parts) + "]"
    return None


def _dump_toml(d: dict) -> str:
    """Dependency-free serializer for the app config to TOML.

    Handles the shape we actually write: a flat table of scalars/lists plus
    nested tables (notably ``[dictionary]``, whose keys may contain spaces and
    therefore must be quoted). Values TOML cannot express (None, NaN, inf,
    unsupported types) are skipped rather than emitting invalid syntax.
    """
    lines = []

    def emit(table: dict, prefix: str) -> None:
        subtables = []
        for key, value in table.items():
            if isinstance(value, dict):
                subtables.append((key, value))
                continue
            literal = _toml_value(value)
            if literal is None:
                continue
            lines.append(f"{_toml_key(key)} = {literal}")
        for key, value in subtables:
            name = f"{prefix}.{_toml_key(key)}" if prefix else _toml_key(key)
            if lines:
                lines.append("")
            lines.append(f"[{name}]")
            emit(value, name)

    emit(d, "")
    return "\n".join(lines) + "\n" if lines else ""

def get_config_file():
    """Find local project config.yaml/config.yml/config.json/config.toml (in root or config/ dir), fallback to global data dir

    ``VT_CONFIG_FILE`` wins over everything, like ``VT_STATS_FILE`` and
    ``VT_LOG_FILE`` do. Tests use it so a run cannot rewrite the live settings
    file that a packaged install and a running engine share; a user can use it
    to keep two profiles apart.
    """
    from voice_transcriber import paths

    override = os.environ.get("VT_CONFIG_FILE", "").strip()
    if override:
        return Path(override)

    repo_root = paths.find_repo_root()
    if repo_root is not None:
        root = Path(repo_root)
        candidates = [
            root / 'config.toml',
            root / 'config/config.toml',
            root / 'config.yaml',
            root / 'config.yml',
            root / 'config/config.yaml',
            root / 'config/config.yml',
            root / 'config.json',
            root / 'config/config.json',
            root / 'audio_device_config.json',
            root / 'config/audio_device_config.json',
            GLOBAL_CONFIG_FILE,
        ]
        for loc in candidates:
            if loc.exists():
                return loc.resolve()
    return GLOBAL_CONFIG_FILE

CONFIG_FILE = get_config_file()


def set_default_input_device(index):
    """Set sounddevice default input device while strictly preserving the default output device."""
    try:
        current = sd.default.device
        out_dev = current[1] if isinstance(current, (list, tuple)) and len(current) > 1 else None
        sd.default.device = (index, out_dev)
    except Exception:
        try:
            sd.default.device = (index, None)
        except Exception:
            pass


def get_input_devices():
    """Return a list of available input audio devices with metadata, prioritizing system defaults."""
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        server_devices = []
        hardware_devices = []
        default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else None

        for i, d in enumerate(devices):
            if d.get('max_input_channels', 0) > 0:
                name = d.get('name', f'Device {i}')
                lower = name.lower()
                is_cur = False
                if PRIMARY_DEVICE_NAME and PRIMARY_DEVICE_NAME.lower() in lower:
                    is_cur = True
                elif INPUT_DEVICE_INDEX is not None and i == INPUT_DEVICE_INDEX:
                    is_cur = True
                elif INPUT_DEVICE_INDEX is None and (i == default_in or lower == 'default'):
                    is_cur = True

                display_name = name
                if lower == 'default':
                    display_name = 'System Default (Recommended)'
                elif lower == 'pipewire':
                    display_name = 'PipeWire Sound Server'
                elif lower == 'pulse':
                    display_name = 'PulseAudio Sound Server'

                item = {
                    'index': i,
                    'name': name,
                    'display_name': display_name,
                    'channels': d.get('max_input_channels', 1),
                    'is_default': (i == default_in or lower == 'default'),
                    'is_active': is_cur,
                }
                if lower in ('default', 'pipewire', 'pulse'):
                    server_devices.append(item)
                else:
                    hardware_devices.append(item)

        # System default first, then PipeWire, then hardware devices
        server_devices.sort(key=lambda x: 0 if x['name'].lower() == 'default' else 1)
        return server_devices + hardware_devices
    except Exception as e:
        logger.debug(f"Failed to query input devices: {e}")
        return []


def _reselect_input_device(devices=None):
    """Re-point the configured mic at its index in a freshly enumerated list.

    A device index is only a position in PortAudio's list, so it shifts the
    moment a device appears or disappears (on the maintainer's machine
    ``default`` moved 9 -> 10 when the Blue Snowball came back). The configured
    *name* is the stable identity, so the selection is re-resolved from it. An
    index that no longer exists is dropped rather than kept, so the auto logic
    picks a working device at record time instead of failing on a stale one.
    """
    global INPUT_DEVICE_INDEX
    if devices is None:
        devices = get_input_devices()

    if OVERRIDE_MODE == 'secondary' and SECONDARY_DEVICE_NAME:
        wanted = SECONDARY_DEVICE_NAME
    else:
        wanted = PRIMARY_DEVICE_NAME

    before = INPUT_DEVICE_INDEX
    if wanted:
        idx = find_device_index(wanted)
        if idx is not None:
            INPUT_DEVICE_INDEX = idx
            set_default_input_device(idx)
        else:
            # The named mic is gone. Keeping the old positional index can point
            # at a different microphone after a hotplug; clear it so the capture
            # path falls back to the system default instead of recording wrong.
            INPUT_DEVICE_INDEX = None
    elif INPUT_DEVICE_INDEX is not None:
        valid = {
            dev.get("index") for dev in devices
            if isinstance(dev, dict) and isinstance(dev.get("index"), int)
        }
        if valid and INPUT_DEVICE_INDEX not in valid:
            INPUT_DEVICE_INDEX = None

    if INPUT_DEVICE_INDEX != before:
        logger.info(f"Microphone selection re-resolved: index {before} -> {INPUT_DEVICE_INDEX}")
        save_audio_config()
    return wanted or None


def _mic_rescan_notice(summary):
    """One line naming why an input is still unlisted, for the modal and TUI."""
    parts = []
    for dev in summary.get("missing") or []:
        if dev.get("holder"):
            parts.append(f"{dev['name']} is being used by {dev['holder']}")
        else:
            parts.append(f"{dev['name']} is busy or unusable")
    return "; ".join(parts)


def rescan_audio_devices():
    """Re-enumerate audio devices, then re-point the selected mic at its index.

    PortAudio builds its device list once, inside ``Pa_Initialize()``, and caches
    it for the life of the process. A device it cannot open *at that moment* is
    left out of the list entirely rather than marked unavailable, so a mic that
    something else held when the app started (PipeWire routing the default
    source, another app's level meter, a browser) stays invisible to the picker
    until the process restarts. Re-initialising is the only way to ask PortAudio
    to look again.

    Precondition: nothing may be capturing. ``Pa_Terminate()`` closes every open
    stream (``CloseOpenStreams`` in pa_front.c), so the warm input-stream cache
    is dropped here first and callers must be idle.

    Returns a summary: ``ok``, ``count``, ``devices`` (names), ``device`` (the
    re-resolved selection), ``missing`` (cards PortAudio still does not list,
    each with whoever holds it — see ``audio_state.missing_input_devices``) and a
    human-readable ``message``.
    """
    summary = {
        "ok": False,
        "count": 0,
        "devices": [],
        "device": None,
        "missing": [],
        "notice": "",
        "message": "",
    }
    try:
        _close_cached_input_streams()
        with silence_stderr():
            sd._terminate()
            sd._initialize()
    except Exception as e:
        logger.warning(f"Audio device re-scan failed: {e}")
        summary["message"] = f"Audio device re-scan failed: {e}"
        return summary

    devices = get_input_devices()
    summary["devices"] = [d.get("name") for d in devices if d.get("name")]
    summary["count"] = len(devices)
    summary["device"] = _reselect_input_device(devices)
    summary["ok"] = True

    try:
        import audio_state
        summary["missing"] = audio_state.missing_input_devices(summary["devices"])
    except Exception as e:
        logger.debug(f"Could not check for unlisted inputs: {e}")

    plural = "" if summary["count"] == 1 else "s"
    message = f"{summary['count']} input device{plural} found"
    notice = _mic_rescan_notice(summary)
    summary["notice"] = notice
    summary["message"] = f"{message} · still missing: {notice}" if notice else message

    try:
        prewarm_input_stream()
    except Exception as e:
        logger.debug(f"Could not re-prewarm the input stream: {e}")
    return summary


def get_wireplumber_bt_autoswitch():
    """Check if WirePlumber autoswitch to headset profile is enabled."""
    import shutil
    if not shutil.which('wpctl'):
        return None
    try:
        res = subprocess.run(['wpctl', 'settings', 'bluetooth.autoswitch-to-headset-profile'],
                             capture_output=True, text=True, timeout=2)
        if 'Value: true' in res.stdout:
            return True
        elif 'Value: false' in res.stdout:
            return False
    except Exception:
        pass
    return None


def set_wireplumber_bt_autoswitch(enable_autoswitch: bool):
    """Enable or disable WirePlumber autoswitch to headset profile."""
    import shutil
    if not shutil.which('wpctl'):
        return False
    val_str = 'true' if enable_autoswitch else 'false'
    try:
        res = subprocess.run(['wpctl', 'settings', '-s', 'bluetooth.autoswitch-to-headset-profile', val_str],
                             capture_output=True, text=True, timeout=2)
        if res.returncode == 0:
            return True
        res = subprocess.run(['wpctl', 'settings', 'bluetooth.autoswitch-to-headset-profile', val_str],
                             capture_output=True, text=True, timeout=2)
        return res.returncode == 0
    except Exception:
        return False


# Snapshot of WirePlumber's Bluetooth headset-profile autoswitch *before* this
# process changed it, so quitting restores the system instead of leaving it
# reconfigured. None = not read yet (and "unreadable" means "do not touch").
_bt_autoswitch_before = None
_bt_restore_registered = False


def _bt_borrow_file():
    """Where a borrowed WirePlumber value is recorded while it is in effect.

    The setting is global and persisted, so a process killed mid-recording
    (SIGKILL, a crash, a closed terminal) never runs its exit hook. Recording
    the loan on disk is what lets the next start put it back instead of leaving
    the machine reconfigured for good.

    ``VT_BT_BORROW_FILE`` overrides the location, like ``VT_STATS_FILE`` and
    ``VT_LOG_FILE`` do: this is real user state, and a test that exercised the
    recording path wrote a loan into the developer's live data dir. The next
    real start then "recovered" a value nothing had changed.
    """
    override = os.environ.get("VT_BT_BORROW_FILE", "").strip()
    if override:
        return Path(override)
    return Path(get_data_dir()) / "bluetooth_autoswitch_borrowed.json"


def _note_bt_borrow(before):
    try:
        path = _bt_borrow_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"before": bool(before)}), encoding="utf-8")
    except Exception as e:
        logger.debug(f"Could not record the borrowed Bluetooth autoswitch value: {e}")


def _forget_bt_borrow():
    try:
        _bt_borrow_file().unlink()
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.debug(f"Could not clear the borrowed Bluetooth autoswitch record: {e}")


def recover_stale_bluetooth_borrow():
    """Undo a borrow that a previous run never returned.

    Called on startup before this run takes its own loan. Returns True when the
    system already matches the recorded value or was put back. Never raises and
    never invents a value: an unreadable record is discarded, and a wpctl that
    cannot report the current setting leaves the record for a later run.
    """
    try:
        before = json.loads(_bt_borrow_file().read_text(encoding="utf-8")).get("before")
    except FileNotFoundError:
        return False
    except Exception:
        _forget_bt_borrow()
        return False
    if not isinstance(before, bool):
        _forget_bt_borrow()
        return False
    current = get_wireplumber_bt_autoswitch()
    if current is None:
        return False
    if current == before:
        _forget_bt_borrow()
        return True
    if not set_wireplumber_bt_autoswitch(before):
        return False
    logger.info(
        "Restored Bluetooth autoswitch-to-headset-profile to %s: a previous run "
        "borrowed it and was killed before putting it back",
        "on" if before else "off",
    )
    _forget_bt_borrow()
    return True


def _register_exit_hook(fn):
    """Indirection over atexit.register so tests can observe the hook."""
    atexit.register(fn)


def restore_bluetooth_autoswitch():
    """Put WirePlumber's Bluetooth autoswitch setting back the way we found it.

    Registered at exit by :func:`apply_bluetooth_handsfree_policy`, so the
    setting is a loan, not a permanent edit. Safe to call more than once and
    safe to call when nothing was ever changed.
    """
    global _bt_autoswitch_before, _bt_restore_registered
    before = _bt_autoswitch_before
    _bt_autoswitch_before = None
    _bt_restore_registered = False
    if before is None:
        return False
    if get_wireplumber_bt_autoswitch() == before:
        _forget_bt_borrow()
        return True
    restored = set_wireplumber_bt_autoswitch(before)
    if restored:
        _forget_bt_borrow()
        logger.info(
            "Restored Bluetooth autoswitch-to-headset-profile to %s on exit",
            "on" if before else "off",
        )
    return restored


def apply_bluetooth_handsfree_policy(keep_handsfree: bool = True):
    """Apply the policy to keep Bluetooth devices in hands-free mode (prevents media pause on record end).

    This setting is global and persisted by WirePlumber, so the previous value is
    snapshotted before the first change and put back on exit — the app must not
    leave the user's system reconfigured after it quits (the same rule as the
    microphone mute in ``audio_state``). If the current value cannot be read
    there is nothing to restore, so the policy is skipped rather than applied
    blind.
    """
    global _bt_autoswitch_before, _bt_restore_registered
    current = get_wireplumber_bt_autoswitch()
    if current is None:
        logger.debug("wpctl could not report the Bluetooth autoswitch setting; leaving it untouched")
        return False
    if _bt_autoswitch_before is None:
        _bt_autoswitch_before = current
    if not _bt_restore_registered:
        _register_exit_hook(restore_bluetooth_autoswitch)
        _bt_restore_registered = True
    desired = not keep_handsfree
    if current == desired:
        return True
    # Recorded before the change, so a kill between here and the exit hook is
    # recoverable on the next start.
    _note_bt_borrow(current)
    return set_wireplumber_bt_autoswitch(desired)


def find_device_index(name):
    """Find device index by name substring match"""
    if not name:
        return None
    try:
        with silence_stderr():
            devices = sd.query_devices()
        for i, d in enumerate(devices):
            if d['max_input_channels'] > 0 and name.lower() in d['name'].lower():
                return i
    except Exception:
        pass
    return None


def input_index_matches_name(index, name):
    """Whether PortAudio's device at ``index`` is still the one called ``name``.

    Indices are positional: every USB/Bluetooth hotplug renumbers them, so a
    saved index silently becomes a *different* microphone. That is how a config
    that selected PipeWire's processed ``default`` source ended up recording from
    a raw ``hw:`` DMIC node, with nothing in the log to show for it.
    """
    if index is None or not name:
        return True
    try:
        with silence_stderr():
            device = sd.query_devices(index)
    except Exception:
        return False  # that index is gone
    actual = str(device.get('name') or '').strip().lower()
    wanted = str(name).strip().lower()
    # ``name in actual`` is the same rule ``find_device_index`` resolves by, so a
    # hand-written partial name does not warn on every start.
    return actual == wanted or wanted in actual

def get_active_device_name(include_model=True):
    """Return the name of the device that will be used or was last used"""
    global LAST_USED_DEVICE_NAME

    prefix = f"{MODEL_BACKEND.capitalize()}: " if include_model else ""

    if OVERRIDE_MODE == 'primary' and PRIMARY_DEVICE_NAME:
        return f"{prefix}Primary: {PRIMARY_DEVICE_NAME}"
    elif OVERRIDE_MODE == 'secondary' and SECONDARY_DEVICE_NAME:
        return f"{prefix}Secondary: {SECONDARY_DEVICE_NAME}"

    # In auto mode, try to find what would be used
    if PRIMARY_DEVICE_NAME:
        idx = find_device_index(PRIMARY_DEVICE_NAME)
        if idx is not None:
            return f"{prefix}Primary: {PRIMARY_DEVICE_NAME}"

    try:
        if INPUT_DEVICE_INDEX is not None:
            with silence_stderr():
                d = sd.query_devices(INPUT_DEVICE_INDEX)
                return f"{prefix}{d['name']}"
        default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
        if default_in is not None and default_in >= 0:
            with silence_stderr():
                d = sd.query_devices(default_in)
                return f"{prefix}{d['name']} (Default)"
    except Exception:
        pass

    return f"{prefix}{LAST_USED_DEVICE_NAME}"

def check_microphone_health():
    """
    Checks if an active microphone source is available.
    Returns: (is_healthy: bool, issues: list of str)
    """
    issues = []

    # 1. SoundDevice device query
    try:
        devs = sd.query_devices()
        input_devs = [d for d in devs if d.get('max_input_channels', 0) > 0]
        if not input_devs:
            issues.append("No audio input devices detected by PortAudio.")
    except Exception as e:
        issues.append(f"PortAudio error: {e}")

    # 3. Muted default source. A mute is invisible to every other check above:
    #    the device opens fine, reports sane channels/rates, and then records pure
    #    silence, so PortAudio reports a perfectly healthy microphone while the
    #    user hears nothing and Discord says "no audio input detected".
    try:
        import audio_state
        state = audio_state.describe_state()
        if state.get("muted"):
            label = state.get("name") or "the default input"
            issues.append(
                f"Default microphone '{label}' is MUTED — recording will capture silence "
                f"(Discord reports \"no audio input detected\"). Unmute with: {state['fix_command']}"
            )
    except Exception as e:
        logger.debug(f"Muted-source check skipped: {e}")

    return (len(issues) == 0), issues

def reset_terminal():
    """Reset terminal settings if they become wonky.

    Never kills clipboard processes by name: ``wl-copy`` owns the user's
    clipboard selection and may belong to another application. Clipboard helpers
    spawned by this app already have bounded lifetimes and clean themselves up.
    """
    try:
        import subprocess
        is_windows = _is_windows()
        # Only run external 'reset' command when NOT running inside vt-tui (which owns raw mode)
        if not is_windows and not os.environ.get("VT_TUI_SOCKET") and not os.environ.get("VT_TUI_BIN"):
            try:
                subprocess.run(["reset"], check=False, timeout=2.0)
            except Exception:
                pass

        # Also re-initialize termios just in case (only if not in vt-tui)
        if not is_windows and not os.environ.get("VT_TUI_SOCKET") and not os.environ.get("VT_TUI_BIN"):
            try:
                import termios
                fd = sys.stdin.fileno()
                termios.tcgetattr(fd)
            except Exception:
                pass

        # Reset hotkey manager transient state (device grab failures, cached scans)
        try:
            from voice_transcriber import hotkeys
            hotkeys.reset_global_hotkeys()
        except Exception:
            pass

        # Ensure cursor is visible on POSIX terminals
        if not is_windows:
            try:
                sys.stdout.write("\033[?25h")
                sys.stdout.flush()
            except Exception:
                pass
    except Exception:
        pass

# Global device variable (lazy to avoid importing torch/urllib at t2 import time)
_DEVICE = None

def get_device():
    global _DEVICE
    if _DEVICE is not None:
        return _DEVICE
    try:
        import torch
        _DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        _DEVICE = "cpu"
    return _DEVICE

def __getattr__(name: str):
    if name == "DEVICE":
        return get_device()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# Audio buffering
stop_recording = threading.Event()


def _normalize_number_mode(value) -> str:
    """Coerce bool / "1"/"0" / mode string into "auto" | "digits" | "words"."""
    try:
        from post_processor import normalize_number_mode
        return normalize_number_mode(value)
    except Exception:
        if isinstance(value, bool):
            return "digits" if value else "words"
        mode = str(value).strip().lower() if value is not None else "auto"
        if mode in ("digits", "1", "true", "yes", "on"):
            return "digits"
        if mode in ("words", "0", "false", "no", "off"):
            return "words"
        return "auto"


def _normalize_bool(value, default: bool = False) -> bool:
    """Coerce common truthy/falsey config spellings into a bool."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on", "enabled", "enable")


#: Guards the config read-modify-write. The TUI thread and a control-API worker
#: can both save, and an interleaved save loses one side's change.
_CONFIG_LOCK = threading.Lock()


def _read_config_file(path):
    """Return ``(config, problem)`` for *path*.

    ``problem`` is ``None`` when the file is absent or parses. A file that
    exists but is empty, or does **not** parse, is not an empty file: callers
    must treat it as a failure, or the next save would replace the user's
    settings with defaults. (The app always writes keys, so a zero-byte config
    can only come from a truncated write.) The file is UTF-8, with a fallback to
    the platform default for a config written by an older build on Windows.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, None
    except OSError as e:
        return {}, f"{type(e).__name__}: {e}"
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        content = raw.decode(locale.getpreferredencoding(False), errors="replace")
    if not content.strip():
        return {}, "empty file"
    try:
        if path.suffix == ".toml":
            import tomllib
            data = tomllib.loads(content)
        elif path.suffix in (".yaml", ".yml"):
            import yaml
            data = yaml.safe_load(content)
        else:
            data = json.loads(content)
        if not isinstance(data, dict):
            return {}, "not a mapping"
        return data, None
    except Exception as e:
        return {}, f"{type(e).__name__}: {e}"


def _backup_unreadable_config(path, problem) -> None:
    """Move an unparseable config aside so a save cannot destroy the user's settings."""
    backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
    try:
        os.replace(path, backup)
    except OSError as e:  # pragma: no cover - the save still proceeds
        logger.error(f"⚠️  {path} is unreadable ({problem}) and could not be moved aside ({e}).")
        return
    logger.error(
        f"⚠️  {path} is unreadable ({problem}); it was preserved at {backup} and "
        f"this save starts from the shipped defaults."
    )


#: VT_* variables this module mirrors from resolved config for downstream
#: readers (the ASR backend reads VT_LANGUAGE; process_recording checks
#: VT_ENABLE_SLM). Remember the value we wrote so the save path can tell our
#: own mirror apart from an override the user exported.
_MIRRORED_ENV: dict[str, str] = {}
#: Config keys genuinely supplied by the process environment this run.
_EXTERNAL_ENV_KEYS: set[str] = set()


def _publish_env(name: str, value: str) -> None:
    """Mirror a resolved setting into ``os.environ`` for downstream readers."""
    os.environ[name] = value
    _MIRRORED_ENV[name] = value


def _note_external_env() -> None:
    """Refresh which VT_* values are genuine external overrides.

    A value equal to what this module last mirrored is our own publication,
    not something the user exported, so it must not block a save from writing
    a changed setting (e.g. ``reset_to_defaults`` changing language).
    """
    for name in list(_MIRRORED_ENV):
        if name not in os.environ:
            _MIRRORED_ENV.pop(name, None)
    present = set()
    for name, value in os.environ.items():
        if not name.startswith("VT_"):
            continue
        key = name[3:].lower()
        present.add(key)
        if _MIRRORED_ENV.get(name) != value:
            _EXTERNAL_ENV_KEYS.add(key)
    _EXTERNAL_ENV_KEYS.intersection_update(present)
    if "VT_PRESET" in os.environ:
        # The documented alias for the punctuation preset.
        _EXTERNAL_ENV_KEYS.update({"punctuation_mode", "preset"})


def _keys_from_environment() -> set:
    """Config keys that a ``VT_*`` variable is overriding in this process.

    ``_apply_env_overrides`` writes those values into the module globals, and the
    save path serialises every global, so without this a one-off
    ``VT_IS_MUTED=0`` run silently became the user's saved default.
    """
    _note_external_env()
    keys = set(_EXTERNAL_ENV_KEYS)
    if "middle_click_enabled" in keys:
        # The legacy override also suppresses the new gesture for this run;
        # saving another setting must not erase the stored hands-free choice.
        keys.add("middle_click_latch_enabled")
    return keys


def _env_override(name: str) -> str:
    """Externally exported value of ``name``, or ``""`` for absent/our mirror.

    ``load_audio_config`` publishes resolved language/SLM values into the
    environment for downstream readers. A later load must not mistake that
    stale mirror for a user override and clobber the newly loaded file.
    """
    value = os.environ.get(name)
    if value is None:
        return ""
    if _MIRRORED_ENV.get(name) == value and name[3:].lower() not in _EXTERNAL_ENV_KEYS:
        return ""
    return value


def _apply_env_overrides() -> None:
    """Apply environment variable overrides (VT_*) unconditionally."""
    global PUNCTUATION_MODE, STRUCTURE_MODE, CLEANUP_MODE, MEETING, MEETING_SPILL_MINUTES
    global DIARIZATION, DIARIZATION_SPEAKERS, DIARIZATION_MODEL, MEETING_OUTPUT_DIR, MEETING_OUTPUT_FORMAT
    global FORMATTER, FORMATTER_MODEL, FORMATTER_STYLE, FORMATTER_CONTEXT, LANGUAGE
    global WAIT_FOR_MODEL_ON_STARTUP, ENABLE_SLM, AUTO_TYPE_TRAILING_SPACE, AUTO_TYPE_AUTO_PUNCTUATE
    global MIDDLE_CLICK_ENABLED, KEEP_BLUETOOTH_HANDSFREE, IS_MUTED, OUTPUT_MODE, AUTO_TYPE
    global MIDDLE_CLICK_LATCH_ENABLED
    global SOUND_THEME, UI_THEME, NUMBER_MODE, NUMBER_DIGITS, SERIAL_COLLAPSE, SPELL_COMMAND, TYPING_WPM

    # Record external overrides before this function overwrites/mirrors them.
    _note_external_env()

    env_punct = os.environ.get("VT_PRESET", "").strip().lower() or os.environ.get("VT_PUNCTUATION_MODE", "").strip().lower()
    if env_punct:
        PUNCTUATION_MODE = get_canonical_preset_name(env_punct)

    env_structure = os.environ.get("VT_STRUCTURE_MODE", "").strip().lower()
    if env_structure:
        STRUCTURE_MODE = normalize_structure_mode(env_structure)

    env_cleanup = os.environ.get("VT_CLEANUP_MODE", "").strip().lower()
    if env_cleanup:
        CLEANUP_MODE = normalize_cleanup_mode(env_cleanup)

    env_meeting = os.environ.get("VT_MEETING", "").strip().lower()
    if env_meeting:
        MEETING = normalize_meeting(env_meeting)

    env_meeting_spill = os.environ.get("VT_MEETING_SPILL_MINUTES", "").strip().lower()
    if env_meeting_spill:
        MEETING_SPILL_MINUTES = normalize_meeting_spill_minutes(env_meeting_spill)

    env_diarization = os.environ.get("VT_DIARIZATION", "").strip().lower()
    if env_diarization:
        DIARIZATION = normalize_diarization(env_diarization)

    env_diarization_speakers = os.environ.get("VT_DIARIZATION_SPEAKERS", "").strip().lower()
    if env_diarization_speakers:
        DIARIZATION_SPEAKERS = normalize_diarization_speakers(env_diarization_speakers)

    env_diarization_model = os.environ.get("VT_DIARIZATION_MODEL", "").strip().lower()
    if env_diarization_model:
        DIARIZATION_MODEL = normalize_diarization_model(env_diarization_model)

    env_meeting_output_dir = os.environ.get("VT_MEETING_OUTPUT_DIR", "").strip()
    if env_meeting_output_dir:
        MEETING_OUTPUT_DIR = env_meeting_output_dir

    env_meeting_output_format = os.environ.get("VT_MEETING_OUTPUT_FORMAT", "").strip().lower()
    if env_meeting_output_format:
        MEETING_OUTPUT_FORMAT = normalize_meeting_output_format(env_meeting_output_format)

    env_formatter = os.environ.get("VT_FORMATTER", "").strip().lower()
    if env_formatter:
        FORMATTER = normalize_formatter_enabled(env_formatter)

    env_formatter_model = os.environ.get("VT_FORMATTER_MODEL", "").strip().lower()
    if env_formatter_model:
        FORMATTER_MODEL = normalize_formatter_model(env_formatter_model)

    env_formatter_style = os.environ.get("VT_FORMATTER_STYLE", "").strip().lower()
    if env_formatter_style:
        FORMATTER_STYLE = normalize_formatter_style(env_formatter_style)

    env_formatter_context = os.environ.get("VT_FORMATTER_CONTEXT", "").strip().lower()
    if env_formatter_context:
        FORMATTER_CONTEXT = normalize_formatter_context(env_formatter_context)

    env_lang = _env_override("VT_LANGUAGE").strip().lower()
    if env_lang:
        LANGUAGE = env_lang
    _publish_env("VT_LANGUAGE", LANGUAGE)

    env_wait = _env_override("VT_WAIT_FOR_MODEL_ON_STARTUP").strip().lower()
    if env_wait in ["1", "true", "yes"]:
        WAIT_FOR_MODEL_ON_STARTUP = True
    elif env_wait in ["0", "false", "no"]:
        WAIT_FOR_MODEL_ON_STARTUP = False

    env_slm = _env_override("VT_ENABLE_SLM").strip().lower()
    if env_slm in ["1", "true", "yes"]:
        ENABLE_SLM = True
    elif env_slm in ["0", "false", "no"]:
        ENABLE_SLM = False
    _publish_env("VT_ENABLE_SLM", "1" if ENABLE_SLM else "0")

    env_trailing_space = os.environ.get("VT_AUTO_TYPE_TRAILING_SPACE", "").strip().lower()
    if env_trailing_space in ["1", "true", "yes"]:
        AUTO_TYPE_TRAILING_SPACE = True
    elif env_trailing_space in ["0", "false", "no"]:
        AUTO_TYPE_TRAILING_SPACE = False

    env_auto_punctuate = os.environ.get("VT_AUTO_TYPE_AUTO_PUNCTUATE", "").strip().lower()
    if env_auto_punctuate in ["1", "true", "yes"]:
        AUTO_TYPE_AUTO_PUNCTUATE = True
    elif env_auto_punctuate in ["0", "false", "no"]:
        AUTO_TYPE_AUTO_PUNCTUATE = False

    env_middle_click = os.environ.get("VT_MIDDLE_CLICK_ENABLED", "").strip().lower()
    if env_middle_click in ["1", "true", "yes"]:
        MIDDLE_CLICK_ENABLED = True
        MIDDLE_CLICK_LATCH_ENABLED = False
    elif env_middle_click in ["0", "false", "no"]:
        MIDDLE_CLICK_ENABLED = False
        MIDDLE_CLICK_LATCH_ENABLED = False

    env_bt_handsfree = os.environ.get("VT_KEEP_BLUETOOTH_HANDSFREE", "").strip().lower()
    if env_bt_handsfree in ["1", "true", "yes"]:
        KEEP_BLUETOOTH_HANDSFREE = True
    elif env_bt_handsfree in ["0", "false", "no"]:
        KEEP_BLUETOOTH_HANDSFREE = False

    env_muted = os.environ.get("VT_IS_MUTED", "").strip().lower()
    if env_muted in ["1", "true", "yes"]:
        IS_MUTED = True
    elif env_muted in ["0", "false", "no"]:
        IS_MUTED = False

    env_auto_type = os.environ.get("VT_AUTO_TYPE", "").strip().lower()
    if env_auto_type in ["1", "true", "yes"]:
        OUTPUT_MODE = "type"
    elif env_auto_type in ["0", "false", "no"] and OUTPUT_MODE in ("type", "type_fast"):
        OUTPUT_MODE = "clipboard"

    env_out_mode = os.environ.get("VT_OUTPUT_MODE", "").strip().lower()
    if env_out_mode in OUTPUT_MODES:
        OUTPUT_MODE = env_out_mode
    elif env_out_mode in ("paste", "paste_terminal"):
        OUTPUT_MODE = "type_fast"

    AUTO_TYPE = (OUTPUT_MODE in ("type", "type_fast"))

    env_sound = os.environ.get("VT_SOUND_THEME", "").strip()
    if env_sound:
        SOUND_THEME = env_sound
    if SOUND_THEME.lower() in ["silent", "muted", "none"]:
        IS_MUTED = True

    env_theme = os.environ.get("VT_UI_THEME", "").strip().lower()
    if env_theme:
        UI_THEME = env_theme

    env_number_digits = os.environ.get("VT_NUMBER_DIGITS", "").strip()
    if env_number_digits:
        NUMBER_MODE = _normalize_number_mode(env_number_digits)
        NUMBER_DIGITS = NUMBER_MODE != "words"

    env_serial_collapse = os.environ.get("VT_SERIAL_COLLAPSE", "").strip().lower()
    if env_serial_collapse in ["1", "true", "yes", "on", "collapsed", "collapse"]:
        SERIAL_COLLAPSE = True
    elif env_serial_collapse in ["0", "false", "no", "off", "spaced", "space"]:
        SERIAL_COLLAPSE = False

    env_spell_command = os.environ.get("VT_SPELL_COMMAND", "").strip().lower()
    if env_spell_command in ["1", "true", "yes", "on"]:
        SPELL_COMMAND = True
    elif env_spell_command in ["0", "false", "no", "off"]:
        SPELL_COMMAND = False

    env_wpm = os.environ.get("VT_TYPING_WPM", "").strip()
    if env_wpm:
        try:
            parsed_wpm = int(env_wpm)
            if parsed_wpm > 0:
                TYPING_WPM = parsed_wpm
        except (ValueError, TypeError):
            pass


def load_audio_config(file_path=None):
    """Load audio device configuration from local file with fallback"""
    global DICTATION_HISTORY
    global FINAL_PASS
    global LIVE_PREVIEW
    global VISUALIZER
    global VOCABULARY
    FINAL_PASS = "auto"
    LIVE_PREVIEW = "off"
    VISUALIZER = "off"
    VOCABULARY = "tech"
    _apply_vocabulary()
    global MIDDLE_CLICK_LATCH_ENABLED
    MIDDLE_CLICK_LATCH_ENABLED = False
    DICTATION_HISTORY = "off"
    global INPUT_DEVICE_INDEX, PRIMARY_DEVICE_NAME, SECONDARY_DEVICE_NAME, OVERRIDE_MODE, MODEL_BACKEND, IS_MUTED, AUTO_TYPE, OUTPUT_MODE, AUTO_TYPE_TRAILING_SPACE, AUTO_TYPE_AUTO_PUNCTUATE, NUMBER_DIGITS, NUMBER_MODE, SERIAL_COLLAPSE, SPELL_COMMAND, MIDDLE_CLICK_ENABLED, HOTKEY_BINDS, KEEP_BLUETOOTH_HANDSFREE, LANGUAGE, WAIT_FOR_MODEL_ON_STARTUP, ENABLE_SLM, SOUND_THEME, UI_THEME, PUNCTUATION_MODE, STRUCTURE_MODE, CLEANUP_MODE, MEETING, MEETING_SPILL_MINUTES, DIARIZATION, DIARIZATION_SPEAKERS, DIARIZATION_MODEL, MEETING_OUTPUT_DIR, MEETING_OUTPUT_FORMAT, FORMATTER, FORMATTER_MODEL, FORMATTER_STYLE, FORMATTER_CONTEXT, TYPING_WPM, CONFIG_FILE
    if file_path is not None:
        CONFIG_FILE = Path(file_path)
    else:
        # Always re-resolve (honors monkeypatched get_config_file in tests, and
        # picks up any new config file created since import)
        CONFIG_FILE = get_config_file()
    try:
        config = {}
        if CONFIG_FILE.exists():
            config, problem = _read_config_file(CONFIG_FILE)
            if problem:
                # Keep the defaults in memory, but never let a later save treat
                # this as an empty file: it is backed up first (see
                # ``_backup_unreadable_config``), so the user's settings survive.
                logger.error(
                    f"⚠️  Could not read {CONFIG_FILE} ({problem}); using the shipped "
                    f"defaults for this run. Your settings are recoverable: the file "
                    f"is backed up before the next save."
                )
                config = {}

            # A load *replaces* the selection. Inheriting the index that a
            # previous config (or a previous session) left in memory meant the
            # name-based re-resolution below was skipped entirely, so pointing the
            # app at another config file kept the old microphone - and it made
            # `test_reset_keeps_microphone_and_unknown_keys` order-dependent: it
            # passed on Linux only because the global happened to be None there,
            # and on macOS (which has real devices, so earlier tests set it) the
            # stale index failed validation and the user's mic was dropped.
            PRIMARY_DEVICE_NAME = config.get('primary_device_name')
            SECONDARY_DEVICE_NAME = config.get('secondary_device_name')
            INPUT_DEVICE_INDEX = config.get('input_device_index')
            OVERRIDE_MODE = config.get('override_mode', 'auto')
            IS_MUTED = _normalize_bool(config.get('is_muted', True), default=True)
            raw_out_mode = config.get('output_mode')
            if raw_out_mode in OUTPUT_MODES:
                OUTPUT_MODE = raw_out_mode
            elif raw_out_mode in ("paste", "paste_terminal"):
                OUTPUT_MODE = "type_fast"
            elif config.get('auto_type', False):
                OUTPUT_MODE = "type"
            elif 'output_mode' not in config and 'auto_type' not in config:
                OUTPUT_MODE = "type_fast"
            else:
                OUTPUT_MODE = "clipboard"
            AUTO_TYPE = (OUTPUT_MODE in ("type", "type_fast"))
            NUMBER_MODE = _normalize_number_mode(config.get('number_digits', config.get('number_mode', 'auto')))
            NUMBER_DIGITS = NUMBER_MODE != "words"
            SERIAL_COLLAPSE = _normalize_bool(config.get('serial_collapse', True), default=True)
            SPELL_COMMAND = _normalize_bool(config.get('spell_command', True), default=True)
            MIDDLE_CLICK_ENABLED = _normalize_bool(config.get('middle_click_enabled', False))
            import hal
            MIDDLE_CLICK_LATCH_ENABLED = (
                hal.supports_middle_click_latch()
                and _normalize_bool(config.get('middle_click_latch_enabled', False)))
            if MIDDLE_CLICK_LATCH_ENABLED:
                MIDDLE_CLICK_ENABLED = False
            HOTKEY_BINDS = _load_hotkey_binds(config.get('hotkeys'))
            MODEL_BACKEND = _load_model_backend(config.get('model_backend'))
            KEEP_BLUETOOTH_HANDSFREE = _normalize_bool(
                config.get('keep_bluetooth_handsfree', True), default=True)

            raw_punct = config.get('preset') or config.get('mode_preset') or config.get('punctuation_mode') or config.get('formatting_level') or DEFAULT_PUNCTUATION_MODE
            PUNCTUATION_MODE = get_canonical_preset_name(raw_punct)

            STRUCTURE_MODE = normalize_structure_mode(config.get('structure_mode', 'off'))
            CLEANUP_MODE = normalize_cleanup_mode(config.get('cleanup_mode', 'artifacts'))
            MEETING = normalize_meeting(config.get('meeting', 'off'))
            MEETING_SPILL_MINUTES = normalize_meeting_spill_minutes(
                config.get('meeting_spill_minutes', MEETING_SPILL_MINUTES))
            DIARIZATION = normalize_diarization(config.get('diarization', 'off'))
            DIARIZATION_SPEAKERS = normalize_diarization_speakers(
                config.get('diarization_speakers', 'auto'))
            DIARIZATION_MODEL = normalize_diarization_model(
                config.get('diarization_model', DIARIZATION_MODEL))
            MEETING_OUTPUT_DIR = str(
                config.get('meeting_output_dir', MEETING_OUTPUT_DIR)).strip() or MEETING_OUTPUT_DIR
            MEETING_OUTPUT_FORMAT = normalize_meeting_output_format(
                config.get('meeting_output_format', 'text'))
            FORMATTER = normalize_formatter_enabled(config.get('formatter', 'off'))
            DICTATION_HISTORY = "on" if config.get('dictation_history') == "on" else "off"
            # YAML reads a bare on/off as a boolean.
            LIVE_PREVIEW = "on" if config.get('live_preview') in ("on", True) else "off"
            VOCABULARY = _clean_vocabulary(config.get('vocabulary', 'tech'))
            _apply_vocabulary()
            VISUALIZER = (config.get('visualizer') if config.get('visualizer') in VISUALIZER_CHOICES
                          else "off")
            raw_pass = config.get('final_pass', 'auto')
            raw_pass = {True: "on", False: "off"}.get(raw_pass, raw_pass)
            FINAL_PASS = raw_pass if raw_pass in FINAL_PASS_MODES else "auto"
            FORMATTER_MODEL = normalize_formatter_model(
                config.get('formatter_model', FORMATTER_MODEL))
            FORMATTER_STYLE = normalize_formatter_style(
                config.get('formatter_style', FORMATTER_STYLE))
            FORMATTER_CONTEXT = normalize_formatter_context(
                config.get('formatter_context', FORMATTER_CONTEXT))
            LANGUAGE = config.get('language', 'en')

            WAIT_FOR_MODEL_ON_STARTUP = _normalize_bool(
                config.get('wait_for_model_on_startup', True), default=True)
            ENABLE_SLM = _normalize_bool(config.get('enable_slm', False))

            try:
                TYPING_WPM = int(config.get('typing_wpm', 40))
                if TYPING_WPM <= 0:
                    TYPING_WPM = 40
            except (ValueError, TypeError):
                TYPING_WPM = 40

            AUTO_TYPE_TRAILING_SPACE = _normalize_bool(
                config.get('auto_type_trailing_space', True), default=True)
            AUTO_TYPE_AUTO_PUNCTUATE = _normalize_bool(
                config.get('auto_type_auto_punctuate', False), default=False)

            SOUND_THEME = str(config.get('sound_theme', 'proximity'))
            if SOUND_THEME.lower() in ["silent", "muted", "none"]:
                IS_MUTED = True

            UI_THEME = config.get('ui_theme', 'auto')

            # Resolve the configured name according to the active policy. A
            # saved index is only a fallback: indices are positions and shift on
            # every hotplug, so following the name is the safe identity.
            saved_index = config.get('input_device_index')
            selected_name = None
            INPUT_DEVICE_INDEX = None
            if OVERRIDE_MODE == 'primary' and PRIMARY_DEVICE_NAME:
                desired = [(PRIMARY_DEVICE_NAME, "[Override] primary")]
            elif OVERRIDE_MODE == 'secondary' and SECONDARY_DEVICE_NAME:
                desired = [(SECONDARY_DEVICE_NAME, "[Override] secondary")]
            else:
                desired = [
                    (PRIMARY_DEVICE_NAME, "primary"),
                    (SECONDARY_DEVICE_NAME, "secondary"),
                ]
            for wanted_name, label in desired:
                if not wanted_name:
                    continue
                if selected_name is not None:
                    break
                idx = find_device_index(wanted_name)
                if idx is not None:
                    INPUT_DEVICE_INDEX = idx
                    selected_name = wanted_name
                    logger.info("Using %s audio device: %s (index %d)", label, wanted_name, idx)
                elif OVERRIDE_MODE in ('primary', 'secondary'):
                    logger.warning("%s device not found: %s", label, wanted_name)

            # Auto mode (and configs without names) falls back to the saved index
            # when no configured name resolves.
            if selected_name is None and saved_index is not None and OVERRIDE_MODE == 'auto':
                INPUT_DEVICE_INDEX = saved_index

            # Double check that the selected INPUT_DEVICE_INDEX exists and can capture.
            if INPUT_DEVICE_INDEX is not None:
                try:
                    with silence_stderr():
                        d = sd.query_devices(INPUT_DEVICE_INDEX)
                        if d.get('max_input_channels', 0) <= 0:
                            INPUT_DEVICE_INDEX = None
                except Exception:
                    INPUT_DEVICE_INDEX = None

            # ...and if a name was resolved, verify the index still points at it.
            if (selected_name and INPUT_DEVICE_INDEX is not None
                    and not input_index_matches_name(INPUT_DEVICE_INDEX, selected_name)):
                resolved = find_device_index(selected_name)
                if resolved is None and OVERRIDE_MODE == 'auto':
                    other_name = (
                        SECONDARY_DEVICE_NAME
                        if selected_name == PRIMARY_DEVICE_NAME
                        else PRIMARY_DEVICE_NAME
                    )
                    if other_name:
                        alt = find_device_index(other_name)
                        if alt is not None:
                            selected_name = other_name
                            resolved = alt
                if resolved is None:
                    logger.warning(
                        "Microphone %r is no longer at index %s and could not be "
                        "found by name; falling back to the system default",
                        selected_name, INPUT_DEVICE_INDEX,
                    )
                else:
                    logger.warning(
                        "Microphone %r is no longer at index %s; using index %s",
                        selected_name, INPUT_DEVICE_INDEX, resolved,
                    )
                INPUT_DEVICE_INDEX = resolved

            if INPUT_DEVICE_INDEX is not None:
                set_default_input_device(INPUT_DEVICE_INDEX)
                # Print secondary device info
                if SECONDARY_DEVICE_NAME:
                    sec_idx = find_device_index(SECONDARY_DEVICE_NAME)
                    if sec_idx is not None:
                        logger.info(f"Secondary audio device: {SECONDARY_DEVICE_NAME} (index {sec_idx})")
            else:
                logger.info("No configured audio devices found. Using system default.")

        # Environment overrides always win, even when no config file exists yet
        # (a fresh install with only VT_* vars exported).
        _apply_env_overrides()

        # Apply Bluetooth hands-free policy on Linux / PipeWire
        recover_stale_bluetooth_borrow()
        apply_bluetooth_handsfree_policy(KEEP_BLUETOOTH_HANDSFREE)

    except Exception as e:
        logger.warning(f"Could not load audio config: {e}")
    finally:
        # Publish the runtime snapshot even when a key above was rejected: the
        # globals are already assigned, and skipping this left the settings UI
        # and the post-processor disagreeing for the whole run (one bad value
        # such as `sound_theme: off` used to cause exactly that).
        try:
            from post_processor import apply_settings_from_config
            apply_settings_from_config(
                language=LANGUAGE,
                number_mode=NUMBER_MODE,
                serial_collapse=SERIAL_COLLAPSE,
                spell_command=SPELL_COMMAND,
                punctuation_mode=PUNCTUATION_MODE,
                structure_mode=get_effective_structure_mode(),
                allow_breaks=not AUTO_TYPE,
                cleanup_mode=CLEANUP_MODE,
                formatter_enabled=(FORMATTER == "on"),
                formatter_model=FORMATTER_MODEL,
                formatter_style=FORMATTER_STYLE,
                formatter_context=FORMATTER_CONTEXT,
                dictionary=config.get('dictionary'),
                dictionary_file=config.get('dictionary_file'),
            )
        except Exception as e:
            logger.warning(f"Could not publish the settings snapshot: {e}")

def save_audio_config(file_path=None):
    """Save audio device configuration to local file preserving existing keys and format"""
    global CONFIG_FILE
    if file_path is not None:
        CONFIG_FILE = Path(file_path)
    elif CONFIG_FILE is None:
        CONFIG_FILE = get_config_file()
    else:
        # The global is a Path in production, but a caller or a test can set it to
        # a str. Coerce here rather than let the writer fail on `.exists`: that
        # error is logged and the save is dropped, so the caller believes it saved
        # and asserts against a file that was never written (19 tests did).
        CONFIG_FILE = Path(CONFIG_FILE)
    with _CONFIG_LOCK:
        _write_audio_config()


def _write_audio_config():
    """The read-modify-write half of :func:`save_audio_config`, under its lock."""
    global AUTO_TYPE, OUTPUT_MODE, AUTO_TYPE_TRAILING_SPACE, AUTO_TYPE_AUTO_PUNCTUATE, SERIAL_COLLAPSE, SPELL_COMMAND, TYPING_WPM
    try:
        existing_config = {}
        if CONFIG_FILE.exists():
            existing_config, problem = _read_config_file(CONFIG_FILE)
            if problem:
                _backup_unreadable_config(CONFIG_FILE, problem)
                existing_config = {}

        if not isinstance(existing_config, dict):
            existing_config = {}

        # Keep AUTO_TYPE and OUTPUT_MODE in sync if updated directly
        if AUTO_TYPE and OUTPUT_MODE == "clipboard":
            OUTPUT_MODE = "type"
        elif not AUTO_TYPE and OUTPUT_MODE in ("type", "type_fast"):
            OUTPUT_MODE = "clipboard"
        AUTO_TYPE = (OUTPUT_MODE in ("type", "type_fast"))

        # A value this run took from a VT_* variable is not the user's choice, so
        # it must not be written back: `VT_IS_MUTED=0 vt` used to persist
        # `is_muted: false` the next time any setting was saved.
        file_values = dict(existing_config)
        env_keys = _keys_from_environment()

        existing_config.update({
            'input_device_index': INPUT_DEVICE_INDEX,
            'primary_device_name': PRIMARY_DEVICE_NAME,
            'secondary_device_name': SECONDARY_DEVICE_NAME,
            'override_mode': OVERRIDE_MODE,
            'is_muted': IS_MUTED,
            'output_mode': OUTPUT_MODE,
            'auto_type': AUTO_TYPE,
            'auto_type_trailing_space': AUTO_TYPE_TRAILING_SPACE,
            'auto_type_auto_punctuate': AUTO_TYPE_AUTO_PUNCTUATE,
            'sound_theme': SOUND_THEME,
            'ui_theme': UI_THEME,
            'number_digits': NUMBER_MODE,
            'serial_collapse': SERIAL_COLLAPSE,
            'spell_command': SPELL_COMMAND,
            'middle_click_enabled': MIDDLE_CLICK_ENABLED,
            'middle_click_latch_enabled': MIDDLE_CLICK_LATCH_ENABLED,
            'keep_bluetooth_handsfree': KEEP_BLUETOOTH_HANDSFREE,
            'punctuation_mode': PUNCTUATION_MODE,
            'preset': PUNCTUATION_MODE,
            'structure_mode': STRUCTURE_MODE,
            'cleanup_mode': CLEANUP_MODE,
            'meeting': MEETING,
            'meeting_spill_minutes': MEETING_SPILL_MINUTES,
            'diarization': DIARIZATION,
            'diarization_speakers': DIARIZATION_SPEAKERS,
            'diarization_model': DIARIZATION_MODEL,
            'meeting_output_dir': MEETING_OUTPUT_DIR,
            'meeting_output_format': MEETING_OUTPUT_FORMAT,
            'formatter': FORMATTER,
            'dictation_history': DICTATION_HISTORY,
            'final_pass': FINAL_PASS,
            'live_preview': LIVE_PREVIEW,
            'visualizer': VISUALIZER,
            'vocabulary': VOCABULARY,
            'formatter_model': FORMATTER_MODEL,
            'formatter_style': FORMATTER_STYLE,
            'formatter_context': FORMATTER_CONTEXT,
            'language': LANGUAGE,
            'enable_slm': ENABLE_SLM,
            'wait_for_model_on_startup': WAIT_FOR_MODEL_ON_STARTUP,
            'typing_wpm': TYPING_WPM,
            'hotkeys': [b.to_config() for b in keybinds.parse_binds(HOTKEY_BINDS)],
            'model_backend': MODEL_BACKEND,
        })

        for _key in env_keys:
            if _key in existing_config:
                if _key in file_values:
                    existing_config[_key] = file_values[_key]
                else:
                    existing_config.pop(_key, None)

        if CONFIG_FILE.suffix == '.toml':
            out_content = _dump_toml(existing_config)
        elif CONFIG_FILE.suffix in ['.yaml', '.yml']:
            try:
                import yaml
                out_content = yaml.dump(existing_config, default_flow_style=False, sort_keys=False)
            except Exception:
                out_content = json.dumps(existing_config, indent=2)
        else:
            out_content = json.dumps(existing_config, indent=2)

        # Same-directory temp + replace, so an interrupted write cannot truncate
        # the user's config (``stats.py:_write_file`` does this for the same
        # reason). ``mkstemp`` gives a unique, owner-only (0600) name, so two
        # engine instances cannot race over a fixed ``.tmp``, and the ``fsync``
        # puts the bytes on disk before the rename makes them visible. A failed
        # write leaves the previous file in place.
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(CONFIG_FILE.parent),
            prefix=f"{CONFIG_FILE.name}.tmp{os.getpid()}.",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(out_content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, CONFIG_FILE)
        except Exception:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise
        logger.debug(f"Saved audio device config to {CONFIG_FILE}")
    except Exception as e:
        logger.error(f"Could not save audio config: {e}")


def reset_to_defaults() -> dict:
    """Restore every user-tunable setting to its shipped default and persist it.

    Applies :data:`DEFAULT_SETTINGS` to the live module globals, then writes the
    result through :func:`save_audio_config`. Microphone selection and the
    custom dictionary are intentionally untouched, and unknown keys already
    present in the config file are preserved.
    """
    global NUMBER_DIGITS, MODEL_BACKEND
    for name, value in DEFAULT_SETTINGS.items():
        globals()[name] = value
    NUMBER_DIGITS = (NUMBER_MODE != "words")
    MODEL_BACKEND = _load_model_backend(MODEL_BACKEND)
    _publish_env("VT_LANGUAGE", LANGUAGE)
    _publish_env("VT_ENABLE_SLM", "1" if ENABLE_SLM else "0")
    # Re-publish every runtime copy through the same single entry point a config
    # load uses, so the reset takes effect immediately and the two paths cannot
    # drift. Without this the reset only took effect on the next launch while
    # save_audio_config() below already wrote the new values to disk - the
    # delayed-action surprise A6 was filed for. The dictionary is deliberately
    # not passed: reset leaves the custom dictionary untouched.
    from post_processor import apply_settings_from_config
    apply_settings_from_config(
        language=LANGUAGE,
        number_mode=NUMBER_MODE,
        serial_collapse=SERIAL_COLLAPSE,
        spell_command=SPELL_COMMAND,
        punctuation_mode=PUNCTUATION_MODE,
        structure_mode=get_effective_structure_mode(),
        allow_breaks=not AUTO_TYPE,
        cleanup_mode=CLEANUP_MODE,
        formatter_enabled=(FORMATTER == "on"),
        formatter_model=FORMATTER_MODEL,
        formatter_style=FORMATTER_STYLE,
        formatter_context=FORMATTER_CONTEXT,
    )
    try:
        import hotkeys

        hotkeys.set_global_binds(HOTKEY_BINDS)
        _push_mouse_settings()
    except Exception:
        pass
    save_audio_config()
    logger.info("All settings restored to shipped defaults")
    return dict(DEFAULT_SETTINGS)


def cycle_output_mode() -> str:
    """Cycle output mode: clipboard -> type -> type_fast."""
    global OUTPUT_MODE, AUTO_TYPE
    idx = (OUTPUT_MODES.index(OUTPUT_MODE) + 1) % len(OUTPUT_MODES)
    OUTPUT_MODE = OUTPUT_MODES[idx]
    AUTO_TYPE = (OUTPUT_MODE in ("type", "type_fast"))
    if AUTO_TYPE and AUTO_TYPE_AUTO_PUNCTUATE:
        set_punctuation_mode("full")
    _push_structure_mode()
    return OUTPUT_MODE


def set_output_mode(mode: str) -> str:
    """Set output mode: clipboard, type, or type_fast."""
    global OUTPUT_MODE, AUTO_TYPE
    clean = str(mode).strip().lower()
    if clean in OUTPUT_MODES:
        OUTPUT_MODE = clean
        AUTO_TYPE = (OUTPUT_MODE in ("type", "type_fast"))
    elif clean in ("paste", "paste_terminal"):
        OUTPUT_MODE = "type_fast"
        AUTO_TYPE = True
    if AUTO_TYPE and AUTO_TYPE_AUTO_PUNCTUATE:
        set_punctuation_mode("full")
    _push_structure_mode()
    return OUTPUT_MODE


def get_output_mode() -> str:
    return OUTPUT_MODE


def toggle_auto_type_trailing_space() -> bool:
    global AUTO_TYPE_TRAILING_SPACE
    AUTO_TYPE_TRAILING_SPACE = not AUTO_TYPE_TRAILING_SPACE
    save_audio_config()
    return AUTO_TYPE_TRAILING_SPACE


def set_auto_type_trailing_space(enabled: bool) -> bool:
    global AUTO_TYPE_TRAILING_SPACE
    AUTO_TYPE_TRAILING_SPACE = bool(enabled)
    save_audio_config()
    return AUTO_TYPE_TRAILING_SPACE


def get_auto_type_trailing_space() -> bool:
    return AUTO_TYPE_TRAILING_SPACE


def toggle_auto_type_auto_punctuate() -> bool:
    global AUTO_TYPE_AUTO_PUNCTUATE
    AUTO_TYPE_AUTO_PUNCTUATE = not AUTO_TYPE_AUTO_PUNCTUATE
    save_audio_config()
    return AUTO_TYPE_AUTO_PUNCTUATE


def set_auto_type_auto_punctuate(enabled: bool) -> bool:
    global AUTO_TYPE_AUTO_PUNCTUATE
    AUTO_TYPE_AUTO_PUNCTUATE = bool(enabled)
    save_audio_config()
    return AUTO_TYPE_AUTO_PUNCTUATE


def get_auto_type_auto_punctuate() -> bool:
    return AUTO_TYPE_AUTO_PUNCTUATE


def set_typing_wpm(wpm: int) -> int:
    """Set average typing WPM and persist to config."""
    global TYPING_WPM
    try:
        val = int(wpm)
        if val > 0:
            TYPING_WPM = val
            save_audio_config()
    except (ValueError, TypeError):
        pass
    return TYPING_WPM


WPM_PRESETS = (30, 40, 50, 60, 70, 80, 100)


def cycle_typing_wpm() -> int:
    """Cycle through WPM presets (30, 40, 50, 60, 70, 80, 100) and persist."""
    global TYPING_WPM
    try:
        cur = int(TYPING_WPM)
    except (ValueError, TypeError):
        cur = 40
    if cur in WPM_PRESETS:
        idx = WPM_PRESETS.index(cur)
        next_wpm = WPM_PRESETS[(idx + 1) % len(WPM_PRESETS)]
    else:
        next_candidates = [w for w in WPM_PRESETS if w > cur]
        next_wpm = next_candidates[0] if next_candidates else WPM_PRESETS[0]
    set_typing_wpm(next_wpm)
    return TYPING_WPM


def calculate_time_saved(text: str, actual_duration_sec: float, wpm: float | None = None) -> float:
    """Calculate estimated time saved in seconds compared to typing.

    Args:
        text: Transcribed text string.
        actual_duration_sec: Actual time taken for speech + processing.
        wpm: Typing words per minute (defaults to TYPING_WPM).

    Returns:
        Time saved in seconds (float >= 0.0). If word count is 0, returns 0.0.
    """
    if not text:
        return 0.0
    words = len(text.strip().split())
    if words == 0:
        return 0.0

    if wpm is None:
        wpm = TYPING_WPM
    try:
        wpm = float(wpm)
    except (ValueError, TypeError):
        wpm = 40.0
    if wpm <= 0:
        wpm = 40.0

    typing_time = (words / wpm) * 60.0
    return max(0.0, typing_time - actual_duration_sec)


def format_duration(seconds: float) -> str:
    """Format duration in seconds to human-readable string.

    Rounds half *up* (``2.5 -> "3s"``), matching ``format_duration`` in
    ``tui-rs/src/ui.rs``. Python's builtin ``round`` is banker's rounding
    (``round(2.5) == 2``), which would make the Rich and ratatui frontends
    disagree by a second on exactly-.5 values.

    Examples:
        format_duration(14) -> "14s"
        format_duration(135) -> "2m 15s"
        format_duration(3900) -> "1h 05m"
    """
    total_sec = max(0, int(seconds + 0.5))
    if total_sec < 60:
        return f"{total_sec}s"
    if total_sec < 3600:
        mins = total_sec // 60
        secs = total_sec % 60
        return f"{mins}m {secs:02d}s"
    hours = total_sec // 3600
    mins = (total_sec % 3600) // 60
    return f"{hours}h {mins:02d}m"


def get_canonical_preset_name(name: str) -> str:
    """Normalize aliases to canonical preset id."""
    clean = str(name or "full").strip().lower().replace("-", "_")
    if clean in ("default", "full", "standard"):
        return "full"
    elif clean in ("casual", "no_terminal_period", "semi_formal", "no_period", "no_ending_period"):
        return "no_terminal_period"
    elif clean in ("autocorrect", "no_punctuation", "phone", "none", "no_punct"):
        return "no_punctuation"
    elif clean in ("aesthetic_lowercase", "aesthetic", "lowercase_punct", "lower_punct"):
        return "aesthetic_lowercase"
    elif clean in ("gen_z", "genz", "pure_gen_z", "lowercase_no_punctuation", "lowercase_no_punct"):
        return "gen_z"
    return "full"


def get_preset_display_name(name: str) -> str:
    canon = get_canonical_preset_name(name)
    return {
        "full": "Default (Standard)",
        "no_terminal_period": "Casual (No Ending Period)",
        "no_punctuation": "Autocorrect (Phone Style)",
        "aesthetic_lowercase": "Aesthetic Lowercase",
        "gen_z": "Pure Gen Z (No Caps/Punct)",
    }.get(canon, "Default (Standard)")


# ---------------------------------------------------------------------------
# Mode preset presentations
# ---------------------------------------------------------------------------
# Spec: docs/mode_presets.md (enforced by tests/shared/test_mode_presets.py).
#
# Every preset is demonstrated with the *same* sample sentence so the
# differences are directly comparable: capitalisation, internal punctuation and
# the trailing period. The previews below are exactly what
# post_processor.apply_punctuation_mode() produces for PRESET_SAMPLE, and the
# ratatui settings modal shows the same strings.
PRESET_SAMPLE = "Hey, how are you? I'm good."

# Switcher ids <-> canonical mode ids. Keep both directions here so the
# switcher and the settings menu can never disagree about what a preset is.
PRESET_SWITCHER_ID_BY_CANON = {
    "full": "default",
    "no_terminal_period": "casual",
    "no_punctuation": "autocorrect",
    "aesthetic_lowercase": "aesthetic_lowercase",
    "gen_z": "gen_z",
}
PRESET_CANON_BY_SWITCHER_ID = {v: k for k, v in PRESET_SWITCHER_ID_BY_CANON.items()}

# (switcher id, display name, badge, description, preview, color)
PRESET_PRESENTATIONS = (
    (
        "default",
        "Default (Standard)",
        "[DEFAULT]",
        "Full punctuation, standard capitalization, and grammar rules",
        "Hey, how are you? I'm good.",
        "green",
    ),
    (
        "casual",
        "Casual (No Ending Period)",
        "[CASUAL]",
        "Standard capitalization and commas, but no period at the end",
        "Hey, how are you? I'm good",
        "yellow",
    ),
    (
        "autocorrect",
        "Autocorrect (Phone Style)",
        "[PHONE]",
        "Capitalizes sentence starts and 'I', but strips punctuation",
        "Hey how are you I'm good",
        "blue",
    ),
    (
        "aesthetic_lowercase",
        "Aesthetic Lowercase",
        "[AESTH]",
        "Keeps commas and questions, but all lowercase (even 'i')",
        "hey, how are you? i'm good",
        "magenta",
    ),
    (
        "gen_z",
        "Pure Gen Z",
        "[GEN Z]",
        "All lowercase, zero punctuation, zero grammar enforcement",
        "hey how are you i'm good",
        "cyan",
    ),
)


def get_preset_presentation(mode=None):
    """Presentation for a mode preset: ``(name, badge, "quoted preview", color)``.

    The single lookup every Python surface uses, so the settings menu and the
    preset switcher cannot drift from each other — or from the previews in
    ``docs/mode_presets.md``.
    """
    canon = get_canonical_preset_name(mode if mode else PUNCTUATION_MODE)
    want = PRESET_SWITCHER_ID_BY_CANON.get(canon, "default")
    for pid, name, badge, _desc, preview, color in PRESET_PRESENTATIONS:
        if pid == want:
            return name, badge, f'"{preview}"', color
    return "Default (Standard)", "[DEFAULT]", f'"{PRESET_SAMPLE}"', "green"


def set_punctuation_mode(mode: str) -> None:
    """Runtime setter for punctuation formatting mode; keeps post-processor in sync."""
    global PUNCTUATION_MODE
    clean = get_canonical_preset_name(mode)
    PUNCTUATION_MODE = clean
    try:
        from post_processor import set_punctuation_mode as post_set_punct
        post_set_punct(PUNCTUATION_MODE)
    except Exception:
        pass


def cycle_punctuation_mode() -> str:
    """Cycle through the 5 preset modes and save."""
    global PUNCTUATION_MODE
    canon = get_canonical_preset_name(PUNCTUATION_MODE)
    idx = PUNCTUATION_MODES.index(canon) if canon in PUNCTUATION_MODES else 0
    next_mode = PUNCTUATION_MODES[(idx + 1) % len(PUNCTUATION_MODES)]
    set_punctuation_mode(next_mode)
    return next_mode


def normalize_structure_mode(value) -> str:
    """Canonicalise a structure mode; anything unrecognised means "off".

    The post-processor owns the behaviour and the alias table, so this delegates
    to it rather than keeping a second copy that could drift.
    """
    try:
        from post_processor import normalize_structure_mode as post_normalize
        return post_normalize(value)
    except Exception:
        return "off"


def get_structure_mode() -> str:
    """The configured structure mode ("off"/"inline"/"blocks")."""
    return STRUCTURE_MODE


def get_effective_structure_mode() -> str:
    """The structure mode that is safe for the current output path.

    "blocks" emits real line breaks, and a newline is an Enter keypress in
    whatever window has focus — Slack sends the message, a terminal executes it.
    "inline" emits markers only, so typing downgrades to it. Clipboard and paste
    output gets the real breaks.
    """
    if STRUCTURE_MODE == "blocks" and OUTPUT_MODE in ("type", "type_fast"):
        return "inline"
    return STRUCTURE_MODE


def _push_structure_mode() -> str:
    """Publish the effective structure mode to the post-processor; never saves.

    The same call publishes whether real line breaks are safe: they are only
    safe where the text is *not* typed into a focused window, which is exactly
    the `AUTO_TYPE` half of the delivery mode. That keeps the formatter from
    emitting an email's blank lines as Enter keypresses.
    """
    effective = get_effective_structure_mode()
    try:
        from post_processor import set_structure_mode as post_set_structure
        post_set_structure(effective)
    except Exception:
        pass
    try:
        from post_processor import set_formatter_allow_breaks as post_set_breaks
        post_set_breaks(not AUTO_TYPE)
    except Exception:
        pass
    return effective


def set_structure_mode(mode) -> str:
    """Set and persist the structure mode; keeps the post-processor in sync."""
    global STRUCTURE_MODE
    STRUCTURE_MODE = normalize_structure_mode(mode)
    _push_structure_mode()
    save_audio_config()
    return STRUCTURE_MODE


def toggle_structure_mode() -> str:
    """Cycle off -> inline -> blocks -> off and persist."""
    global STRUCTURE_MODE
    index = STRUCTURE_MODES.index(STRUCTURE_MODE) if STRUCTURE_MODE in STRUCTURE_MODES else 0
    STRUCTURE_MODE = STRUCTURE_MODES[(index + 1) % len(STRUCTURE_MODES)]
    _push_structure_mode()
    save_audio_config()
    return STRUCTURE_MODE


def structure_setting_state(structure_mode: str, effective_mode: str):
    """``(description, badge, colour)`` for the settings modal's structure row.

    Extracted from the nested closure inside ``select_settings_picker()`` so it
    can be tested: while it lived in there the Python labels silently drifted
    away from the ratatui ones, and nothing could catch it.

    The configured mode and the effective one differ when typing downgrades
    ``blocks`` to ``inline``. In that case the row must say what is actually in
    force rather than advertising the configured value - the modal previously
    read "Bullets on their own lines (typed text stays inline)", which claims a
    formatting the engine had already refused. ``tui-rs/src/settings_picker.rs``
    had this right, so Python is being brought into line with Rust, not the
    reverse. ``tests/shared/test_config_sync.py`` holds the two together.
    """
    if structure_mode == "off":
        return "Flat prose (no list formatting)", "[OFF]", "dim white"
    if structure_mode == "inline":
        return "Bullets on one line: - one. - two.", "[INLINE]", "cyan"
    if effective_mode != structure_mode:
        return "Typed text stays inline", "[PASTE]", "yellow"
    return "Bullets on their own lines", "[BLOCKS]", "green"


# ---------------------------------------------------------------------------
# Optional on-device formatter (the formatter design plan)
# ---------------------------------------------------------------------------

def normalize_formatter_enabled(value) -> str:
    """Map a user value onto ``off``/``on``; unknown means ``off``.

    The opposite of ``cleanup_mode``, and deliberately so: this setting is off by
    default, so a typo must not switch a language model on by accident.
    """
    if value is None:
        return "off"
    text = str(value).strip().lower()
    return "on" if text in ("on", "true", "yes", "enabled", "1") else "off"


def normalize_formatter_style(value) -> str:
    text = str(value).strip().lower().replace("_", "-") if value is not None else ""
    return text if text in FORMATTER_STYLES else "semi-formal"


def normalize_formatter_context(value) -> str:
    text = str(value).strip().lower() if value is not None else ""
    return text if text in FORMATTER_CONTEXTS else "general"


def normalize_formatter_model(value) -> str:
    """A model id, validated against :data:`FORMATTER_MODELS`.

    An unknown or empty value falls back to the shipped default **with a warning**,
    following `_load_model_backend`'s pattern rather than the structure-mode one.
    This setting names *what to load*, so a typo should name the default and carry
    on; silently disabling the feature would look like the formatter had stopped
    working rather than like a bad config value.
    """
    fallback = FORMATTER_DEFAULT_MODEL
    if value is None:
        return fallback
    text = str(value).strip().lower()
    if not text:
        return fallback
    if text not in FORMATTER_MODELS:
        logger.warning(
            "Unknown formatter model %r; using %r (known: %s)",
            text, fallback, ", ".join(FORMATTER_MODELS))
        return fallback
    return text


def formatter_model_display_name(model=None) -> str:
    """The human label for a formatter model id.

    The machine id (``s1-mini``) stays the stored config value; every surface
    that *names* the model shows the licence-required label (``"S1-mini" by
    "Superwhisper"``). It is read out of the model registry's own
    ``display_name`` so the settings row, the status reply and the model
    download path cannot drift apart.
    """
    model = normalize_formatter_model(FORMATTER_MODEL if model is None else model)
    try:
        from model_download import MODELS, registry_name_for_model
        registry_key = registry_name_for_model(model)
        if registry_key is not None:
            return MODELS[registry_key].display_name
    except Exception:
        logger.debug("formatter display-name lookup failed", exc_info=True)
    return model


def get_formatter() -> str:
    """The configured formatter mode ("off"/"on")."""
    return FORMATTER


def get_formatter_model() -> str:
    return FORMATTER_MODEL


def get_formatter_style() -> str:
    return FORMATTER_STYLE


def get_formatter_context() -> str:
    return FORMATTER_CONTEXT


def get_effective_formatter() -> str:
    """What the pipeline will actually do, which is not always what was configured.

    ``cleanup_mode: off`` promises that nothing is deleted, and the formatter's
    entire contract is deleting fillers and retracted words. It therefore cannot
    run there however the user set ``formatter``. Reporting both values is what
    stops a silently-inert setting from looking like a broken feature.
    """
    if FORMATTER != "on":
        return "off"
    return "off" if CLEANUP_MODE == "off" else "on"


def _push_formatter_settings() -> dict:
    """Publish the formatter settings to the post-processor; never saves."""
    try:
        from post_processor import set_formatter_settings
        return set_formatter_settings(
            enabled=(FORMATTER == "on"), model=FORMATTER_MODEL,
            style=FORMATTER_STYLE, context=FORMATTER_CONTEXT,
        )
    except Exception:
        return {}


def set_formatter(value) -> str:
    """Set and persist the formatter mode; keeps the post-processor in sync."""
    global FORMATTER
    FORMATTER = normalize_formatter_enabled(value)
    _push_formatter_settings()
    save_audio_config()
    return FORMATTER


def dictation_history_setting_state(value):
    if value == "on":
        return "Saves local audio + text (1 GiB limit)", "[ON]", "green"
    return "Off: no dictation history saved", "[OFF]", "dim white"


def get_dictation_history() -> str:
    return DICTATION_HISTORY


def set_dictation_history(value) -> str:
    global DICTATION_HISTORY
    value = str(value).strip().lower()
    if value not in ("off", "on"):
        raise ValueError("dictation history must be off or on")
    DICTATION_HISTORY = value
    save_audio_config()
    return value


def toggle_dictation_history() -> str:
    return set_dictation_history("off" if DICTATION_HISTORY == "on" else "on")


def live_preview_setting_state(value):
    if value == "on":
        return "Shows words in the recording box as you speak (Linux, more CPU)", "[ON]", "green"
    return "Off: plain recording box", "[OFF]", "dim white"


def get_live_preview() -> str:
    return LIVE_PREVIEW


def set_live_preview(value) -> str:
    global LIVE_PREVIEW
    global VISUALIZER
    value = str(value).strip().lower()
    if value not in ("off", "on"):
        raise ValueError("live preview must be off or on")
    LIVE_PREVIEW = value
    save_audio_config()
    return value


def toggle_live_preview() -> str:
    return set_live_preview("off" if LIVE_PREVIEW == "on" else "on")


VOCABULARY_TITLES = {"tech": "Tech", "medical": "Medical", "government": "Government"}
VOCABULARY_EXAMPLES = {"tech": "sudo, kubectl, nginx", "medical": "EKG, HIPAA, A1c",
                       "government": "FEMA, FedRAMP, FOIA"}


def _clean_vocabulary(value) -> str:
    """"tech,medical" from a string or list; unknown names are dropped."""
    parts = value if isinstance(value, (list, tuple)) else str(value).split(",")
    wanted = {str(p).strip().lower() for p in parts}
    return ",".join(n for n in VOCABULARY_TITLES if n in wanted) or "none"


def _apply_vocabulary():
    import post_processor
    post_processor.set_vocabulary_packs(VOCABULARY.split(","))


def get_vocabulary() -> str:
    return VOCABULARY


def set_vocabulary(value) -> str:
    global VOCABULARY
    parts = value if isinstance(value, (list, tuple)) else str(value).split(",")
    unknown = [p for p in (str(p).strip().lower() for p in parts)
               if p and p != "none" and p not in VOCABULARY_TITLES]
    if unknown:
        raise ValueError("vocabulary must be none or a list of tech, medical, government")
    VOCABULARY = _clean_vocabulary(value)
    _apply_vocabulary()
    save_audio_config()
    return VOCABULARY


def toggle_vocabulary_pack(name) -> str:
    return set_vocabulary(sorted(set(VOCABULARY.split(",")) ^ {name} - {"none"}))


def vocabulary_setting_state(name, value):
    if name in value.split(","):
        return f"Corrects terms like {VOCABULARY_EXAMPLES[name]}", "[ON]", "green"
    return f"Off: terms like {VOCABULARY_EXAMPLES[name]}", "[OFF]", "dim white"


VISUALIZER_CHOICES = ("off", "wave", "bars", "pulse")


def visualizer_setting_state(value):
    if value == "off":
        return "Off: plain recording box", "[OFF]", "dim white"
    described = {"wave": "a scrolling waveform", "bars": "equaliser bars",
                 "pulse": "a pulsing beam"}[value]
    return f"Moves with your voice: {described} (Linux)", f"[{value.upper()}]", "green"


def get_visualizer() -> str:
    return VISUALIZER


def set_visualizer(value) -> str:
    global VISUALIZER
    value = str(value).strip().lower()
    if value not in VISUALIZER_CHOICES:
        raise ValueError("visualizer must be off, wave, bars or pulse")
    VISUALIZER = value
    save_audio_config()
    return value


def cycle_visualizer() -> str:
    following = (VISUALIZER_CHOICES.index(VISUALIZER) + 1) % len(VISUALIZER_CHOICES)
    return set_visualizer(VISUALIZER_CHOICES[following])


def final_pass_setting_state(value):
    if value == "on":
        return "Re-reads the whole recording on release: slower, fewer stray periods", "[ON]", "green"
    if value == "off":
        return "Off: fastest, no re-checking", "[OFF]", "dim white"
    return "Auto: full pass with a GPU, else re-check pauses", "[AUTO]", "cyan"


def get_final_pass() -> str:
    return FINAL_PASS


def final_pass_active() -> bool:
    """Whether this machine runs the final pass with the current setting."""
    if FINAL_PASS == "auto":
        try:
            return get_device() == "cuda"
        except Exception:
            return False
    return FINAL_PASS == "on"


def set_final_pass(value) -> str:
    global FINAL_PASS
    value = str(value).strip().lower()
    if value not in FINAL_PASS_MODES:
        raise ValueError("final pass must be auto, on or off")
    FINAL_PASS = value
    save_audio_config()
    return value


def cycle_final_pass() -> str:
    index = FINAL_PASS_MODES.index(FINAL_PASS)
    return set_final_pass(FINAL_PASS_MODES[(index + 1) % len(FINAL_PASS_MODES)])


def toggle_formatter() -> str:
    """Cycle off -> on -> off and persist."""
    return set_formatter("off" if FORMATTER == "on" else "on")


def set_formatter_model(value) -> str:
    global FORMATTER_MODEL
    FORMATTER_MODEL = normalize_formatter_model(value)
    _push_formatter_settings()
    save_audio_config()
    return FORMATTER_MODEL


def cycle_formatter_model() -> str:
    index = FORMATTER_MODELS.index(FORMATTER_MODEL) if FORMATTER_MODEL in FORMATTER_MODELS else -1
    return set_formatter_model(FORMATTER_MODELS[(index + 1) % len(FORMATTER_MODELS)])


def set_formatter_style(value) -> str:
    global FORMATTER_STYLE
    FORMATTER_STYLE = normalize_formatter_style(value)
    _push_formatter_settings()
    save_audio_config()
    return FORMATTER_STYLE


def cycle_formatter_style() -> str:
    index = FORMATTER_STYLES.index(FORMATTER_STYLE) if FORMATTER_STYLE in FORMATTER_STYLES else 0
    return set_formatter_style(FORMATTER_STYLES[(index + 1) % len(FORMATTER_STYLES)])


def set_formatter_context(value) -> str:
    global FORMATTER_CONTEXT
    FORMATTER_CONTEXT = normalize_formatter_context(value)
    _push_formatter_settings()
    save_audio_config()
    return FORMATTER_CONTEXT


def cycle_formatter_context() -> str:
    index = FORMATTER_CONTEXTS.index(FORMATTER_CONTEXT) if FORMATTER_CONTEXT in FORMATTER_CONTEXTS else 0
    return set_formatter_context(FORMATTER_CONTEXTS[(index + 1) % len(FORMATTER_CONTEXTS)])


def formatter_setting_state(enabled: str):
    """``(description, badge, colour)`` for the settings modal's formatter row.

    The labels are mirrored in ``tui-rs/src/settings_picker.rs`` and held
    together by a source-level parity guard, exactly as the structure row is.
    """
    if enabled != "on":
        return "Off: fast cleanup; enabling may delay text", "[OFF]", "dim white"
    return "Local rewrite; may delay text by several seconds", "[ON]", "green"


def formatter_model_setting_state(model: str = FORMATTER_MODEL):
    return f"Model: {formatter_model_display_name(model)}", "[MODEL]", "cyan"


def formatter_style_setting_state(style: str = FORMATTER_STYLE):
    notes = {
        "casual": "informal",
        "semi-casual": "work chat",
        "semi-formal": "pro grammar",
        "formal": "expands",
    }
    note = notes.get(style, "style")
    return f"Writing style: {style} ({note})", "[STYLE]", "cyan"


def formatter_context_setting_state(context: str = FORMATTER_CONTEXT):
    note = "greeting/signoff" if context == "email" else "standard prose"
    return f"Context: {context} ({note})", "[CONTEXT]", "cyan"


def normalize_cleanup_mode(value) -> str:
    """Canonicalise a cleanup mode; the post-processor owns the alias table."""
    try:
        from post_processor import normalize_cleanup_mode as post_normalize
        return post_normalize(value)
    except Exception:
        return "full"


def get_cleanup_mode() -> str:
    """The configured cleanup mode ("off"/"artifacts"/"full")."""
    return CLEANUP_MODE


def _push_cleanup_mode() -> str:
    """Publish the cleanup mode to the post-processor; never saves."""
    try:
        from post_processor import set_cleanup_mode as post_set_cleanup
        post_set_cleanup(CLEANUP_MODE)
    except Exception:
        pass
    return CLEANUP_MODE


def set_cleanup_mode(mode) -> str:
    """Set and persist the cleanup mode; keeps the post-processor in sync."""
    global CLEANUP_MODE
    CLEANUP_MODE = normalize_cleanup_mode(mode)
    _push_cleanup_mode()
    save_audio_config()
    return CLEANUP_MODE


def toggle_cleanup_mode() -> str:
    """Cycle off -> artifacts -> full -> off and persist."""
    global CLEANUP_MODE
    index = CLEANUP_MODES.index(CLEANUP_MODE) if CLEANUP_MODE in CLEANUP_MODES else 0
    CLEANUP_MODE = CLEANUP_MODES[(index + 1) % len(CLEANUP_MODES)]
    _push_cleanup_mode()
    save_audio_config()
    return CLEANUP_MODE


# ---------------------------------------------------------------------------
# Meeting mode (the diarization design plan sec 5.2)
# ---------------------------------------------------------------------------
# Meeting mode is a second capture lifecycle. Everything here is only the
# *setting*: whether the feature may run at all, and how much audio the spill
# buffer may hold in memory. The capture itself lives in
# ``voice_transcriber.meeting`` and is owned by the engine; these settings are
# read at ``meeting-start`` time. With MEETING == "off" the dictation path is
# untouched, which is what keeps the dictation SLA provably unaffected.

def normalize_meeting(value) -> str:
    """Map a user value onto ``off``/``on``; unknown means ``off``.

    Fail-safe off, like the formatter: this gates a feature that opens the
    microphone for hours, so a typo must not switch it on by accident.
    """
    if value is None:
        return "off"
    text = str(value).strip().lower()
    return "on" if text in ("on", "true", "yes", "enabled", "1") else "off"


def get_meeting() -> str:
    """The configured meeting-mode toggle ("off"/"on")."""
    return MEETING


def set_meeting(mode) -> str:
    """Set and persist the meeting-mode toggle."""
    global MEETING
    MEETING = normalize_meeting(mode)
    save_audio_config()
    return MEETING


def toggle_meeting() -> str:
    """Cycle off -> on -> off and persist."""
    global MEETING
    index = MEETING_MODES.index(MEETING) if MEETING in MEETING_MODES else 0
    MEETING = MEETING_MODES[(index + 1) % len(MEETING_MODES)]
    save_audio_config()
    return MEETING


def meeting_setting_state(meeting_mode: str):
    """``(description, badge, colour)`` for the settings modal's meeting row.

    Extracted so the Rich and ratatui labels can be held together by a
    source-level parity guard, the same way ``structure_setting_state`` is.
    """
    if normalize_meeting(meeting_mode) == "on":
        return "Long, non-injecting capture", "[ON]", "green"
    return "Off: dictation only", "[OFF]", "dim white"


def normalize_meeting_spill_minutes(value) -> int:
    """Map the spill knob onto a safe integer (delegates to the meeting module)."""
    from voice_transcriber import meeting as _meeting
    return _meeting.normalize_spill_minutes(value)


def get_meeting_spill_minutes() -> int:
    """The configured in-memory spill threshold, in minutes."""
    return MEETING_SPILL_MINUTES


def set_meeting_spill_minutes(value) -> int:
    """Set and persist the spill threshold; unknown values keep the default."""
    global MEETING_SPILL_MINUTES
    MEETING_SPILL_MINUTES = normalize_meeting_spill_minutes(value)
    save_audio_config()
    return MEETING_SPILL_MINUTES


def cycle_meeting_spill_minutes() -> int:
    """Cycle through the shipped spill choices and persist."""
    global MEETING_SPILL_MINUTES
    choices = MEETING_SPILL_CHOICES
    index = choices.index(MEETING_SPILL_MINUTES) if MEETING_SPILL_MINUTES in choices else 0
    MEETING_SPILL_MINUTES = choices[(index + 1) % len(choices)]
    save_audio_config()
    return MEETING_SPILL_MINUTES


def meeting_spill_setting_state(minutes: int):
    """``(description, badge, colour)`` for the spill-threshold row."""
    minutes = normalize_meeting_spill_minutes(minutes)
    return f"Spills to disk past {minutes} min", "[SPILL]", "cyan"


# -- diarization (speaker labels for meeting mode) -------------------------
# The diarization *mode* is hot (it only decides whether to run the pass); the
# *model* is startup-loaded, like model_backend. The values here are the
# settings only - the pass itself lives in ``diarize.py`` and is wired into the
# meeting pipeline by the engine.

def normalize_diarization(value) -> str:
    """Map a user value onto ``off``/``on``; unknown means ``off``.

    Fail-safe off: the pass loads a model, so a typo must not turn it on by
    accident (the same policy as ``normalize_meeting``).
    """
    if value is None:
        return "off"
    text = str(value).strip().lower()
    return "on" if text in ("on", "true", "yes", "enabled", "1") else "off"


def get_diarization() -> str:
    """The configured diarization toggle ("off"/"on")."""
    return DIARIZATION


def set_diarization(mode) -> str:
    """Set and persist the diarization toggle."""
    global DIARIZATION
    DIARIZATION = normalize_diarization(mode)
    save_audio_config()
    return DIARIZATION


def toggle_diarization() -> str:
    """Cycle off -> on -> off and persist."""
    global DIARIZATION
    index = DIARIZATION_MODES.index(DIARIZATION) if DIARIZATION in DIARIZATION_MODES else 0
    DIARIZATION = DIARIZATION_MODES[(index + 1) % len(DIARIZATION_MODES)]
    save_audio_config()
    return DIARIZATION


def diarization_setting_state(mode: str):
    """``(description, badge, colour)`` for the settings modal's speaker row."""
    if normalize_diarization(mode) == "on":
        return "Labels who said what in meeting transcripts", "[ON]", "green"
    return "Off: one speaker per transcript", "[OFF]", "dim white"


def normalize_diarization_speakers(value):
    """Canonicalise the speaker-count hint: ``"auto"`` or an int in 2..8.

    An out-of-range or unparseable value keeps auto-detection rather than
    guessing a count, because a wrong hint is more damaging than none.
    """
    if value is None or isinstance(value, bool):
        return "auto"
    if isinstance(value, int):
        return value if 2 <= value <= 8 else "auto"
    text = str(value).strip().lower()
    if text in ("", "auto", "none"):
        return "auto"
    try:
        num = int(text)
    except (TypeError, ValueError):
        return "auto"
    return num if 2 <= num <= 8 else "auto"


def get_diarization_speakers():
    """The configured speaker-count hint: ``"auto"`` or an int."""
    return DIARIZATION_SPEAKERS


def set_diarization_speakers(value):
    """Set and persist the speaker-count hint; unknown values mean auto."""
    global DIARIZATION_SPEAKERS
    DIARIZATION_SPEAKERS = normalize_diarization_speakers(value)
    save_audio_config()
    return DIARIZATION_SPEAKERS


def cycle_diarization_speakers():
    """Cycle auto -> 2 -> 3 ... -> 8 -> auto and persist."""
    global DIARIZATION_SPEAKERS
    current = normalize_diarization_speakers(DIARIZATION_SPEAKERS)
    choices = DIARIZATION_SPEAKER_CHOICES
    index = choices.index(current) if current in choices else 0
    DIARIZATION_SPEAKERS = choices[(index + 1) % len(choices)]
    save_audio_config()
    return DIARIZATION_SPEAKERS


def diarization_speakers_setting_state(value):
    """``(description, badge, colour)`` for the speaker-count row."""
    value = normalize_diarization_speakers(value)
    if value == "auto":
        return "Auto-detect the speaker count", "[AUTO]", "cyan"
    return f"Expecting {value} speakers", f"[{value}]", "cyan"


def normalize_diarization_model(value) -> str:
    """A registry model id, validated against :data:`DIARIZATION_MODELS`.

    Unknown values warn and fall back to the shipped default (the
    ``normalize_formatter_model`` policy): the setting names *what to load*, so a
    typo should name the default and carry on rather than silently switching the
    feature off and looking like a broken model.
    """
    fallback = DIARIZATION_DEFAULT_MODEL
    if value is None:
        return fallback
    text = str(value).strip().lower()
    if not text:
        return fallback
    if text not in DIARIZATION_MODELS:
        logger.warning(
            "Unknown diarization model %r; using %r (known: %s)",
            text, fallback, ", ".join(DIARIZATION_MODELS))
        return fallback
    return text


def get_diarization_model() -> str:
    return DIARIZATION_MODEL


def set_diarization_model(value) -> str:
    global DIARIZATION_MODEL
    DIARIZATION_MODEL = normalize_diarization_model(value)
    save_audio_config()
    return DIARIZATION_MODEL


def cycle_diarization_model() -> str:
    index = DIARIZATION_MODELS.index(DIARIZATION_MODEL) if DIARIZATION_MODEL in DIARIZATION_MODELS else -1
    return set_diarization_model(DIARIZATION_MODELS[(index + 1) % len(DIARIZATION_MODELS)])


def diarization_model_setting_state(model: str = DIARIZATION_MODEL):
    return f"Model: {model}", "[MODEL]", "cyan"


# -- meeting artifact: output location, form, and the speakers map --------
# The output directory and form are app *config* (settings modal + config file +
# control verb). The speakers map is transcript *metadata* and deliberately NOT
# here: it is edited live from the meeting screen. See the hooks below.

def get_meeting_output_dir() -> str:
    """The configured transcript directory (repo-relative by default)."""
    return MEETING_OUTPUT_DIR


def set_meeting_output_dir(value) -> str:
    """Set and persist the transcript directory; empty means the default."""
    global MEETING_OUTPUT_DIR
    text = str(value).strip() if value is not None else ""
    MEETING_OUTPUT_DIR = text or "meetings"
    save_audio_config()
    return MEETING_OUTPUT_DIR


def meeting_output_dir_setting_state(path: str = MEETING_OUTPUT_DIR):
    return f"Saved to {path}", "[DIR]", "cyan"


def normalize_meeting_output_format(value) -> str:
    """Canonicalise the artifact form; unknown values fall back to ``text``.

    Fail safe to the shipped form: a typo must not produce a format the user did
    not ask for (mirroring ``normalize_cleanup_mode``'s fallback-to-shipped
    policy, not the formatter's fallback-to-default).
    """
    text = str(value).strip().lower() if value is not None else ""
    if text in ("md", "markdown"):
        return "markdown"
    if text == "json":
        return "json"
    return "text"


def get_meeting_output_format() -> str:
    """The configured transcript form ("text"/"json"/"markdown")."""
    return MEETING_OUTPUT_FORMAT


def set_meeting_output_format(value) -> str:
    global MEETING_OUTPUT_FORMAT
    MEETING_OUTPUT_FORMAT = normalize_meeting_output_format(value)
    save_audio_config()
    return MEETING_OUTPUT_FORMAT


def cycle_meeting_output_format() -> str:
    global MEETING_OUTPUT_FORMAT
    index = (MEETING_OUTPUT_FORMATS.index(MEETING_OUTPUT_FORMAT)
             if MEETING_OUTPUT_FORMAT in MEETING_OUTPUT_FORMATS else 0)
    MEETING_OUTPUT_FORMAT = MEETING_OUTPUT_FORMATS[(index + 1) % len(MEETING_OUTPUT_FORMATS)]
    save_audio_config()
    return MEETING_OUTPUT_FORMAT


def meeting_output_format_setting_state(fmt: str = MEETING_OUTPUT_FORMAT):
    return f"Transcript form: {normalize_meeting_output_format(fmt)}", "[FORM]", "cyan"


# -- the speakers map (transcript metadata, not app config) ---------------
# This is the one editable thing that is NOT in the settings modal, on purpose:
# a speaker name is metadata about one meeting's transcript, not a setting of
# the app. It is edited live from the meeting screen (the ``s`` key) and read by
# the pipeline when it renders labels. The engine registers the hooks so the
# modal-layer editor can read and write the engine's list without importing it.

def normalize_speaker_names(value) -> list:
    """Coerce a value into an ordered list of non-empty speaker names.

    Accepts a list/tuple of names or a comma-separated string (the control-API
    form). Whitespace is stripped and empty entries dropped, so a trailing comma
    cannot create a nameless slot that would swallow a speaker.
    """
    if value is None:
        return []
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return []
    names: list = []
    for item in items:
        text = str(item).strip()
        if text:
            names.append(text)
    return names


def add_speaker_name(names, name, index=None) -> list:
    """Return ``names`` with ``name`` inserted (at ``index``, or appended)."""
    result = list(names)
    text = str(name).strip()
    if not text:
        return result
    if index is None or index >= len(result):
        result.append(text)
    else:
        result.insert(max(0, int(index)), text)
    return result


def rename_speaker_name(names, index, name) -> list:
    """Return ``names`` with the entry at ``index`` replaced (blank clears it)."""
    result = list(names)
    if not 0 <= int(index) < len(result):
        return result
    result[int(index)] = str(name).strip()
    return result


def remove_speaker_name(names, index) -> list:
    result = list(names)
    if 0 <= int(index) < len(result):
        del result[int(index)]
    return result


def move_speaker_name(names, index, delta) -> list:
    """Return ``names`` with the entry moved by ``delta`` slots (clamped)."""
    result = list(names)
    idx = int(index)
    if not 0 <= idx < len(result):
        return result
    target = max(0, min(len(result) - 1, idx + int(delta)))
    if target != idx:
        result.insert(target, result.pop(idx))
    return result


#: Hooks the engine registers so the meeting screen can read/write the map.
_SPEAKER_HOOKS = {"get": None, "set": None}


def register_speaker_hooks(get=None, set=None) -> None:  # noqa: A002 - mirrors set_* setters
    """Let the meeting-screen editor reach the engine's live speakers map."""
    _SPEAKER_HOOKS["get"] = get
    _SPEAKER_HOOKS["set"] = set


def get_speaker_names() -> list:
    """The live speakers map from the engine, or an empty list if unwired."""
    hook = _SPEAKER_HOOKS.get("get")
    return list(hook()) if callable(hook) else []


def set_speaker_names(names):
    """Replace the live speakers map through the engine hook."""
    hook = _SPEAKER_HOOKS.get("set")
    if callable(hook):
        hook(normalize_speaker_names(names))
        return True
    return False


def meeting_elapsed_label(seconds) -> str:
    """``MM:SS`` (or ``H:MM:SS`` past an hour) for the meeting timer."""
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        total = 0
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


#: Hooks the engine registers so the settings modal can start/stop a capture.
#: The capture needs the microphone and the TUI, so it is owned by the engine;
#: the modal only needs a way to ask for a toggle and read a status snapshot.
_MEETING_HOOKS = {"toggle": None, "status": None}


def register_meeting_hooks(toggle=None, status=None) -> None:
    """Let the engine expose its meeting capture to the settings modal."""
    _MEETING_HOOKS["toggle"] = toggle
    _MEETING_HOOKS["status"] = status


def meeting_capture_status():
    """The live meeting status from the engine, or ``None`` if unwired."""
    hook = _MEETING_HOOKS.get("status")
    return hook() if callable(hook) else None


def toggle_meeting_capture():
    """Ask the engine to start or stop a meeting capture (settings modal action)."""
    hook = _MEETING_HOOKS.get("toggle")
    if callable(hook):
        hook()
        return True
    return False


def set_number_digits(value):
    """Set number formatting mode; keeps post-processor in sync.

    Accepts a mode string ("auto"/"digits"/"words") or a backwards-compatible
    boolean (True -> "digits", False -> "words").
    """
    global NUMBER_DIGITS, NUMBER_MODE
    NUMBER_MODE = _normalize_number_mode(value)
    NUMBER_DIGITS = NUMBER_MODE != "words"
    if "VT_NUMBER_DIGITS" in os.environ:
        os.environ["VT_NUMBER_DIGITS"] = NUMBER_MODE
    try:
        from post_processor import set_number_digits_mode
        set_number_digits_mode(NUMBER_MODE)
    except Exception:
        pass


def set_serial_collapse(enabled):
    """Set whether serial numbers / codes / NATO strings collapse into one token."""
    global SERIAL_COLLAPSE
    if isinstance(enabled, str):
        SERIAL_COLLAPSE = enabled.strip().lower() in ("1", "true", "yes", "on", "collapsed", "collapse")
    else:
        SERIAL_COLLAPSE = bool(enabled)
    try:
        from post_processor import set_serial_collapse as post_set_serial_collapse
        post_set_serial_collapse(SERIAL_COLLAPSE)
    except Exception:
        pass
    return SERIAL_COLLAPSE


def toggle_serial_collapse() -> bool:
    """Flip serial collapsing on/off; returns the new state."""
    return set_serial_collapse(not SERIAL_COLLAPSE)


def set_spell_command(enabled):
    """Enable/disable the verbal 'spell' command."""
    global SPELL_COMMAND
    if isinstance(enabled, str):
        SPELL_COMMAND = enabled.strip().lower() in ("1", "true", "yes", "on")
    else:
        SPELL_COMMAND = bool(enabled)
    try:
        from post_processor import set_spell_command as post_set_spell_command
        post_set_spell_command(SPELL_COMMAND)
    except Exception:
        pass
    return SPELL_COMMAND


def toggle_spell_command() -> bool:
    """Flip the verbal spell command on/off; returns the new state."""
    return set_spell_command(not SPELL_COMMAND)


def cycle_number_mode() -> str:
    """Cycle AUTO -> DIGITS -> WORDS -> AUTO; returns the new mode."""
    global NUMBER_MODE
    order = ("auto", "digits", "words")
    idx = order.index(NUMBER_MODE) if NUMBER_MODE in order else 0
    set_number_digits(order[(idx + 1) % len(order)])
    return NUMBER_MODE


def set_middle_click_enabled(enabled):
    """Runtime toggle for middle click hold push-to-talk mode."""
    global MIDDLE_CLICK_ENABLED
    global MIDDLE_CLICK_LATCH_ENABLED
    MIDDLE_CLICK_ENABLED = bool(enabled)
    if MIDDLE_CLICK_ENABLED:
        MIDDLE_CLICK_LATCH_ENABLED = False
    _push_mouse_settings()


def _push_mouse_settings():
    try:
        import hotkeys
        if not hotkeys.set_global_middle_click_latch(
                MIDDLE_CLICK_LATCH_ENABLED, MIDDLE_CLICK_ENABLED or MIDDLE_CLICK_LATCH_ENABLED):
            raise ValueError("Stationary middle-button dictation is unavailable")
    except ValueError:
        raise
    except Exception:
        pass


def set_middle_click_latch(enabled):
    global MIDDLE_CLICK_LATCH_ENABLED, MIDDLE_CLICK_ENABLED
    import hal
    if enabled and not hal.supports_middle_click_latch():
        raise ValueError("Stationary middle-button dictation is currently Linux-only")
    previous = MIDDLE_CLICK_LATCH_ENABLED, MIDDLE_CLICK_ENABLED
    MIDDLE_CLICK_LATCH_ENABLED = bool(enabled)
    if enabled:
        MIDDLE_CLICK_ENABLED = False
    try:
        _push_mouse_settings()
    except Exception:
        MIDDLE_CLICK_LATCH_ENABLED, MIDDLE_CLICK_ENABLED = previous
        raise


def set_hotkey_binds(binds):
    """Replace the push-to-talk binds at runtime (loads + live manager).

    ``binds`` is anything :func:`keybinds.parse_binds` accepts: a chord string
    (``"ctrl+shift"``), a list of them, or ``{"keys": [...], "action": ...}``
    mappings. Raises :class:`keybinds.KeybindError` for an unusable chord so the
    control API and the settings prompt can report a real message rather than
    silently ignoring the request. Persisting is the caller's job, matching
    every other setter here.
    """
    global HOTKEY_BINDS
    HOTKEY_BINDS = keybinds.parse_binds(binds)
    try:
        import hotkeys
        hotkeys.set_global_binds(HOTKEY_BINDS)
    except Exception:
        pass
    return HOTKEY_BINDS


def get_dictionary():
    """Get currently active custom word/phrase replacement dictionary."""
    try:
        from post_processor import get_custom_dictionary
        return get_custom_dictionary()
    except Exception:
        return {}


#: The theme vocabulary and the resolution of ``auto`` live in ``accent`` (the
#: Rich TUI and the ratatui binary draw the same colours; see that module).
COLOR_PALETTES = accent.COLOR_PALETTES


def effective_ui_theme() -> str:
    """The colour to paint with: ``UI_THEME`` with ``auto`` resolved.

    ``auto`` follows the desktop accent where one can be read, so every modal
    resolves through here rather than falling back to green on its own -- that
    would paint the settings panel a different colour than the status bar.
    """
    return accent.resolve(UI_THEME)


def theme_swatch_color(theme_name: str) -> str:
    """The colour a theme entry is drawn in.

    ``auto`` is shown as the colour it actually resolves to (the desktop
    accent), never as a hard-coded green: the picker previews the highlighted
    entry, so a wrong answer here is visible before the user commits to it --
    which is exactly how a preview can disagree with the screen that follows.
    """
    return accent.resolve(theme_name)


def _fuzzy_subsequence(pattern: str, target: str) -> int | None:
    p_idx = 0
    dist = 0
    p_len = len(pattern)
    for i, c in enumerate(target):
        if p_idx < p_len and c == pattern[p_idx]:
            p_idx += 1
            dist += i
    if p_idx == p_len:
        return dist
    return None


def _score_setting(query: str, title: str, keywords: str = "") -> int | None:
    if not query:
        return 0
    q = query.strip().lower()
    if not q:
        return 0
    t = title.lower()
    kw = keywords.lower()

    if t == q:
        return 1000
    name = t.split(": ", 1)[1] if ": " in t else t
    if name == q or (len(q) > 3 and q.endswith("s") and name == q[:-1]):
        return 900
    if t.startswith(q):
        return 800 - len(q)
    if name.startswith(q):
        return 750 - len(q)
    if q in t:
        return 600 - t.find(q) * 10
    if kw and q in kw:
        return 400 - kw.find(q) * 5

    dist = _fuzzy_subsequence(q, t)
    if dist is not None:
        return 200 - dist

    if kw:
        dist_kw = _fuzzy_subsequence(q, kw)
        if dist_kw is not None:
            return 100 - dist_kw

    return None


def _read_key():
    if _is_windows():
        try:
            import msvcrt
            ch = msvcrt.getwch()
            if ch in ('\x00', '\xe0'):
                ch2 = msvcrt.getwch()
                if ch2 == 'H':
                    return 'UP'
                elif ch2 == 'P':
                    return 'DOWN'
                elif ch2 == 'M':
                    return 'RIGHT'
                elif ch2 == 'K':
                    return 'LEFT'
                elif ch2 == '\x0f':
                    return 'UP'  # Shift+Tab
                return ''
            elif ch == '\x1b':
                return 'ESC'
            elif ch in ('\r', '\n'):
                return 'ENTER'
            elif ch in ('\x7f', '\x08'):
                return 'BACKSPACE'
            elif ch == '\x03':
                return 'CTRL_C'
            elif ch == '\t':
                return 'DOWN'
            return ch
        except Exception:
            return sys.stdin.read(1)

    import termios
    import tty
    import select
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
        if ch == '\x1b':
            r, _, _ = select.select([fd], [], [], 0.05)
            if r:
                ch2 = sys.stdin.read(1)
                if ch2 == '[':
                    ch3 = sys.stdin.read(1)
                    if ch3 == 'A':
                        return 'UP'
                    elif ch3 == 'B':
                        return 'DOWN'
                    elif ch3 == 'C':
                        return 'RIGHT'
                    elif ch3 == 'D':
                        return 'LEFT'
                    elif ch3 == 'Z':
                        return 'UP'  # Shift+Tab
            return 'ESC'
        elif ch in ('\r', '\n'):
            return 'ENTER'
        elif ch in ('\x7f', '\x08'):
            return 'BACKSPACE'
        elif ch == '\x03':
            return 'CTRL_C'
        elif ch == '\t':
            return 'DOWN'
        return ch
    except Exception:
        return sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def select_theme_picker(current_theme=None):
    """Interactive theme picker with fuzzy search and arrow key navigation"""
    global UI_THEME
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich import box

    palettes = [
        ("auto", "Auto", "Follow the desktop accent color"),
        ("green", "Green", "Classic emerald / forest green"),
        ("cyan", "Cyan", "Cyber electric cyan / aqua"),
        ("blue", "Blue", "Ocean royal blue / cobalt"),
        ("magenta", "Magenta", "Neon magenta / purple / violet"),
        ("yellow", "Yellow", "Solar amber / gold / warm yellow"),
        ("red", "Red", "Crimson / coral / bold red"),
        ("white", "White", "Monochrome / crisp clean white"),
    ]

    active = (current_theme or UI_THEME or "auto").lower()
    selected_idx = 0
    for i, (name, _, _) in enumerate(palettes):
        if name == active:
            selected_idx = i
            break

    query = ""
    console = Console()

    def filter_palettes(q):
        if not q.strip():
            return list(enumerate(palettes))
        q = q.strip().lower()
        scored = []
        for i, (name, label, desc) in enumerate(palettes):
            score = 0
            if name == q:
                score = 1000
            elif name.startswith(q):
                score = 800 - len(q)
            elif label.lower().startswith(q):
                score = 700 - len(q)
            elif q in name:
                score = 600 - name.find(q) * 10
            elif q in desc.lower():
                score = 400 - desc.lower().find(q) * 5
            else:
                idx = 0
                for c in name:
                    if idx < len(q) and c == q[idx]:
                        idx += 1
                if idx == len(q):
                    score = 200
            if score > 0:
                scored.append((score, i, palettes[i]))
        scored.sort(key=lambda x: -x[0])
        return [(i, p) for _, i, p in scored]

    while True:
        console.clear()
        matches = filter_palettes(query)
        if selected_idx >= len(matches):
            selected_idx = max(0, len(matches) - 1)

        preview_color = theme_swatch_color(matches[selected_idx][1][0]) if matches else theme_swatch_color(active)

        table = Table(box=None, padding=(0, 1), show_header=False)
        table.add_column("Ind", justify="right", width=2)
        table.add_column("Dot", justify="center", width=2)
        table.add_column("Name", width=10)
        table.add_column("Description", width=42)
        table.add_column("Action", width=12)

        for row_i, (_orig_i, (name, label, desc)) in enumerate(matches):
            is_sel = (row_i == selected_idx)
            is_active = (name == active)
            dot_color = theme_swatch_color(name)

            ind = "❯" if is_sel else " "
            ind_style = f"bold {dot_color}" if is_sel else "dim white"

            name_style = f"bold {dot_color}" if is_sel else ("bold white" if is_active else "white")
            desc_style = "bold white" if is_sel else "dim white"

            status = "↵ Select" if is_sel else ("[Active]" if is_active else "")
            status_style = f"bold black on {dot_color}" if is_sel else f"dim {dot_color}"

            table.add_row(
                Text(ind, style=ind_style),
                Text("●", style=dot_color),
                Text(label, style=name_style),
                Text(desc, style=desc_style),
                Text(status, style=status_style),
            )

        if not matches:
            table.add_row("", "", "No match", f"No themes match '{query}'", "")

        q_disp = query if query else "[dim]type to search (e.g. cyan, magenta)...[/dim]"
        search_panel = Panel(
            Text.from_markup(f"🔍 [bold]Filter:[/bold] [yellow]{q_disp}[/yellow]"),
            border_style=preview_color,
            box=box.ROUNDED,
            padding=(0, 1)
        )

        footer = Text.from_markup("  [cyan][↑/↓ ←/→][/cyan] Navigate   [cyan][Type][/cyan] Search   [green][Enter][/green] Apply   [red][Esc][/red] Cancel")
        main_panel = Panel(
            table,
            title="🎨  Select UI Color Theme",
            subtitle=footer,
            border_style=preview_color,
            box=box.ROUNDED,
            padding=(0, 1)
        )

        console.print(search_panel)
        console.print(main_panel)

        key = _read_key()
        if key in ('ESC', 'CTRL_C'):
            console.clear()
            return None
        elif key == 'ENTER':
            if matches:
                chosen = matches[selected_idx][1][0]
                UI_THEME = chosen
                save_audio_config()
                console.clear()
                return chosen
            console.clear()
            return None
        elif key == 'UP':
            if matches:
                selected_idx = (selected_idx - 1) % len(matches)
        elif key in ('DOWN', '\t'):
            if matches:
                selected_idx = (selected_idx + 1) % len(matches)
        elif key == 'BACKSPACE':
            query = query[:-1]
            selected_idx = 0
        elif len(key) == 1 and key.isprintable():
            query += key
            selected_idx = 0


def select_microphone_picker():
    """Interactive microphone picker with fuzzy search and arrow key navigation"""
    global INPUT_DEVICE_INDEX, PRIMARY_DEVICE_NAME, UI_THEME
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich import box

    console = Console()
    devices = get_input_devices()
    if not devices:
        return None

    selected_idx = 0
    for i, dev in enumerate(devices):
        if dev.get('is_active'):
            selected_idx = i
            break

    query = ""

    def filter_devs(q):
        if not q.strip():
            return list(enumerate(devices))
        q = q.strip().lower()
        scored = []
        for i, dev in enumerate(devices):
            score = _score_setting(q, dev['name'])
            if score is not None:
                scored.append((score, i, dev))
        scored.sort(key=lambda x: -x[0])
        return [(i, d) for _, i, d in scored]

    while True:
        console.clear()
        matches = filter_devs(query)
        if selected_idx >= len(matches):
            selected_idx = max(0, len(matches) - 1)

        theme_color = effective_ui_theme()

        table = Table(box=None, padding=(0, 1), show_header=False, expand=True)
        table.add_column("Ind", justify="right", width=2)
        table.add_column("Dot", justify="center", width=2)
        table.add_column("Name", ratio=1)
        table.add_column("Badges", justify="right", width=22)

        for row_i, (_orig_i, dev) in enumerate(matches):
            is_sel = (row_i == selected_idx)
            is_active = dev.get('is_active', False)
            is_default = dev.get('is_default', False)

            ind = "❯ " if is_sel else "  "
            ind_style = f"bold {theme_color}" if is_sel else "dim white"

            dot = "●" if is_active else "○"
            dot_style = "bold green" if is_active else "dim white"

            name_style = f"bold {theme_color}" if is_sel else ("bold white" if is_active else "white")

            badges = Text()
            if is_default:
                badges.append("[DEFAULT] ", style="bold cyan")
            if is_active:
                badges.append("[ACTIVE]", style="bold green")

            table.add_row(
                Text(ind, style=ind_style),
                Text(dot, style=dot_style),
                Text(dev['name'], style=name_style),
                badges,
            )

        if not matches:
            table.add_row("", "", f"No devices match '{query}'. Press Backspace or Esc.", "")

        q_disp = query if query else "[dim]type to search (e.g. default, usb, quadcast)...[/dim]"
        search_panel = Panel(
            Text.from_markup(f"🔍 [bold]Filter:[/bold] [yellow]{q_disp}[/yellow]"),
            border_style=theme_color,
            box=box.ROUNDED,
            padding=(0, 1),
        )

        tip = Text.from_markup(
            "  [yellow]🎙 Tip:[/yellow] [dim]Prefer the default/pipewire device; "
            "use Rescan after plugging in a microphone (live meters are in the ratatui UI)[/dim]\n"
        )

        footer = Text.from_markup(
            "  [cyan][↑/↓ ←/→][/cyan] Navigate   [cyan][Type][/cyan] Search   [green][Enter][/green] Select   [yellow][Ctrl+R][/yellow] Rescan   [red][Esc][/red] Cancel"
        )

        main_content = Table.grid(expand=True)
        main_content.add_row(tip)
        main_content.add_row(table)

        main_panel = Panel(
            main_content,
            title="🎤  Microphone Input Device",
            subtitle=footer,
            border_style=theme_color,
            box=box.ROUNDED,
            padding=(0, 1),
        )

        console.print(search_panel)
        console.print(main_panel)

        key = _read_key()
        if key in ('ESC', 'CTRL_C'):
            console.clear()
            return None
        elif key in ('\x12', 'CTRL_R') or (key in ('r', 'R') and not query):
            rescan_audio_devices()
            devices = get_input_devices()
            selected_idx = 0
            continue
        elif key == 'ENTER' or (key == ' ' and not query):
            if matches:
                chosen_dev = matches[selected_idx][1]
                PRIMARY_DEVICE_NAME = chosen_dev['name']
                INPUT_DEVICE_INDEX = chosen_dev['index']
                set_default_input_device(INPUT_DEVICE_INDEX)
                save_audio_config()
                console.clear()
                return PRIMARY_DEVICE_NAME
            console.clear()
            return None
        elif key == 'UP':
            if matches:
                selected_idx = (selected_idx - 1) % len(matches)
        elif key in ('DOWN', '\t'):
            if matches:
                selected_idx = (selected_idx + 1) % len(matches)
        elif key == 'BACKSPACE':
            query = query[:-1]
            selected_idx = 0
        elif len(key) == 1 and key.isprintable():
            query += key
            selected_idx = 0


def select_preset_picker(current_preset=None):
    """Interactive mode preset picker modal with live preview and fuzzy search."""
    global PUNCTUATION_MODE
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich import box

    presets = list(PRESET_PRESENTATIONS)

    active = get_canonical_preset_name(current_preset or PUNCTUATION_MODE)
    active_pid = {
        "full": "default",
        "no_terminal_period": "casual",
        "no_punctuation": "autocorrect",
        "aesthetic_lowercase": "aesthetic_lowercase",
        "gen_z": "gen_z",
    }.get(active, "default")

    selected_idx = 0
    for i, (pid, _, _, _, _, _) in enumerate(presets):
        if pid == active_pid:
            selected_idx = i
            break

    query = ""
    console = Console()

    def filter_presets(q):
        if not q.strip():
            return list(enumerate(presets))
        q = q.strip().lower()
        scored = []
        for i, (pid, name, _badge, desc, _preview, _color) in enumerate(presets):
            score = 0
            if pid == q or q in pid:
                score += 500
            if q in name.lower():
                score += 300
            if q in desc.lower():
                score += 200
            if score > 0:
                scored.append((score, i, presets[i]))
        scored.sort(key=lambda x: -x[0])
        return [(i, p) for _, i, p in scored]

    while True:
        console.clear()
        matches = filter_presets(query)
        if selected_idx >= len(matches):
            selected_idx = max(0, len(matches) - 1)

        eff_theme = effective_ui_theme()

        table = Table(box=None, padding=(0, 1), show_header=False, expand=True)
        table.add_column("Indicator", justify="center", width=3)
        table.add_column("Name", width=28)
        table.add_column("Badge", justify="center", width=14)
        table.add_column("Preview / Description")

        for row_idx, (_orig_idx, (pid, name, badge, desc, preview, color)) in enumerate(matches):
            is_cursor = (row_idx == selected_idx)
            is_active = (pid == active_pid)

            if is_active:
                indicator = Text("●", style=f"bold {color}")
            else:
                indicator = Text("○", style="dim white")

            name_style = f"bold {color}" if is_cursor else ("bold white" if is_active else "white")
            if is_cursor:
                name_text = Text(f"> {name}", style=name_style)
            else:
                name_text = Text(f"  {name}", style=name_style)

            badge_text = Text(badge, style=f"bold {color}" if (is_cursor or is_active) else "dim white")

            detail = Text()
            detail.append(f'"{preview}"\n', style=f"italic {color}" if is_cursor else "italic white")
            detail.append(f"  {desc}", style="dim white")

            table.add_row(indicator, name_text, badge_text, detail)

        search_text = Text("  Search: ", style="bold white")
        search_text.append(query if query else "(type to search presets)", style="cyan" if query else "dim white")
        search_panel = Panel(search_text, box=box.ROUNDED, border_style=eff_theme, padding=(0, 1))

        main_panel = Panel(
            table,
            title="[bold white]✨ Mode Preset Switcher[/bold white]",
            subtitle="[dim white]↑/↓ Navigate · Enter Select · Esc Cancel[/dim white]",
            border_style=eff_theme,
            box=box.ROUNDED,
            padding=(0, 1),
        )

        console.print(search_panel)
        console.print(main_panel)

        key = _read_key()
        if key in ("ESC", "CTRL_C", "q", "Q"):
            console.clear()
            return None
        elif key == "ENTER":
            if matches:
                chosen = matches[selected_idx][1][0]
                canon = PRESET_CANON_BY_SWITCHER_ID.get(chosen, "full")
                set_punctuation_mode(canon)
                save_audio_config()
                console.clear()
                return canon
            console.clear()
            return None
        elif key == "UP":
            if matches:
                selected_idx = (selected_idx - 1) % len(matches)
        elif key in ("DOWN", "\t"):
            if matches:
                selected_idx = (selected_idx + 1) % len(matches)
        elif key == "BACKSPACE":
            query = query[:-1]
            selected_idx = 0
        elif len(key) == 1 and key.isprintable():
            query += key
            selected_idx = 0


def select_settings_picker():
    """Interactive settings picker modal with live in-place toggling and fuzzy search."""
    global INPUT_DEVICE_INDEX, PRIMARY_DEVICE_NAME, SECONDARY_DEVICE_NAME, OVERRIDE_MODE
    global MODEL_BACKEND, IS_MUTED, SOUND_THEME, AUTO_TYPE
    global UI_THEME, NUMBER_DIGITS, NUMBER_MODE, MIDDLE_CLICK_ENABLED, KEEP_BLUETOOTH_HANDSFREE
    global AUTO_TYPE_TRAILING_SPACE, AUTO_TYPE_AUTO_PUNCTUATE, OUTPUT_MODE, PUNCTUATION_MODE

    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich import box

    console = Console()
    reset_done = False
    defaults_done = False
    mic_rescan = None
    confirm_defaults = False
    query = ""
    selected_idx = 0

    current_menu = "main"

    def _settings_snapshot():
        """The values this modal can change, for detecting a no-op close."""
        return (
            INPUT_DEVICE_INDEX, PRIMARY_DEVICE_NAME, SECONDARY_DEVICE_NAME,
            OVERRIDE_MODE, MODEL_BACKEND, IS_MUTED, SOUND_THEME, AUTO_TYPE,
            OUTPUT_MODE, AUTO_TYPE_TRAILING_SPACE, AUTO_TYPE_AUTO_PUNCTUATE,
            NUMBER_MODE, SERIAL_COLLAPSE, SPELL_COMMAND, TYPING_WPM,
            PUNCTUATION_MODE, STRUCTURE_MODE, CLEANUP_MODE, FORMATTER,
            DICTATION_HISTORY, FINAL_PASS, LIVE_PREVIEW, VISUALIZER, VOCABULARY,
            FORMATTER_MODEL, FORMATTER_STYLE, FORMATTER_CONTEXT, MEETING,
            MEETING_SPILL_MINUTES, DIARIZATION, DIARIZATION_SPEAKERS,
            DIARIZATION_MODEL, MEETING_OUTPUT_DIR, MEETING_OUTPUT_FORMAT,
            MIDDLE_CLICK_ENABLED, KEEP_BLUETOOTH_HANDSFREE, UI_THEME,
            MIDDLE_CLICK_LATCH_ENABLED,
            tuple((b.keys, b.action) for b in keybinds.parse_binds(HOTKEY_BINDS)),
        )

    initial_settings = _settings_snapshot()

    MAIN_SETTINGS_DEFS = [
        {
            "id": "microphone",
            "icon": "🎙️ ",
            "title": "Audio: Microphone",
            "keywords": "mic mics microphone microphones audio device input hardware primary secondary",
        },
        {
            "id": "sound_mute",
            "icon": "🔊 ",
            "title": "Audio: Sound Cues",
            "keywords": "sound effects mute volume chimes audio audio cues notify silent audio sounds",
        },
        {
            "id": "dictation_history",
            "icon": "•",
            "title": "Data: Dictation History",
            "keywords": "history audio transcript correction dataset local privacy recording log flac",
        },
        {
            "id": "live_preview",
            "icon": "•",
            "title": "Display: Live Preview",
            "keywords": "live preview transcript overlay words while recording streaming box",
        },
        {
            "id": "visualizer",
            "icon": "•",
            "title": "Display: Visualizer",
            "keywords": "audio visualizer waveform bars pulse voice level animation recording box",
        },
        {
            "id": "final_pass",
            "icon": "•",
            "title": "Accuracy: Final Pass",
            "keywords": "accuracy second pass whole recording periods punctuation gpu cpu slow",
        },
        {
            "id": "middle_click",
            "icon": "🖱️ ",
            "title": "Hotkey: Mouse (PTT)",
            "keywords": "middle click mouse hotkey push to talk button hold ptt",
        },
        {
            "id": "middle_click_latch", "icon": "•",
            "title": "Hotkey: Mouse (Hands-free)",
            "keywords": "mouse middle button trackpoint stationary latch hold release scroll hands free",
        },
        {
            "id": "hotkey_menu",
            "icon": "▸ ",
            "title": "Menu: Hotkeys",
            "keywords": "hotkey keys keyboard mouse push to talk menu",
        },
        {
            "id": "output_menu",
            "icon": "▸ ",
            "title": "Menu: Output",
            "keywords": "output delivery typing clipboard menu",
        },
        {
            "id": "look_menu",
            "icon": "▸ ",
            "title": "Menu: Look & Sound",
            "keywords": "display look sound theme visualizer appearance menu",
        },
        {
            "id": "vocabulary_menu",
            "icon": "▸ ",
            "title": "Menu: Vocabulary",
            "keywords": "vocabulary words terms acronyms preset field tech medical government menu",
        },
        {
            "id": "vocabulary_tech",
            "icon": "•",
            "title": "Words: Tech",
            "keywords": "vocabulary preset pack tech terms acronyms dictionary",
        },
        {
            "id": "vocabulary_medical",
            "icon": "•",
            "title": "Words: Medical",
            "keywords": "vocabulary preset pack medical terms acronyms dictionary",
        },
        {
            "id": "vocabulary_government",
            "icon": "•",
            "title": "Words: Government",
            "keywords": "vocabulary preset pack government terms acronyms dictionary",
        },
        {
            "id": "formatter_menu",
            "icon": "✦ ",
            "title": "Menu: Formatting",
            "keywords": "formatter format rewrite slm llm model style context cleanup preset number spell serial list blocks menu",
        },
        {
            "id": "meeting_menu",
            "icon": "⏺ ",
            "title": "Menu: Meeting",
            "keywords": "meeting diarization speaker speakers capture spill transcript folder output notes long record hours menu",
        },
        {
            "id": "advanced_menu",
            "icon": "▸ ",
            "title": "Menu: Advanced",
            "keywords": "advanced history accuracy reset rescan menu",
        },
        {
            "id": "output_mode",
            "icon": "📋 ",
            "title": "Output: Delivery",
            "keywords": "output mode delivery clipboard type typing paste speed fast slow safe",
        },
        {
            "id": "trailing_space",
            "icon": "␣ ",
            "title": "Output: Space",
            "keywords": "space trailing space auto type whitespace append space",
        },
        {
            "id": "typing_wpm",
            "icon": "⚡ ",
            "title": "Output: Typing WPM",
            "keywords": "typing speed wpm words per minute time saved benchmark calculation stats speed",
        },
        {
            "id": "reset_defaults",
            "icon": "↩️ ",
            "title": "Reset: Defaults",
            "keywords": "reset defaults factory restore revert shipped initial config settings default everything",
        },
        {
            "id": "rescan_mics",
            "icon": "♻ ",
            "title": "Reset: Microphones",
            "keywords": "reset rescan refresh microphones mics devices audio input list enumerate plugged busy stale missing",
        },
        {
            "id": "reset_terminal",
            "icon": "🖥 ",
            "title": "Reset: Terminal",
            "keywords": "reset terminal clipboard bridge clear state fix",
        },
        {
            "id": "theme",
            "icon": "🎨 ",
            "title": "UI: Color Theme",
            "keywords": "theme color ui palette cyan magenta green blue yellow red white",
        },
    ]

    FORMATTER_SETTINGS_DEFS = [
        {
            "id": "cleanup",
            "icon": "🧹 ",
            "title": "Format: Cleanup",
            "keywords": "cleanup mode corrections retractions hallucination filler stutter verbatim artifacts noise full off",
        },
        {
            "id": "formatter",
            "icon": "✦ ",
            "title": "Formatter",
            "keywords": "formatter local rewrite slm llm language model cleanup polish rewrite offline on off",
        },
        {
            "id": "formatter_model",
            "icon": "📦 ",
            "title": "Formatter Backend",
            "keywords": "formatter model backend s1-mini llama-server which model swap",
        },
        {
            "id": "formatter_style",
            "icon": "✍️ ",
            "title": "Formatter Style",
            "keywords": "formatter style tone casual semi-casual semi-formal formal writing voice",
        },
        {
            "id": "formatter_context",
            "icon": "✉️ ",
            "title": "Formatter Context",
            "keywords": "formatter context general email message greeting sign-off destination",
        },
        {
            "id": "preset",
            "icon": "✨ ",
            "title": "Format: Preset",
            "keywords": "mode preset switcher formatting gen z casual autocorrect aesthetic default punctuation capitalization grammar",
        },
        {
            "id": "structure",
            "icon": "☰ ",
            "title": "Format: List Blocks",
            "keywords": "structure list bullet bullets enumeration spoken lists formatting newline paragraph break clipboard inline",
        },
        {
            "id": "number_digits",
            "icon": "🔢 ",
            "title": "Format: Numbers",
            "keywords": "numbers digits words spelled format numeric conversion digits auto",
        },
        {
            "id": "serial_collapse",
            "icon": "🔤 ",
            "title": "Format: Serials",
            "keywords": "serial code alphanumeric nato phonetic spelled collapse spacing identifier model vin license plate",
        },
        {
            "id": "spell_command",
            "icon": "✍️ ",
            "title": "Format: Spell Cmd",
            "keywords": "spell spelled verbal command letters c a t acronym dictation spelling",
        },
    ]

    MEETING_SETTINGS_DEFS = [
        {
            "id": "meeting",
            "icon": "🗣️ ",
            "title": "Meeting Mode",
            "keywords": "meeting diarization speakers capture long recording minutes hours transcript notes",
        },
        {
            "id": "meeting_capture",
            "icon": "⏺ ",
            "title": "Meeting Capture",
            "keywords": "meeting capture start stop record long session elapsed timer microphone",
        },
        {
            "id": "meeting_spill",
            "icon": "💾 ",
            "title": "Meeting Spill",
            "keywords": "meeting spill memory temp file threshold minutes long recording buffer disk",
        },
        {
            "id": "diarization",
            "icon": "👥️ ",
            "title": MEETING_SETTINGS_TITLES["diarization"],
            "keywords": "diarization diarize speaker speakers labels who said meeting transcript separation",
        },
        {
            "id": "diarization_speakers",
            "icon": "👥 ",
            "title": MEETING_SETTINGS_TITLES["diarization_speakers"],
            "keywords": "diarization speakers count number hint auto known how many people",
        },
        {
            "id": "diarization_model",
            "icon": "🧠 ",
            "title": MEETING_SETTINGS_TITLES["diarization_model"],
            "keywords": "diarization model backend sherpa onnx speaker embed which model swap",
        },
        {
            "id": "meeting_output_dir",
            "icon": "📁 ",
            "title": MEETING_SETTINGS_TITLES["meeting_output_dir"],
            "keywords": "meeting transcript output directory folder path save location where written meetings",
        },
        {
            "id": "meeting_output_format",
            "icon": "📄 ",
            "title": MEETING_SETTINGS_TITLES["meeting_output_format"],
            "keywords": "meeting transcript output format form text json markdown md artifact",
        },
    ]

    def get_setting_state(item_id):
        eff_theme = effective_ui_theme()
        if item_id == "dictation_history":
            return dictation_history_setting_state(DICTATION_HISTORY)
        elif item_id == "live_preview":
            return live_preview_setting_state(LIVE_PREVIEW)
        elif item_id == "visualizer":
            return visualizer_setting_state(VISUALIZER)
        elif item_id == "final_pass":
            return final_pass_setting_state(FINAL_PASS)
        elif item_id in ("preset", "punctuation_mode"):
            # Same sample sentence the ratatui settings modal shows, so the
            # style of each preset is visible at a glance.
            _name, badge, preview, color = get_preset_presentation(PUNCTUATION_MODE)
            return preview, badge, color
        elif item_id == "cleanup":
            if CLEANUP_MODE == "off":
                return "Verbatim: keeps every spoken word", "[OFF]", "dim white"
            elif CLEANUP_MODE == "artifacts":
                return "Drops 'um' & noise, keeps words", "[NOISE]", "cyan"
            else:
                return "'Tuesday no Wed' -> Wednesday", "[FULL]", "green"
        elif item_id == "formatter_menu":
            if FORMATTER == "on":
                return "Active · rewrites transcript", "[ON]", "green"
            elif CLEANUP_MODE != "off":
                return f"Cleanup: {CLEANUP_MODE} · LLM off", "[CLEAN]", "cyan"
            else:
                return "Off · deterministic cleanup only", "[OFF]", "dim white"
        elif item_id == "meeting_menu":
            if MEETING == "on":
                return "Active · audio held for turns", "[ON]", "green"
            else:
                return "Off · dictation path only", "[OFF]", "dim white"
        elif item_id == "structure":
            # The configured mode and the effective one can differ: typing
            # downgrades "blocks" to "inline" because a newline is an Enter
            # keypress in whatever window has focus. The labels live in
            # structure_setting_state() so they can be tested against the
            # ratatui ones.
            return structure_setting_state(
                STRUCTURE_MODE, get_effective_structure_mode()
            )
        elif item_id == "meeting":
            return meeting_setting_state(MEETING)
        elif item_id == "hotkey_menu":
            return "Push-to-talk keys and mouse", "[OPEN]", "cyan"
        elif item_id == "output_menu":
            return "Delivery, spacing, typing speed", "[OPEN]", "cyan"
        elif item_id == "look_menu":
            return "Visualizer, live preview, theme, sounds", "[OPEN]", "cyan"
        elif item_id == "advanced_menu":
            return "Accuracy, history and resets", "[OPEN]", "cyan"
        elif item_id == "vocabulary_menu":
            return "Terms for your field, on top of General", "[OPEN]", "cyan"
        elif item_id.startswith("vocabulary_"):
            return vocabulary_setting_state(item_id.removeprefix("vocabulary_"), VOCABULARY)
        elif item_id == "meeting_capture":
            if MEETING == "off":
                return "Switch Meeting Mode on first", "[OFF]", "dim white"
            status = meeting_capture_status()
            if status is None:
                return "Start a meeting capture", "[START]", "yellow"
            if status.state == "recording":
                return f"Capturing · {meeting_elapsed_label(status.elapsed_s)}", "[STOP]", "red"
            if status.state == "processing":
                return f"Finishing · {status.progress_pct}%", "[BUSY]", "yellow"
            return "Start a meeting capture", "[START]", "yellow"
        elif item_id == "meeting_spill":
            return meeting_spill_setting_state(MEETING_SPILL_MINUTES)
        elif item_id == "diarization":
            return diarization_setting_state(DIARIZATION)
        elif item_id == "diarization_speakers":
            return diarization_speakers_setting_state(DIARIZATION_SPEAKERS)
        elif item_id == "diarization_model":
            return diarization_model_setting_state(DIARIZATION_MODEL)
        elif item_id == "meeting_output_dir":
            return meeting_output_dir_setting_state(MEETING_OUTPUT_DIR)
        elif item_id == "meeting_output_format":
            return meeting_output_format_setting_state(MEETING_OUTPUT_FORMAT)
        elif item_id == "formatter":
            # The labels live in formatter_setting_state() so they can be held to
            # the ratatui ones by a source-level parity guard, the same way the
            # structure row is.
            return formatter_setting_state(FORMATTER)
        elif item_id == "formatter_model":
            return formatter_model_setting_state(FORMATTER_MODEL)
        elif item_id == "formatter_style":
            return formatter_style_setting_state(FORMATTER_STYLE)
        elif item_id == "formatter_context":
            return formatter_context_setting_state(FORMATTER_CONTEXT)
        elif item_id == "trailing_space":
            if AUTO_TYPE_TRAILING_SPACE:
                return "Chains: 'first ' + 'next '", "[ON]", "green"
            else:
                return "Exact: 'first' (no extra space)", "[OFF]", "dim white"
        elif item_id == "number_digits":
            if NUMBER_MODE == "digits":
                return "All Digits (1, 2, 3)", "[DIGITS]", "green"
            elif NUMBER_MODE == "words":
                return "Words Only (one, two, three)", "[WORDS]", "dim white"
            else:
                return "Auto (Consecutive Numbers)", "[AUTO]", "cyan"
        elif item_id == "serial_collapse":
            if SERIAL_COLLAPSE:
                return "Collapsed (ABC123)", "[COLLAPSE]", "cyan"
            else:
                return "Spaced (A B C 1 2 3)", "[SPACED]", "dim white"
        elif item_id == "spell_command":
            if SPELL_COMMAND:
                return "Enabled (say 'spell C A T')", "[ON]", "green"
            else:
                return "Disabled", "[OFF]", "dim white"
        elif item_id == "typing_wpm":
            return f"{TYPING_WPM} WPM (time saved baseline)", f"[{TYPING_WPM} WPM]", "cyan"
        elif item_id == "middle_click_latch":
            import hal
            if not hal.supports_middle_click_latch():
                return "Unavailable on this platform", "[N/A]", "dim white"
            if MIDDLE_CLICK_LATCH_ENABLED:
                return "Still hold 100 ms, release to start; click to stop", "[ON]", "green"
            return "Off: preserves normal mouse behavior", "[OFF]", "dim white"
        elif item_id == "middle_click":
            if MIDDLE_CLICK_ENABLED:
                return "Enabled (hold middle click)", "[ON]", "green"
            else:
                return "Disabled", "[OFF]", "dim white"
        elif item_id == "sound_mute":
            if not IS_MUTED:
                return "Enabled (sound chimes on)", "[ON]", "green"
            else:
                return "Muted (silent)", "[MUTED]", "red"
        elif item_id == "output_mode":
            mode = OUTPUT_MODE
            if mode == "type_fast":
                return "Auto-Type (Fast / Optimized)", "[FAST]", "cyan"
            elif mode == "type":
                return "Auto-Type (Slow / Safe)", "[SLOW]", "cyan"
            else:
                return "Clipboard Only", "[CLIP]", "cyan"
        elif item_id == "theme":
            name = (UI_THEME or "auto").capitalize()
            return f"{name} palette", "[PICKER]", eff_theme
        elif item_id == "microphone":
            dev = PRIMARY_DEVICE_NAME or "Default Microphone"
            if len(dev) > 30:
                dev = dev[:27] + "..."
            return dev, "[SELECT]", "yellow"
        elif item_id == "rescan_mics":
            if mic_rescan is None:
                return "Re-scan for microphones", "[RUN]", "yellow"
            if mic_rescan.get("missing"):
                return f"{mic_rescan['count']} found · {len(mic_rescan['missing'])} still in use", "[HELD]", "yellow"
            return f"{mic_rescan['count']} input devices found", "[DONE]", "green"
        elif item_id == "reset_terminal":
            if reset_done:
                return "Terminal & clipboard bridge reset", "[DONE]", "green"
            else:
                return "Reset terminal state & clipboard bridge", "[RUN]", "yellow"
        elif item_id == "reset_defaults":
            if defaults_done:
                return "All settings restored to defaults", "[DONE]", "green"
            elif confirm_defaults:
                return "Press Enter again to confirm factory reset", "[SURE?]", "red"
            else:
                return "Restore all settings to shipped defaults", "[RESET]", "red"
        return "", "", "white"

    all_defs = MAIN_SETTINGS_DEFS + FORMATTER_SETTINGS_DEFS + MEETING_SETTINGS_DEFS
    by_id = {item["id"]: item for item in all_defs}
    group_ids = {
        "hotkeys": ("middle_click", "middle_click_latch"),
        "output": ("output_mode", "trailing_space", "typing_wpm"),
        "look": ("sound_mute", "live_preview", "visualizer", "theme"),
        "vocabulary": ("vocabulary_tech", "vocabulary_medical", "vocabulary_government"),
        "advanced": ("dictation_history", "final_pass", "rescan_mics", "reset_terminal", "reset_defaults"),
    }
    menus = {name: [by_id[i] for i in ids if i in by_id] for name, ids in group_ids.items()}
    menus["formatter"] = FORMATTER_SETTINGS_DEFS
    menus["meeting"] = MEETING_SETTINGS_DEFS
    grouped = {i for ids in group_ids.values() for i in ids}
    menus["main"] = [item for item in MAIN_SETTINGS_DEFS if item["id"] not in grouped]
    submenus = {f"{name}_menu": name for name in menus if name != "main"}
    submenus["hotkey_menu"] = submenus.pop("hotkeys_menu")

    def parent_row(name):
        opener = next(k for k, v in submenus.items() if v == name)
        return next(i for i, item in enumerate(menus["main"]) if item["id"] == opener)

    def filter_settings(q):
        if not q.strip():
            return list(enumerate(menus[current_menu]))
        # A search looks through every group at once.
        active_defs = all_defs
        q = q.strip().lower()
        scored = []
        for i, item in enumerate(active_defs):
            score = _score_setting(q, item["title"], item["keywords"])
            if score is not None:
                scored.append((score, i, item))
        scored.sort(key=lambda x: -x[0])
        return [(i, item) for _, i, item in scored]

    while True:
        console.clear()
        matches = filter_settings(query)
        if selected_idx >= len(matches):
            selected_idx = max(0, len(matches) - 1)

        eff_theme = effective_ui_theme()

        table = Table(box=None, padding=(0, 1), show_header=False, expand=True)
        table.add_column("Ind", justify="right", width=2)
        table.add_column("Icon", justify="center", width=3)
        table.add_column("Title", width=20)
        table.add_column("Description", ratio=1)
        table.add_column("Badge", justify="right", width=12)

        for row_i, (_orig_i, item) in enumerate(matches):
            is_sel = (row_i == selected_idx)
            val_str, badge, badge_color = get_setting_state(item["id"])

            ind = "❯ " if is_sel else "  "
            ind_style = f"bold {eff_theme}" if is_sel else "dim white"

            title_style = f"bold {eff_theme}" if is_sel else "bold white"
            desc_style = "bold white" if is_sel else "dim white"
            badge_style = f"bold {badge_color}"

            table.add_row(
                Text(ind, style=ind_style),
                Text(item["icon"], style="default"),
                Text(item["title"], style=title_style),
                Text(val_str, style=desc_style),
                Text(badge, style=badge_style),
            )

        if not matches:
            table.add_row("", "", f"No settings match '{query}'. Press Backspace or Esc.", "", "")

        q_disp = query if query else "[dim]type to search (e.g. space, num, mouse, punc, mode)...[/dim]"
        search_panel = Panel(
            Text.from_markup(f"🔍 [bold]Filter:[/bold] [yellow]{q_disp}[/yellow]"),
            border_style=eff_theme,
            box=box.ROUNDED,
            padding=(0, 1),
        )

        menu_titles = {
            "main": "⚙️  Settings & Configuration",
            "formatter": "✦  Settings · Formatting & Style",
            "meeting": "⏺  Settings · Meeting & Diarization",
            "hotkeys": "⚙️  Settings · Hotkeys",
            "output": "⚙️  Settings · Output",
            "look": "⚙️  Settings · Look & Sound",
            "vocabulary": "⚙️  Settings · Vocabulary",
            "advanced": "⚙️  Settings · Advanced",
        }
        title_text = menu_titles.get(current_menu, "⚙️  Settings & Configuration")
        footer_esc = "Close" if current_menu == "main" else "Back"
        footer = Text.from_markup(
            f"  [cyan][↑/↓ ←/→][/cyan] Navigate   [cyan][Type][/cyan] Search   [green][Enter/Space][/green] Toggle/Select   [red][Esc][/red] {footer_esc}"
        )
        main_panel = Panel(
            table,
            title=title_text,
            subtitle=footer,
            border_style=eff_theme,
            box=box.ROUNDED,
            padding=(0, 1),
        )

        console.print(search_panel)
        console.print(main_panel)

        # A mic that is still absent needs saying out loud, on every redraw: it is
        # the one row state the user cannot act on from inside this modal.
        _notice = _mic_rescan_notice(mic_rescan) if mic_rescan else ""
        if _notice:
            console.print(Text.from_markup(f"  [yellow]⚠ {_notice}. Close it and pick this again.[/yellow]"))

        key = _read_key()
        if key != 'ENTER':
            confirm_defaults = False
        if key in ('ESC', 'CTRL_C'):
            if current_menu != "main":
                prev = current_menu
                current_menu = "main"
                query = ""
                selected_idx = parent_row(prev)
                continue
            changed = _settings_snapshot() != initial_settings
            if changed:
                save_audio_config()
            console.clear()
            return changed
        elif key in ('q', 'Q') and not query:
            if current_menu != "main":
                prev = current_menu
                current_menu = "main"
                query = ""
                selected_idx = parent_row(prev)
                continue
            changed = _settings_snapshot() != initial_settings
            if changed:
                save_audio_config()
            console.clear()
            return changed
        elif key == 'BACKSPACE' and not query and current_menu != "main":
            prev = current_menu
            current_menu = "main"
            selected_idx = parent_row(prev)
            continue
        elif key == 'ENTER' or (key == ' ' and not query):
            if matches:
                item_id = matches[selected_idx][1]["id"]
                if item_id in submenus:
                    current_menu = submenus[item_id]
                    query = ""
                    selected_idx = 0
                    continue
                elif item_id in ("preset", "punctuation_mode"):
                    if key == 'ENTER':
                        select_preset_picker()
                    else:
                        cycle_punctuation_mode()
                    save_audio_config()
                elif item_id == "cleanup":
                    toggle_cleanup_mode()
                elif item_id == "structure":
                    toggle_structure_mode()
                elif item_id == "meeting":
                    toggle_meeting()
                elif item_id == "meeting_capture":
                    toggle_meeting_capture()
                elif item_id == "meeting_spill":
                    cycle_meeting_spill_minutes()
                elif item_id == "diarization":
                    toggle_diarization()
                elif item_id == "diarization_speakers":
                    cycle_diarization_speakers()
                elif item_id == "diarization_model":
                    cycle_diarization_model()
                elif item_id == "meeting_output_dir":
                    console.clear()
                    console.print()
                    console.print("[bold cyan]📁 Transcript Folder[/bold cyan]")
                    console.print(f"[dim white]Current folder: {MEETING_OUTPUT_DIR}[/dim white]\n")
                    console.print("Enter the folder for meeting transcripts (relative to the repo, or absolute):")
                    console.print("[dim white](Press Enter without typing to keep the current folder)[/dim white]")
                    try:
                        val_str = input("❯ ").strip()
                        if val_str:
                            set_meeting_output_dir(val_str)
                    except (ValueError, EOFError, KeyboardInterrupt):
                        pass
                    console.clear()
                elif item_id == "meeting_output_format":
                    cycle_meeting_output_format()
                elif item_id == "dictation_history":
                    toggle_dictation_history()
                elif item_id == "live_preview":
                    toggle_live_preview()
                elif item_id.startswith("vocabulary_"):
                    toggle_vocabulary_pack(item_id.removeprefix("vocabulary_"))
                elif item_id == "visualizer":
                    cycle_visualizer()
                elif item_id == "final_pass":
                    cycle_final_pass()
                elif item_id == "formatter":
                    toggle_formatter()
                elif item_id == "formatter_model":
                    cycle_formatter_model()
                elif item_id == "formatter_style":
                    cycle_formatter_style()
                elif item_id == "formatter_context":
                    cycle_formatter_context()
                elif item_id == "output_mode":
                    cycle_output_mode()
                    save_audio_config()
                elif item_id == "trailing_space":
                    toggle_auto_type_trailing_space()
                elif item_id == "number_digits":
                    cycle_number_mode()
                    save_audio_config()
                elif item_id == "serial_collapse":
                    toggle_serial_collapse()
                    save_audio_config()
                elif item_id == "spell_command":
                    toggle_spell_command()
                    save_audio_config()
                elif item_id == "typing_wpm":
                    if key == 'ENTER':
                        console.clear()
                        console.print()
                        console.print("[bold cyan]⚡ Typing Speed Configuration[/bold cyan]")
                        console.print(f"[dim white]Current speed: {TYPING_WPM} words/minute[/dim white]\n")
                        console.print("Enter your average typing speed in words per minute (e.g. 40, 65, 80):")
                        console.print("[dim white](Press Enter without typing to keep current)[/dim white]")
                        try:
                            val_str = input("❯ ").strip()
                            if val_str:
                                val = int(val_str)
                                if 0 < val <= 500:
                                    set_typing_wpm(val)
                        except (ValueError, EOFError, KeyboardInterrupt):
                            pass
                        console.clear()
                    else:
                        cycle_typing_wpm()
                    save_audio_config()
                elif item_id == "middle_click":
                    set_middle_click_enabled(not MIDDLE_CLICK_ENABLED)
                elif item_id == "middle_click_latch":
                    import hal
                    if hal.supports_middle_click_latch():
                        set_middle_click_latch(not MIDDLE_CLICK_LATCH_ENABLED)
                    save_audio_config()
                elif item_id == "sound_mute":
                    IS_MUTED = not IS_MUTED
                    save_audio_config()
                elif item_id == "theme":
                    select_theme_picker()
                elif item_id == "microphone":
                    select_microphone_picker()
                elif item_id == "rescan_mics":
                    mic_rescan = rescan_audio_devices()
                elif item_id == "reset_terminal":
                    reset_terminal()
                    reset_done = True
                elif item_id == "reset_defaults":
                    if confirm_defaults:
                        reset_to_defaults()
                        defaults_done = True
                        confirm_defaults = False
                    else:
                        confirm_defaults = True
        elif key == 'RIGHT':
            if matches and matches[selected_idx][1]["id"] in submenus:
                current_menu = submenus[matches[selected_idx][1]["id"]]
                query = ""
                selected_idx = 0
        elif key == 'LEFT':
            if not query and current_menu != "main":
                selected_idx = parent_row(current_menu)
                current_menu = "main"
        elif key == 'UP':
            if matches:
                selected_idx = (selected_idx - 1) % len(matches)
        elif key in ('DOWN', '\t'):
            if matches:
                selected_idx = (selected_idx + 1) % len(matches)
        elif key == 'BACKSPACE':
            query = query[:-1]
            selected_idx = 0
        elif len(key) == 1 and key.isprintable():
            query += key
            selected_idx = 0


def select_speaker_editor():
    """Edit the meeting's speaker names: an ordered, editable list of names.

    This is deliberately NOT part of the settings modal. A speaker name is
    transcript **metadata** for one meeting, not an app setting, so it gets its
    own action on the meeting screen (the ``s`` key). The list order is the
    speaker order the transcript uses: entry 1 names speaker 1, and so on.
    Speakers beyond the end of the list keep the readable ``Speaker N`` fallback.

    Keys: up/down (or ``k``/``j``) move, Enter renames, ``a`` adds, ``d``
    deletes, ``J``/``K`` reorder, and ``s``/Esc/``q``/Ctrl+C close. Clearing a
    name removes that slot and shifts later names up. Changes are applied live,
    so closing never rolls them back. Returns True when names were changed,
    False otherwise.
    """
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich import box

    console = Console()
    names = get_speaker_names()
    changed = False
    selected = 0

    def _commit():
        nonlocal changed
        if set_speaker_names(names):
            changed = True

    while True:
        console.clear()
        table = Table(box=None, padding=(0, 1), show_header=False, expand=True)
        table.add_column("Ind", justify="right", width=2)
        table.add_column("Name", ratio=1)
        if not names:
            table.add_row("", "[dim]No speakers yet - press 'a' to add a name[/dim]")
        for i, name in enumerate(names):
            marker = "❯ " if i == selected else "  "
            style = "bold cyan" if i == selected else "white"
            table.add_row(marker, f"[{style}]{name}[/{style}]")
        footer = (
            "  [cyan][↑/↓][/cyan] Select   [green][Enter][/green] Rename   "
            "[green][a][/green] Add   [red][d][/red] Delete   "
            "[cyan][J/K][/cyan] Reorder   [green][s/Esc/q][/green] Close"
        )
        console.print(Panel(
            table,
            title="🗣️  Speakers for this meeting",
            subtitle=footer,
            border_style="cyan",
            box=box.ROUNDED,
            padding=(0, 1),
        ))
        console.print(
            "[dim]Names apply in order: the first name labels the first speaker. "
            "Clearing a name deletes that slot and shifts later names up; "
            "speakers past the end keep the default 'Speaker N' label.[/dim]"
        )

        key = _read_key()
        if key in ("ESC", "s", "S") or key == "ENTER":
            if key == "ENTER":
                if names:
                    console.print("New name for this speaker (blank to clear):")
                    try:
                        value = input("❯ ")
                    except (EOFError, KeyboardInterrupt):
                        value = ""
                    names = rename_speaker_name(names, selected, value)
                    if not (value or "").strip() and selected < len(names):
                        names = remove_speaker_name(names, selected)
                        selected = max(0, min(selected, len(names) - 1))
                    _commit()
                continue
            _commit()
            console.clear()
            return changed
        if key in ("q", "CTRL_C"):
            console.clear()
            return changed
        if key in ("UP", "k"):
            selected = max(0, selected - 1)
        elif key in ("DOWN", "j"):
            selected = min(max(0, len(names) - 1), selected + 1)
        elif key == "a":
            console.print("Name for the new speaker:")
            try:
                value = input("❯ ")
            except (EOFError, KeyboardInterrupt):
                value = ""
            names = add_speaker_name(names, value)
            if names:
                selected = len(names) - 1
            _commit()
        elif key == "d" and names:
            names = remove_speaker_name(names, selected)
            selected = max(0, min(selected, len(names) - 1))
            _commit()
        elif key == "J":
            names = move_speaker_name(names, selected, 1)
            selected = min(max(0, len(names) - 1), selected + 1)
            _commit()
        elif key == "K":
            names = move_speaker_name(names, selected, -1)
            selected = max(0, selected - 1)
            _commit()


def select_audio_device():
    """Interactive settings and configuration picker (matches Linux ratatui frontend)."""
    return select_settings_picker()

# ---------------------------------------------------------------------------
# Warm input-stream cache (Windows/WASAPI)
# ---------------------------------------------------------------------------
# Opening a PortAudio input stream costs ~50-300ms on Windows/WASAPI, which
# clipped the first syllable of push-to-talk dictation. We keep the constructed
# stream alive (stopped between recordings) so the next press starts capturing
# instantly. No audio is captured while the stream is stopped. Disable with
# VT_WARM_MIC=0. Other platforms keep the original per-recording open.
_stream_cache = {}
_stream_cache_lock = threading.Lock()
_active_warm_sink = {"queue": None, "lock": threading.Lock()}


def _warm_mic_enabled() -> bool:
    if not _is_windows():
        return False
    return os.environ.get("VT_WARM_MIC", "1").strip().lower() not in ("0", "false", "no", "off")


def _cached_stream_callback(indata, frames, time_info, status):
    if status:
        print(status, file=sys.stderr)
    with _active_warm_sink["lock"]:
        q = _active_warm_sink["queue"]
    if q is not None:
        q.put(indata.copy())


def _get_cached_input_stream(device_idx, rate):
    """Return a constructed (possibly stopped) stream for this device/rate.

    Opens it once, then reuses it across recordings so the device-open cost is
    paid a single time instead of on every push-to-talk press.
    """
    key = (device_idx, rate, CHANNELS)
    stale = []
    with _stream_cache_lock:
        for k in list(_stream_cache):
            if k != key:
                stale.append(_stream_cache.pop(k))
        stream = _stream_cache.get(key)
        if stream is None:
            stream = sd.InputStream(
                samplerate=rate,
                channels=CHANNELS,
                callback=_cached_stream_callback,
                device=device_idx,
                blocksize=1024,
                latency="low",
            )
            _stream_cache[key] = stream
    for s in stale:
        try:
            s.stop()
            s.close()
        except Exception:
            pass
    return stream


def _drop_cached_input_stream(device_idx, rate):
    with _stream_cache_lock:
        stream = _stream_cache.pop((device_idx, rate, CHANNELS), None)
    if stream is not None:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass


def _close_cached_input_streams():
    with _stream_cache_lock:
        streams = list(_stream_cache.values())
        _stream_cache.clear()
    for s in streams:
        try:
            s.stop()
            s.close()
        except Exception:
            pass


atexit.register(_close_cached_input_streams)


def prewarm_input_stream():
    """Construct (but do not start) the cached input stream at startup.

    Pays the one-time PortAudio device-open cost before the first
    push-to-talk press so the first dictation is not clipped. No audio is
    captured while the stream is stopped. Windows-only; a no-op elsewhere or
    with ``VT_WARM_MIC=0``.
    """
    if not _warm_mic_enabled():
        return
    try:
        device_idx = INPUT_DEVICE_INDEX
        if device_idx is None:
            device_idx = sd.default.device[0]
        if device_idx is not None and int(device_idx) >= 0:
            _get_cached_input_stream(device_idx, RATE)
    except Exception as e:
        logger.debug(f"Input stream prewarm skipped: {e}")


class StreamingResampler:
    """Block-wise polyphase resampling that neither drifts nor rings.

    ``resample_poly`` treats every call as a whole signal: it zero-pads both
    ends, so per-block use puts a filter transient at every boundary, and it
    returns ``ceil(len * up / down)`` samples, so a 48 kHz stream comes out a
    little short of 16 kHz and the error accumulates across an utterance.

    Two things fix that cheaply. The tail of the previous block is carried in
    front of the next one, so the filter always has real neighbours; and the
    number of samples emitted is pinned to ``round(samples_in * up / down)``, so
    the stream stays at exactly the target rate. Measured on a two-tone signal,
    48 kHz -> 16 kHz in 1024-sample blocks: -3 dB SNR against a whole-signal
    resample before, +18 dB after, with the exact expected length.
    """

    #: Input samples of context carried between blocks. 48 kHz -> 16 kHz needs
    #: 32 output samples of it, and resample_poly's filter is 10 taps per phase.
    CARRY = 96

    def __init__(self, up, down):
        divisor = math.gcd(int(up), int(down))
        self.up = int(up) // divisor
        self.down = int(down) // divisor
        self._ratio = self.up / self.down
        self._carry = np.zeros(0, dtype=np.float32)
        self._seen = 0
        self._emitted = 0

    def process(self, block):
        """Return the next slice of the resampled stream for one input block."""
        import scipy.signal

        block = np.asarray(block, dtype=np.float32).ravel()
        if block.size == 0:
            return block
        joined = (np.concatenate([self._carry, block])
                  if self._carry.size else block)
        out = scipy.signal.resample_poly(joined, self.up, self.down)
        self._seen += block.size
        # The output belonging to the carried context was emitted last time.
        left = int(round(self._carry.size * self._ratio))
        want = int(round(self._seen * self._ratio)) - self._emitted
        chunk = np.asarray(out[left:left + want], dtype=np.float32)
        self._emitted += chunk.size
        self._carry = joined[-self.CARRY:].copy()
        return chunk


class _NoResampler:
    """Stand-in when the device already runs at the target rate (or no scipy)."""

    def process(self, block):
        return np.asarray(block, dtype=np.float32).ravel()


def make_resampler(rate, target=16000):
    """Resampler for ``rate`` -> ``target``, or a pass-through at native rate."""
    if not rate or int(rate) == int(target):
        return _NoResampler()
    try:
        import scipy.signal  # noqa: F401
    except ImportError:
        return _NoResampler()
    return StreamingResampler(target, rate)


def record_audio_stream(interactive_mode=False, stream_callback=None, stop_event=None):
    """Record audio using sounddevice with fallback and auto-recovery support"""
    global INPUT_DEVICE_INDEX, ACTUAL_RATE, LAST_USED_DEVICE_NAME

    if stop_event is None:
        stop_event = stop_recording

    q = queue.Queue()

    def callback(indata, frames, time, status):
        """This is called (from a separate thread) for each audio block."""
        if status:
            print(status, file=sys.stderr)
        q.put(indata.copy())

    def perform_recording(device_idx, rate, stop_event=stop_event):
        nonlocal q
        frames = []
        resampler = make_resampler(rate)

        def _consume():
            while not stop_event.is_set():
                try:
                    # Responsive 10ms timeout for instant stop_recording detection
                    frame_processed = resampler.process(q.get(timeout=0.01))
                    if frame_processed.size:
                        frames.append(frame_processed)
                        if stream_callback:
                            stream_callback(frame_processed)
                except queue.Empty:
                    continue

            # Drain any remaining frames in the queue
            while not q.empty():
                try:
                    frame_processed = resampler.process(q.get_nowait())
                    if frame_processed.size:
                        frames.append(frame_processed)
                        if stream_callback:
                            stream_callback(frame_processed)
                except queue.Empty:
                    break

        try:
            # Fast path: reuse a warm stream so capture starts instantly
            # (no device-open gap on the first syllable).
            if _warm_mic_enabled():
                try:
                    # Silence only the device open. The capture window must keep a
                    # live stderr, or every log record and traceback raised while
                    # recording is thrown away.
                    with silence_stderr():
                        stream = _get_cached_input_stream(device_idx, rate)
                        with _active_warm_sink["lock"]:
                            _active_warm_sink["queue"] = q
                    try:
                        stream.start()
                        try:
                            _consume()
                        finally:
                            try:
                                with silence_stderr():
                                    stream.stop()
                            except Exception:
                                pass
                            with _active_warm_sink["lock"]:
                                _active_warm_sink["queue"] = None
                    except Exception:
                        # Ten seconds in the mic dies: that audio is not discarded.
                        if not frames:
                            raise
                        logger.error(
                            "Capture failed mid-recording; keeping %d frame(s) already captured",
                            len(frames), exc_info=True,
                        )
                    return frames
                except Exception as e:
                    logger.debug(f"Warm input stream failed ({e}); falling back to a fresh open")
                    _drop_cached_input_stream(device_idx, rate)

            # Cold path: open a fresh stream for this recording
            # Use blocksize=1024 and latency='low' for instant audio capture response
            stream = None
            with silence_stderr():
                try:
                    stream = sd.InputStream(
                        samplerate=rate,
                        channels=CHANNELS,
                        callback=callback,
                        device=device_idx,
                        blocksize=1024,
                        latency="low",
                    )
                except Exception:
                    stream = sd.InputStream(
                        samplerate=rate,
                        channels=CHANNELS,
                        callback=callback,
                        device=device_idx,
                    )
            try:
                with stream:
                    _consume()
            except Exception:
                if not frames:
                    raise
                logger.error(
                    "Capture failed mid-recording; keeping %d frame(s) already captured",
                    len(frames), exc_info=True,
                )
            return frames
        except Exception:
            # If it's specifically a sample rate error, we'll try a fallback in the parent
            return None

    # Interactive mode helpers
    if interactive_mode:
        countdown_thread = threading.Thread(target=countdown_timer)
        countdown_thread.daemon = True
        countdown_thread.start()

        input_thread = threading.Thread(target=check_for_stop_key)
        input_thread.daemon = True
        input_thread.start()

        print("Recording... Press Space to stop")

    # Fast path: If INPUT_DEVICE_INDEX is already known, immediately record without
    # scanning all audio endpoints across all host APIs on every push-to-talk press.
    frames = None
    if INPUT_DEVICE_INDEX is not None:
        frames = perform_recording(INPUT_DEVICE_INDEX, RATE)
        if frames is not None:
            ACTUAL_RATE = 16000
            return frames

    # Fallback / Auto-Recovery Path: triggered only if INPUT_DEVICE_INDEX was None or recording failed
    # Manual Override Logic for Native Windows/Linux
    if OVERRIDE_MODE == 'primary' and PRIMARY_DEVICE_NAME:
        primary_idx = find_device_index(PRIMARY_DEVICE_NAME)
        if primary_idx is not None:
            if INPUT_DEVICE_INDEX != primary_idx:
                print(f"[Override] Using primary device: {PRIMARY_DEVICE_NAME}")
                INPUT_DEVICE_INDEX = primary_idx
                set_default_input_device(INPUT_DEVICE_INDEX)
        else:
            print(f"[Override] Primary device not found: {PRIMARY_DEVICE_NAME}")
    elif OVERRIDE_MODE == 'secondary' and SECONDARY_DEVICE_NAME:
        secondary_idx = find_device_index(SECONDARY_DEVICE_NAME)
        if secondary_idx is not None:
            if INPUT_DEVICE_INDEX != secondary_idx:
                print(f"[Override] Using secondary device: {SECONDARY_DEVICE_NAME}")
                INPUT_DEVICE_INDEX = secondary_idx
                set_default_input_device(INPUT_DEVICE_INDEX)
        else:
            print(f"[Override] Secondary device not found: {SECONDARY_DEVICE_NAME}")
    elif PRIMARY_DEVICE_NAME:
        # Auto-recovery: Always try to see if the primary device has returned before starting
        primary_idx = find_device_index(PRIMARY_DEVICE_NAME)
        if primary_idx is not None:
            if INPUT_DEVICE_INDEX != primary_idx:
                print(f"Switching to primary device: {PRIMARY_DEVICE_NAME}")
                INPUT_DEVICE_INDEX = primary_idx
                set_default_input_device(INPUT_DEVICE_INDEX)
        elif SECONDARY_DEVICE_NAME:
            # If primary is gone, ensure we at least use the secondary if it's available
            secondary_idx = find_device_index(SECONDARY_DEVICE_NAME)
            if secondary_idx is not None and INPUT_DEVICE_INDEX != secondary_idx:
                print(f"Using secondary device: {SECONDARY_DEVICE_NAME}")
                INPUT_DEVICE_INDEX = secondary_idx
                set_default_input_device(INPUT_DEVICE_INDEX)

    # Verify INPUT_DEVICE_INDEX is still valid
    if INPUT_DEVICE_INDEX is not None:
        try:
            with silence_stderr():
                d = sd.query_devices(INPUT_DEVICE_INDEX)
                if d.get('max_input_channels', 0) <= 0:
                    INPUT_DEVICE_INDEX = None
        except Exception:
            INPUT_DEVICE_INDEX = None

    # Try primary/current device
    frames = perform_recording(INPUT_DEVICE_INDEX, RATE)
    ACTUAL_RATE = 16000

    # If it failed, try current device with its default sample rate
    if frames is None:
        try:
            with silence_stderr():
                device_info = sd.query_devices(INPUT_DEVICE_INDEX)
            default_rate = int(device_info['default_samplerate'])
            if default_rate != RATE:
                print(f"{RATE}Hz failed on '{device_info['name']}', trying default {default_rate}Hz (resampling to 16000Hz)...")
                frames = perform_recording(INPUT_DEVICE_INDEX, default_rate)
                if frames is not None:
                    try:
                        import scipy.signal  # noqa: F401
                        ACTUAL_RATE = 16000
                    except ImportError:
                        ACTUAL_RATE = default_rate
        except Exception:
            pass

    # If it still failed, try to find a fallback (only if not in manual override mode)
    if frames is None and OVERRIDE_MODE == 'auto':
        print("Attempting fallback to secondary device...")
        fallback_idx = find_device_index(SECONDARY_DEVICE_NAME)
        if fallback_idx is not None and fallback_idx != INPUT_DEVICE_INDEX:
            print(f"Primary device failed. Trying secondary: {SECONDARY_DEVICE_NAME} (index {fallback_idx})")

            # Try secondary at standard rate
            frames = perform_recording(fallback_idx, RATE)
            ACTUAL_RATE = RATE

            # If secondary standard rate fails, try its default rate
            if frames is None:
                try:
                    with silence_stderr():
                        device_info = sd.query_devices(fallback_idx)
                    default_rate = int(device_info['default_samplerate'])
                    if default_rate != RATE:
                        print(f"{RATE}Hz failed on secondary, trying default {default_rate}Hz...")
                        frames = perform_recording(fallback_idx, default_rate)
                        if frames is not None:
                            try:
                                import scipy.signal  # noqa: F401
                                ACTUAL_RATE = 16000
                            except ImportError:
                                ACTUAL_RATE = default_rate
                except Exception:
                    pass

            if frames is not None:
                # Update current device if fallback succeeded
                INPUT_DEVICE_INDEX = fallback_idx
                set_default_input_device(INPUT_DEVICE_INDEX)
                print("Fallback successful!")
        else:
            print("No valid secondary device found or secondary device is the same as failed device.")

    # Ultimate fallback: try system default audio device if primary/secondary failed
    if frames is None:
        try:
            with silence_stderr():
                default_idx = find_device_index('default')
                if default_idx is None:
                    default_idx = find_device_index('pipewire')
            if default_idx is not None and default_idx != INPUT_DEVICE_INDEX:
                print(f"Device failed. Attempting fallback to system default (index {default_idx})...")
                frames = perform_recording(default_idx, RATE)
                if frames is None:
                    try:
                        with silence_stderr():
                            d_info = sd.query_devices(default_idx)
                        d_rate = int(d_info['default_samplerate'])
                        frames = perform_recording(default_idx, d_rate)
                        if frames is not None:
                            try:
                                import scipy.signal  # noqa: F401
                                ACTUAL_RATE = 16000
                            except ImportError:
                                ACTUAL_RATE = d_rate
                    except Exception:
                        pass
                if frames is not None:
                    INPUT_DEVICE_INDEX = default_idx
                    set_default_input_device(default_idx)
                    print("System default fallback successful!")
        except Exception:
            pass

    elif frames is None:
        print(f"Recording failed on {OVERRIDE_MODE} device.")

    # Update the last used device name for reporting
    try:
        if INPUT_DEVICE_INDEX is not None:
            with silence_stderr():
                name = sd.query_devices(INPUT_DEVICE_INDEX)['name']
            LAST_USED_DEVICE_NAME = name
    except Exception:
        pass

    if not frames:
        return np.array([], dtype=np.float32)
    if len(frames) == 1:
        f0 = frames[0]
        return f0.ravel() if f0.ndim > 1 else f0
    concatenated = np.concatenate(frames, axis=0)
    return concatenated.ravel() if concatenated.ndim > 1 else concatenated



def countdown_timer():
    """Display countdown timer"""
    for i in range(RECORD_SECONDS, 0, -1):
        if stop_recording.is_set():
            break
        print(f'Recording: {i}s... (press space to stop)', end='\r')
        if stop_recording.wait(timeout=1.0):
            break

def check_for_stop_key():
    """Check for space key"""
    if _is_windows():
        try:
            import msvcrt
            while not stop_recording.is_set():
                if msvcrt.kbhit():
                    c = msvcrt.getwch()
                    if c == ' ':
                        stop_recording.set()
                        break
                time.sleep(0.05)
        except Exception:
            pass
        return

    import select
    try:
        import termios
        import tty
        old_settings = termios.tcgetattr(sys.stdin)
        tty.setcbreak(sys.stdin.fileno())
        while not stop_recording.is_set():
            rlist, _, _ = select.select([sys.stdin], [], [], 0.05)
            if rlist:
                c = sys.stdin.read(1)
                if c == ' ':
                    stop_recording.set()
                    break
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)
    except Exception:
        pass

def process_audio_stream(audio_data=None):
    """Process audio frames. If None, it's expected to be passed in."""
    if audio_data is None or len(audio_data) == 0:
        return "", 0

    # Flatten audio before checking sample duration (audio_data may be a list of chunks)
    try:
        if isinstance(audio_data, np.ndarray) and audio_data.dtype == np.float32 and audio_data.ndim == 1:
            flat_audio = audio_data
        elif isinstance(audio_data, list) and len(audio_data) > 0 and isinstance(audio_data[0], np.ndarray):
            flat_audio = np.concatenate([c.ravel() for c in audio_data]).astype(np.float32)
        else:
            flat_audio = np.asarray(audio_data, dtype=np.float32).ravel()
    except Exception as e:
        print(f"Processing error: {e}")
        return "", 0

    duration = len(flat_audio) / ACTUAL_RATE
    if duration < 0.15:  # Support short single-word utterances (0.2s - 0.5s)
        return "", 0

    get_model(device=get_device())

    transcribe_start_time = time.time()

    # Transcribe directly from numpy array (zero-copy flattening)
    try:
        result = transcribe_audio(audio_data=flat_audio, sample_rate=ACTUAL_RATE, device=get_device())
    except Exception as e:
        print(f"Processing error: {e}")
        result = ""

    transcribe_end_time = time.time()

    return result, transcribe_end_time - transcribe_start_time

def copy_text_to_clipboard(text):
    """Copy ``text`` using the platform HAL, with a pyperclip fallback."""
    try:
        import hal

        if hal.get_clipboard_sink().copy_text(text):
            return True
    except Exception:
        pass
    try:
        import pyperclip

        pyperclip.copy(text)
        return True
    except Exception:
        return False


def record_and_transcribe():
    """Record audio and transcribe it"""
    process_start_time = time.time()
    stop_recording.clear()

    frames = record_audio_stream(interactive_mode=True)

    # Transcribe using the optimized process_audio_stream
    result, transcribe_time = process_audio_stream(frames)

    transcription = result.strip()

    if transcription:
        # Copy to clipboard with retry mechanism
        max_retries = 3

        for attempt in range(max_retries):
            try:
                if copy_text_to_clipboard(transcription):
                    print("Transcription copied to clipboard")
                    break
                raise RuntimeError("clipboard backend returned failure")
            except Exception as e:
                if attempt < max_retries - 1:
                    print(f"Clipboard copy failed (attempt {attempt+1}), retrying...")
                    time.sleep(0.5)
                else:
                    print(f"Failed to copy to clipboard after {max_retries} attempts: {e}")

    print(f"Total time: {time.time() - process_start_time:.2f}s (Transcribe: {transcribe_time:.2f}s)")
    print(f"\nTranscription: {transcription}")
    return transcription

def getch():
    """Get single character with echo"""
    if _is_windows():
        try:
            import msvcrt
            return msvcrt.getwche()
        except Exception:
            return sys.stdin.read(1)

    try:
        import termios
        import tty
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            ch = sys.stdin.read(1)
            # Echo the character manually to be sure it shows up
            sys.stdout.write(ch)
            sys.stdout.flush()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        return ch
    except Exception:
        return sys.stdin.read(1)

def main():
    print("T2 Transcription Tool (Optimized)")
    print(f"Using device: {get_device()}")
    load_audio_config()

    # Preload model at startup
    preload_thread = preload_model(device=get_device())

    if preload_thread.is_alive():
        print("Waiting for model...")
        preload_thread.join()
        print("Model ready!")

    while True:
        try:
            print("> ", end="", flush=True)
            ch = getch()
            if ch in [' ', '\r', '\n']:
                print()
                record_and_transcribe()
            elif ch in ['M', 'i', 'I']:
                print()
                select_audio_device()
            elif ch.lower() == 'r':
                print("\nResetting terminal and clipboard...")
                reset_terminal()
            elif ch.lower() == 'q':
                break
        except KeyboardInterrupt:
            break

if __name__ == "__main__":
    main()
