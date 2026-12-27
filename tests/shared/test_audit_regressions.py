#!/usr/bin/env python3
"""Regression tests for bugs found in the pre-launch audit.

Each test here pins a *specific defect* that shipped and was found by turning on
a linter and reading the code — not by a test, because no test covered it. They
are grouped in one file so the failure modes are documented together. Every one
of these passed silently before the fix, so they are worth more than their line
count:

1. ``load_audio_config`` assigned to three module globals without declaring them
   ``global``, so ``language``, ``wait_for_model_on_startup`` and ``enable_slm``
   were written to throwaway locals and silently ignored.
2. ``reset_terminal`` used ``sys`` before a later ``import sys`` made it local,
   so it raised ``UnboundLocalError`` on every call and the enclosing
   ``except Exception`` hid it. The terminal/clipboard reset did nothing.
3. The tkinter notification overlay built a Python script by string
   interpolation and ran it with ``python -c``, so a quote in the notification
   text broke the script and crafted text injected code.
"""

import os
import socket
import sys
from pathlib import Path

import pytest
import yaml

#: Repo root, for the flake-text pins below.
REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 1. Config values must actually reach the module globals.
# ---------------------------------------------------------------------------
class TestConfigGlobalsReachTheModule:
    """`language`, `wait_for_model_on_startup` and `enable_slm` are globals."""

    @pytest.fixture
    def cfg(self, tmp_path, monkeypatch):
        import t2
        import post_processor

        path = tmp_path / "config.yaml"
        # `load_audio_config()` resolves its own path; point it at the temp file
        # so the real user config is never read or written.
        monkeypatch.setattr(t2, "get_config_file", lambda: path)
        saved = (t2.LANGUAGE, t2.WAIT_FOR_MODEL_ON_STARTUP, t2.ENABLE_SLM)
        saved_language = post_processor.get_language()
        saved_env = {
            k: os.environ.get(k)
            for k in ("VT_LANGUAGE", "VT_ENABLE_SLM", "VT_WAIT_FOR_MODEL_ON_STARTUP")
        }
        yield path
        # These are process-wide globals, so a test that changes them must put
        # them back or it contaminates every later test in the same run.
        t2.LANGUAGE, t2.WAIT_FOR_MODEL_ON_STARTUP, t2.ENABLE_SLM = saved
        post_processor.set_language(saved_language)
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_language_from_config_reaches_the_global(self, cfg, monkeypatch):
        import t2

        monkeypatch.delenv("VT_LANGUAGE", raising=False)
        cfg.write_text(yaml.dump({"language": "fr"}))
        t2.load_audio_config()
        assert t2.LANGUAGE == "fr"

    def test_wait_for_model_from_config_reaches_the_global(self, cfg, monkeypatch):
        import t2

        monkeypatch.delenv("VT_WAIT_FOR_MODEL_ON_STARTUP", raising=False)
        cfg.write_text(yaml.dump({"wait_for_model_on_startup": False}))
        t2.load_audio_config()
        assert t2.WAIT_FOR_MODEL_ON_STARTUP is False

    def test_enable_slm_from_config_reaches_the_global(self, cfg, monkeypatch):
        import t2

        monkeypatch.delenv("VT_ENABLE_SLM", raising=False)
        cfg.write_text(yaml.dump({"enable_slm": True}))
        t2.load_audio_config()
        assert t2.ENABLE_SLM is True

    def test_loaded_language_is_not_clobbered_on_save(self, cfg, monkeypatch):
        """A save used to write the stale default back over the user's file."""
        import t2

        monkeypatch.delenv("VT_LANGUAGE", raising=False)
        cfg.write_text(yaml.dump({"language": "de"}))
        t2.load_audio_config()
        t2.save_audio_config(file_path=cfg)
        assert yaml.safe_load(cfg.read_text())["language"] == "de"

    def test_env_still_overrides_the_config_file(self, cfg, monkeypatch):
        import t2

        cfg.write_text(yaml.dump({"language": "fr"}))
        monkeypatch.setenv("VT_LANGUAGE", "ja")
        t2.load_audio_config()
        assert t2.LANGUAGE == "ja"

    def test_resolved_language_is_published_to_the_backend(self, cfg, monkeypatch):
        """The acoustic backend reads `VT_LANGUAGE`, not the global."""
        import t2

        monkeypatch.delenv("VT_LANGUAGE", raising=False)
        cfg.write_text(yaml.dump({"language": "es"}))
        t2.load_audio_config()
        assert os.environ["VT_LANGUAGE"] == "es"


