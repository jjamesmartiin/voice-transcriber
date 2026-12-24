#!/usr/bin/env python3
"""Backward-compatible global hotkey entry points.

The implementation now lives in the Hardware/OS Abstraction Layer under
``src/platform/``. This module is kept as a thin shim so existing callers keep
working unchanged::

    from hotkeys import create_global_hotkeys

    create_global_hotkeys(cb_start, cb_stop, cb_config)
    set_global_sound_theme("proximity")

New code should import the HAL façade directly::

    import hal
    manager = hal.create_hotkey_manager(...)
"""
from __future__ import annotations

import logging

import hal

logger = logging.getLogger(__name__)

# The most recently created hotkey manager, so ``set_global_sound_theme`` can
# reach it without threading a reference through every call site.
_current_hotkey_instance = None


def register_manager(manager):
    """Point this shim at the live hotkey ``manager``.

    The engine builds its manager straight from the HAL (``hal.create_hotkey_manager``),
    which used to leave this module pointing at nothing, so every ``set_global_*``
    call silently did nothing on that path. Callers assigned
    ``hotkeys._current_hotkey_instance`` themselves to work around it; this is
    that assignment, in one place, named.
    """
    global _current_hotkey_instance
    _current_hotkey_instance = manager


def release_manager(manager):
    """Drop ``manager`` if it is the registered one, and only then.

    A newer manager may already have replaced it (a restart, or the settings
    modal toggling hotkeys), and clearing unconditionally would then steal the
    live manager's registration during the old one's teardown.
    """
    global _current_hotkey_instance
    if _current_hotkey_instance is manager:
        _current_hotkey_instance = None


def is_running_in_wsl() -> bool:
    """Always ``False``; WSL support was removed. Kept for import compatibility."""
    return False


def set_global_sound_theme(theme):
    """Propagate a sound theme to the active bridge if one supports it."""
    global _current_hotkey_instance
    if _current_hotkey_instance and hasattr(_current_hotkey_instance, "set_sound_theme"):
        try:
            _current_hotkey_instance.set_sound_theme(theme)
        except Exception as e:
            logger.debug(f"set_global_sound_theme failed: {e}")


def set_global_middle_click_enabled(enabled: bool):
    """Propagate middle click push-to-talk toggle to the active hotkey manager."""
    global _current_hotkey_instance
    if _current_hotkey_instance and hasattr(_current_hotkey_instance, "set_middle_click_enabled"):
        try:
            _current_hotkey_instance.set_middle_click_enabled(enabled)
        except Exception as e:
            logger.debug(f"set_global_middle_click_enabled failed: {e}")


def set_global_middle_click_latch(enabled: bool, pointer_enabled: bool) -> bool:
    """Apply mouse gesture mode, without hiding a backend rejection."""
    manager = _current_hotkey_instance
    if manager is None:
        return True  # Config loads before the engine constructs its manager.
    setter = getattr(manager, 'set_middle_click_latch', None)
    if setter is None:
        if enabled:
            return False
    elif not setter(bool(enabled)):
        return False
    manager.set_middle_click_enabled(bool(pointer_enabled))
    return True


def reset_global_hotkeys():
    """Reset failed device grabs and path caches on the active hotkey manager."""
    global _current_hotkey_instance
    if _current_hotkey_instance and hasattr(_current_hotkey_instance, "reset"):
        try:
            _current_hotkey_instance.reset()
        except Exception as e:
            logger.debug(f"reset_global_hotkeys failed: {e}")


def set_global_binds(binds):
    """Propagate push-to-talk binds to the active hotkey manager.

    Returns ``True`` when a live manager applied them. Backends that cannot
    apply a change report so instead of silently keeping the old chord.
    """
    global _current_hotkey_instance
    if not _current_hotkey_instance:
        return False
    setter = getattr(_current_hotkey_instance, "set_binds", None)
    if not callable(setter):
        return False
    try:
        return bool(setter(binds))
    except Exception as e:
        logger.debug(f"set_global_binds failed: {e}")
        return False


def create_global_hotkeys(callback_start, callback_stop):
    """Create the platform-appropriate global hotkey manager via the HAL.

    Kept for backwards compatibility; prefer ``hal.create_hotkey_manager``.
    """
    global _current_hotkey_instance
    _current_hotkey_instance = hal.create_hotkey_manager(
        callback_start=callback_start,
        callback_stop=callback_stop,
    )
    return _current_hotkey_instance


def __getattr__(name):
    """Lazily expose the legacy backend class names.

    ``evdev``/``pynput``/Windows libraries are imported only when a caller
    actually asks for the class, keeping this module import-safe everywhere.
    """
    if name in ("WaylandGlobalHotkeys", "LinuxHotkeyManager"):
        return hal.load_backend("linux", "hotkeys").LinuxHotkeyManager
    if name in ("WindowsGlobalHotkeys", "WindowsHotkeyManager"):
        return hal.load_backend("windows", "hotkeys").WindowsHotkeyManager
    if name in ("MacOSGlobalHotkeys", "MacOSHotkeyManager"):
        return hal.load_backend("macos", "hotkeys").MacOSHotkeyManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "create_global_hotkeys",
    "is_running_in_wsl",
    "register_manager",
    "release_manager",
    "reset_global_hotkeys",
    "set_global_sound_theme",
    "set_global_middle_click_enabled",
    "set_global_middle_click_latch",
    "WaylandGlobalHotkeys",
    "WindowsGlobalHotkeys",
    "MacOSGlobalHotkeys",
    "MacOSHotkeyManager",
]
