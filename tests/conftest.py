import glob
import os

# Configure OpenBLAS and MKL single-threading before NumPy/PyTorch are imported:
# a multithreaded OpenBLAS can abort in its static destructor while the
# interpreter is finalizing. These must be set before the first BLAS import to
# take effect, hence the placement above the remaining imports.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import sys
import time
import tempfile
import socket
import warnings
import pytest
import numpy as np
import soundfile as sf
from pathlib import Path
from unittest.mock import MagicMock

# Add src directory to sys.path
src_dir = Path(__file__).parent.parent / "src"
if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

# NOTE: there is deliberately no pytest_unconfigure/pytest_sessionfinish that
# calls os._exit(). That hack was added to dodge a PyTorch/OpenBLAS static
# destructor abort during Py_FinalizeEx, but it skipped every finalizer, atexit
# handler and plugin teardown (hiding real failures). The single-threaded BLAS
# settings above, applied before the first import, are what actually keep the
# model-free tier exiting cleanly; verified over repeated full runs on Linux and
# with the real Cohere model loaded. tests/e2e is the only tier that loads the
# model.


# src/main.py configures logging the moment it is imported, and several test
# modules import it - which would create and write the developer's real per-user
# log (~/.local/share/vt/vt.log, %LOCALAPPDATA%\\vt\\vt.log on Windows) on every
# test run. VT_LOG_FILE wins over that default location, so point it at a temp
# file for the session. Tests that exercise the default path unset it for
# themselves (tests/shared/test_logging_setup.py).
_TEST_LOG_FILE = Path(tempfile.gettempdir()) / f"vt-tests-{os.getpid()}.log"
os.environ.setdefault("VT_LOG_FILE", str(_TEST_LOG_FILE))

# Lifetime dictation stats are persisted to <data dir>/stats.json. Tests must
# never touch the developer's real totals, so point VT_STATS_FILE at a temp file
# for the whole session. Tests that want a specific path monkeypatch the env var
# themselves (tests/shared/test_stats.py).
_TEST_STATS_FILE = Path(tempfile.gettempdir()) / f"vt-stats-tests-{os.getpid()}.json"
os.environ.setdefault("VT_STATS_FILE", str(_TEST_STATS_FILE))

# Control API socket and endpoint must never touch or conflict with a live
# running engine on the user's default socket.
_TEST_CONTROL_SOCKET = Path(tempfile.gettempdir()) / f"vt-control-tests-{os.getpid()}.sock"
os.environ.setdefault("VT_CONTROL_SOCKET", str(_TEST_CONTROL_SOCKET))
_TEST_CONTROL_ENDPOINT = Path(tempfile.gettempdir()) / f"vt-control-tests-{os.getpid()}.json"
os.environ.setdefault("VT_CONTROL_ENDPOINT", str(_TEST_CONTROL_ENDPOINT))
os.environ.setdefault("VT_CONTROL_ENDPOINT_FILE", str(_TEST_CONTROL_ENDPOINT))

# Never pop up the first-run Tkinter setup window in the test suite (it blocks
# on mainloop() under tests/windows/test_windows_desktop_ux.py when no model is found).
os.environ.setdefault("VT_SETUP_WINDOW", "0")

# The Bluetooth hands-free autoswitch records which WirePlumber value it borrowed
# in the per-user data dir, so a killed process can put it back on the next start.
# A test that exercises the recording path wrote that loan into the developer's
# live data dir, and the next real start then "recovered" a value nothing had
# changed. Same mitigation as the log and stats files above.
_TEST_BT_BORROW_FILE = Path(tempfile.gettempdir()) / f"vt-bt-borrow-tests-{os.getpid()}.json"
os.environ.setdefault("VT_BT_BORROW_FILE", str(_TEST_BT_BORROW_FILE))

# The settings file. From a checkout this resolves to <repo>/config/config.yaml,
# which is usually absent - so it fell through to the per-user
# audio_device_config.json, the very file a packaged install and a *running
# engine* share. Every t2 setter a test called without patching CONFIG_FILE
# rewrote the developer's live settings (mic, output mode, theme, mute) and the
# test still passed. Tests that pin the resolution itself unset this for
# themselves, exactly as tests/shared/test_logging_setup.py does for VT_LOG_FILE.
_TEST_CONFIG_FILE = Path(tempfile.gettempdir()) / f"vt-config-tests-{os.getpid()}.yaml"
os.environ.setdefault("VT_CONFIG_FILE", str(_TEST_CONFIG_FILE))

#: The shipped custom dictionary, captured once per session by
#: ``_isolate_runtime_settings`` (see the note there).
_SHIPPED_DICTIONARY = None