class TestLanguagePlumbing:
    def test_transcribe2_uses_the_configured_language_when_none_given(self, monkeypatch):
        import transcribe2

        seen = {}

        class FakeBackend:
            @staticmethod
            def transcribe_audio(**kwargs):
                seen.update(kwargs)
                return "text"

        monkeypatch.setattr(transcribe2, "get_backend", lambda *a, **k: FakeBackend)
        monkeypatch.setenv("VT_LANGUAGE", "de")
        transcribe2.transcribe_audio(audio_data=[])
        assert seen["language"] == "de"
        transcribe2.transcribe_audio(audio_data=[], language="fr")
        assert seen["language"] == "fr"

    def test_non_english_cleanup_keeps_native_words(self):
        import post_processor as pp

        german = "Wir treffen uns um drei Uhr."
        assert pp.clean_speech_transcription(
            german, skip_slm=True, cleanup_mode="artifacts", language="de"
        ) == german


# ---------------------------------------------------------------------------
# 2. reset_terminal must actually do its job.
# ---------------------------------------------------------------------------
class TestResetTerminal:
    """It used to raise `UnboundLocalError` and swallow it, doing nothing."""

    @pytest.mark.skipif(sys.platform == "win32", reason="reset_terminal is a POSIX path")
    def test_outside_the_tui_it_runs_reset(self, monkeypatch):
        import subprocess

        import t2

        monkeypatch.delenv("VT_TUI_SOCKET", raising=False)
        monkeypatch.delenv("VT_TUI_BIN", raising=False)
        ran = []
        monkeypatch.setattr(os, "system", lambda cmd: ran.append(cmd))
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a))

        t2.reset_terminal()

        assert any(call and call[0] == ["reset"] for call in ran), (
            "reset_terminal did not reach the reset command"
        )

    def test_inside_the_tui_it_leaves_the_terminal_alone(self, monkeypatch):
        """The TUI owns raw mode, so `reset_terminal` must not fight it."""
        import subprocess

        import t2

        monkeypatch.setenv("VT_TUI_SOCKET", "/tmp/vt-test.sock")
        ran = []
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a))

        t2.reset_terminal()

        assert ran == [], "reset_terminal must not kill or spawn unrelated processes in the TUI"

    @pytest.mark.skipif(sys.platform == "win32", reason="reset_terminal is a POSIX path")
    def test_it_never_shells_out_or_pkills_clipboard_owners(self, monkeypatch):
        import subprocess
        import t2

        monkeypatch.delenv("VT_TUI_SOCKET", raising=False)
        monkeypatch.delenv("VT_TUI_BIN", raising=False)
        calls = []
        monkeypatch.setattr(os, "system", lambda cmd: calls.append(cmd))
        monkeypatch.setattr(subprocess, "run", lambda argv, **kw: calls.append(tuple(argv)))

        t2.reset_terminal()

        assert ("reset",) in calls
        assert not any("pkill" in str(call) for call in calls)
        assert "reset" not in calls


# ---------------------------------------------------------------------------
# 3. The overlay script must treat notification text as data, never code.
# ---------------------------------------------------------------------------
class _FakePopen:
    """Records the argv instead of spawning a process."""

    last_args = None

    def __init__(self, args, **kwargs):
        _FakePopen.last_args = list(args)
        self.args = list(args)

    def terminate(self):
        pass

    def wait(self, timeout=None):
        pass

    def kill(self):
        pass


@pytest.fixture
def overlay(monkeypatch):
    import notifications

    # Keep the test hermetic: no display probing, no `which` subprocesses.
    monkeypatch.setattr(
        notifications.VisualNotification, "_detect_display_environment", lambda self: "none"
    )
    monkeypatch.setattr(
        notifications.VisualNotification, "_detect_available_tools", lambda self: []
    )
    monkeypatch.delenv("XAUTHORITY", raising=False)  # no session lookup
    monkeypatch.setattr(notifications.subprocess, "Popen", _FakePopen)
    _FakePopen.last_args = None
    return notifications


