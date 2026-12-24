"""Linux (Wayland/X11) global hotkey backend using evdev + uinput.

Extracted from ``src/hotkeys.py`` so the unified entry point can select it
through the HAL. ``WaylandGlobalHotkeys`` is kept as an alias for backwards
compatibility.
"""
from __future__ import annotations

import errno
import glob
import logging
import os
import select
import threading
import time
from types import SimpleNamespace

from voice_transcriber import keybinds

from ..base import BaseHotkeyManager

logger = logging.getLogger(__name__)


def _grab_opted_out() -> bool:
    """Whether ``VT_GRAB_MOUSE`` explicitly asks us not to grab the pointer.

    Parsed, not truth-tested: ``VT_GRAB_MOUSE=0`` is a non-empty string, so the
    obvious ``if not os.environ.get(...)`` would read it as "yes, grab" - the
    opposite of what someone typing ``=0`` means.
    """
    return (os.environ.get("VT_GRAB_MOUSE") or "").strip().lower() in (
        "0", "false", "no", "off")

#: Kernel ``EV_SYN`` codes (input-event-codes.h).
SYN_REPORT = 0
SYN_DROPPED = 3


class _EvdevMouseClone:
    """Keep input properties (notably pointing-stick scrolling) on a clone."""

    def __init__(self, device):
        self.device = device

    def emit(self, code, value, syn=True):
        self.device.write(code[0], code[1], value)
        if syn:
            self.device.syn()

    def syn(self):
        self.device.syn()

    def destroy(self):
        self.device.close()