def _user_state_dirs():
    """The real directories holding state that belongs to the user, not a test.

    ``AGENTS.md``: *"tests must monkeypatch `t2.CONFIG_FILE`; never let a test or
    a manual command write the user's live settings."* Nothing enforced that,
    and the failure mode is invisible — the test passes while the developer's own
    config, dictionary or device settings are overwritten.

    Resolved from the pure path helper (``paths``, which imports nothing but
    ``os``) rather than from ``t2``, so the guard cannot drag the app into the
    tests that deliberately pin import behaviour in subprocesses.
    """
    dirs = [Path(__file__).resolve().parent.parent / "config"]
    try:
        from voice_transcriber import paths
        data = Path(paths._data_dir())
    except Exception:  # pragma: no cover - an unimportable app is another test's job
        return dirs
    return dirs + [data, data / "config"]


def _user_state_snapshot():
    """mtime + size for every entry in each user-state directory.

    mtime and size, not contents: they are three syscalls per test rather than a
    hash of the weights directory, and a write cannot preserve both — including
    through the atomic ``mkstemp`` + ``os.replace`` path the config and
    dictionary writers use, which a ``open(..., "w")`` hook would miss.
    """
    state = {}
    for directory in _user_state_dirs():
        try:
            with os.scandir(directory) as entries:
                found = list(entries)
        except OSError:
            continue
        for entry in found:
            try:
                # A folder's own timestamp moves without any write by a test
                # (NTFS updates it lazily), so only its existence counts.
                if entry.is_dir():
                    state[entry.path] = ()
                    continue
                info = entry.stat()
            except OSError:
                continue
            state[entry.path] = (info.st_mtime_ns, info.st_size)
    return state


def _an_engine_is_running():
    """True when the developer's own Voice Transcriber holds the control socket.

    It appends to the same per-user log and rewrites the device settings itself,
    so the guard below cannot attribute its writes. Any engine the *suite* starts
    binds a temp socket (the ``VT_CONTROL_*`` overrides at the top of this file),
    so the probe ignores those overrides and only finds a separate instance.
    """
    try:
        from voice_transcriber import control
    except Exception:  # pragma: no cover - an unimportable app is another test's job
        return False

    overrides = {
        name: os.environ.pop(name, None)
        for name in (control.CONTROL_SOCKET_ENV, control.CONTROL_ENDPOINT_ENV,
                     "VT_CONTROL_ENDPOINT", "VT_CONTROL_ENDPOINT_FILE")
    }
    try:
        if control.unix_sockets_supported():
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(0.25)
            try:
                sock.connect(control.default_socket_path())
                return True
            except OSError:
                return False
            finally:
                sock.close()
        # No AF_UNIX (stock Windows CPython): a bound engine publishes a file.
        return os.path.exists(control.default_endpoint_file())
    finally:
        for name, value in overrides.items():
            if value is not None:
                os.environ[name] = value


@pytest.fixture(scope="session")
def live_engine_running():
    """The engine state at session start; teardown re-probes for mid-run starts."""
    return _an_engine_is_running()


@pytest.fixture(autouse=True)
def _no_writes_to_real_user_state(live_engine_running):
    """Fail the test that writes the user's live config, dictionary or data dir.

    With an engine running, blame is not provable: it writes the same log and
    settings file from another process, so a full run used to fail two tests at
    random while the developer's own instance was up. Then this warns instead.
    """
    before = _user_state_snapshot()
    yield
    after = _user_state_snapshot()
    changed = sorted(
        path for path in set(before) | set(after) if before.get(path) != after.get(path)
    )
    if not changed:
        return
    message = (
        "this test wrote real user state: " + ", ".join(changed)
        + " -- point the path (usually t2.CONFIG_FILE, VT_STATS_FILE, VT_LOG_FILE"
        " or a VT_MODEL_DIR-style env var) at tmp_path instead"
    )
    # Probe again: the developer may launch their engine while the suite is
    # running (observed 2026-12-19, when a fresh engine rewrote stats.json
    # mid-tier and the error landed on an unrelated test's teardown).
    if live_engine_running or _an_engine_is_running():
        warnings.warn(
            UserWarning(
                "not blaming this test, a running engine writes these itself: "
                + message
            ),
            stacklevel=2,
        )
        return
    assert not changed, message


