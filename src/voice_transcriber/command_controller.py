"""Voice-command controller: turn command-mode transcripts into safe actions.

This is the client-side bridge between the engine's non-injecting
``command-mode`` capture and actually doing things on the computer. It is
deliberately a small, strict allowlist, not a general natural-language shell:

* matching is **exact** after case/punctuation/whitespace normalisation - no
  fuzzy matching, no substring matching, no regex, no transcript interpolation;
* an action is an ``argv`` list from a user-owned YAML file, executed with
  ``shell=False``; the shell never interprets the transcript or the arguments;
* running is a **dry run by default**; ``--execute`` is required to actually run
  anything, and actions with ``confirm: true`` (the default) need either a TTY
  confirmation or an explicit ``--yes``;
* while the controller runs it keeps the engine in command mode so matched
  captures never type or copy anything, and restores the previous setting on
  exit whenever it changed it.

Configuration is YAML at ``$VT_COMMAND_CONFIG``, ``--commands PATH``, or
``<data-dir>/config/commands.yaml``. See
``config/example-config/commands.yaml.example`` and ``docs/command_mode.md``.
"""
from __future__ import annotations

import argparse
import math
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from voice_transcriber import console_text, paths

ENV_COMMANDS = "VT_COMMAND_CONFIG"
_ACTIVE_STATES = ("RECORDING", "PROCESSING", "REWRITING")
_ALLOWED_TOP = {"version", "commands"}
_ALLOWED_ENTRY = {"phrase", "phrases", "argv", "description", "confirm", "timeout", "cwd"}


class CommandConfigError(ValueError):
    """The command allowlist file is missing, malformed or unsafe."""


class EngineUnavailable(RuntimeError):
    """The running engine could not be reached or rejected a control request."""


@dataclass(frozen=True)
class CommandAction:
    phrase: str
    normalized: str
    argv: tuple[str, ...]
    description: str = ""
    confirm: bool = True
    timeout_s: float = 30.0
    cwd: str | None = None


def normalize_phrase(text: str) -> str:
    """Case/punctuation/whitespace-insensitive key for exact matching."""
    cleaned = re.sub(r"[^\w\s]", " ", str(text).lower())
    return " ".join(cleaned.split())


class CommandBook:
    """Validated allowlist with exact normalised transcript matching."""

    def __init__(self, actions: Iterable[CommandAction]):
        self.actions = tuple(actions)
        self._by_phrase: dict[str, CommandAction] = {}
        for action in self.actions:
            if action.normalized in self._by_phrase:
                raise CommandConfigError(
                    f"duplicate command phrase after normalisation: {action.phrase!r}")
            self._by_phrase[action.normalized] = action

    def match(self, transcript: str) -> CommandAction | None:
        return self._by_phrase.get(normalize_phrase(transcript))


def default_commands_path() -> Path:
    override = (os.environ.get(ENV_COMMANDS) or "").strip()
    if override:
        return Path(override).expanduser()
    return Path(paths.get_data_dir()) / "config" / "commands.yaml"


def load_commands(path: str | os.PathLike | None = None) -> CommandBook:
    """Load and validate the YAML allowlist; raise CommandConfigError."""
    config_path = Path(path) if path is not None else default_commands_path()
    if not config_path.is_file():
        raise CommandConfigError(
            f"no command allowlist at {config_path}; copy "
            f"config/example-config/commands.yaml.example or pass --commands PATH")
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CommandConfigError(f"cannot read {config_path}: {exc}") from exc
    try:
        import yaml

        raw = yaml.safe_load(text)
    except Exception as exc:
        raise CommandConfigError(f"{config_path}: not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise CommandConfigError(f"{config_path}: top level must be a mapping")
    unknown = sorted(set(raw) - _ALLOWED_TOP)
    if unknown:
        raise CommandConfigError(f"{config_path}: unknown top-level key(s): {', '.join(unknown)}")
    version = raw.get("version", 1)
    if isinstance(version, bool) or version != 1:
        raise CommandConfigError(f"{config_path}: unsupported commands version {version!r}")
    entries = raw.get("commands")
    if not isinstance(entries, list):
        raise CommandConfigError(f"{config_path}: 'commands' must be a list")

    actions: list[CommandAction] = []
    seen: dict[str, str] = {}
    for index, entry in enumerate(entries, start=1):
        where = f"{config_path}: command #{index}"
        if not isinstance(entry, dict):
            raise CommandConfigError(f"{where}: must be a mapping")
        unknown = sorted(set(entry) - _ALLOWED_ENTRY)
        if unknown:
            raise CommandConfigError(f"{where}: unknown key(s): {', '.join(unknown)}")

        phrases: list[str] = []
        if "phrase" in entry:
            phrases.append(entry["phrase"])
        if "phrases" in entry:
            extra = entry["phrases"]
            if not isinstance(extra, list) or not extra:
                raise CommandConfigError(f"{where}: 'phrases' must be a non-empty list")
            phrases.extend(extra)
        if not phrases:
            raise CommandConfigError(f"{where}: needs a 'phrase' or 'phrases'")
        for phrase in phrases:
            if not isinstance(phrase, str) or not normalize_phrase(phrase):
                raise CommandConfigError(f"{where}: phrase must be a non-empty string")

        argv = entry.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in argv)
        ):
            raise CommandConfigError(
                f"{where}: 'argv' must be a non-empty list of non-empty strings")

        description = entry.get("description", "")
        if not isinstance(description, str):
            raise CommandConfigError(f"{where}: 'description' must be a string")
        confirm = entry.get("confirm", True)
        if not isinstance(confirm, bool):
            raise CommandConfigError(f"{where}: 'confirm' must be true or false")
        timeout = entry.get("timeout", 30.0)
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or float(timeout) <= 0
        ):
            raise CommandConfigError(f"{where}: 'timeout' must be a positive number of seconds")
        cwd_raw = entry.get("cwd")
        cwd: str | None = None
        if cwd_raw is not None:
            if not isinstance(cwd_raw, str) or not cwd_raw.strip():
                raise CommandConfigError(f"{where}: 'cwd' must be a non-empty path")
            cwd_path = Path(cwd_raw).expanduser()
            if not cwd_path.is_absolute():
                cwd_path = (config_path.parent / cwd_path).resolve()
            if not cwd_path.is_dir():
                raise CommandConfigError(f"{where}: 'cwd' is not a directory: {cwd_path}")
            cwd = str(cwd_path)

        for phrase in phrases:
            normalized = normalize_phrase(phrase)
            if normalized in seen:
                raise CommandConfigError(
                    f"{where}: phrase {phrase!r} duplicates {seen[normalized]!r}")
            seen[normalized] = phrase
            actions.append(
                CommandAction(
                    phrase=phrase.strip(),
                    normalized=normalized,
                    argv=tuple(argv),
                    description=description,
                    confirm=confirm,
                    timeout_s=float(timeout),
                    cwd=cwd,
                )
            )
    return CommandBook(actions)