class TestOverlayScriptIsNotInjectable:
    HOSTILE = 'x"); import os; os.system("echo pwned"); ("'

    def test_hostile_text_still_compiles(self, overlay):
        """The payload used to close the string and break (or inject into) it."""
        notifier = overlay.VisualNotification(app_name='App "quoted"', enable_logging=False)
        notifier._create_tkinter_overlay(self.HOSTILE, "#ff4444", False)

        script = _FakePopen.last_args[2]
        code = compile(script, "<overlay>", "exec")  # SyntaxError if the payload escaped
        assert code is not None

    def test_payload_is_passed_as_a_literal_not_as_code(self, overlay):
        notifier = overlay.VisualNotification(app_name="App", enable_logging=False)
        notifier._create_tkinter_overlay(self.HOSTILE, "#ff4444", False)

        script = _FakePopen.last_args[2]
        # repr() of the payload appears verbatim, i.e. as data inside a literal.
        assert repr(self.HOSTILE) in script
        # And the dangerous call is inside that literal, not a statement.
        assert 'import os; os.system("echo pwned")' not in script.replace(repr(self.HOSTILE), "")

    def test_the_persistence_flag_is_a_literal(self, overlay):
        notifier = overlay.VisualNotification(app_name="App", enable_logging=False)
        notifier._create_tkinter_overlay("hi", "#ff4444", True)
        script = _FakePopen.last_args[2]
        code = compile(script, "<overlay>", "exec")
        assert code is not None
        assert "if True:" in script


class TestOverlayProcessListIsGuarded:
    def test_cleanup_empties_the_list(self, overlay):
        notifier = overlay.VisualNotification(app_name="App", enable_logging=False)
        notifier._create_tkinter_overlay("hi", "#ff4444", False)
        assert len(notifier.overlay_processes) == 1

        notifier._cleanup_overlays()

        assert notifier.overlay_processes == []

    def test_cleanup_is_safe_to_call_when_empty(self, overlay):
        notifier = overlay.VisualNotification(app_name="App", enable_logging=False)
        notifier._cleanup_overlays()
        assert notifier.overlay_processes == []


