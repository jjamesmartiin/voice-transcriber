"""Tests for the allowlisted voice-command controller (model-free, no engine)."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest
import yaml

import command_controller as cc


def _write(tmp_path, data):
    path = tmp_path / "commands.yaml"
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _entry(**overrides):
    entry = {
        "phrase": "open browser",
        "argv": ["xdg-open", "https://example.com"],
        "confirm": False,
    }
    entry.update(overrides)
    return entry


def _config(*entries, extra=None):
    data = {"version": 1, "commands": list(entries)}
    if extra:
        data.update(extra)
    return data


class FakeEngine:
    def __init__(self, statuses, *, command_mode=False):
        self.statuses = list(statuses)
        self.command_mode = command_mode
        self.calls = []
        self._last = {"state": "READY", "last_transcription": ""}

    def status(self):
        if self.statuses:
            nxt = self.statuses.pop(0)
            if isinstance(nxt, BaseException):
                raise nxt
            self._last = dict(nxt)
        status = dict(self._last)
        status.setdefault("state", "READY")
        if "command_mode" not in status:
            status["command_mode"] = self.command_mode
        return status

    def set_command_mode(self, enabled):
        self.calls.append(enabled)
        self.command_mode = enabled
        return {"ok": True, "command_mode": enabled}


class FakeRunner:
    def __init__(self, *, returncode=0, raises=None):
        self.calls = []
        self.returncode = returncode
        self.raises = raises

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.raises is not None:
            raise self.raises
        return SimpleNamespace(returncode=self.returncode)


def _collect():
    lines = []
    return lines, lines.append


def test_load_and_exact_normalised_matching(tmp_path):
    path = _write(
        tmp_path,
        _config(
            {
                "phrases": ["Open Browser", "launch the browser"],
                "argv": ["xdg-open", "https://example.com"],
                "description": "Open a browser",
            },
            _entry(phrase="what's the time?", argv=["notify-send", "hi"]),
        ),
    )
    book = cc.load_commands(path)
    assert len(book.actions) == 3

    action = book.match("  OPEN   browser!!! ")
    assert action is not None and action.phrase == "Open Browser"
    assert action.argv == ("xdg-open", "https://example.com")
    assert action.confirm is True
    assert action.timeout_s == 30.0

    time_action = book.match("What's the time")
    assert time_action is not None and time_action.phrase == "what's the time?"

    # Exact only: added words, partial phrases and empty/unknown text never match.
    assert book.match("open browser now") is None
    assert book.match("open") is None
    assert book.match("something else") is None
    assert book.match("   ") is None


def test_relative_cwd_is_resolved_and_timeout_preserved(tmp_path):
    sub = tmp_path / "work"
    sub.mkdir()
    path = _write(tmp_path, _config(_entry(cwd="work", timeout=2.5)))
    action = cc.load_commands(path).match("open browser")
    assert action is not None
    assert action.cwd == str(sub.resolve())
    assert action.timeout_s == 2.5


@pytest.mark.parametrize(
    "payload,needle",
    [
        ("not: [valid", "not valid YAML"),
        ("- just\n- a list\n", "top level must be a mapping"),
        ("commands: []\nextra: 1\n", "unknown top-level key"),
        ("version: 2\ncommands: []\n", "unsupported commands version"),
        ("version: true\ncommands: []\n", "unsupported commands version"),
        ("version: 1\ncommands: {}\n", "'commands' must be a list"),
        ("version: 1\ncommands: [1]\n", "must be a mapping"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: [echo]\n    nope: 1\n",
         "unknown key"),
        ("version: 1\ncommands:\n  - argv: [echo]\n", "needs a 'phrase' or 'phrases'"),
        ("version: 1\ncommands:\n  - phrase: '!!!'\n    argv: [echo]\n",
         "phrase must be a non-empty string"),
        ("version: 1\ncommands:\n  - phrases: nope\n    argv: [echo]\n",
         "'phrases' must be a non-empty list"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: echo\n",
         "'argv' must be a non-empty list"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: []\n",
         "'argv' must be a non-empty list"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: [echo, 5]\n",
         "'argv' must be a non-empty list"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: [echo, '']\n",
         "'argv' must be a non-empty list"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: [echo]\n    description: 5\n",
         "'description' must be a string"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: [echo]\n    confirm: 'yes'\n",
         "'confirm' must be true or false"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: [echo]\n    timeout: 0\n",
         "'timeout' must be a positive number"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: [echo]\n    timeout: .nan\n",
         "'timeout' must be a positive number"),
        ("version: 1\ncommands:\n  - phrase: hi\n    argv: [echo]\n    cwd: /no/such/dir\n",
         "'cwd' is not a directory"),
        ("version: 1\ncommands:\n  - phrase: open x\n    argv: [a]\n"
         "  - phrase: 'Open, X!'\n    argv: [b]\n",
         "duplicates"),
    ],
)
def test_malformed_configs_are_rejected(tmp_path, payload, needle):
    path = _write(tmp_path, payload)
    with pytest.raises(cc.CommandConfigError) as caught:
        cc.load_commands(path)
    assert needle in str(caught.value)


def test_missing_config_is_a_clear_error(tmp_path):
    with pytest.raises(cc.CommandConfigError) as caught:
        cc.load_commands(tmp_path / "absent.yaml")
    assert "no command allowlist" in str(caught.value)


def test_dry_run_never_calls_the_runner(tmp_path):
    action = cc.load_commands(_write(tmp_path, _config(_entry()))).match("open browser")
    lines, out = _collect()
    runner = FakeRunner()
    assert cc.execute_action(action, execute=False, runner=runner, out=out) is False
    assert runner.calls == []
    assert any("Dry run" in line for line in lines)


def test_execute_requires_confirmation_on_a_tty(tmp_path):
    action = cc.load_commands(
        _write(tmp_path, _config(_entry(confirm=True)))
    ).match("open browser")
    lines, out = _collect()
    runner = FakeRunner()

    # Non-TTY without --yes is refused (never hangs waiting for input).
    assert cc.execute_action(
        action, execute=True, yes=False, stdin_isatty=lambda: False,
        runner=runner, out=out,
    ) is False
    assert runner.calls == []
    assert any("Refused" in line for line in lines)

    # Declining also leaves it unrunnable.
    assert cc.execute_action(
        action, execute=True, yes=False, stdin_isatty=lambda: True,
        prompt=lambda _: "n", runner=runner, out=out,
    ) is False
    assert runner.calls == []

    # Accepting runs exactly one argv list with shell disabled.
    assert cc.execute_action(
        action, execute=True, yes=False, stdin_isatty=lambda: True,
        prompt=lambda _: "yes", runner=runner, out=out,
    ) is True
    assert len(runner.calls) == 1
    argv, kwargs = runner.calls[0]
    assert argv == ["xdg-open", "https://example.com"]
    assert kwargs == {"shell": False, "cwd": None, "timeout": 30.0}


def test_confirm_false_and_yes_bypass_the_prompt(tmp_path):
    action = cc.load_commands(_write(tmp_path, _config(_entry(confirm=False)))).match(
        "open browser")
    runner = FakeRunner()
    assert cc.execute_action(
        action, execute=True, yes=False, stdin_isatty=lambda: False,
        runner=runner, out=lambda line: None,
    ) is True
    assert len(runner.calls) == 1

    confirming = cc.CommandAction(
        phrase="x", normalized="x", argv=("echo", "ok"), confirm=True
    )
    runner2 = FakeRunner()
    assert cc.execute_action(
        confirming, execute=True, yes=True, stdin_isatty=lambda: False,
        runner=runner2, out=lambda line: None,
    ) is True
    assert len(runner2.calls) == 1


def test_shell_metacharacters_stay_in_one_argv_element():
    payload = "a; touch /tmp/should-not-exist && echo pwned"
    action = cc.CommandAction(
        phrase="x", normalized="x", argv=("printf", "%s", payload), confirm=False
    )
    runner = FakeRunner()
    assert cc.execute_action(
        action, execute=True, runner=runner, out=lambda line: None
    ) is True
    argv, kwargs = runner.calls[0]
    assert argv == ["printf", "%s", payload]
    assert kwargs["shell"] is False


def test_action_failures_are_reported_not_raised():
    action = cc.CommandAction(phrase="x", normalized="x", argv=("no-such-bin",), confirm=False)
    lines, out = _collect()
    missing = FakeRunner(raises=FileNotFoundError("no-such-bin"))
    assert cc.execute_action(action, execute=True, runner=missing, out=out) is False
    assert any("failed to start" in line for line in lines)

    lines, out = _collect()
    timed_out = FakeRunner(raises=subprocess.TimeoutExpired(["x"], 1))
    assert cc.execute_action(action, execute=True, runner=timed_out, out=out) is False
    assert any("timed out" in line for line in lines)

    lines, out = _collect()
    failed = FakeRunner(returncode=3)
    assert cc.execute_action(action, execute=True, runner=failed, out=out) is False
    assert any("status 3" in line for line in lines)


def test_controller_processes_one_capture_and_restores_command_mode(tmp_path):
    action_book = cc.load_commands(_write(tmp_path, _config(_entry(confirm=False))))
    engine = FakeEngine([
        {"state": "READY", "last_transcription": "old"},
        {"state": "RECORDING"},
        {"state": "PROCESSING"},
        {"state": "READY", "last_transcription": "open browser"},
    ])
    lines, out = _collect()
    runner = FakeRunner()
    code = cc.run_command_controller(
        engine, action_book, execute=True, yes=False, once=True, poll_s=0.01,
        out=out, runner=runner, sleep=lambda _: None,
    )
    assert code == 0
    assert engine.calls == [True, False], "must enable then restore command mode off"
    assert len(runner.calls) == 1
    assert runner.calls[0][0] == ["xdg-open", "https://example.com"]
    assert any("open browser" in line for line in lines)


def test_controller_ignores_stale_transcript_without_a_new_capture_sequence(tmp_path):
    """An empty/error capture must not replay the previous command.

    `last_transcription` keeps its old value when the latest capture produces
    nothing; only the capture sequence/outcome tells the controller a new
    capture completed.
    """
    action_book = cc.load_commands(_write(tmp_path, _config(_entry(confirm=False))))
    engine = FakeEngine([
        {"state": "READY", "last_transcription": "open browser",
         "last_capture_seq": 4, "last_capture_outcome": "ok"},
        {"state": "RECORDING", "last_transcription": "open browser",
         "last_capture_seq": 4, "last_capture_outcome": "ok"},
        {"state": "READY", "last_transcription": "open browser",
         "last_capture_seq": 5, "last_capture_outcome": "empty"},
    ])
    runner = FakeRunner()
    lines, out = _collect()
    code = cc.run_command_controller(
        engine, action_book, execute=True, yes=False, once=True, poll_s=0.01,
        out=out, runner=runner, sleep=lambda _: None,
    )
    assert code == 0
    assert runner.calls == [], "stale last_transcription must not run an action"
    assert any("no command" in line.lower() for line in lines)


def test_controller_sees_a_fast_capture_between_polls(tmp_path):
    """A capture that starts and finishes between polls still advances the seq."""
    action_book = cc.load_commands(_write(tmp_path, _config(_entry(confirm=False))))
    engine = FakeEngine([
        {"state": "READY", "last_capture_seq": 1, "last_capture_outcome": "ok"},
        {"state": "READY", "last_transcription": "open browser",
         "last_capture_seq": 2, "last_capture_outcome": "ok"},
    ])
    runner = FakeRunner()
    code = cc.run_command_controller(
        engine, action_book, execute=True, yes=False, once=True, poll_s=0.01,
        out=lambda line: None, runner=runner, sleep=lambda _: None,
    )
    assert code == 0
    assert len(runner.calls) == 1


def test_controller_waits_out_an_in_flight_capture_and_ignores_its_result(tmp_path):
    action_book = cc.load_commands(
        _write(tmp_path, _config(_entry(confirm=False, phrase="open browser")))
    )
    engine = FakeEngine([
        {"state": "PROCESSING", "last_transcription": "open browser"},
        {"state": "READY", "last_transcription": "open browser"},
        {"state": "RECORDING"},
        {"state": "READY", "last_transcription": "something unmatched"},
    ])
    runner = FakeRunner()
    code = cc.run_command_controller(
        engine, action_book, execute=True, once=True, poll_s=0.01,
        out=lambda line: None, runner=runner, sleep=lambda _: None,
    )
    assert code == 0
    assert runner.calls == [], "stale in-flight transcript must not run an action"
    assert engine.calls == [True, False]


def test_controller_reports_no_match_and_stops_if_mode_turned_off(tmp_path):
    action_book = cc.load_commands(_write(tmp_path, _config(_entry(confirm=False))))
    lines, out = _collect()
    engine = FakeEngine([
        {"state": "READY"},
        {"state": "RECORDING"},
        {"state": "READY", "last_transcription": "unmatched words"},
    ])
    assert cc.run_command_controller(
        engine, action_book, once=True, poll_s=0.01, out=out,
        runner=FakeRunner(), sleep=lambda _: None,
    ) == 0
    assert any("No configured command matches" in line for line in lines)
    assert engine.calls == [True, False]

    lines, out = _collect()
    engine2 = FakeEngine([
        {"state": "READY"},
        {"state": "RECORDING", "command_mode": False},
    ])
    assert cc.run_command_controller(
        engine2, action_book, once=True, poll_s=0.01, out=out,
        runner=FakeRunner(), sleep=lambda _: None,
    ) == 1
    assert any("turned off externally" in line for line in lines)
    assert engine2.calls == [True, False]


def test_controller_leaves_an_already_on_command_mode_on(tmp_path):
    action_book = cc.load_commands(_write(tmp_path, _config(_entry(confirm=False))))
    engine = FakeEngine([
        {"state": "READY", "command_mode": True},
        {"state": "RECORDING"},
        {"state": "READY", "last_transcription": "open browser"},
    ], command_mode=True)
    runner = FakeRunner()
    code = cc.run_command_controller(
        engine, action_book, execute=True, once=True, poll_s=0.01,
        out=lambda line: None, runner=runner, sleep=lambda _: None,
    )
    assert code == 0
    assert engine.calls == [], "must not toggle a mode the user already enabled"
    assert len(runner.calls) == 1


def test_controller_restores_command_mode_on_keyboard_interrupt(tmp_path):
    action_book = cc.load_commands(_write(tmp_path, _config(_entry(confirm=False))))
    engine = FakeEngine([
        {"state": "READY"},
        KeyboardInterrupt(),
    ])
    code = cc.run_command_controller(
        engine, action_book, poll_s=0.01, out=lambda line: None,
        sleep=lambda _: None,
    )
    assert code == 130
    assert engine.calls == [True, False]


def test_controller_rejects_non_positive_poll_interval(tmp_path):
    action_book = cc.load_commands(_write(tmp_path, _config(_entry(confirm=False))))
    with pytest.raises(ValueError):
        cc.run_command_controller(FakeEngine([]), action_book, poll_s=0)


def test_cli_match_and_path(tmp_path, monkeypatch, capsys):
    path = _write(tmp_path, _config(_entry()))
    assert cc.main(["match", "OPEN BROWSER!", "--commands", str(path)]) == 0
    assert "Matched 'open browser'" in capsys.readouterr().out

    assert cc.main(["match", "nope", "--commands", str(path)]) == 1
    assert "No configured command matches" in capsys.readouterr().out

    assert cc.main(["match", "open browser", "--commands", str(tmp_path / "missing")]) == 2
    assert "command config error" in capsys.readouterr().err

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv(cc.ENV_COMMANDS, raising=False)
    assert cc.main(["path"]) == 0
    assert str(tmp_path / "data" / "vt" / "config" / "commands.yaml") in capsys.readouterr().out


def test_cli_run_uses_engine_client_and_restores(tmp_path, monkeypatch, capsys):
    path = _write(tmp_path, _config(_entry(confirm=False)))
    engine = FakeEngine([
        {"state": "READY"},
        {"state": "RECORDING"},
        {"state": "READY", "last_transcription": "open browser"},
    ])
    seen = {}

    def fake_client(socket_path=None):
        seen["socket"] = socket_path
        return engine

    monkeypatch.setattr(cc, "EngineClient", fake_client)
    code = cc.main([
        "run", "--commands", str(path), "--socket", "/tmp/custom.sock",
        "--once", "--poll", "0.01",
    ])
    assert code == 0
    assert seen["socket"] == "/tmp/custom.sock"
    assert engine.calls == [True, False]
    output = capsys.readouterr().out
    assert "Dry run" in output


def test_cli_run_reports_engine_error(tmp_path, monkeypatch, capsys):
    path = _write(tmp_path, _config(_entry(confirm=False)))

    class BadEngine:
        def status(self):
            raise cc.EngineUnavailable("no running engine")

    monkeypatch.setattr(cc, "EngineClient", lambda socket_path=None: BadEngine())
    assert cc.main(["run", "--commands", str(path), "--once"]) == 1
    assert "engine error: no running engine" in capsys.readouterr().err