class EngineClient:
    """Thin wrapper over the engine's control API for command-mode sessions."""

    def __init__(self, socket_path: str | None = None):
        self.socket_path = socket_path

    def _send(self, verb: str, **fields) -> dict:
        from voice_transcriber import control

        reply = control.send_command(verb, socket_path=self.socket_path, **fields)
        if not isinstance(reply, dict):
            raise EngineUnavailable(f"{verb}: malformed reply from engine")
        return reply

    def status(self) -> dict:
        reply = self._send("status")
        if reply.get("ok") is False:
            raise EngineUnavailable(str(reply.get("error") or "status failed"))
        return reply

    def set_command_mode(self, enabled: bool) -> dict:
        reply = self._send("command-mode", value="on" if enabled else "off")
        if reply.get("ok") is False:
            raise EngineUnavailable(str(reply.get("error") or "command-mode failed"))
        return reply


def execute_action(
    action: CommandAction,
    *,
    execute: bool = False,
    yes: bool = False,
    prompt: Callable[[str], str] = input,
    stdin_isatty: Callable[[], bool] | None = None,
    runner: Callable[..., object] = subprocess.run,
    out: Callable[[str], None] = print,
) -> bool:
    """Show and (only when explicitly allowed) run one action. Returns success."""
    suffix = f" ({action.description})" if action.description else ""
    out(f"Action: {action.phrase!r} -> {list(action.argv)}{suffix}")
    if not execute:
        out("Dry run: not executed (pass --execute to run configured actions).")
        return False
    if action.confirm and not yes:
        is_tty = sys.stdin.isatty() if stdin_isatty is None else stdin_isatty()
        if not is_tty:
            out("Refused: this action requires confirmation but stdin is not a TTY "
                "(pass --yes to approve configured actions).")
            return False
        try:
            answer = prompt(f"Run {action.phrase!r}? [y/N] ")
        except EOFError:
            answer = ""
        if str(answer).strip().lower() not in ("y", "yes"):
            out("Declined.")
            return False
    try:
        result = runner(
            list(action.argv),
            shell=False,
            cwd=action.cwd,
            timeout=action.timeout_s,
        )
    except subprocess.TimeoutExpired:
        out(f"Action timed out after {action.timeout_s:g}s: {action.argv[0]}")
        return False
    except OSError as exc:
        out(f"Action failed to start: {exc}")
        return False
    code = int(getattr(result, "returncode", 0) or 0)
    if code:
        out(f"Action exited with status {code}.")
        return False
    out("Action completed.")
    return True