@pytest.fixture(autouse=True)
def _no_real_input_listeners():
    """Keep pynput from hooking the developer's real keyboard and mouse.

    Building a Windows or macOS hotkey manager starts listeners. Under Xorg
    their ``stop()`` can block forever, which hung the suite.

    Uses its own MonkeyPatch: requesting the shared ``monkeypatch`` here would
    set it up before the real-user-state guard, so a test's patched env would
    still be in place when the guard takes its second snapshot.
    """
    try:
        from pynput import keyboard, mouse
    except Exception:  # not installed, or no display to import against
        yield
        return
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(keyboard, "Listener", MagicMock())
        patch.setattr(mouse, "Listener", MagicMock())
        yield


@pytest.fixture(autouse=True)
def _no_real_input_devices():
    """Keep the Linux backend off the developer's real input devices.

    Building a hotkey manager created a real uinput keyboard each time. A full
    run made hundreds a minute, and the desktop reacted to every hotplug with
    lag and repeated keys. It also opened the real ``/dev/input`` nodes.
    """
    with pytest.MonkeyPatch.context() as patch:
        try:
            import uinput
            patch.setattr(uinput, "Device", MagicMock())
        except Exception:  # not installed on this platform
            pass
        try:
            import evdev
            patch.setattr(evdev, "UInput", MagicMock())
            patch.setattr(evdev, "list_devices", lambda *args, **kwargs: [])
        except Exception:
            pass
        real_glob = glob.glob
        patch.setattr(
            glob, "glob",
            lambda pattern, *args, **kwargs: []
            if str(pattern).startswith("/dev/input")
            else real_glob(pattern, *args, **kwargs),
        )
        yield


@pytest.fixture(autouse=True)
def _isolate_runtime_settings():
    """Stop a test's settings mutation leaking into the next one.

    ``t2`` delegates to ``post_processor``, which keeps its own copy of the
    punctuation / structure / cleanup / number / serial / spell / formatter
    modes. ``monkeypatch`` restores ``t2``'s globals but cannot reach across
    into that module, so a test that calls ``load_audio_config()`` or
    ``reset_to_defaults()`` used to leave the renderer in whatever state it
    ended in. That order-dependent leakage is exactly why A6 was reverted once;
    restoring both sides around every test keeps the suite order-independent.

    Only modules already imported are touched, so this cannot force an import
    order on a test that deliberately controls it (the diarization and ASR
    backends pin their own import behaviour in subprocesses).
    """
    modules = {}
    for key in ("t2", "voice_transcriber.t2"):
        mod = sys.modules.get(key)
        if mod is not None:
            modules["t2"] = mod
            break
    for key in ("post_processor", "voice_transcriber.post_processor"):
        mod = sys.modules.get(key)
        if mod is not None:
            modules["pp"] = mod
            break

    t2_attrs = (
        "PUNCTUATION_MODE", "STRUCTURE_MODE", "CLEANUP_MODE", "NUMBER_MODE",
        "NUMBER_DIGITS", "SERIAL_COLLAPSE", "SPELL_COMMAND",
        "FORMATTER", "FORMATTER_MODEL", "FORMATTER_STYLE", "FORMATTER_CONTEXT",
        "DICTATION_HISTORY",
        "MEETING", "MEETING_SPILL_MINUTES", "TYPING_WPM",
        "DIARIZATION", "DIARIZATION_SPEAKERS", "DIARIZATION_MODEL",
        "MEETING_OUTPUT_DIR", "MEETING_OUTPUT_FORMAT",
        "OUTPUT_MODE", "AUTO_TYPE", "AUTO_TYPE_TRAILING_SPACE", "AUTO_TYPE_AUTO_PUNCTUATE",
        "IS_MUTED", "MIDDLE_CLICK_ENABLED", "KEEP_BLUETOOTH_HANDSFREE",
        "MIDDLE_CLICK_LATCH_ENABLED",
        "INPUT_DEVICE_INDEX", "PRIMARY_DEVICE_NAME", "SECONDARY_DEVICE_NAME",
        "OVERRIDE_MODE",
        "SOUND_THEME", "UI_THEME", "MODEL_BACKEND", "OVERRIDE_MODE",
        "LANGUAGE", "WAIT_FOR_MODEL_ON_STARTUP", "HOTKEY_BINDS",
    )
    pp_attrs = (
        "_PUNCTUATION_MODE", "_STRUCTURE_MODE", "_CLEANUP_MODE",
        "_number_digits_mode", "_serial_collapse", "_spell_command",
        "_FORMATTER_ENABLED", "_FORMATTER_MODEL", "_FORMATTER_STYLE",
        "_FORMATTER_CONTEXT",
    )
    saved = []
    t2_mod = modules.get("t2")
    if t2_mod is not None:
        for name in t2_attrs:
            if hasattr(t2_mod, name):
                saved.append((t2_mod, name, getattr(t2_mod, name)))
    pp_mod = modules.get("pp")
    if pp_mod is not None:
        for name in pp_attrs:
            if hasattr(pp_mod, name):
                saved.append((pp_mod, name, getattr(pp_mod, name)))

    # The custom dictionary is module state too, but it is a mapping plus a
    # derived replacer rather than a scalar, so it is restored through its setter
    # instead of setattr. It is captured once per session, and that first capture
    # is itself what triggers the first-use auto-load, so it holds the *shipped*
    # mapping. Without it, a test that loaded a config whose [dictionary] is a
    # small stand-in left the shipped mapping replaced, and test_cleanup_modes
    # then lost `nixos -> NixOS` whenever it happened to run after such a file -
    # which several files do (test_dictionary, test_config_sync, test_post_processor,
    # test_user_workflows), making results depend on file order. The comparison
    # before restoring keeps the common path to a dict copy and a compare.
    global _SHIPPED_DICTIONARY
    if pp_mod is not None and _SHIPPED_DICTIONARY is None:
        _SHIPPED_DICTIONARY = pp_mod.get_custom_dictionary()

    yield

    for mod, name, value in saved:
        setattr(mod, name, value)
    if pp_mod is not None and _SHIPPED_DICTIONARY is not None:
        if pp_mod.get_custom_dictionary() != _SHIPPED_DICTIONARY:
            pp_mod.set_custom_dictionary(_SHIPPED_DICTIONARY)