# ---------------------------------------------------------------------------
# 4. TUI ratatui socket security & permissions
# ---------------------------------------------------------------------------
@pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(socket, "AF_UNIX") or not hasattr(os, "getuid"),
    reason="Ratatui socket is Unix-only",
)
class TestTuiSocketSecurity:
    """Socket must use isolated directory (mode 0700) when XDG_RUNTIME_DIR is unset
    and socket file itself must be chmod 0600."""

    def test_default_socket_path_with_xdg(self, monkeypatch, tmp_path):
        import tui_ratatui

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        tui_obj = tui_ratatui.RatatuiTui(binary="dummy")
        assert tui_obj.socket_path == os.path.join(str(tmp_path), f"vt-tui-{os.getuid()}.sock")

    def test_default_socket_path_without_xdg_creates_isolated_dir(self, monkeypatch, tmp_path):
        import tempfile
        import tui_ratatui

        monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

        tui_obj = tui_ratatui.RatatuiTui(binary="dummy")
        expected_dir = os.path.join(str(tmp_path), f"vt-{os.getuid()}")
        assert tui_obj.socket_path == os.path.join(expected_dir, f"vt-tui-{os.getuid()}.sock")
        assert os.path.isdir(expected_dir)
        mode = os.stat(expected_dir).st_mode & 0o777
        assert mode == 0o700

    @pytest.mark.parametrize("kind", ["permissive", "symlink"])
    def test_unsafe_directory_leaves_existing_file_untouched(self, tmp_path, kind):
        import tui_ratatui

        actual = tmp_path / "actual"
        actual.mkdir(mode=0o700)
        directory = actual
        if kind == "permissive":
            actual.chmod(0o755)
        else:
            directory = tmp_path / "link"
            directory.symlink_to(actual, target_is_directory=True)
        target = actual / "test.sock"
        target.write_text("keep me")
        tui = tui_ratatui.RatatuiTui(binary="dummy", socket_path=str(directory / "test.sock"))
        with pytest.raises(PermissionError):
            tui.start()
        assert target.read_text() == "keep me"

    def test_existing_regular_file_is_not_unlinked(self, tmp_path):
        import tui_ratatui

        target = tmp_path / "test.sock"
        target.write_text("keep me")
        tui = tui_ratatui.RatatuiTui(binary="dummy", socket_path=str(target))
        with pytest.raises(PermissionError):
            tui.start()
        assert target.read_text() == "keep me"

    def test_stop_after_failed_bind_does_not_unlink_another_file(self, tmp_path, monkeypatch):
        import tui_ratatui

        target = tmp_path / "test.sock"
        tui = tui_ratatui.RatatuiTui(binary="dummy", socket_path=str(target))

        class FailedSocket:
            def bind(self, path):
                target.write_text("keep me")
                raise OSError("bind failed")

            def close(self):
                pass

        monkeypatch.setattr(tui_ratatui.socket, "socket", lambda *args: FailedSocket())
        with pytest.raises(OSError, match="bind failed"):
            tui.start()
        tui.stop()
        assert target.read_text() == "keep me"

    def test_directory_creation_failure_does_not_fall_back_to_shared_tmp(self, monkeypatch, tmp_path):
        import tempfile
        import tui_ratatui

        monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        def fail(*args, **kwargs):
            raise OSError("cannot create directory")
        monkeypatch.setattr(os, "makedirs", fail)
        with pytest.raises(OSError, match="cannot create"):
            tui_ratatui.RatatuiTui(binary="dummy")

    def test_socket_permissions_chmod_0600(self, monkeypatch):
        import shutil
        import socket
        import subprocess
        import tempfile
        import tui_ratatui

        d = tempfile.mkdtemp(prefix="vtsock-")
        sock_path = os.path.join(d, "test.sock")
        tui_obj = tui_ratatui.RatatuiTui(binary="dummy", socket_path=sock_path)
        tui_obj.ui_theme = "cyan"

        real_popen = subprocess.Popen

        def fake_popen(*args, **kwargs):
            if args and args[0] and args[0][0] == "dummy":
                client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                client.connect(sock_path)
                fake_popen._client = client

                class DummyProc:
                    def poll(self):
                        return None

                    def kill(self):
                        pass

                    def wait(self, timeout=None):
                        pass

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        pass

                return DummyProc()
            return real_popen(*args, **kwargs)

        monkeypatch.setattr(subprocess, "Popen", fake_popen)
        try:
            tui_obj.start()
            mode = os.stat(sock_path).st_mode & 0o777
            assert mode == 0o600
        finally:
            tui_obj.stop()
            if hasattr(fake_popen, "_client"):
                fake_popen._client.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_start_unlinking_handles_oserror_gracefully(self, monkeypatch):
        import shutil
        import socket
        import subprocess
        import tempfile
        import tui_ratatui

        d = tempfile.mkdtemp(prefix="vtsock-")
        sock_path = os.path.join(d, "test_oserror.sock")
        tui_obj = tui_ratatui.RatatuiTui(binary="dummy", socket_path=sock_path)
        tui_obj.ui_theme = "cyan"

        real_unlink = os.unlink

        def mock_unlink(path):
            if path == sock_path:
                raise OSError("Simulated unlink failure")
            real_unlink(path)

        monkeypatch.setattr(os, "unlink", mock_unlink)

        real_popen = subprocess.Popen

        def fake_popen(*args, **kwargs):
            if args and args[0] and args[0][0] == "dummy":
                client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                client.connect(sock_path)
                fake_popen._client = client

                class DummyProc:
                    def poll(self):
                        return None

                    def kill(self):
                        pass

                    def wait(self, timeout=None):
                        pass

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        pass

                return DummyProc()
            return real_popen(*args, **kwargs)

        monkeypatch.setattr(subprocess, "Popen", fake_popen)
        try:
            # Should not raise OSError
            tui_obj.start()
        finally:
            # Restore unlink before stop() cleans up
            monkeypatch.undo()
            tui_obj.stop()
            if hasattr(fake_popen, "_client"):
                fake_popen._client.close()
            shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------------------