def run_command_controller(
    engine,
    book: CommandBook,
    *,
    execute: bool = False,
    yes: bool = False,
    once: bool = False,
    poll_s: float = 0.2,
    out: Callable[[str], None] = print,
    prompt: Callable[[str], str] = input,
    stdin_isatty: Callable[[], bool] | None = None,
    runner: Callable[..., object] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Watch the engine for completed captures and dispatch matched actions."""
    if poll_s <= 0:
        raise ValueError("poll interval must be positive")
    initial = engine.status()
    was_on = bool(initial.get("command_mode"))
    if was_on:
        out("Command mode is already on.")
    else:
        engine.set_command_mode(True)
        out("Command mode enabled for this controller session.")
    try:
        status = initial
        # Ignore any capture that was already in flight (or a stale transcript)
        # when command mode was switched on; only captures completed from READY
        # onward are treated as commands.
        while str(status.get("state") or "READY") != "READY":
            sleep(poll_s)
            status = engine.status()
            if status.get("command_mode") is False:
                out("Command mode was turned off while waiting; stopping controller.")
                return 1

        # Newer engines publish a monotonically increasing capture sequence and
        # outcome. Dispatch on that alone: `last_transcription` stays stale after
        # an empty/error capture, so a READY transition used to replay the
        # previous command, and a capture that started and finished between two
        # polls was missed entirely. Older engines without the field keep the
        # legacy state-transition fallback.
        initial_seq = status.get("last_capture_seq")
        use_sequence = isinstance(initial_seq, int) and not isinstance(initial_seq, bool)
        last_seq = initial_seq if use_sequence else None
        prev_state = "READY"
        while True:
            sleep(poll_s)
            status = engine.status()
            if not status.get("command_mode"):
                out("Command mode was turned off externally; stopping so captures "
                    "use normal dictation output.")
                return 1
            state = str(status.get("state") or "READY")
            seq = status.get("last_capture_seq")
            seq_advanced = (
                use_sequence
                and isinstance(seq, int)
                and not isinstance(seq, bool)
                and seq != last_seq
            )
            if seq_advanced:
                last_seq = seq
                outcome = str(status.get("last_capture_outcome") or "")
                transcript = str(status.get("last_transcription") or "").strip()
                if outcome == "ok" and transcript:
                    action = book.match(transcript)
                    if action is None:
                        out(f'No configured command matches: "{transcript}"')
                    else:
                        out(f'Transcript: "{transcript}"')
                        execute_action(
                            action,
                            execute=execute,
                            yes=yes,
                            prompt=prompt,
                            stdin_isatty=stdin_isatty,
                            runner=runner,
                            out=out,
                        )
                elif outcome in ("empty", "error"):
                    out(f"Capture finished with no command ({outcome}).")
                if once:
                    return 0
            elif not use_sequence and prev_state in _ACTIVE_STATES and state == "READY":
                transcript = str(status.get("last_transcription") or "").strip()
                if transcript:
                    action = book.match(transcript)
                    if action is None:
                        out(f'No configured command matches: "{transcript}"')
                    else:
                        out(f'Transcript: "{transcript}"')
                        execute_action(
                            action,
                            execute=execute,
                            yes=yes,
                            prompt=prompt,
                            stdin_isatty=stdin_isatty,
                            runner=runner,
                            out=out,
                        )
                if once:
                    return 0
            prev_state = state
    except KeyboardInterrupt:
        out("Stopping controller.")
        return 130
    finally:
        if not was_on:
            try:
                engine.set_command_mode(False)
                out("Command mode restored to off.")
            except Exception as exc:
                out(f"Could not restore command mode off: {exc}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python src/command_controller.py",
        description="Voice command controller over the engine's command-mode control API.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    match = sub.add_parser("match", help="Match one transcript against the allowlist")
    match.add_argument("transcript", help="The transcript text to match")
    match.add_argument("--commands", "-f", default=None, help="Path to commands YAML")

    run = sub.add_parser("run", help="Watch for captures and dispatch matched actions")
    run.add_argument("--commands", "-f", default=None, help="Path to commands YAML")
    run.add_argument("--socket", default=None, help="Target a specific engine control socket")
    run.add_argument("--execute", action="store_true",
                     help="Actually run matched actions (default: dry run)")
    run.add_argument("--yes", action="store_true",
                     help="Approve confirm:true actions without an interactive prompt")
    run.add_argument("--once", action="store_true",
                     help="Exit after the first completed capture")
    run.add_argument("--poll", type=float, default=0.2,
                     help="Status poll interval in seconds (default 0.2)")

    sub.add_parser("path", help="Print the active commands file path")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Never calls the engine for ``match`` or ``path``."""
    console_text.harden_standard_streams()
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "path":
            print(default_commands_path())
            return 0
        config_path = Path(args.commands) if args.commands else None
        book = load_commands(config_path)
        if args.command == "match":
            action = book.match(args.transcript)
            if action is None:
                print(f'No configured command matches: "{args.transcript}"')
                return 1
            description = f" ({action.description})" if action.description else ""
            print(f"Matched {action.phrase!r} -> {list(action.argv)}{description}")
            return 0
        if args.poll <= 0:
            parser.error("--poll must be positive")
        engine = EngineClient(socket_path=args.socket)
        return run_command_controller(
            engine,
            book,
            execute=args.execute,
            yes=args.yes,
            once=args.once,
            poll_s=args.poll,
        )
    except CommandConfigError as exc:
        print(f"command config error: {exc}", file=sys.stderr)
        return 2
    except EngineUnavailable as exc:
        print(f"engine error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
