"""Hardware/OS Abstraction Layer (HAL) for Voice Transcriber.

This package is the single place that knows whether the process is running on
native Linux or native Windows. Everything else in the codebase
asks this package for the right clipboard sink, audio-cue player and hotkey
manager instead of branching on ``os.uname()`` / ``sys.platform`` itself.

The package directory is named ``platform`` as required by the convergence
plan. Because ``src/`` is placed on ``sys.path`` at runtime, loading this
package through the plain ``import platform`` name would shadow Python's
standard-library :mod:`platform` module. Consumers must therefore import the
:mod:`hal` façade (``src/hal.py``), which loads this package under the private
module name ``vt_platform``. See ``src/hal.py`` for details.
"""
from __future__ import annotations

import os
import sys

# ---------------------------------------------------------------------------
# Shadow guard
# ---------------------------------------------------------------------------
# This package directory is named ``platform`` (required by the convergence
# plan) and ``src/`` is on ``sys.path``. If any module does a plain
# ``import platform`` before the stdlib module is cached, Python would resolve
# it to *this* package and third-party libraries (numpy, torch, pynput, ...)
# would lose ``platform.uname()`` etc.
#
# When we detect we were imported as the stdlib name, we immediately replace
# ``sys.modules['platform']`` with the real stdlib module and re-execute it, so
# callers transparently get the standard library. The HAL itself is always
# loaded by the ``hal`` façade under the private name ``vt_platform``.
if __name__ == "platform":  # pragma: no cover - depends on import order
    try:
        import importlib.util as _ilu

        # A frozen PyInstaller build packs *this* package as the archive's
        # ``platform`` module, so the real stdlib module is shipped as data and
        # loaded from ``stdlib_shim/platform.py`` (see build_offline.py).
        # Running from a source checkout, the stdlib module sits next to os.py.
        _candidates = []
        _meipass = getattr(sys, "_MEIPASS", None)
        if _meipass:
            _candidates.append(os.path.join(_meipass, "stdlib_shim", "platform.py"))
        _candidates.append(os.path.join(os.path.dirname(os.__file__), "platform.py"))

        _stdlib_spec = None
        for _candidate in _candidates:
            if not os.path.exists(_candidate):
                continue
            _stdlib_spec = _ilu.spec_from_file_location("platform", _candidate)
            if _stdlib_spec is not None and _stdlib_spec.loader is not None:
                break
            _stdlib_spec = None
        if _stdlib_spec is None:
            raise ImportError("stdlib platform.py not found")

        _stdlib_module = _ilu.module_from_spec(_stdlib_spec)
        sys.modules["platform"] = _stdlib_module
        _stdlib_spec.loader.exec_module(_stdlib_module)
        globals().update(_stdlib_module.__dict__)
    except Exception:
        # Best effort: if delegation fails, fall through to the HAL definitions.
        pass

LINUX = "linux"
WINDOWS = "windows"
MACOS = "macos"

VALID_PLATFORMS = (LINUX, WINDOWS, MACOS)


def detect_platform() -> str:
    """Return the active target platform: ``linux`` | ``windows`` | ``macos``.

    ``VT_PLATFORM`` (set by tests / CI / launchers) always wins. When unset we
    auto-detect the host: macOS by ``sys.platform == "darwin"``, native Windows
    by ``sys.platform``, otherwise native Linux.

    An unknown ``VT_PLATFORM`` value is a hard error: silently guessing across
    platforms is exactly the class of bug the HAL exists to eliminate.
    """
    override = os.environ.get("VT_PLATFORM", "").strip().lower()
    if override:
        if override not in VALID_PLATFORMS:
            raise ValueError(
                f"Unknown VT_PLATFORM={override!r}; expected one of {VALID_PLATFORMS}"
            )
        return override

    if sys.platform == "darwin":
        return MACOS
    if sys.platform.startswith("win"):
        return WINDOWS
    return LINUX


# ---------------------------------------------------------------------------
# Factory functions
# ---------------------------------------------------------------------------
def get_clipboard_sink(platform: str | None = None):
    """Return the :class:`~platform.base.BaseClipboardSink` for ``platform``."""
    platform = platform or detect_platform()
    if platform == LINUX:
        from .linux.clipboard import LinuxClipboardSink as _Cls
    elif platform == WINDOWS:
        from .windows.clipboard import WindowsClipboardSink as _Cls
    elif platform == MACOS:
        from .macos.clipboard import MacOSClipboardSink as _Cls
    else:
        raise ValueError(f"Unknown platform: {platform!r}")
    return _Cls()