class PowerCpuMonitor:
    """Utility class to measure CPU utilization and ACPI battery power consumption."""
    def __init__(self, sample_interval=0.05):
        import psutil
        self.process = psutil.Process(os.getpid())
        self.sample_interval = sample_interval

    def measure_cpu_percent(self, duration=1.0):
        """
        Measure process CPU utilization percentage over a specified duration in seconds.
        Returns average CPU percent across samples.
        """
        start_time = time.time()
        cpu_samples = []
        # Prime the psutil cpu_percent calculation
        self.process.cpu_percent(interval=None)

        while time.time() - start_time < duration:
            time.sleep(self.sample_interval)
            cpu_samples.append(self.process.cpu_percent(interval=None))

        return float(np.mean(cpu_samples)) if cpu_samples else 0.0

    def measure_system_power_watts(self):
        """
        Attempt to read power draw in Watts from Linux sysfs power_supply (e.g. laptop battery).
        Returns float Watts if available, or None if unavailable (e.g. AC desktop/VM).
        """
        power_supply_dir = Path("/sys/class/power_supply")
        if not power_supply_dir.exists():
            return None

        for bat in power_supply_dir.glob("BAT*"):
            power_now = bat / "power_now"
            current_now = bat / "current_now"
            voltage_now = bat / "voltage_now"

            if power_now.exists():
                try:
                    return float(power_now.read_text().strip()) / 1e6
                except Exception:
                    pass
            elif current_now.exists() and voltage_now.exists():
                try:
                    c = float(current_now.read_text().strip()) / 1e6  # Amps
                    v = float(voltage_now.read_text().strip()) / 1e6  # Volts
                    return c * v
                except Exception:
                    pass
        return None

@pytest.fixture
def cpu_power_monitor():
    return PowerCpuMonitor()


@pytest.fixture
def fake_asr(monkeypatch):
    """Replace the ASR backend with a deterministic stub (no model / no torch).

    Patches ``transcribe2.transcribe_audio``, which is the single seam used by
    both ``main.process_audio_stream`` and ``micro_batcher``'s worker. Tests can
    mutate ``state['text']`` to control the returned transcript.
    """
    import transcribe2

    state = {"text": "hello world", "calls": []}

    def _fake_transcribe_audio(audio_data=None, audio_path=None, sample_rate=16000, device="cpu", language="en"):
        n = 0 if audio_data is None else len(audio_data)
        state["calls"].append(n)
        return state["text"]

    monkeypatch.setattr(transcribe2, "transcribe_audio", _fake_transcribe_audio, raising=False)
    return state

@pytest.fixture(scope="session", autouse=True)
def cleanup_after_tests():
    """Unload ML models and collect garbage at session teardown."""
    yield
    try:
        import transcribe2
        transcribe2.unload_model()
    except Exception:
        pass
    import gc
    gc.collect()

_BENCHMARK_REPORTS = []


def record_benchmark(category: str, target: str, latency_str: str, throughput_str: str, accuracy_str: str, status: str = "PASS"):
    """Register a benchmark metric row to be reported in the pytest terminal summary."""
    _BENCHMARK_REPORTS.append({
        "category": category,
        "target": target,
        "latency": latency_str,
        "throughput": throughput_str,
        "accuracy": accuracy_str,
        "status": status,
    })