# 5. Config resolution must not hijack files from CWD when outside repo
# ---------------------------------------------------------------------------
class TestConfigResolutionIsolation:
    """Installed builds outside a repo checkout must not hijack arbitrary CWD files."""

    def test_get_config_file_ignores_cwd_when_repo_root_is_none(self, monkeypatch, tmp_path):
        import t2
        from voice_transcriber import paths

        # See test_get_config_file_anchors_to_repo_root: the session default is a
        # temp file, and this test is about the resolution itself.
        monkeypatch.delenv("VT_CONFIG_FILE", raising=False)

        foreign_dir = tmp_path / "foreign"
        foreign_dir.mkdir()
        dummy_json = foreign_dir / "config.json"
        dummy_json.write_text('{"hijacked": true}')

        dummy_yaml = foreign_dir / "config.yaml"
        dummy_yaml.write_text("hijacked: true")

        monkeypatch.chdir(foreign_dir)
        monkeypatch.setattr(paths, "find_repo_root", lambda: None)

        config_path = t2.get_config_file()
        assert config_path != dummy_json.resolve()
        assert config_path != dummy_yaml.resolve()
        assert config_path == t2.GLOBAL_CONFIG_FILE

    def test_get_config_file_anchors_to_repo_root(self, monkeypatch, tmp_path):
        import t2
        from voice_transcriber import paths

        # The session points VT_CONFIG_FILE at a temp file so a test cannot write
        # the live settings; this test is about the *resolution*, so it unseats
        # that default for its own duration.
        monkeypatch.delenv("VT_CONFIG_FILE", raising=False)

        repo_dir = tmp_path / "fake_repo"
        repo_config_dir = repo_dir / "config"
        repo_config_dir.mkdir(parents=True)
        repo_yaml = repo_config_dir / "config.yaml"
        repo_yaml.write_text("language: en")

        other_dir = tmp_path / "other"
        other_dir.mkdir()
        other_yaml = other_dir / "config.yaml"
        other_yaml.write_text("language: es")

        monkeypatch.chdir(other_dir)
        monkeypatch.setattr(paths, "find_repo_root", lambda: str(repo_dir))

        config_path = t2.get_config_file()
        assert config_path == repo_yaml.resolve()
        assert config_path != other_yaml.resolve()

    def test_dictionary_does_not_pollute_cwd_when_repo_root_is_none(self, monkeypatch, tmp_path):
        from voice_transcriber import dictionary, paths

        work_dir = tmp_path / "work"
        work_dir.mkdir()
        monkeypatch.chdir(work_dir)
        monkeypatch.setattr(paths, "find_repo_root", lambda: None)
        monkeypatch.setattr(paths, "get_data_dir", lambda: str(tmp_path / "data"))

        common = dictionary.get_common_dictionary_path()
        local = dictionary.get_local_dictionary_path(create=True)

        assert not (work_dir / "config").exists(), "CWD config directory should not be created"
        assert str(common).startswith(str(tmp_path / "data" / "config"))
        assert str(local).startswith(str(tmp_path / "data" / "config"))

    @pytest.mark.slow
    def test_the_cohere_loader_does_not_search_cwd(self, monkeypatch, tmp_path):
        """A model directory is loaded with ``trust_remote_code=True``.

        Regression: ``load_model`` searched ``<cwd>/models/cohere`` and accepted
        any directory holding a ``model.safetensors``, so a ``config.json`` plus a
        ``modeling_*.py`` dropped next to the directory the user launches from was
        executed as that user - remote code with no trust boundary at all.
        """
        # `tests/shared` also runs in the pip-based Windows and macOS CI jobs,
        # which are deliberately model-free - no torch. Skip rather than fail the
        # whole file: the CWD-trust fix still gets checked on Linux, and this is
        # the same guard style `test_devshell_toolchain_pins` uses.
        pytest.importorskip("torch")
        from voice_transcriber import transcribe_cohere

        work_dir = tmp_path / "foreign"
        work_dir.mkdir()
        monkeypatch.chdir(work_dir)

        dirs = transcribe_cohere._candidate_model_dirs()
        cwd = os.path.abspath(str(work_dir))
        assert dirs
        assert not any(os.path.abspath(d).startswith(cwd) for d in dirs), dirs