def get_audio_cue_player(platform: str | None = None):
    """Return the :class:`~platform.base.BaseAudioCuePlayer` for ``platform``."""
    platform = platform or detect_platform()
    if platform == LINUX:
        from .linux.audio_cues import LinuxAudioCuePlayer as _Cls
    elif platform == WINDOWS:
        from .windows.audio_cues import WindowsAudioCuePlayer as _Cls
    elif platform == MACOS:
        from .macos.audio_cues import MacOSAudioCuePlayer as _Cls
    else:
        raise ValueError(f"Unknown platform: {platform!r}")
    return _Cls()


def create_hotkey_manager(
    platform: str | None = None,
    callback_start=None,
    callback_stop=None,
    binds=None,
):
    """Return the :class:`~platform.base.BaseHotkeyManager` for ``platform``.

    ``binds`` is the user's push-to-talk bind list (anything
    :func:`voice_transcriber.keybinds.parse_binds` accepts); ``None`` keeps the
    shipped Alt+Shift chord. The concrete backend is imported lazily so that,
    for example, importing the Linux backend never requires ``pynput`` and vice
    versa.
    """
    platform = platform or detect_platform()
    if platform == LINUX:
        from .linux.hotkeys import LinuxHotkeyManager as _Cls
    elif platform == WINDOWS:
        from .windows.hotkeys import WindowsHotkeyManager as _Cls
    elif platform == MACOS:
        from .macos.hotkeys import MacOSHotkeyManager as _Cls
    else:
        raise ValueError(f"Unknown platform: {platform!r}")
    return _Cls(
        callback_start=callback_start,
        callback_stop=callback_stop,
        binds=binds,
    )


def supports_middle_click_latch():
    """Stationary-pointer suppression is currently implemented only on Linux."""
    return detect_platform() == LINUX


def get_overlay_monitor_bounds():
    """Bounds for the generic Tk overlay, or None for Tk's screen fallback."""
    if detect_platform() == LINUX:
        from .linux.display import primary_monitor_bounds

        return primary_monitor_bounds()
    return None


def on_wsl() -> bool:
    """True for the Linux build running inside WSL (still platform ``linux``)."""
    if detect_platform() != LINUX:
        return False
    from .linux.wsl import on_wsl as check

    return check()


def prepare_audio() -> None:
    """Set up the audio route. Call before importing ``sounddevice``."""
    if detect_platform() == LINUX:
        from .linux.wsl import prepare_audio as prepare

        prepare()


def refresh_display_auth():
    """Recover from a display key left over from an earlier login (Linux)."""
    if detect_platform() == LINUX:
        from .linux.display import refresh_display_auth as refresh

        refresh()


def get_visual_notification(*, app_name: str = "Voice Transcriber", tui=None,
                            on_quit=None, on_device_changed=None):
    """Return a platform-appropriate visual notification backend.

    Windows uses the native Win32 overlay + system tray; macOS uses native user
    notifications via osascript; Linux uses the generic TUI-aware
    notification object from :mod:`notifications`.

    ``on_quit`` / ``on_device_changed`` are optional engine callbacks. Only the
    Windows tray has a settings surface to invoke them from; other backends
    ignore them.
    """
    platform = detect_platform()
    if platform == WINDOWS:
        from .windows.notifications import WindowsVisualNotification

        return WindowsVisualNotification(
            app_name=app_name,
            tui=tui,
            on_quit=on_quit,
            on_device_changed=on_device_changed,
        )
    elif platform == MACOS:
        from .macos.notifications import MacOSVisualNotification

        return MacOSVisualNotification(app_name=app_name, tui=tui)
    from notifications import VisualNotification

    return VisualNotification(app_name=app_name, tui=tui)


__all__ = [
    "LINUX",
    "WINDOWS",
    "MACOS",
    "VALID_PLATFORMS",
    "detect_platform",
    "get_clipboard_sink",
    "get_audio_cue_player",
    "create_hotkey_manager",
    "get_visual_notification",
    "get_overlay_monitor_bounds",
    "refresh_display_auth",
    "on_wsl",
    "prepare_audio",
    "supports_middle_click_latch",
]