@pytest.fixture
def benchmark_reporter():
    return record_benchmark


@pytest.fixture
def wait_until():
    """Wait for a transition instead of sleeping a guessed margin.

    Several backends fire their callbacks from a ``threading.Timer`` or a freshly
    spawned thread (middle-click hold on Linux/Windows/macOS,
    reader loop). A test that asserts on such a callback after a fixed ``sleep``
    is racing the scheduler: CI failed on exactly that
    (``test_mouse_mode_contract.py`` on macOS, competing with the release
    workflow's builds) while passing on a rerun of identical sources.

    Poll for the state you expect. Callers must keep every "must not have
    happened yet" assertion *before* the wait, so waiting longer can never turn
    a real regression into a pass — and put the state the callback sets into the
    predicate, not just ``call_count``, so a start that fires without the state
    change still fails.

    Returns the predicate's final value, so ``assert wait_until(...)`` reports
    the expectation rather than a bare ``False``.
    """

    def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.005):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(interval)
        return predicate()

    return _wait_until


@pytest.fixture
def require_tap():
    """Skip when a "quick tap" was not quick any more — the host stalled.

    The mirror of :func:`wait_until`. A 20–50 ms press whose release took 300 ms
    of wall clock was not a tap: the backend would have started recording, and
    been right to. Say that, naming the measured numbers, instead of blaming the
    code under test.

    Deliberately *not* skipped when the delay is degenerate (``0``): that is a
    regression, and the caller's "nothing fired" assertions must fail on it.
    """

    def _require_tap(manager, held: float):
        delay = manager.MIDDLE_CLICK_HOLD_DELAY
        if delay > 0 and held >= delay:
            pytest.skip(
                f"host stalled: a quick tap took {held * 1000:.0f} ms, at or "
                f"past the {delay * 1000:.0f} ms hold delay"
            )

    return _require_tap


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Print a clean latency & accuracy benchmark matrix table if any benchmarks ran."""
    if not _BENCHMARK_REPORTS:
        return

    tr = terminalreporter
    tr.write_sep("=", "⚡ LATENCY & ACCURACY BENCHMARK REPORT ⚡", bold=True, cyan=True)
    header = f"{'CATEGORY':<16} {'TARGET / SCENARIO':<26} {'LATENCY':<14} {'THROUGHPUT / RTF':<22} {'ACCURACY / STATUS'}"
    tr.write_line(header, bold=True)
    tr.write_line("-" * (len(header) + 4))

    for row in _BENCHMARK_REPORTS:
        status_color = {"green": True} if row["status"] == "PASS" else {"red": True}
        line = f"{row['category']:<16} {row['target']:<26} {row['latency']:<14} {row['throughput']:<22} {row['accuracy']}"
        tr.write_line(line, **status_color)
    tr.write_sep("=", "", cyan=True)


@pytest.fixture(scope="session")
def sample_audio_file(tmp_path_factory):
    """
    Provides a clean sample audio file with known ground truth text validation.
    Returns tuple: (audio_filepath, expected_text, sample_rate, duration_seconds).
    """
    tmp_dir = tmp_path_factory.mktemp("audio_data")
    wav_path = tmp_dir / "sample_speech.wav"
    expected_text = "the quick brown fox jumps over the lazy dog"

    # Try generating audio with gTTS if available
    try:
        from gtts import gTTS
        mp3_path = tmp_dir / "sample_speech.mp3"
        tts = gTTS(expected_text, lang="en")
        tts.save(str(mp3_path))

        # Convert to 16kHz mono WAV using soundfile / librosa or mpg123
        try:
            import librosa
            audio, sr = librosa.load(str(mp3_path), sr=16000)
            sf.write(str(wav_path), audio, 16000)
            duration = len(audio) / 16000
            return str(wav_path), expected_text, 16000, duration
        except Exception:
            pass
    except Exception:
        pass

    # Fallback synthetic clean 16kHz WAV audio signal
    sr = 16000
    duration = 2.0
    t = np.linspace(0, duration, int(sr * duration), False)
    # Multi-tone voice formant synthesis
    audio = (0.4 * np.sin(2 * np.pi * 300 * t) +
             0.3 * np.sin(2 * np.pi * 700 * t) +
             0.2 * np.sin(2 * np.pi * 2100 * t)).astype(np.float32)

    sf.write(str(wav_path), audio, sr)
    # Tones are not speech: no expected text, so accuracy assertions can skip.
    return str(wav_path), None, sr, duration