# ---------------------------------------------------------------------------
# 6. Zenity notifications must escape XML/Pango characters
# ---------------------------------------------------------------------------
class TestZenityNotificationEscaping:
    """Zenity Pango markup requires <>& to be escaped to prevent syntax errors."""

    def test_zenity_escapes_xml_characters(self, monkeypatch):
        import notifications

        monkeypatch.setattr(
            notifications.VisualNotification, "_detect_display_environment", lambda self: "none"
        )
        monkeypatch.setattr(
            notifications.VisualNotification, "_detect_available_tools", lambda self: []
        )

        commands = []

        def fake_popen(cmd, **kwargs):
            commands.append(cmd)

            class DummyProcess:
                pass

            return DummyProcess()

        monkeypatch.setattr(notifications.subprocess, "Popen", fake_popen)
        notifier = notifications.VisualNotification(app_name="TestApp", enable_logging=False)
        notifier._create_zenity_notification('Error: <50% & "High"> alert!', persistent=False)

        assert len(commands) == 1
        cmd = commands[0]
        text_arg = next(arg for arg in cmd if arg.startswith("--text="))
        assert '<span font="12">Error: &lt;50% &amp; &quot;High&quot;&gt; alert!</span>' in text_arg
        assert "<50%" not in text_arg
        assert "& " not in text_arg

    def test_terminal_notification_fallback_survives_ascii_stdout(self, monkeypatch):
        import notifications
        notifier = notifications.VisualNotification(app_name="TestApp", enable_logging=False)
        real_print = print

        def ascii_only_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            text.encode("ascii")
            real_print(*args, **kwargs)

        monkeypatch.setattr("builtins.print", ascii_only_print)
        # Printing box chars will raise UnicodeEncodeError and trigger fallback
        notifier._show_terminal_notification("hello", "info")



# ---------------------------------------------------------------------------
# 7. Backend import must not permanently silence stderr (fd 2).
# ---------------------------------------------------------------------------
class TestStderrNotSilencedOnBackendImport:
    """Importing the Cohere backend must not redirect process fd 2 to /dev/null."""

    @pytest.mark.slow
    @pytest.mark.skipif(not sys.platform.startswith("linux"), reason="inspects /proc/self/fd/2")
    def test_import_cohere_backend_keeps_stderr_intact(self):
        import subprocess

        code = (
            "import sys; sys.path.insert(0, 'src'); "
            "import voice_transcriber.transcribe2 as t; "
            "t.get_backend('cohere'); "
            "import os; "
            "print(os.readlink('/proc/self/fd/2'))"
        )
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        target = res.stdout.strip()
        assert target != "/dev/null", f"fd 2 was redirected to {target}"


class TestProcessAudioStreamChunkedInput:
    """process_audio_stream must calculate duration from sample count, not chunk count."""

    def test_list_of_chunks_is_not_dropped_as_under_duration(self, monkeypatch):
        import numpy as np
        import t2

        # 30 chunks of 1024 samples = 30,720 samples (~1.92s at 16kHz)
        chunks = [np.zeros(1024, dtype=np.float32) for _ in range(30)]

        called = []
        monkeypatch.setattr(t2, "get_model", lambda **kw: None)
        monkeypatch.setattr(
            t2,
            "transcribe_audio",
            lambda audio_data, sample_rate, **kw: (
                called.append((len(audio_data), sample_rate)) or "test transcription"
            ),
        )

        text, _ = t2.process_audio_stream(chunks)
        assert text == "test transcription"
        assert len(called) == 1
        assert called[0][0] == 30 * 1024


class TestStartupInterruptionCleansUp:
    """Interruption (SIGINT / KeyboardInterrupt) during startup waits must clean up resources."""

    def test_interruption_during_preload_wait_calls_cleanup(self, monkeypatch):
        from unittest.mock import MagicMock
        import voice_transcriber.main as vt_main

        cleaned = []

        class FakePreloadThread:
            def is_alive(self):
                return True

            def join(self, timeout=None):
                raise KeyboardInterrupt()

        monkeypatch.setattr(vt_main, "load_audio_config", lambda: None)
        monkeypatch.setattr(vt_main, "preload_model", lambda **kw: FakePreloadThread())
        monkeypatch.setattr(vt_main, "create_tui", lambda: MagicMock())
        monkeypatch.setattr(vt_main.SimpleVoiceTranscriber, "_start_model_load_watcher", lambda self: None)
        monkeypatch.setattr(vt_main.SimpleVoiceTranscriber, "_safe_tui_start", lambda self: None)
        monkeypatch.setattr(vt_main.SimpleVoiceTranscriber, "cleanup", lambda self: cleaned.append(True))

        with pytest.raises(KeyboardInterrupt):
            vt_main.SimpleVoiceTranscriber()

        assert len(cleaned) == 1


