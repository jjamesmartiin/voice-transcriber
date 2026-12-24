"""Abstract base classes for the Hardware/OS Abstraction Layer (HAL).

These interfaces define the contract every platform backend must satisfy.
Keeping them dependency-free is deliberate: importing this module must never
pull in ``evdev``, ``pynput``, ``winsound`` or any other OS-specific library,
so it can be loaded on every host (Linux, Windows, macOS).

See :mod:`src.platform` for the concrete factories.
"""
from __future__ import annotations

from voice_transcriber.keybinds import DEFAULT_BINDS


class BaseClipboardSink:
    """Unified clipboard + typing-injection sink."""

    platform = "unknown"

    def copy_text(self, text: str) -> bool:
        """Copy ``text`` to the system clipboard. Return ``True`` on success."""
        raise NotImplementedError

    def type_text(self, text: str, fast: bool = False) -> bool:
        """Inject ``text`` as synthetic keystrokes into the active window.

        The default implementation degrades to the clipboard so callers always
        have a functional output path.
        """
        return self.copy_text(text)


class BaseAudioCuePlayer:
    """Unified start/stop/complete earcon player."""

    platform = "unknown"

    def play_cue(self, name: str) -> None:
        """Play the earcon identified by ``name`` (``start``/``stop``/``complete``)."""
        raise NotImplementedError

    # Convenience wrappers -------------------------------------------------
    def play_start(self) -> None:
        self.play_cue("start")

    def play_stop(self) -> None:
        self.play_cue("stop")

    def set_sound_theme(self, theme: str) -> None:
        """Optionally switch the active sound theme (no-op by default)."""


class BaseHotkeyManager:
    """Unified global push-to-talk hotkey manager.

    Concrete backends drive the ``callback_start`` / ``callback_stop``
    callbacks in response to any configured push-to-talk *bind* (default: hold
    Alt+Shift) and the Space hands-free latch, and are responsible for typing
    text into the active window when asked.

    A bind is a chord of OS-neutral key names plus the action it triggers; see
    :mod:`voice_transcriber.keybinds` for the vocabulary and the semantics every
    backend must honour. Backends that cannot honour a bind change return
    ``False`` from :meth:`set_binds` rather than silently keeping the old chord.

    Configuration is deliberately *not* a global hotkey: settings are opened
    from the terminal frontend (``s`` / ``S`` / ``,``) or through the control
    API in :mod:`control`.
    """

    def __init__(
        self,
        callback_start=None,
        callback_stop=None,
    ) -> None:
        self.callback_start = callback_start
        self.callback_stop = callback_stop

        self.running = False
        self.hotkey_active = False
        self.latch_release = False
        self.copy_to_clipboard_mode = False
        self.middle_click_enabled = False
        self.middle_click_latch_enabled = False
        self.recording_getter = None

        # Push-to-talk chords, as :class:`keybinds.Bind` values. The default is
        # the Alt+Shift chord this app has always shipped with.
        self.binds: list = list(DEFAULT_BINDS)

        # Non-empty when the backend successfully initialised; ``main.py`` uses
        # this to decide whether global hotkeys are available.
        self.devices: list = []

    # Lifecycle ------------------------------------------------------------
    def run(self) -> bool:
        """Block and process hotkey events until :meth:`stop` is called."""
        raise NotImplementedError

    def stop(self) -> None:
        """Stop the event loop and release resources."""

    def reset(self) -> None:
        """Reset transient state and re-evaluate devices if supported."""

    def cleanup(self) -> None:
        """Full teardown; defaults to :meth:`stop`."""
        self.stop()

    # State queries --------------------------------------------------------
    def are_modifiers_pressed(self) -> bool:
        """Return ``True`` while any hotkey modifier is still physically held."""
        return False

    def is_hotkey_pressed(self) -> bool:
        """Return ``True`` while the push-to-talk session is active."""
        return self.hotkey_active

    # Output helpers -------------------------------------------------------
    def type_text(self, text: str, fast: bool = False) -> bool:
        """Inject ``text`` into the active window. Optional backend feature."""
        return False

    def paste_text(self, terminal: bool = False) -> bool:
        """Emit a synthetic paste keystroke (Ctrl+V or Ctrl+Shift+V). Optional backend feature."""
        return False

    def set_sound_theme(self, theme: str) -> bool:
        """Propagate a sound theme to the backend. Optional."""
        return False

    def set_middle_click_enabled(self, enabled: bool) -> None:
        """Toggle middle click push-to-talk mode."""
        self.middle_click_enabled = bool(enabled)

    def set_middle_click_latch(self, enabled: bool) -> bool:
        """Opt into stationary middle-button latching where suppression is supported."""
        return not enabled

    @property
    def middle_click_latch_devices(self):
        return []

    def set_binds(self, binds) -> bool:
        """Replace the push-to-talk binds.

        Accepts anything :func:`keybinds.parse_binds` understands (chord strings
        or ``{"keys": [...], "action": ...}`` mappings) and returns ``False``
        when this backend cannot apply the change.
        """
        return False