class LinuxHotkeyManager(BaseHotkeyManager):
    """Wayland/X11-compatible global hotkeys via evdev + uinput.

    Hold any configured push-to-talk bind (default ``Alt+Shift``) to record,
    tap ``Space`` while holding to latch hands-free. ``Ctrl`` held at activation
    switches the output mode to clipboard. Settings are opened from the terminal
    frontend, not from a global hotkey.

    The binds are user-configurable (see :mod:`voice_transcriber.keybinds`);
    :meth:`set_binds` applies a change at runtime, and :meth:`is_bind_pressed`
    reports whether any of them is currently held.
    """

    # Bucket for events handed to ``handle_key_event`` without naming a device
    # (legacy seams and tests). It has no provenance, so its keys are checked
    # against every monitored device instead of one.
    _UNNAMED_DEVICE = "<unnamed>"

    def __init__(self, callback_start, callback_stop, binds=None):
        super().__init__(callback_start, callback_stop)
        # Normalise the configured push-to-talk chords once, up front; ``None``
        # means the shipped default (Alt+Shift).
        self.binds = keybinds.parse_binds(binds)
        self.devices = []
        self.virtual_keyboard = None
        self.evdev = None
        self.uinput = None
        self._typing_lock = threading.Lock()

        self.ALT_KEYS = [56, 100]  # KEY_LEFTALT, KEY_RIGHTALT
        self.SHIFT_KEYS = [42, 54]  # KEY_LEFTSHIFT, KEY_RIGHTSHIFT
        # KEY_SPACE (pressed during a push-to-talk hold = hands-free latch)
        self.SPACE_KEY = [57]

        # Modifier key codes (Ctrl is also the clipboard override at release).
        self.CTRL_KEYS = [29, 97]  # KEY_LEFTCTRL, KEY_RIGHTCTRL
        # Super/Meta is a supported bind name, and the engine waits on
        # are_modifiers_pressed() before injecting text: leaving it out typed
        # letters while Super was down, which the desktop reads as shortcuts.
        self.META_KEYS = [125, 126]  # KEY_LEFTMETA, KEY_RIGHTMETA

        # Middle mouse button code (BTN_MIDDLE = 274) and hold delay (quarter second)
        self.MIDDLE_MOUSE_KEYS = [274]
        self.MIDDLE_CLICK_HOLD_DELAY = 0.25
        self._middle_click_timer = None
        self.middle_click_active = False
        self._stationary_middle = {}
        self.MIDDLE_LATCH_MIN_HOLD = 0.100

        # A middle tap shorter than this passes through as a normal click; once
        # the window elapses while still held we promote it to push-to-talk.
        self.MIDDLE_CLICK_TAP_WINDOW = 0.1
        self._pending_middle_events = []
        self._pending_middle_forwarder = None
        self._pending_middle_deadline = 0.0
        self._middle_eaten = False

        # Left+right mouse chord -> Enter. While mouse mode is on the pointing
        # device is grabbed (EVIOCGRAB) and every event is re-emitted through a
        # virtual mouse, so a left+right chord can be swallowed entirely rather
        # than leaking through to the OS.
        self.BTN_LEFT = 272
        self.BTN_RIGHT = 273
        self.MOUSE_BUTTON_KEYS = [272, 273]
        self.MOUSE_CHORD_WINDOW = 0.05  # seconds allowed between the two presses
        self.EV_SYN = 0
        self._resyncing = set()  # paths whose event buffer overflowed
        self.EV_KEY = 1
        self.EV_REL = 2
        self.EV_ABS = 3
        self._pending_btn = None
        self._pending_events = []
        self._pending_forwarder = None
        self._pending_deadline = 0.0
        #: Gap between the two halves of a replayed click. Some toolkits ignore a
        #: click whose press and release land in the same millisecond, so the
        #: release is *deferred* until this much has passed (see
        #: :meth:`_defer_click_release`).
        self.CLICK_REPLAY_GAP = 0.025
        self._pending_click_releases = []
        self._chord_swallow = False
        self._mouse_forwards = {}  # device.path -> {"device": dev, "virtual": Device}
        self._mouse_grab_failed = set()  # paths we already gave up on
        self._grab_sync_pending = True
        self._ignored_paths = set()  # paths examined and found to not be monitored devices

        # What each device's *event stream* last said about each key, keyed by
        # device path: an fd is reused the moment it is closed, so fd-keyed
        # bookkeeping can be inherited by a different device.
        self._seen_keys = {}
        self._lock = threading.Lock()

        self.init_devices()

    def init_devices(self):
        """Initialize evdev and uinput dependencies."""
        try:
            import evdev
            import uinput

            self.evdev = evdev
            self.uinput = uinput
            if hasattr(evdev.ecodes, "BTN_MIDDLE"):
                self.MIDDLE_MOUSE_KEYS = [evdev.ecodes.BTN_MIDDLE]
            self.BTN_LEFT = getattr(evdev.ecodes, "BTN_LEFT", 272)
            self.BTN_RIGHT = getattr(evdev.ecodes, "BTN_RIGHT", 273)
            self.MOUSE_BUTTON_KEYS = [self.BTN_LEFT, self.BTN_RIGHT]
            self.EV_SYN = evdev.ecodes.EV_SYN
            self.EV_KEY = evdev.ecodes.EV_KEY
            self.EV_REL = evdev.ecodes.EV_REL
            self.EV_ABS = evdev.ecodes.EV_ABS
        except ImportError as e:
            logger.error(f"Missing dependencies: {e}")
            logger.error("Install with: pip install evdev python-uinput")
            return False

        # Create virtual keyboard for sending events
        try:
            all_keys = [
                getattr(uinput, name)
                for name in dir(uinput)
                if name.startswith("KEY_")
            ]
            self.virtual_keyboard = uinput.Device(all_keys)
            logger.debug(
                f"Created virtual keyboard device with {len(all_keys)} keys"
            )
        except Exception as e:
            logger.debug(f"Could not create virtual keyboard: {e}")

        return self.scan_for_devices()

    def type_text(self, text, fast: bool = False):
        """Type text using the virtual keyboard device."""
        if not self.virtual_keyboard or not self.uinput:
            logger.warning("Virtual keyboard not available for typing")
            return False

        with self._typing_lock:
            return self._type_text_locked(text, fast=fast)

    def _type_text_locked(self, text, fast: bool = False):
        try:
            uinput = self.uinput

            # In fast/optimized mode, normalize common Unicode punctuation before mapping
            if fast:
                text = (
                    text.replace("“", '"')
                    .replace("”", '"')
                    .replace("‘", "'")
                    .replace("’", "'")
                    .replace("—", "-")
                    .replace("–", "-")
                    .replace("…", "...")
                )

            key_map = {
                "a": (uinput.KEY_A, False), "b": (uinput.KEY_B, False),
                "c": (uinput.KEY_C, False), "d": (uinput.KEY_D, False),
                "e": (uinput.KEY_E, False), "f": (uinput.KEY_F, False),
                "g": (uinput.KEY_G, False), "h": (uinput.KEY_H, False),
                "i": (uinput.KEY_I, False), "j": (uinput.KEY_J, False),
                "k": (uinput.KEY_K, False), "l": (uinput.KEY_L, False),
                "m": (uinput.KEY_M, False), "n": (uinput.KEY_N, False),
                "o": (uinput.KEY_O, False), "p": (uinput.KEY_P, False),
                "q": (uinput.KEY_Q, False), "r": (uinput.KEY_R, False),
                "s": (uinput.KEY_S, False), "t": (uinput.KEY_T, False),
                "u": (uinput.KEY_U, False), "v": (uinput.KEY_V, False),
                "w": (uinput.KEY_W, False), "x": (uinput.KEY_X, False),
                "y": (uinput.KEY_Y, False), "z": (uinput.KEY_Z, False),
                "1": (uinput.KEY_1, False), "2": (uinput.KEY_2, False),
                "3": (uinput.KEY_3, False), "4": (uinput.KEY_4, False),
                "5": (uinput.KEY_5, False), "6": (uinput.KEY_6, False),
                "7": (uinput.KEY_7, False), "8": (uinput.KEY_8, False),
                "9": (uinput.KEY_9, False), "0": (uinput.KEY_0, False),
                " ": (uinput.KEY_SPACE, False),
                ".": (uinput.KEY_DOT, False),
                ",": (uinput.KEY_COMMA, False),
                "!": (uinput.KEY_1, True),
                "@": (uinput.KEY_2, True),
                "#": (uinput.KEY_3, True),
                "$": (uinput.KEY_4, True),
                "%": (uinput.KEY_5, True),
                "^": (uinput.KEY_6, True),
                "&": (uinput.KEY_7, True),
                "*": (uinput.KEY_8, True),
                "(": (uinput.KEY_9, True),
                ")": (uinput.KEY_0, True),
                "?": (uinput.KEY_SLASH, True),
                "/": (uinput.KEY_SLASH, False),
                "\n": (uinput.KEY_ENTER, False),
                "\t": (uinput.KEY_TAB, False),
                "-": (uinput.KEY_MINUS, False),
                "_": (uinput.KEY_MINUS, True),
                "=": (uinput.KEY_EQUAL, False),
                "+": (uinput.KEY_EQUAL, True),
                ":": (uinput.KEY_SEMICOLON, True),
                ";": (uinput.KEY_SEMICOLON, False),
                '"': (uinput.KEY_APOSTROPHE, True),
                "'": (uinput.KEY_APOSTROPHE, False),
                "<": (uinput.KEY_COMMA, True),
                ">": (uinput.KEY_DOT, True),
                "[": (uinput.KEY_LEFTBRACE, False),
                "]": (uinput.KEY_RIGHTBRACE, False),
                "{": (uinput.KEY_LEFTBRACE, True),
                "}": (uinput.KEY_RIGHTBRACE, True),
                "\\": (uinput.KEY_BACKSLASH, False),
                "|": (uinput.KEY_BACKSLASH, True),
                "`": (uinput.KEY_GRAVE, False),
                "~": (uinput.KEY_GRAVE, True),
            }

            # If text contains characters not expressible in raw uinput US scancodes
            # (e.g. non-ASCII, accents, emoji, CJK), delegate to the clipboard typing sink
            # rather than silently dropping characters.
            unmappable = [c for c in text if c.lower() not in key_map]
            if unmappable:
                logger.debug(
                    "Text contains %d characters unmappable to basic uinput scancodes (%r); falling back to clipboard typing sink",
                    len(unmappable), unmappable[0]
                )
                from .clipboard import LinuxClipboardSink
                return LinuxClipboardSink().type_text(text, fast=fast)

            for char in text:
                shift = False
                key = None

                char_lower = char.lower()
                if char_lower in key_map:
                    key, shift = key_map[char_lower]
                    if char.isupper():
                        shift = True
                else:
                    continue

                if fast:
                    if shift:
                        self.virtual_keyboard.emit(uinput.KEY_LEFTSHIFT, 1, syn=False)
                        self.virtual_keyboard.emit(key, 1, syn=True)
                        self.virtual_keyboard.emit(key, 0, syn=False)
                        self.virtual_keyboard.emit(uinput.KEY_LEFTSHIFT, 0, syn=True)
                    else:
                        self.virtual_keyboard.emit(key, 1, syn=True)
                        self.virtual_keyboard.emit(key, 0, syn=True)
                    time.sleep(0.001)
                else:
                    if shift:
                        self.virtual_keyboard.emit(uinput.KEY_LEFTSHIFT, 1)

                    self.virtual_keyboard.emit(key, 1)  # Press
                    self.virtual_keyboard.emit(key, 0)  # Release

                    if shift:
                        self.virtual_keyboard.emit(uinput.KEY_LEFTSHIFT, 0)

                    time.sleep(0.01)

            return True
        except Exception as e:
            logger.error(f"Error typing text via uinput: {e}")
            return False

    def paste_text(self, terminal: bool = False) -> bool:
        """Emit Ctrl+V (or Ctrl+Shift+V for terminal) via the virtual keyboard."""
        if not self.virtual_keyboard or not self.uinput:
            logger.warning("Virtual keyboard not available for paste")
            return False

        with self._typing_lock:
            return self._paste_text_locked(terminal=terminal)

    def _paste_text_locked(self, terminal: bool = False) -> bool:
        try:
            uinput = self.uinput
            ctrl = uinput.KEY_LEFTCTRL
            v = uinput.KEY_V
            if terminal:
                shift = uinput.KEY_LEFTSHIFT
                self.virtual_keyboard.emit(ctrl, 1)
                self.virtual_keyboard.emit(shift, 1)
                self.virtual_keyboard.emit(v, 1)
                time.sleep(0.01)
                self.virtual_keyboard.emit(v, 0)
                self.virtual_keyboard.emit(shift, 0)
                self.virtual_keyboard.emit(ctrl, 0)
            else:
                self.virtual_keyboard.emit(ctrl, 1)
                self.virtual_keyboard.emit(v, 1)
                time.sleep(0.01)
                self.virtual_keyboard.emit(v, 0)
                self.virtual_keyboard.emit(ctrl, 0)
            return True
        except Exception as e:
            logger.error(f"Error emitting paste via uinput: {e}")
            return False

    def _bind_codes(self):
        """Every evdev key code the configured binds care about.

        A device only needs to expose *one* of these to be worth monitoring: a
        foot pedal that emits nothing but KEY_F13 is a perfectly good
        push-to-talk trigger, and the Alt+Shift requirement below is only a
        heuristic for recognising a keyboard.
        """
        codes = set()
        for bind in self.binds:
            codes.update(keybinds.evdev_codes(bind))
        return codes

    def _is_keyboard_device(self, device):
        """Check if a device looks like a keyboard, or carries a bound key."""
        try:
            caps = device.capabilities()
            if self.evdev.ecodes.EV_KEY not in caps:
                return False

            key_caps = caps[self.evdev.ecodes.EV_KEY]

            # A device that can emit a configured bind is monitorable whatever
            # else it looks like. Without this, rebinding to a dedicated
            # macropad/pedal silently never fired: the scan required Alt+Shift
            # (a leftover from the fixed default chord) before opening a device
            # at all.
            if self._bind_codes() & set(key_caps):
                return True

            has_letters = any(
                key in key_caps
                for key in [
                    self.evdev.ecodes.KEY_A, self.evdev.ecodes.KEY_B,
                    self.evdev.ecodes.KEY_C, self.evdev.ecodes.KEY_Q,
                    self.evdev.ecodes.KEY_W, self.evdev.ecodes.KEY_E,
                ]
            )
            has_modifiers = any(
                key in key_caps
                for key in [
                    self.evdev.ecodes.KEY_LEFTALT, self.evdev.ecodes.KEY_RIGHTALT,
                    self.evdev.ecodes.KEY_LEFTSHIFT, self.evdev.ecodes.KEY_RIGHTSHIFT,
                    self.evdev.ecodes.KEY_LEFTCTRL, self.evdev.ecodes.KEY_RIGHTCTRL,
                ]
            )
            has_space_enter = any(
                key in key_caps
                for key in [self.evdev.ecodes.KEY_SPACE, self.evdev.ecodes.KEY_ENTER]
            )

            has_alt = any(
                key in key_caps
                for key in [self.evdev.ecodes.KEY_LEFTALT, self.evdev.ecodes.KEY_RIGHTALT]
            )
            has_shift = any(
                key in key_caps
                for key in [self.evdev.ecodes.KEY_LEFTSHIFT, self.evdev.ecodes.KEY_RIGHTSHIFT]
            )

            return (has_letters or has_modifiers or has_space_enter) and has_alt and has_shift
        except Exception:
            return False

    def _is_mouse_device(self, device):
        """Check if a device looks like a pointer with left/right/middle buttons."""
        try:
            name = getattr(device, "name", "").lower()
            # Keyboards, remap daemons, and virtual bridges must NEVER be grabbed as mice
            if any(k in name for k in ("kanata", "kmonad", "keyboard", "kbd")):
                return False

            caps = device.capabilities()
            if self.evdev.ecodes.EV_KEY not in caps:
                return False

            key_caps = caps[self.evdev.ecodes.EV_KEY]

            # If device has standard typing keys (e.g. KEY_A = 30), it is a keyboard
            if getattr(self.evdev.ecodes, "KEY_A", 30) in key_caps:
                return False

            # If it qualifies as a keyboard, it is not a mouse
            if self._is_keyboard_device(device):
                return False

            return any(
                key in key_caps
                for key in (self.MIDDLE_MOUSE_KEYS + self.MOUSE_BUTTON_KEYS)
            )
        except Exception:
            return False

    def _is_monitored_device(self, device):
        """Check if a device should be monitored (keyboard or mouse)."""
        name = getattr(device, "name", "")
        if name == "python-uinput" or name.startswith("vt-"):
            return False
        if not self.middle_click_enabled:
            return self._is_keyboard_device(device)
        return self._is_keyboard_device(device) or self._is_mouse_device(device)

    def scan_for_devices(self):
        """Scan for new keyboard and mouse devices."""
        try:
            evdev = self.evdev
            if not hasattr(self, "_ignored_paths"):
                self._ignored_paths = set()

            current_paths = set(d.path for d in list(self.devices))

            device_paths = evdev.list_devices()

            all_event_paths = glob.glob("/dev/input/event*")
            for path in all_event_paths:
                if path not in device_paths:
                    device_paths.append(path)

            all_known = set(device_paths)
            self._ignored_paths = {p for p in self._ignored_paths if p in all_known}

            new_devices = []

            for path in device_paths:
                if path in current_paths or path in self._ignored_paths:
                    continue
                try:
                    device = evdev.InputDevice(path)
                    if self._is_monitored_device(device):
                        new_devices.append(device)
                    else:
                        self._ignored_paths.add(path)
                except (PermissionError, OSError):
                    self._ignored_paths.add(path)
                    continue

            if new_devices:
                self.devices.extend(new_devices)
                return True

            return False
        except Exception as e:
            logger.error(f"Error scanning for devices: {e}")
            return False

    # -- hotkey state queries ---------------------------------------------
    def _record_key_state(self, device, code, value):
        """Remember what ``device``'s event stream last said about ``code``."""
        if value not in (0, 1):
            return  # EV_KEY autorepeat reports no new press/release
        key = device.path if device is not None else self._UNNAMED_DEVICE
        with self._lock:
            self._seen_keys.setdefault(key, {})[code] = (value == 1)

    def _device_live_keys(self, device):
        """Keys the kernel reports as held on ``device`` right now.

        ``EVIOCGKEY`` (``active_keys()``): the kernel's own bitmap, so a key-up
        we never received cannot leave a key looking pressed.
        """
        try:
            return set(device.active_keys())
        except Exception:
            # Disconnected, or the fd is already closed: holds nothing.
            return set()

    def _pressed_on(self, device, wanted):
        """``wanted`` keys that ``device`` reported pressed *and* still holds.

        Both halves are load-bearing:

        * The event stream is the only place a remapper's decision is visible,
          so a key the remapper deleted does not count, however the kernel
          still reports the physical key underneath it. ``kanata``'s home-row
          mods make this concrete: the physical Right-Alt *position* emits
          Right-Ctrl, so the grabbed keyboard's bitmap still says
          ``KEY_RIGHTALT`` (that is the pre-remap truth) while the system only
          ever received ``KEY_RIGHTCTRL``. Trusting the bitmap alone invented an
          Alt the user had deliberately removed, and Right-Ctrl + Shift started
          a recording.
        * The kernel bitmap is the only place a key-up we never received
          (a remapper grabbing a device mid-press, an abrupt wireless
          disconnect, an fd being reused) has already happened, so a lost key-up
          cannot latch a modifier and turn the next lone Alt press into a chord.
        """
        wanted = set(wanted)
        if not wanted:
            return set()
        if device is None:
            # No provenance: nothing can be attributed to one device, so the
            # event stream is checked against every monitored device's live
            # state (the same rule, minus the per-device attribution). Only
            # legacy seams and tests reach this.
            seen = self._seen_keys.get(self._UNNAMED_DEVICE)
            if not seen:
                return set()
            live = set()
            for monitored in list(self.devices):
                live |= self._device_live_keys(monitored)
            return {code for code in wanted if seen.get(code) and code in live}
        seen = self._seen_keys.get(device.path)
        if not seen:
            return set()
        live = self._device_live_keys(device)
        return {code for code in wanted if seen.get(code) and code in live}

    def _held_keys(self, keys):
        """Every key in ``keys`` currently held, with per-device provenance."""
        held = set()
        for device in list(self.devices):
            held |= self._pressed_on(device, keys)
        return held | self._pressed_on(None, keys)

    def is_key_pressed(self, keys):
        """Check if any of the given keys is held right now."""
        return bool(self._held_keys(keys))

    def is_bind_pressed(self) -> bool:
        """Check whether any configured push-to-talk bind is currently held.

        A bind is satisfied when *every* canonical name in its chord has at
        least one of its evdev codes in the held set. A bare
        ``ctrl``/``alt``/``shift``/``meta`` matches either side (its code tuple
        carries both sides), while ``leftalt``/``rightctrl``/... match exactly
        one. The per-device event-stream/kernel-bitmap rule lives in
        :meth:`_pressed_on`, so a remapper-removed key cannot satisfy a chord.
        """
        for bind in list(self.binds):
            held = self._held_keys(keybinds.evdev_codes(bind))
            if all(
                any(code in held for code in keybinds.EVDEV_CODES[name])
                for name in bind.keys
            ):
                return True
        return False

    def is_alt_shift_pressed(self):
        """Backwards-compatible alias for :meth:`is_bind_pressed`."""
        return self.is_bind_pressed()

    def set_binds(self, binds) -> bool:
        """Replace the push-to-talk binds with a newly parsed set.

        Accepts anything :func:`keybinds.parse_binds` understands. Returns
        ``False`` without raising when the value cannot be parsed, so a bad
        control-API request can never take the engine down; the previous binds
        stay live in that case.
        """
        try:
            parsed = keybinds.parse_binds(binds)
        except (keybinds.KeybindError, TypeError) as exc:
            logger.warning("Rejected invalid push-to-talk binds: %s", exc)
            return False
        with self._lock:
            self.binds = parsed
        logger.info("Push-to-talk binds set to %s", keybinds.describe_binds(parsed))
        # A new chord may name a key on a device that was not monitored for the
        # old one (a pedal that only emits F13, say), so rescan rather than keep
        # the previous device list.
        try:
            self._ignored_paths = set()
            self.scan_for_devices()
        except Exception as exc:
            logger.debug("Rescan after a bind change failed: %s", exc)
        return True

    def is_middle_click_pressed(self):
        """Check if the middle mouse button is currently pressed."""
        if not self.middle_click_enabled:
            return False
        return self.is_key_pressed(self.MIDDLE_MOUSE_KEYS)

    def is_hotkey_pressed(self):
        """Check if any push-to-talk trigger is currently pressed."""
        return self.is_alt_shift_pressed() or (self.middle_click_active and self.is_middle_click_pressed())

    def is_ctrl_pressed(self):
        """Check if Ctrl is currently pressed."""
        return self.is_key_pressed(self.CTRL_KEYS)

    def are_modifiers_pressed(self):
        """Check if any modifier keys (Alt, Shift, Ctrl, Super) or middle click are still pressed."""
        alt_pressed = self.is_key_pressed(self.ALT_KEYS)
        shift_pressed = self.is_key_pressed(self.SHIFT_KEYS)
        ctrl_pressed = self.is_key_pressed(self.CTRL_KEYS)
        meta_pressed = self.is_key_pressed(self.META_KEYS)
        middle_pressed = self.is_middle_click_pressed()
        return alt_pressed or shift_pressed or ctrl_pressed or meta_pressed or middle_pressed

    def set_middle_click_enabled(self, enabled: bool):
        """Toggle middle click push-to-talk mode."""
        release_mice = False
        with self._lock:
            self.middle_click_enabled = bool(enabled)
            if hasattr(self, "_ignored_paths"):
                self._ignored_paths.clear()
            if not self.middle_click_enabled:
                if self._middle_click_timer:
                    self._middle_click_timer.cancel()
                    self._middle_click_timer = None
                if self.middle_click_active:
                    self.middle_click_active = False
                    if not self.is_alt_shift_pressed():
                        self.hotkey_active = False
                        # A surviving latch would swallow the next chord release.
                        self.latch_release = False
                        if self.callback_stop:
                            self.callback_stop(copy_to_clipboard=self.copy_to_clipboard_mode)
                release_mice = True
            else:
                self._mouse_grab_failed.clear()
                # Ask the event loop to grab pointing devices on its next tick.
                self._grab_sync_pending = True

        if release_mice:
            self._release_all_mice()

    def set_middle_click_latch(self, enabled):
        enabled = bool(enabled)
        if enabled and not callable(self.recording_getter):
            return False
        with self._lock:
            if enabled == self.middle_click_latch_enabled:
                return True
            if self.middle_click_active:
                return False  # Do not change the gesture owning an active hold.
            if self._middle_click_timer:
                self._middle_click_timer.cancel()
                self._middle_click_timer = None
        self._release_all_mice()
        self.middle_click_latch_enabled = enabled
        self._grab_sync_pending = True
        return True

    @property
    def middle_click_latch_devices(self):
        if not self.middle_click_latch_enabled or not self.middle_click_enabled:
            return []
        return [entry["device"].name for entry in list(self._mouse_forwards.values())]

    def _handle_stationary_middle(self, device, forwarder, event):
        """Decide only on release; motion at ANY time preserves normal scrolling."""
        path = device.path
        timestamp = getattr(event, "timestamp", None)
        event_time = timestamp() if callable(timestamp) else time.monotonic()
        if event.value == 1:
            self._stationary_middle[path] = {
                "at": event_time, "moved": False, "forwarder": forwarder,
            }
            return
        if event.value != 0:
            return
        gesture = self._stationary_middle.pop(path, None)
        if gesture is None:
            # Unknown press (e.g. mode changed while held): do not toggle.
            self._forward_button(forwarder, event.code, 0)
            return
        if gesture["moved"]:
            self._forward_button(forwarder, event.code, 0)
            return
        recording = bool(self.recording_getter and self.recording_getter())
        elapsed = event_time - gesture["at"]
        if not self.hotkey_active and (recording or elapsed >= self.MIDDLE_LATCH_MIN_HOLD):
            if recording:
                if self.callback_stop:
                    self.callback_stop(copy_to_clipboard=self.is_ctrl_pressed())
            elif self.callback_start:
                self.callback_start()
            return
        # An idle short tap is still a normal click. Reuse the nonblocking
        # release replay gap so the compositor sees both halves of the click.
        self._expire_click_releases(force=True)
        self._forward_button(forwarder, event.code, 1)
        self._defer_click_release(forwarder, event.code)

    def _stationary_middle_moved(self, device):
        gesture = self._stationary_middle.get(device.path)
        if gesture is not None and not gesture["moved"]:
            gesture["moved"] = True
            # Deliver the held button BEFORE the first motion, preserving the
            # TrackPoint's native button-scroll interpretation.
            self._forward_button(gesture["forwarder"], self.MIDDLE_MOUSE_KEYS[0], 1)

    def _on_middle_click_hold_timeout(self):
        """Called when middle click has been held for >= 0.25s."""
        with self._lock:
            if self._middle_click_timer is None:
                return
            if self.is_middle_click_pressed() and not self.hotkey_active:
                logger.debug("Middle click held >= 0.25s - starting recording")
                self.hotkey_active = True
                self.middle_click_active = True
                self.copy_to_clipboard_mode = self.is_ctrl_pressed()
                if self.callback_start:
                    self.callback_start()

    def _handle_middle_mouse_event(self, event):
        """Handle middle mouse button event for push-to-talk."""
        if not self.middle_click_enabled or self.middle_click_latch_enabled:
            return

        key_state = event.value  # 1 = press, 0 = release

        with self._lock:
            if key_state == 1:
                if not self.hotkey_active:
                    if self._middle_click_timer:
                        self._middle_click_timer.cancel()
                    self._middle_click_timer = threading.Timer(
                        self.MIDDLE_CLICK_HOLD_DELAY,
                        self._on_middle_click_hold_timeout,
                    )
                    self._middle_click_timer.daemon = True
                    self._middle_click_timer.start()

            elif key_state == 0:
                if self._middle_click_timer:
                    self._middle_click_timer.cancel()
                    self._middle_click_timer = None

                if self.middle_click_active:
                    # Held >= 0.25s: was push-to-talk.
                    self.middle_click_active = False
                    if not self.is_alt_shift_pressed():
                        self.hotkey_active = False
                        if self.latch_release:
                            logger.debug("⏸️ Space-latched release - continuing recording hands-free")
                            self.latch_release = False
                        else:
                            logger.debug("⏹️ Middle click released - stopping recording")
                            if self.callback_stop:
                                self.callback_stop(copy_to_clipboard=self.copy_to_clipboard_mode)

    # -- left+right mouse chord -> Enter -----------------------------------
    def _uinput_specs_for(self, device):
        """Mirror a device's key/rel/abs capabilities for a uinput clone."""
        wanted = (self.EV_KEY, self.EV_REL, self.EV_ABS)
        specs = []
        seen = set()
        for ev_type, entries in device.capabilities().items():
            if ev_type not in wanted:
                continue
            for entry in entries:
                if isinstance(entry, tuple):
                    code, info = entry[0], entry[1]
                    spec = (
                        ev_type,
                        code,
                        getattr(info, "min", 0),
                        getattr(info, "max", 0),
                        getattr(info, "fuzz", 0),
                        getattr(info, "flat", 0),
                    )
                else:
                    spec = (ev_type, entry)
                if spec[:2] in seen:
                    continue
                seen.add(spec[:2])
                specs.append(spec)
        return specs

    def _create_virtual_mouse(self, device):
        """Create a uinput clone of ``device`` so it can be safely grabbed."""
        if not self.uinput:
            return None
        try:
            if self.middle_click_latch_enabled:
                capabilities = {kind: values for kind, values in device.capabilities().items()
                                if kind in (self.EV_KEY, self.EV_REL, self.EV_ABS)}
                info = device.info
                clone = self.evdev.UInput(
                    capabilities, name="vt-mouse", vendor=info.vendor,
                    product=info.product, version=info.version, bustype=info.bustype,
                    input_props=device.input_props(),
                )
                return _EvdevMouseClone(clone)
            specs = self._uinput_specs_for(device)
            if not specs:
                return None
            # BUS_USB makes libinput treat the clone as a plain pointer.
            return self.uinput.Device(specs, name="vt-mouse", bustype=0x03)
        except Exception as e:
            logger.warning(f"Could not create virtual mouse for {device.name}: {e}")
            return None

    def _can_grab_mouse(self, device):
        """Only grab real relative pointers, and only unless asked not to.

        Grabbing is what makes middle-click push-to-talk safe to use while typing:
        it routes the pointer's events through this process, so a dictation *hold*
        can be swallowed rather than also pasting the primary selection. The cost is
        that raw relative motion (``EV_REL``) then travels through a Python loop and
        a uinput virtual mouse, so a high-polling-rate pointer can stutter while the
        GIL is contended (model inference, audio capture, GC).

        Mice are only monitored at all while mouse mode is on (see
        :meth:`_is_monitored_device`), so that trade is confined to middle-click
        push-to-talk - which is off by default. ``VT_GRAB_MOUSE=0`` prefers the
        smooth cursor and accepts the leaked click.
        """
        if _grab_opted_out():
            return False
        try:
            name = getattr(device, "name", "").lower()
            if self.middle_click_latch_enabled and not (
                    set(self.MIDDLE_MOUSE_KEYS) & set(device.capabilities().get(self.EV_KEY, []))):
                return False  # Do not clone auxiliary touchpad/two-button interfaces.
            if (self.middle_click_latch_enabled and "forwarded" in name
                    and 5 in device.input_props()):  # INPUT_PROP_POINTING_STICK
                return self.EV_ABS not in device.capabilities()
            if any(
                k in name
                for k in (
                    "kanata", "kmonad", "remapper", "ydotool", "wtype",
                    "dotool", "virtual", "forwarded",
                )
            ):
                return False
            # Mirroring an absolute pointer would drop its gesture properties.
            return self.EV_ABS not in device.capabilities()
        except Exception:
            return False

    def _grab_mouse(self, device):
        """Grab a mouse and start re-emitting its events (enables suppression)."""
        if device.path in self._mouse_forwards:
            return True
        if device.path in self._mouse_grab_failed:
            return False
        # A grab hides this device from every other reader, libinput included. A
        # button held *now* would therefore never send libinput its release, and
        # since buttons are counted seat-wide (libinput's seat_button_count, then
        # mutter's own gate) that one device then pins the button for every
        # pointer: every later click of it is dropped until the device goes
        # away. Skip without blacklisting, so the next rescan retries.
        try:
            held = device.active_keys()
        except Exception:
            held = ()
        if any(key in held for key in self.MOUSE_BUTTON_KEYS + self.MIDDLE_MOUSE_KEYS):
            logger.debug(f"Not grabbing {device.name}: a button is held down")
            return False
        if not self.virtual_keyboard:
            # Without a virtual keyboard we could swallow clicks but never send
            # Enter, so leave the mouse alone.
            logger.warning(
                f"Mouse chord disabled for {device.name}: virtual keyboard unavailable"
            )
            self._mouse_grab_failed.add(device.path)
            return False
        if hasattr(device, "ungrab"):
            try:
                device.grab()
                device.ungrab()
            except OSError as e:
                if getattr(e, "errno", None) in (errno.EBUSY, errno.EACCES, errno.EPERM):
                    logger.info(
                        f"Skipping {device.name} for mouse grab: device is busy or inaccessible ({e})"
                    )
                else:
                    logger.warning(f"Could not grab {device.name} for mouse chord: {e}")
                self._mouse_grab_failed.add(device.path)
                return False
            except Exception as e:
                logger.warning(f"Could not grab {device.name} for mouse chord: {e}")
                self._mouse_grab_failed.add(device.path)
                return False

        virtual = self._create_virtual_mouse(device)
        if virtual is None:
            logger.warning(
                f"Mouse chord disabled for {device.name}: no virtual mouse available"
            )
            self._mouse_grab_failed.add(device.path)
            return False
        # Give udev/libinput a moment to enumerate the clone before we take the
        # physical device exclusively, otherwise the pointer can stutter.
        time.sleep(0.15)
        if self.middle_click_latch_enabled:
            try:
                held = device.active_keys()
                if any(key in held for key in self.MOUSE_BUTTON_KEYS + self.MIDDLE_MOUSE_KEYS):
                    virtual.destroy()
                    return False  # Retry after release; never hide a live button-up.
            except Exception:
                virtual.destroy()
                return False
        try:
            device.grab()
        except OSError as e:
            if getattr(e, "errno", None) in (errno.EBUSY, errno.EACCES, errno.EPERM):
                logger.info(
                    f"Skipping {device.name} for mouse grab: device is busy or inaccessible ({e})"
                )
            else:
                logger.warning(f"Could not grab {device.name} for mouse chord: {e}")
            try:
                virtual.destroy()
            except Exception:
                pass
            self._mouse_grab_failed.add(device.path)
            return False
        except Exception as e:
            logger.warning(f"Could not grab {device.name} for mouse chord: {e}")
            try:
                virtual.destroy()
            except Exception:
                pass
            self._mouse_grab_failed.add(device.path)
            return False
        self._mouse_forwards[device.path] = {"device": device, "virtual": virtual}
        self._mouse_grab_failed.discard(device.path)
        logger.info(f"🖱️ Grabbed {device.name}: left+right click now sends Enter")
        return True

    def _release_mouse(self, path):
        self._mouse_grab_failed.discard(path)
        entry = self._mouse_forwards.pop(path, None)
        if not entry:
            return
        gesture = self._stationary_middle.pop(path, None)
        if gesture is not None and gesture["moved"]:
            self._forward_button(entry["virtual"], self.MIDDLE_MOUSE_KEYS[0], 0)
        try:
            entry["device"].ungrab()
        except Exception:
            pass
        try:
            entry["virtual"].destroy()
        except Exception:
            pass
        self._clear_pending_mouse_gestures()

    def _release_all_mice(self):
        for path in list(self._mouse_forwards):
            self._release_mouse(path)
        self._mouse_grab_failed.clear()
        if hasattr(self, "_ignored_paths"):
            self._ignored_paths.clear()
        if not self.middle_click_enabled:
            for device in list(self.devices):
                if self._is_mouse_device(device):
                    self.devices.remove(device)
                    try:
                        device.close()
                    except Exception:
                        pass

    def _sync_mouse_grabs(self):
        """Grab any newly-seen mice while mouse mode is enabled."""
        if not self.middle_click_enabled or not self.evdev:
            return
        for device in list(self.devices):
            if device.path in self._mouse_forwards:
                continue
            try:
                if self._is_mouse_device(device) and self._can_grab_mouse(device):
                    self._grab_mouse(device)
            except Exception:
                continue

    def _forward_event(self, forwarder, event):
        """Re-emit a raw event on the virtual mouse (grabbed devices only)."""
        if forwarder is None:
            return
        try:
            ev_type = event.type
            if ev_type == self.EV_SYN:
                forwarder.syn()
                return
            if ev_type not in (self.EV_KEY, self.EV_REL, self.EV_ABS):
                return
            forwarder.emit((ev_type, event.code), event.value, syn=False)
        except Exception as e:
            logger.debug(f"Failed to forward mouse event: {e}")

    def _forward_button(self, forwarder, code, value):
        if forwarder is None:
            return
        try:
            forwarder.emit((self.EV_KEY, code), value, syn=True)
        except Exception as e:
            logger.debug(f"Failed to forward mouse button: {e}")

    def _emit_enter(self):
        """Emit a synthetic Enter keystroke for the left+right chord."""
        if not self.virtual_keyboard or not self.uinput:
            logger.warning("Cannot send Enter: virtual keyboard unavailable")
            return False
        try:
            enter = self.uinput.KEY_ENTER
            self.virtual_keyboard.emit(enter, 1)
            self.virtual_keyboard.emit(enter, 0)
            logger.debug("🖱️ Left+right click -> Enter")
            return True
        except Exception as e:
            logger.error(f"Failed to send Enter for mouse chord: {e}")
            return False

    def _handle_grabbed_event(self, device, forwarder, event):
        """Handle an event from a grabbed mouse, forwarding everything else."""
        if event.type == self.EV_SYN and event.code == SYN_DROPPED:
            self._resyncing.add(device.path)
            return
        if getattr(device, "path", None) in self._resyncing:
            # Everything up to the next report is incomplete.
            if event.type == self.EV_SYN and event.code == SYN_REPORT:
                self._resyncing.discard(device.path)
                self._release_lost_buttons(device, forwarder)
                self._forward_event(forwarder, event)
            return
        if self.middle_click_latch_enabled:
            if event.type == self.EV_KEY and event.code in self.MIDDLE_MOUSE_KEYS:
                self._record_key_state(device, event.code, event.value)
                self._handle_stationary_middle(device, forwarder, event)
                return
            if ((event.type in (self.EV_REL, self.EV_ABS) and event.value)
                    or (event.type == self.EV_KEY and event.value == 1)):
                self._stationary_middle_moved(device)
            self._forward_event(forwarder, event)
            return
        if event.type == self.EV_KEY:
            # Grabbed devices never reach ``handle_key_event``, so this is the
            # seam that feeds their button state to the chord queries.
            self._record_key_state(device, event.code, event.value)
            if event.code in self.MIDDLE_MOUSE_KEYS:
                if self.middle_click_enabled:
                    self._handle_grabbed_middle_event(forwarder, event)
                    return
                self._forward_event(forwarder, event)
                return
            if event.code in self.MOUSE_BUTTON_KEYS:
                self._handle_mouse_button_event(event, forwarder, device)
                return
        self._forward_event(forwarder, event)

    def _release_lost_buttons(self, device, forwarder):
        """Deliver button releases that a dropped buffer swallowed.

        Without this the virtual mouse keeps the button held, and every later
        click of it is ignored.
        """
        try:
            held = set(device.active_keys())
        except Exception:
            return
        with self._lock:
            seen = dict(self._seen_keys.get(device.path, {}))
        for code in self.MOUSE_BUTTON_KEYS + self.MIDDLE_MOUSE_KEYS:
            if seen.get(code) and code not in held:
                release = SimpleNamespace(type=self.EV_KEY, code=code, value=0)
                self._handle_grabbed_event(device, forwarder, release)
                self._forward_event(forwarder, SimpleNamespace(type=self.EV_SYN, code=SYN_REPORT, value=0))

    def _handle_grabbed_middle_event(self, forwarder, event):
        """Middle click: a sub-100ms tap passes through, a hold records.

        The press is buffered for the tap window so a hold never leaks a
        primary-selection paste; if the window elapses we swallow the click and
        promote it to push-to-talk.
        """
        value = event.value
        # Keep push-to-talk bookkeeping (key state + fallback timer) in sync.
        self._handle_middle_mouse_event(event)
        forwarded = []
        with self._lock:
            if value == 2:
                return
            if self._middle_eaten:
                if value == 0:
                    self._middle_eaten = False
                return
            if value == 1:
                self._pending_middle_events = [1]
                self._pending_middle_forwarder = forwarder
                self._pending_middle_deadline = (
                    time.monotonic() + self.MIDDLE_CLICK_TAP_WINDOW
                )
                return
            if value == 0 and self._pending_middle_events:
                # Released inside the tap window: replay it as a real click.
                self._pending_middle_events.append(0)
                forwarded = self._pending_middle_events
                self._pending_middle_events = []
                self._pending_middle_forwarder = None
                self._pending_middle_deadline = 0.0
        for v in forwarded:
            self._forward_button(forwarder, event.code, v)

    def _expire_pending_middle_click(self, now=None, force=False):
        """Promote a middle press that outlived the tap window to a recording."""
        start_recording = False
        with self._lock:
            if not self._pending_middle_events:
                return
            now = time.monotonic() if now is None else now
            if not force and now < self._pending_middle_deadline:
                return
            self._pending_middle_events = []
            self._pending_middle_forwarder = None
            self._pending_middle_deadline = 0.0
            self._middle_eaten = True
            # Cancel the 0.25s fallback timer; we promote to a hold right now.
            if self._middle_click_timer:
                self._middle_click_timer.cancel()
                self._middle_click_timer = None
            if not self.hotkey_active:
                start_recording = True
                self.hotkey_active = True
                self.middle_click_active = True
                self.copy_to_clipboard_mode = self.is_ctrl_pressed()
        if start_recording:
            logger.debug("Middle click held past tap window - starting recording")
            if self.callback_start:
                self.callback_start()

    def _handle_mouse_button_event(self, event, forwarder, device=None):
        """Buffer left/right presses; a near-simultaneous pair becomes Enter."""
        code = event.code
        value = event.value
        self._record_key_state(device, code, value)
        dev_key = device.path if device is not None else self._UNNAMED_DEVICE
        forward_later = []
        with self._lock:
            if self._chord_swallow:
                if value == 0 and not any(
                    self._seen_keys.get(dev_key, {}).get(k, False)
                    for k in self.MOUSE_BUTTON_KEYS
                ):
                    self._chord_swallow = False
                return

            if value == 1:
                if self._pending_btn is None:
                    self._pending_btn = code
                    self._pending_events = [1]
                    self._pending_forwarder = forwarder
                    self._pending_deadline = time.monotonic() + self.MOUSE_CHORD_WINDOW
                    return
                if self._pending_btn == code:
                    self._pending_events.append(1)
                    return
                # A different button arrived inside the window -> chord.
                self._pending_btn = None
                self._pending_events = []
                self._pending_forwarder = None
                self._pending_deadline = 0.0
                self._chord_swallow = True
                self._emit_enter()
                return

            if value == 0:
                if self._pending_btn == code:
                    self._pending_events.append(0)
                    return
                forward_later.append((forwarder, code, value))

        for fwd, c, v in forward_later:
            self._forward_button(fwd, c, v)

    def _expire_pending_mouse_chord(self, now=None, force=False):
        """Flush a buffered press once its chord window has elapsed."""
        with self._lock:
            if self._pending_btn is None:
                return
            now = time.monotonic() if now is None else now
            if not force and now < self._pending_deadline:
                return
            code = self._pending_btn
            events = self._pending_events
            forwarder = self._pending_forwarder
            self._pending_btn = None
            self._pending_events = []
            self._pending_forwarder = None
            self._pending_deadline = 0.0
        for index, value in enumerate(events):
            if index and value == 0 and events[index - 1] == 1:
                # Defer the release half instead of sleeping it off: this runs on
                # the reader thread, which also reads every other device and
                # detects hotkeys, so a sleep here delays them all.
                self._defer_click_release(forwarder, code)
                continue
            if value == 1:
                # A press must not overtake a release still waiting to be
                # replayed, or the app sees press,press,release,release and
                # drops the first click.
                self._expire_click_releases(force=True)
            self._forward_button(forwarder, code, value)

    def _defer_click_release(self, forwarder, code):
        """Queue a click's release half to be forwarded after the replay gap."""
        self._pending_click_releases.append(
            (time.monotonic() + self.CLICK_REPLAY_GAP, forwarder, code)
        )

    def _expire_click_releases(self, now=None, force=False):
        """Forward deferred click releases whose gap has elapsed."""
        if not self._pending_click_releases:
            return
        now = time.monotonic() if now is None else now
        due = [entry for entry in self._pending_click_releases
               if force or entry[0] <= now]
        if not due:
            return
        self._pending_click_releases = [
            entry for entry in self._pending_click_releases if entry not in due
        ]
        for _, forwarder, code in due:
            self._forward_button(forwarder, code, 0)

    def _clear_pending_mouse_gestures(self):
        with self._lock:
            self._pending_btn = None
            self._pending_events = []
            self._pending_forwarder = None
            self._pending_deadline = 0.0
            self._pending_click_releases = []
            self._chord_swallow = False
            self._pending_middle_events = []
            self._pending_middle_forwarder = None
            self._pending_middle_deadline = 0.0
            self._middle_eaten = False

    def handle_key_event(self, event, device=None, forwarder=None):
        """Handle a key event and check for hotkey activation.

        The chord needs both halves of ``_pressed_on``: what this device's event
        stream decided (which is all a remapper lets us see) *and* what the
        kernel says is still down (which is what a lost key-up cannot fool).
        Naming the ``device`` is what ties the two together; without it the
        press is attributed to no device and only the kernel state is usable.
        """
        if event.type != self.evdev.ecodes.EV_KEY:
            return

        key_code = event.code
        key_state = event.value  # 1 = press, 0 = release, 2 = repeat
        self._record_key_state(device, key_code, key_state)

        # Delegate middle mouse button events to _handle_middle_mouse_event
        if key_code in self.MIDDLE_MOUSE_KEYS:
            self._handle_middle_mouse_event(event)
            return

        # Left/right only matter for the mouse chord, which consults the live
        # button state itself; there is nothing to record here.
        if key_code in self.MOUSE_BUTTON_KEYS:
            return

        with self._lock:
            # Space pressed while the hotkey is held = hold the recording hands-free.
            if key_state == 1 and key_code in self.SPACE_KEY and self.hotkey_active:
                logger.debug("Space latched - recording will hold after release")
                self.latch_release = True

            # Push-to-talk: hold any configured bind to record.
            if self.is_bind_pressed() and not self.hotkey_active:
                logger.debug("Hotkey activated - starting recording")
                self.hotkey_active = True
                self.copy_to_clipboard_mode = self.is_ctrl_pressed()
                if self.callback_start:
                    self.callback_start()
            elif self.hotkey_active and not self.middle_click_active and not self.is_bind_pressed():
                self.hotkey_active = False
                if self.latch_release:
                    logger.debug("⏸️ Space-latched release - continuing recording hands-free")
                    self.latch_release = False
                else:
                    logger.debug("⏹️ Hotkey released - stopping recording")
                    if self.callback_stop:
                        self.callback_stop(copy_to_clipboard=self.copy_to_clipboard_mode)

    def run(self):
        """Main event loop for monitoring keyboard events."""
        self.running = True
        logger.info("Started hotkey monitor loop")

        last_scan_time = time.time()
        scan_interval = 5.0  # Seconds between scans when no devices found

        while self.running:
            try:
                current_time = time.time()
                if current_time - last_scan_time > scan_interval:
                    self.scan_for_devices()
                    last_scan_time = current_time
                    self._grab_sync_pending = False
                    self._sync_mouse_grabs()
                elif self._grab_sync_pending:
                    self._grab_sync_pending = False
                    self.scan_for_devices()
                    self._sync_mouse_grabs()

                if not self.devices:
                    time.sleep(0.5)
                    continue

                # Snapshot: the settings/control thread can drop mouse devices
                # from this list while we are iterating it.
                devices_map = {
                    dev.fd: dev for dev in list(self.devices) if dev.fd is not None
                }

                if not devices_map:
                    if self.devices:
                        logger.warning("Devices lost (fd invalid). clearing list.")
                    self.devices = []
                    self._seen_keys.clear()
                    continue

                timeout = 1.0
                now = time.monotonic()
                if self._pending_btn is not None:
                    timeout = max(0.0, min(timeout, self._pending_deadline - now))
                if self._pending_middle_events:
                    timeout = max(
                        0.0, min(timeout, self._pending_middle_deadline - now)
                    )
                if self._pending_click_releases:
                    # Wake in time to replay the release half of the click.
                    timeout = max(
                        0.0,
                        min(timeout, self._pending_click_releases[0][0] - now),
                    )
                r, w, x = select.select(devices_map, [], [], timeout)

                # Flush any gesture whose decision window elapsed while blocked,
                # so event ordering stays faithful.
                self._expire_pending_mouse_chord()
                self._expire_pending_middle_click()
                self._expire_click_releases()

                for fd in r:
                    device = devices_map.get(fd)
                    if device is None:
                        continue
                    forwarder = self._mouse_forwards.get(device.path, {}).get("virtual")
                    try:
                        for event in device.read():
                            if forwarder is not None:
                                self._handle_grabbed_event(device, forwarder, event)
                            elif event.type == self.evdev.ecodes.EV_KEY:
                                self.handle_key_event(event, device=device)
                    except OSError as e:
                        is_disconnect = (e.errno == 19) or ("No such device" in str(e))

                        if is_disconnect:
                            logger.warning(f"Device disconnected: {device.name}")
                        else:
                            logger.warning(f"Device {device.path} error: {e}")

                        self._release_mouse(device.path)
                        self._seen_keys.pop(device.path, None)

                        if device in self.devices:
                            self.devices.remove(device)
                            try:
                                device.close()
                            except Exception:
                                pass
                        continue

            except Exception as e:
                logger.error(f"Error in event loop: {e}")
                time.sleep(1)

        return True

    def reset(self):
        """Reset failed device grabs and path caches so devices can be re-evaluated."""
        self._mouse_grab_failed.clear()
        if hasattr(self, "_ignored_paths"):
            self._ignored_paths.clear()
        self._grab_sync_pending = True

    def stop(self):
        """Stop the hotkey monitoring."""
        self.running = False
        with self._lock:
            if self._middle_click_timer:
                try:
                    self._middle_click_timer.cancel()
                except Exception:
                    pass
                self._middle_click_timer = None
            self.middle_click_active = False
            self.hotkey_active = False
            # No session outlives stop(): a stale latch would swallow the next
            # chord release and leave the mic hot.
            self.latch_release = False

        self._release_all_mice()

        for device in list(self.devices):
            try:
                device.close()
            except Exception:
                pass
        self.devices = []
        self._seen_keys.clear()
        if hasattr(self, "_ignored_paths"):
            self._ignored_paths.clear()
        if self.virtual_keyboard:
            try:
                self.virtual_keyboard.destroy()
            except Exception:
                pass
            self.virtual_keyboard = None


# Backwards-compatible alias used by the original ``src/hotkeys.py``.
WaylandGlobalHotkeys = LinuxHotkeyManager