class TestProcessReaping:
    """Spawned notification and audio cue processes must be waited on to prevent zombie leaks."""

    def test_notification_overlay_waits_for_child_process(self, monkeypatch):
        import notifications
        waited = []

        class MockProc:
            def wait(self, timeout=None):
                waited.append(True)

        monkeypatch.setattr(notifications.subprocess, "Popen", lambda *a, **kw: MockProc())
        notifier = notifications.VisualNotification(app_name="TestApp", enable_logging=False)
        notifier._create_zenity_notification("Test", persistent=False)
        import time
        time.sleep(0.05)
        assert len(waited) == 1

    def test_linux_audio_cue_waits_for_child_process(self, monkeypatch):
        from voice_transcriber.platform.linux.audio_cues import LinuxAudioCuePlayer
        import shutil
        waited = []

        class MockProc:
            def wait(self, timeout=None):
                waited.append(True)

        player = LinuxAudioCuePlayer()
        monkeypatch.setattr(shutil, "which", lambda cmd: "/bin/paplay" if cmd == "paplay" else None)
        monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: MockProc())
        player.play_cue("start")
        import time
        time.sleep(0.05)
        assert len(waited) == 1


def test_visual_notification_show_warning_signatures(monkeypatch):
    """show_warning must accept both single-arg and (title, message) two-arg forms."""
    from unittest.mock import MagicMock
    import notifications
    warnings = []
    fake_tui = MagicMock()
    fake_tui.print_warning = lambda title, msg: warnings.append((title, msg))

    monkeypatch.setattr(notifications.VisualNotification, "_create_overlay", lambda *a, **kw: None)
    monkeypatch.setattr(notifications.threading, "Timer", lambda *a, **kw: MagicMock())

    notifier = notifications.VisualNotification(app_name="VT", tui=fake_tui, enable_logging=False)
    notifier.show_warning("Just a warning message")
    assert warnings[-1] == ("WARNING", "Just a warning message")

    notifier.show_warning("Custom Title", "Detailed warning message")
    assert warnings[-1] == ("Custom Title", "Detailed warning message")







def test_missing_portaudio_is_a_clear_error_not_an_import_crash():
    """`import sounddevice` calls Pa_Initialize(), which raises where no audio
    stack answers (container, headless session, AppImage namespace hiding
    /dev/snd). That used to abort the whole process at import, so `help` and
    `doctor` - neither of which touches audio - died with a traceback.
    """
    import t2

    fallback = t2.NoAudioBackend(RuntimeError("Pa_Initialize failed"))
    with pytest.raises(RuntimeError, match="no audio backend"):
        fallback.query_devices()
    # The real module must still expose a sounddevice object when audio works.
    assert t2.sd is not None


def test_bundled_alsa_config_is_only_used_when_the_host_one_cannot_load():
    """The AppImage workaround must not reach `nix run` on the same host.

    v1.5.1 forced `ALSA_CONFIG_PATH` to the bundle's own alsa.conf whenever
    `/etc/NIXOS` existed. The bundle's copy has the pre-load hook deleted, so
    `alsa.conf.d` (PipeWire, PulseAudio) never loads: PortAudio then enumerates
    *only* raw `hw:` nodes, PipeWire's processed source disappears from the mic
    list, and the device a user had picked becomes unopenable. Verified on a
    NixOS box: the wrapper's env gave `[HD-Audio Generic, acp-pdm-mach]`, while
    the host config gave `[HD-Audio Generic, pipewire, default]`.

    The discriminator has to be whether the host config actually loads, not
    whether the box is NixOS.
    """
    flake = (REPO_ROOT / "flake.nix").read_text(encoding="utf-8")
    wrapper = flake.split('cat > $out/bin/vt << EOF', 1)[1].split("EOF", 1)[0]
    assert "ALSA_CONFIG_PATH" in wrapper, "the AppImage ALSA fix was removed"

    branch = wrapper.split('if [ -z "\\$ALSA_CONFIG_PATH" ]', 1)[1]
    branch = branch.split("fi", 1)[0]
    assert "aplay -L" in branch, (
        "the bundled ALSA config is selected without probing the host config; "
        "that hides PipeWire from `nix run`/`nix build` users"
    )
