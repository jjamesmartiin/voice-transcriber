#!/usr/bin/env python3
"""Tests for Middle Click hold (>= 0.25s) push-to-talk functionality."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import hal  # noqa: E402

pytest.importorskip("evdev", reason="Linux evdev backend required")

_LinuxHotkeyManager = hal.load_backend("linux", "hotkeys").LinuxHotkeyManager


class ScriptedKeyboard:
    """Device stand-in whose ``active_keys()`` is the state a test scripts."""

    def __init__(self, held=()):
        self.name = "scripted-device"
        self.path = "/dev/input/event-scripted"
        self.held = set(held)

    def active_keys(self):
        return set(self.held)

    def close(self):
        pass


class ScriptedLinuxHotkeyManager(_LinuxHotkeyManager):
    """Backend whose device state follows every event the test feeds it.

    The backend reads the Alt+Shift chord and the mouse buttons from each
    device's *live* key state (``EVIOCGKEY``) rather than from event
    bookkeeping, because a cache latches a modifier forever whenever one key-up
    is missed. The kernel updates that state before an event becomes readable,
    so this double does the same: the tests' event feeds stay exactly as they
    were, they just now move the device state the backend reads.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for device in self.devices:
            try:
                device.close()
            except Exception:
                pass
        self.scripted_device = ScriptedKeyboard()
        self.devices = [self.scripted_device]

    def _apply(self, event):
        if event.value == 1:
            self.scripted_device.held.add(event.code)
        elif event.value == 0:
            self.scripted_device.held.discard(event.code)

    def handle_key_event(self, event, forwarder=None):
        self._apply(event)
        return super().handle_key_event(event, forwarder)

    def _handle_mouse_button_event(self, event, forwarder, device=None):
        self._apply(event)
        return super()._handle_mouse_button_event(event, forwarder, device=device)


class FakeEvdevEvent:
    def __init__(self, code, value, ev_type=1):  # EV_KEY = 1
        self.code = code
        self.value = value
        self.type = ev_type


class FakeDevice:
    def __init__(self, name, key_caps):
        self.name = name
        self.path = f"/dev/input/fake_{name.replace(' ', '_')}"
        self._key_caps = set(key_caps)
        self.closed = False

    def close(self):
        self.closed = True

    def capabilities(self):
        return {1: self._key_caps}  # EV_KEY = 1


def test_linux_device_filtering():
    """Verify mouse devices with BTN_MIDDLE are detected and uinput is excluded."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    manager.set_middle_click_enabled(True)
    try:
        # Standard keyboard
        kb = FakeDevice("Standard Keyboard", [56, 100, 42, 54, 57, 28, 30])
        assert manager._is_keyboard_device(kb) is True
        assert manager._is_mouse_device(kb) is False
        assert manager._is_monitored_device(kb) is True

        # Mouse with BTN_MIDDLE (274)
        mouse = FakeDevice("Optical Mouse", [272, 273, 274])
        assert manager._is_keyboard_device(mouse) is False
        assert manager._is_mouse_device(mouse) is True
        assert manager._is_monitored_device(mouse) is True

        # A two-button pointer (no middle click) still qualifies for the chord
        two_button = FakeDevice("Two Button Mouse", [272, 273])
        assert manager._is_mouse_device(two_button) is True

        # Keyboard/remapper with BTN_MIDDLE (e.g. kanata / kmonad / laptop trackpoint keyboard)
        kanata = FakeDevice("kanata", [56, 100, 42, 54, 57, 28, 30, 274])
        assert manager._is_keyboard_device(kanata) is True
        assert manager._is_mouse_device(kanata) is False
        assert manager._is_monitored_device(kanata) is True

        # Device with KEY_A and BTN_MIDDLE should never be a mouse
        macro_kb = FakeDevice("Macro Pad", [30, 274])
        assert manager._is_mouse_device(macro_kb) is False

        # Virtual keyboard (python-uinput) should be excluded
        uinput_dev = FakeDevice("python-uinput", [56, 100, 42, 54, 274])
        assert manager._is_monitored_device(uinput_dev) is False
    finally:
        manager.cleanup()


def test_linux_quick_middle_click_does_not_trigger(require_tap):
    """Quick middle click (<0.25s) should NOT trigger push-to-talk."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    cb_start = MagicMock()
    cb_stop = MagicMock()
    manager = LinuxHotkeyManager(cb_start, cb_stop)
    manager.set_middle_click_enabled(True)
    try:
        delay = manager.MIDDLE_CLICK_HOLD_DELAY
        pressed_at = time.monotonic()
        # Press middle click (BTN_MIDDLE = 274)
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        time.sleep(0.05)  # Quick click: release after 50ms
        manager.handle_key_event(FakeEvdevEvent(274, 0))
        require_tap(manager, time.monotonic() - pressed_at)

        # Wait past the 0.25s threshold to ensure cancelled timer doesn't fire
        time.sleep(delay + 0.3)

        assert cb_start.call_count == 0
        assert cb_stop.call_count == 0
        assert manager.is_hotkey_pressed() is False
        assert manager.hotkey_active is False
    finally:
        manager.cleanup()


def test_linux_middle_click_hold_triggers_and_releases(wait_until):
    """Middle click held for >=0.25s triggers push-to-talk, release stops it."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    cb_start = MagicMock()
    cb_stop = MagicMock()
    manager = LinuxHotkeyManager(cb_start, cb_stop)
    manager.set_middle_click_enabled(True)
    try:
        # Press middle click
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        assert manager.are_modifiers_pressed() is True

        # The hold fires from a threading.Timer, so wait for the transition
        # rather than sleeping a guessed margin (that raced the scheduler on a
        # loaded CI runner: see tests/conftest.py::wait_until).
        assert wait_until(
            lambda: cb_start.call_count == 1
            and manager.hotkey_active is True
            and manager.middle_click_active is True
        ), "the hold delay elapsed but push-to-talk never started"
        assert manager.is_hotkey_pressed() is True
        assert manager.are_modifiers_pressed() is True

        # Release middle click
        manager.handle_key_event(FakeEvdevEvent(274, 0))

        assert cb_stop.call_count == 1
        assert manager.hotkey_active is False
        assert manager.middle_click_active is False
        assert manager.is_hotkey_pressed() is False
        assert manager.are_modifiers_pressed() is False
    finally:
        manager.cleanup()


def test_linux_middle_click_space_latch(wait_until):
    """Holding middle click, tapping Space latches hands-free recording."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    cb_start = MagicMock()
    cb_stop = MagicMock()
    manager = LinuxHotkeyManager(cb_start, cb_stop)
    manager.set_middle_click_enabled(True)
    try:
        # Press and hold middle click
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        assert wait_until(
            lambda: cb_start.call_count == 1 and manager.hotkey_active is True
        ), "the hold delay elapsed but push-to-talk never started"

        # Tap Space (57)
        manager.handle_key_event(FakeEvdevEvent(57, 1))
        manager.handle_key_event(FakeEvdevEvent(57, 0))

        # Release middle click -> latched, so cb_stop must NOT be called
        manager.handle_key_event(FakeEvdevEvent(274, 0))
        assert cb_stop.call_count == 0

        # Now stop the latched recording by pressing and holding middle click
        # again. Its release only stops when the hold was recognised (the timer
        # sets middle_click_active), so wait for that rather than sleeping a
        # guessed margin — and then for the stop, which the release fires.
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        assert wait_until(lambda: manager.middle_click_active is True), (
            "the second middle-click hold was never recognised"
        )
        # Release to stop
        manager.handle_key_event(FakeEvdevEvent(274, 0))
        assert wait_until(lambda: cb_stop.call_count == 1), (
            "releasing the second hold did not stop the latched recording"
        )
    finally:
        manager.cleanup()


def test_linux_latch_does_not_survive_mouse_mode_off(wait_until):
    """A latch left over from a torn-down recording must not swallow the next stop.

    Tap Space while a middle-click recording runs, then switch mouse mode off:
    the toggle ends the recording, but the latch used to survive it. The next
    chord press+release was then read as "latched", its stop was dropped, and
    the mic stayed hot for one extra utterance.
    """
    manager = ScriptedLinuxHotkeyManager(MagicMock(), MagicMock())
    cb_start, cb_stop = manager.callback_start, manager.callback_stop
    manager.set_middle_click_enabled(True)
    try:
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        assert wait_until(lambda: manager.middle_click_active is True), (
            "the middle-click hold was never recognised"
        )
        manager.handle_key_event(FakeEvdevEvent(57, 1))
        manager.handle_key_event(FakeEvdevEvent(57, 0))
        assert manager.latch_release is True

        manager.set_middle_click_enabled(False)
        assert cb_stop.call_count == 1
        assert manager.latch_release is False

        # Clear the stale held state the dropped release would have cleared.
        manager.handle_key_event(FakeEvdevEvent(274, 0))

        manager.handle_key_event(FakeEvdevEvent(56, 1))
        manager.handle_key_event(FakeEvdevEvent(42, 1))
        assert cb_start.call_count == 2
        manager.handle_key_event(FakeEvdevEvent(42, 0))
        manager.handle_key_event(FakeEvdevEvent(56, 0))
        assert cb_stop.call_count == 2, (
            "the first chord release after the toggle was swallowed as latched"
        )
    finally:
        manager.cleanup()


def test_linux_stop_clears_the_latch(wait_until):
    """No latch may outlive ``stop()``: a new session starts unlatched."""
    manager = ScriptedLinuxHotkeyManager(MagicMock(), MagicMock())
    manager.set_middle_click_enabled(True)
    try:
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        assert wait_until(lambda: manager.middle_click_active is True), (
            "the middle-click hold was never recognised"
        )
        manager.handle_key_event(FakeEvdevEvent(57, 1))
        assert manager.latch_release is True

        manager.stop()
        assert manager.latch_release is False
    finally:
        manager.cleanup()


def test_linux_alt_shift_still_works():
    """Alt+Shift recording works normally alongside middle click support."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    cb_start = MagicMock()
    cb_stop = MagicMock()
    manager = LinuxHotkeyManager(cb_start, cb_stop)
    try:
        # Press Alt (56) + Shift (42)
        manager.handle_key_event(FakeEvdevEvent(56, 1))
        assert cb_start.call_count == 0
        manager.handle_key_event(FakeEvdevEvent(42, 1))
        assert cb_start.call_count == 1
        assert manager.hotkey_active is True

        # Release Shift (42)
        manager.handle_key_event(FakeEvdevEvent(42, 0))
        assert cb_stop.call_count == 1
        assert manager.hotkey_active is False
    finally:
        manager.cleanup()


def test_linux_middle_click_quick_click_cancels(require_tap):
    """Quick middle click (<0.25s) cancels the hold timer and does not trigger PTT."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    cb_start = MagicMock()
    cb_stop = MagicMock()
    manager = LinuxHotkeyManager(cb_start, cb_stop)
    manager.set_middle_click_enabled(True)
    try:
        delay = manager.MIDDLE_CLICK_HOLD_DELAY
        pressed_at = time.monotonic()
        # Press middle click (274, 1)
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        time.sleep(0.05)  # Quick click
        # Release middle click (274, 0)
        manager.handle_key_event(FakeEvdevEvent(274, 0))
        require_tap(manager, time.monotonic() - pressed_at)
        time.sleep(delay + 0.3)
        assert cb_start.call_count == 0
        assert cb_stop.call_count == 0
        assert manager.hotkey_active is False
    finally:
        manager.cleanup()


def test_middle_click_toggle_disabled(wait_until):
    """When middle click mode is toggled off, middle clicks are ignored for push-to-talk."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    cb_start = MagicMock()
    cb_stop = MagicMock()
    manager = LinuxHotkeyManager(cb_start, cb_stop)
    try:
        # Disable middle click mode
        manager.set_middle_click_enabled(False)
        assert manager.middle_click_enabled is False

        # Press middle click and hold >= 0.25s
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        time.sleep(0.3)

        # Should NOT have started recording
        assert cb_start.call_count == 0
        assert manager.hotkey_active is False
        assert manager.middle_click_active is False
        assert manager.is_middle_click_pressed() is False

        # Re-enable
        manager.set_middle_click_enabled(True)
        assert manager.middle_click_enabled is True

        # Now hold >= 0.25s should trigger push-to-talk
        manager.handle_key_event(FakeEvdevEvent(274, 1))
        assert wait_until(
            lambda: cb_start.call_count == 1 and manager.hotkey_active is True
        ), "the hold delay elapsed but push-to-talk never started"

        manager.handle_key_event(FakeEvdevEvent(274, 0))
        assert cb_stop.call_count == 1
    finally:
        manager.cleanup()


class FakeForwarder:
    """Stand-in for the uinput virtual mouse owned by a grabbed device."""

    def __init__(self):
        self.events = []
        self.syns = 0

    def emit(self, event, value, syn=True):
        self.events.append((event, value, syn))

    def syn(self):
        self.syns += 1


def _chord_manager():
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    manager.set_middle_click_enabled(True)
    manager.virtual_keyboard = MagicMock()
    manager.uinput = MagicMock()
    # Marker tuple so the emit calls are easy to assert against.
    manager.uinput.KEY_ENTER = ("KEY_ENTER", 28)
    return manager


def test_linux_left_right_chord_sends_enter_and_swallows_clicks():
    """Left+right within the window -> Enter, and neither click leaks through."""
    manager = _chord_manager()
    fwd = FakeForwarder()
    try:
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 1), fwd)
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_RIGHT, 1), fwd)

        assert manager.virtual_keyboard.emit.call_args_list == [
            call(manager.uinput.KEY_ENTER, 1),
            call(manager.uinput.KEY_ENTER, 0),
        ]
        assert fwd.events == []
        assert manager._chord_swallow is True

        # Both releases are swallowed too, then the swallow state clears.
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 0), fwd)
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_RIGHT, 0), fwd)
        assert fwd.events == []
        assert manager._chord_swallow is False
    finally:
        manager.cleanup()


def test_linux_right_then_left_chord_is_symmetric():
    manager = _chord_manager()
    fwd = FakeForwarder()
    try:
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_RIGHT, 1), fwd)
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 1), fwd)
        assert manager.virtual_keyboard.emit.call_count == 2
        assert fwd.events == []
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 0), fwd)
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_RIGHT, 0), fwd)
        assert fwd.events == []
    finally:
        manager.cleanup()


def test_linux_single_click_passes_through_after_window():
    """A lone left click is buffered briefly, then replayed with a real gap.

    The replay must not sleep the reader thread, which is what staggered the two
    halves before: it is deferred to a deadline that the select loop wakes for
    (``CLICK_REPLAY_GAP``), so this asserts both the gap and the absence of a
    blocking sleep.
    """
    manager = _chord_manager()
    fwd = FakeForwarder()
    try:
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 1), fwd)
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 0), fwd)
        assert fwd.events == []  # still inside the decision window

        started = time.monotonic()
        manager._expire_pending_mouse_chord(force=True)
        elapsed = time.monotonic() - started

        # Only the press so far, and the reader thread was not blocked for it.
        assert fwd.events == [((manager.EV_KEY, manager.BTN_LEFT), 1, True)]
        assert elapsed < manager.CLICK_REPLAY_GAP, (
            "the chord flush slept instead of deferring the release"
        )
        # Still held back while the gap is open...
        manager._expire_click_releases(now=started + manager.CLICK_REPLAY_GAP / 2)
        assert fwd.events == [((manager.EV_KEY, manager.BTN_LEFT), 1, True)]
        # ...and forwarded once it has elapsed.
        manager._expire_click_releases(now=started + manager.CLICK_REPLAY_GAP + 0.001)
        assert fwd.events == [
            ((manager.EV_KEY, manager.BTN_LEFT), 1, True),
            ((manager.EV_KEY, manager.BTN_LEFT), 0, True),
        ]
        assert manager._pending_click_releases == []
        assert manager.virtual_keyboard.emit.call_count == 0
    finally:
        manager.cleanup()


def test_linux_a_second_click_does_not_overtake_a_deferred_release():
    """Ordering: press, release, press, release -- never the presses first.

    A press forwarded while an earlier release is still waiting would reach the
    app as press,press,release,release, and the first click is dropped.
    """
    manager = _chord_manager()
    fwd = FakeForwarder()
    try:
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 1), fwd)
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 0), fwd)
        manager._expire_pending_mouse_chord(force=True)

        # A second click inside the gap: its press must flush the pending release
        # first, keeping the pairs in order.
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 1), fwd)
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 0), fwd)
        manager._expire_pending_mouse_chord(force=True)
        manager._expire_click_releases(force=True)

        assert [value for _, value, _ in fwd.events] == [1, 0, 1, 0]
        assert manager._pending_click_releases == []
    finally:
        manager.cleanup()


def test_linux_clicks_outside_window_do_not_chord():
    """Once the first window elapses, a later second button is not a chord."""
    manager = _chord_manager()
    fwd = FakeForwarder()
    try:
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 1), fwd)
        manager._expire_pending_mouse_chord(force=True)  # left press leaks through
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 0), fwd)
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_RIGHT, 1), fwd)
        manager._expire_pending_mouse_chord(force=True)  # right press leaks through
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_RIGHT, 0), fwd)

        assert manager.virtual_keyboard.emit.call_count == 0
        codes = [event[0][1] for event in fwd.events]
        assert codes == [
            manager.BTN_LEFT,
            manager.BTN_LEFT,
            manager.BTN_RIGHT,
            manager.BTN_RIGHT,
        ]
    finally:
        manager.cleanup()


def test_linux_grabbed_middle_hold_records_and_is_eaten():
    """A middle press held past the tap window becomes a recording (no paste)."""
    cb_start = MagicMock()
    cb_stop = MagicMock()
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(cb_start, cb_stop)
    manager.set_middle_click_enabled(True)
    manager.virtual_keyboard = MagicMock()
    manager.uinput = MagicMock()
    manager.uinput.KEY_ENTER = ("KEY_ENTER", 28)
    fwd = FakeForwarder()
    try:
        manager._handle_grabbed_event(None, fwd, FakeEvdevEvent(274, 1))
        assert fwd.events == []  # buffered during the tap window
        assert manager._pending_middle_events == [1]  # press held for the decision

        # Tap window elapses while still held -> promote to push-to-talk.
        manager._expire_pending_middle_click(force=True)
        assert fwd.events == []
        assert manager.middle_click_active is True
        assert manager.hotkey_active is True
        assert cb_start.call_count == 1

        # Release is swallowed and stops the recording.
        manager._handle_grabbed_event(None, fwd, FakeEvdevEvent(274, 0))
        assert fwd.events == []
        assert manager.middle_click_active is False
        assert cb_stop.call_count == 1
        assert manager.virtual_keyboard.emit.call_count == 0
    finally:
        manager.cleanup()


def test_linux_grabbed_middle_quick_tap_passes_through():
    """Press+release inside the tap window replays as a normal middle click."""
    cb_start = MagicMock()
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(cb_start, MagicMock())
    manager.set_middle_click_enabled(True)
    manager.virtual_keyboard = MagicMock()
    manager.uinput = MagicMock()
    fwd = FakeForwarder()
    try:
        manager._handle_grabbed_event(None, fwd, FakeEvdevEvent(274, 1))
        manager._handle_grabbed_event(None, fwd, FakeEvdevEvent(274, 0))
        assert fwd.events == [
            ((manager.EV_KEY, 274), 1, True),
            ((manager.EV_KEY, 274), 0, True),
        ]
        assert cb_start.call_count == 0
        assert manager.middle_click_active is False
    finally:
        manager.cleanup()


def test_linux_grabbed_middle_click_forwarded_when_disabled():
    """If mouse mode is off, a grabbed middle click is still replayed normally."""
    manager = _chord_manager()
    fwd = FakeForwarder()
    try:
        manager.middle_click_enabled = False
        manager._handle_grabbed_event(None, fwd, FakeEvdevEvent(274, 1))
        manager._handle_grabbed_event(None, fwd, FakeEvdevEvent(274, 0))
        assert ((manager.EV_KEY, 274), 1, False) in fwd.events
        assert ((manager.EV_KEY, 274), 0, False) in fwd.events
    finally:
        manager.cleanup()


def test_linux_grabbed_motion_and_sync_are_forwarded():
    """Movement/scroll frames are replayed so the cursor keeps working."""
    manager = _chord_manager()
    fwd = FakeForwarder()
    try:
        manager._forward_event(fwd, FakeEvdevEvent(0, 5, ev_type=manager.EV_REL))
        manager._forward_event(fwd, FakeEvdevEvent(0, 0, ev_type=manager.EV_SYN))
        assert fwd.events == [((manager.EV_REL, 0), 5, False)]
        assert fwd.syns == 1
    finally:
        manager.cleanup()


def test_t2_middle_click_config_sync(tmp_path, monkeypatch):
    """Test t2 config loading/saving and env override for middle_click_enabled."""
    import t2
    yaml_config = tmp_path / "config.yaml"
    import yaml
    yaml_config.write_text(yaml.dump({"middle_click_enabled": True}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: yaml_config)

    t2.load_audio_config()
    assert t2.MIDDLE_CLICK_ENABLED is True

    # Test toggle setter
    t2.set_middle_click_enabled(False)
    assert t2.MIDDLE_CLICK_ENABLED is False
    t2.save_audio_config()

    saved_data = yaml.safe_load(yaml_config.read_text())
    assert saved_data["middle_click_enabled"] is False

    # Test env override
    monkeypatch.setenv("VT_MIDDLE_CLICK_ENABLED", "1")
    t2.load_audio_config()
    assert t2.MIDDLE_CLICK_ENABLED is True


def test_linux_mouse_grabbing_is_the_default_with_an_opt_out(monkeypatch):
    """Grabbing is what swallows the dictation hold's middle click.

    Without EVIOCGRAB the hold also reaches the focused app, which on Linux means
    a primary-selection paste and, over a link, a new tab. Grabbing routes raw
    relative motion through this process though, so a high-polling-rate pointer
    can stutter while the GIL is contended: ``VT_GRAB_MOUSE=0`` prefers the smooth
    cursor and accepts the leaked click.
    """
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    mouse = FakeDevice("Optical Mouse", [272, 273, 274])
    try:
        monkeypatch.delenv("VT_GRAB_MOUSE", raising=False)
        assert manager._can_grab_mouse(mouse) is True

        for spelled in ("1", "true", "yes"):
            monkeypatch.setenv("VT_GRAB_MOUSE", spelled)
            assert manager._can_grab_mouse(mouse) is True, spelled

        # Truthiness reads every one of these as "yes, grab".
        for spelled in ("0", "false", "no", "off", "FALSE"):
            monkeypatch.setenv("VT_GRAB_MOUSE", spelled)
            assert manager._can_grab_mouse(mouse) is False, spelled

        # A remapper/bridge output is never grabbed - opting out or not - and an
        # absolute pointer is not either, since mirroring one drops its gestures.
        monkeypatch.delenv("VT_GRAB_MOUSE", raising=False)
        assert manager._can_grab_mouse(FakeDevice("kanata virtual mouse", [272])) is False
    finally:
        manager.cleanup()


def test_linux_sync_actually_grabs_a_mouse_by_default(monkeypatch):
    """The predicate is not the contract: this pins the wiring.

    Asserting only ``_can_grab_mouse`` would still pass if nothing consulted it,
    which is how the middle-click suppression could have gone missing unnoticed.
    """
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    if manager.evdev is None:
        pytest.skip("evdev is unavailable, so device identification cannot run")
    manager.set_middle_click_enabled(True)
    mouse = FakeDevice("Optical Mouse", [272, 273, 274])
    manager.devices = [mouse]
    grabbed = []
    monkeypatch.setattr(manager, "_grab_mouse",
                        lambda device: grabbed.append(device) or True)
    try:
        monkeypatch.delenv("VT_GRAB_MOUSE", raising=False)
        manager._sync_mouse_grabs()
        assert grabbed == [mouse], "a monitored mouse must be grabbed by default"

        grabbed.clear()
        monkeypatch.setenv("VT_GRAB_MOUSE", "0")
        manager._sync_mouse_grabs()
        assert grabbed == [], "VT_GRAB_MOUSE=0 must leave the pointer alone"
    finally:
        manager.cleanup()


def test_linux_grab_is_skipped_while_a_button_is_held(monkeypatch):
    """Grabbing mid-press would strand libinput with the press and no release.

    EVIOCGRAB is device-level: from that instant libinput stops receiving this
    device's events, so a button that is already down never sends it a release.
    Buttons are counted seat-wide, so that one device pins the button for every
    pointer and each later click of it is dropped until the device disappears -
    a dead button that no amount of clicking clears.
    """
    manager = ScriptedLinuxHotkeyManager(MagicMock(), MagicMock())
    device = FakeDevice("Optical Mouse", [272, 273, 274])
    grabbed = []
    device.active_keys = lambda: {272}  # left button held right now
    device.grab = lambda: grabbed.append(device)
    manager.virtual_keyboard = MagicMock()
    monkeypatch.setattr(manager, "_create_virtual_mouse", lambda d: MagicMock())
    try:
        assert manager._grab_mouse(device) is False
        assert grabbed == [], "a device with a button held must not be grabbed"
        assert device.path not in manager._mouse_grab_failed, (
            "the skip must be retried on the next rescan, not blacklisted"
        )

        device.active_keys = lambda: set()
        assert manager._grab_mouse(device) is True
        assert grabbed == [device], "with nothing held the grab must still happen"
    finally:
        manager.cleanup()


def test_linux_disabling_mouse_mode_drops_monitored_mice():
    """Disabling mouse mode must purge mouse devices from monitoring."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    mouse = FakeDevice("Optical Mouse", [272, 273, 274])
    kb = FakeDevice("AT Keyboard", [30, 31, 32])
    manager.devices = [mouse, kb]
    manager.set_middle_click_enabled(True)
    try:
        manager.set_middle_click_enabled(False)
        assert mouse not in manager.devices
        assert kb in manager.devices
        assert mouse.closed is True
    finally:
        manager.cleanup()


def test_linux_chord_swallow_resets_on_button_up():
    """Chord swallow must reset as soon as buttons are released on the device."""
    manager = _chord_manager()
    fwd = FakeForwarder()
    mouse = FakeDevice("Optical Mouse", [272, 273])
    try:
        manager._chord_swallow = True
        # Delivering release of BTN_LEFT clears chord swallow
        manager._handle_mouse_button_event(FakeEvdevEvent(manager.BTN_LEFT, 0), fwd, device=mouse)
        assert manager._chord_swallow is False
    finally:
        manager.cleanup()


def test_linux_scan_for_devices_caches_ignored_paths(monkeypatch):
    """scan_for_devices must cache non-monitored paths to avoid stalling the loop."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    ignored_dev = FakeDevice("Lid Switch", [0])
    opened_paths = []

    def fake_input_device(path):
        opened_paths.append(path)
        return ignored_dev

    monkeypatch.setattr(manager.evdev, "list_devices", lambda: [ignored_dev.path])
    monkeypatch.setattr("glob.glob", lambda pat: [ignored_dev.path])
    monkeypatch.setattr(manager.evdev, "InputDevice", fake_input_device)

    try:
        manager._ignored_paths.clear()
        manager.scan_for_devices()
        assert ignored_dev.path in manager._ignored_paths
        assert len(opened_paths) == 1

        # Second scan: ignored path must be skipped without re-opening
        manager.scan_for_devices()
        assert len(opened_paths) == 1
    finally:
        manager.cleanup()


def test_linux_toggling_mouse_mode_clears_ignored_paths():
    """Toggling middle click mode must reset _ignored_paths so mice are rescanned."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    try:
        manager._ignored_paths.add("/dev/input/fake_mouse")
        manager.set_middle_click_enabled(True)
        assert len(manager._ignored_paths) == 0

        manager._ignored_paths.add("/dev/input/fake_mouse")
        manager.set_middle_click_enabled(False)
        assert len(manager._ignored_paths) == 0
    finally:
        manager.cleanup()


def test_linux_grab_mouse_busy_device_handled_cleanly(monkeypatch, caplog):
    """A busy pointing device (e.g. held by input-remapper) must skip without WARNING."""
    import errno
    import logging

    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    manager.virtual_keyboard = MagicMock()
    device = FakeDevice("TPPS/2 Elan TrackPoint", [272, 273, 274])
    device.ungrab = lambda: None

    def fail_busy():
        err = OSError("Device or resource busy")
        err.errno = errno.EBUSY
        raise err

    device.grab = fail_busy
    virtual_created = []
    monkeypatch.setattr(manager, "_create_virtual_mouse", lambda d: virtual_created.append(d))

    try:
        with caplog.at_level(logging.DEBUG):
            res = manager._grab_mouse(device)
        assert res is False
        assert device.path in manager._mouse_grab_failed
        assert len(virtual_created) == 0, "must not create a virtual clone for a busy device"

        # Verify no WARNING was logged, only INFO
        warnings = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
        assert len(warnings) == 0, f"Expected no warnings, got: {warnings}"
        infos = [rec for rec in caplog.records if "busy" in rec.message]
        assert len(infos) == 1
    finally:
        manager.cleanup()


def test_linux_reset_clears_failed_grabs_and_syncs():
    """manager.reset() must clear failed grabs and cached paths to retry devices."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    try:
        manager._mouse_grab_failed.add("/dev/input/failed_mouse")
        manager._ignored_paths.add("/dev/input/ignored_dev")
        manager._grab_sync_pending = False

        manager.reset()

        assert len(manager._mouse_grab_failed) == 0
        assert len(manager._ignored_paths) == 0
        assert manager._grab_sync_pending is True
    finally:
        manager.cleanup()


def test_linux_set_middle_click_enabled_clears_failed_grabs():
    """Enabling mouse mode must clear _mouse_grab_failed to retry grabbing."""
    LinuxHotkeyManager = ScriptedLinuxHotkeyManager
    manager = LinuxHotkeyManager(MagicMock(), MagicMock())
    try:
        manager._mouse_grab_failed.add("/dev/input/failed_mouse")
        manager.set_middle_click_enabled(True)
        assert len(manager._mouse_grab_failed) == 0
    finally:
        manager.cleanup()


def test_reset_global_hotkeys_calls_manager_reset():
    """hotkeys.reset_global_hotkeys must call reset() on the registered manager."""
    from voice_transcriber import hotkeys

    mock_mgr = MagicMock()
    hotkeys.register_manager(mock_mgr)
    try:
        hotkeys.reset_global_hotkeys()
        assert mock_mgr.reset.called
    finally:
        hotkeys.release_manager(mock_mgr)











@pytest.fixture
def stationary_mouse(monkeypatch):
    """Real grabbed-event routing, deterministic clock, no OS input injection."""
    manager = ScriptedLinuxHotkeyManager(MagicMock(), MagicMock())
    state = {"recording": False}
    manager.recording_getter = lambda: state["recording"]
    manager.callback_start.side_effect = lambda: state.update(recording=True)
    manager.callback_stop.side_effect = lambda **kw: state.update(recording=False)
    manager.set_middle_click_latch(True)
    manager.set_middle_click_enabled(True)
    forwarder = MagicMock()
    clock = [0.0]
    monkeypatch.setattr(hal.load_backend("linux", "hotkeys").time, "monotonic", lambda: clock[0])

    def send(code, value, ev_type=1):
        event = FakeEvdevEvent(code, value, ev_type)
        if ev_type == 1:
            manager._apply(event)
        manager._handle_grabbed_event(manager.scripted_device, forwarder, event)

    yield manager, forwarder, state, clock, send
    manager.cleanup()


@pytest.mark.parametrize("duration, starts", [(0.050, False), (0.075, False),
                                              (0.099, False), (0.100, True), (0.500, True)])
def test_stationary_hold_decides_only_on_release(stationary_mouse, duration, starts):
    manager, forwarder, state, clock, send = stationary_mouse
    send(274, 1)
    clock[0] = duration
    manager._expire_pending_middle_click()
    manager.callback_start.assert_not_called()
    send(274, 0)
    assert state["recording"] is starts
    assert manager.callback_start.call_count == int(starts)
    if starts:
        forwarder.emit.assert_not_called()
    else:
        manager._expire_click_releases(force=True)
        assert forwarder.emit.call_args_list == [
            call((1, 274), 1, syn=True), call((1, 274), 0, syn=True)]


@pytest.mark.parametrize("motion_at", [0.030, 0.100, 0.250, 0.750])
def test_motion_even_after_timeout_keeps_trackpoint_scroll(stationary_mouse, motion_at):
    manager, forwarder, state, clock, send = stationary_mouse
    send(274, 1)
    clock[0] = motion_at
    send(1, 4, ev_type=2)  # REL_Y, including motion well after the hold threshold.
    clock[0] += 0.1
    send(274, 0)
    assert forwarder.emit.call_args_list == [
        call((1, 274), 1, syn=True), call((2, 1), 4, syn=False),
        call((1, 274), 0, syn=True)]
    manager.callback_start.assert_not_called()
    manager.callback_stop.assert_not_called()
    assert not state["recording"]


def test_quick_click_stops_latched_recording_without_middle_paste(stationary_mouse):
    manager, forwarder, state, clock, send = stationary_mouse
    send(274, 1)
    clock[0] = .12
    send(274, 0)
    assert state["recording"]
    send(274, 1)
    clock[0] += .02
    send(274, 0)
    assert not state["recording"]
    manager.callback_start.assert_called_once_with()
    manager.callback_stop.assert_called_once_with(copy_to_clipboard=False)
    forwarder.emit.assert_not_called()


def test_scrolling_while_recording_does_not_stop_it(stationary_mouse):
    manager, forwarder, state, clock, send = stationary_mouse
    state["recording"] = True  # Started by the UI/control API, not a mouse flag.
    send(274, 1)
    clock[0] = .2
    send(8, 1, ev_type=2)  # Wheel events cancel the gesture too.
    send(274, 0)
    assert state["recording"]
    manager.callback_stop.assert_not_called()


def test_engine_state_not_a_stale_mouse_latch_controls_next_tap(stationary_mouse):
    manager, forwarder, state, clock, send = stationary_mouse
    send(274, 1)
    clock[0] = .15
    send(274, 0)
    state["recording"] = False  # Stopped through a different input path.
    send(274, 1)
    clock[0] += .02
    send(274, 0)
    manager.callback_start.assert_called_once_with()
    manager.callback_stop.assert_not_called()
    manager._expire_click_releases(force=True)
    assert forwarder.emit.call_count == 2


def test_ungrabbed_pointer_cannot_activate_stationary_mode(stationary_mouse):
    manager, _, _, clock, _ = stationary_mouse
    manager.handle_key_event(FakeEvdevEvent(274, 1))
    clock[0] = 1
    manager.handle_key_event(FakeEvdevEvent(274, 0))
    assert manager._middle_click_timer is None
    manager.callback_start.assert_not_called()


def test_stationary_clone_preserves_pointing_stick_properties(stationary_mouse, monkeypatch):
    from types import SimpleNamespace
    manager, _, _, _, _ = stationary_mouse
    device = SimpleNamespace(
        capabilities=lambda: {1: [272, 273, 274], 2: [0, 1]},
        input_props=lambda: [0, 5],
        info=SimpleNamespace(vendor=2, product=10, version=99, bustype=17))
    create = MagicMock()
    monkeypatch.setattr(manager.evdev, "UInput", create)
    clone = manager._create_virtual_mouse(device)
    create.assert_called_once_with(
        {1: [272, 273, 274], 2: [0, 1]}, name="vt-mouse", vendor=2,
        product=10, version=99, bustype=17, input_props=[0, 5])
    clone.emit((2, 0), 3, syn=False)
    create.return_value.write.assert_called_once_with(2, 0, 3)
    create.return_value.syn.assert_not_called()


def test_forwarded_trackpoint_can_be_grabbed_but_other_remappers_cannot(
        stationary_mouse, monkeypatch):
    manager, _, _, _, _ = stationary_mouse
    monkeypatch.delenv("VT_GRAB_MOUSE", raising=False)
    trackpoint = FakeDevice("input-remapper TrackPoint forwarded", [272, 273, 274])
    trackpoint.input_props = lambda: [0, 5]
    assert manager._can_grab_mouse(trackpoint)
    trackpoint.input_props = lambda: []
    assert not manager._can_grab_mouse(trackpoint)
    monkeypatch.setenv("VT_GRAB_MOUSE", "0")
    trackpoint.input_props = lambda: [0, 5]
    assert not manager._can_grab_mouse(trackpoint)


def test_stationary_hold_uses_event_timestamps_when_reader_is_delayed(stationary_mouse):
    manager, _, state, _, _ = stationary_mouse
    press = FakeEvdevEvent(274, 1)
    press.timestamp = lambda: 1000.0
    release = FakeEvdevEvent(274, 0)
    release.timestamp = lambda: 1000.125
    # Both events reach the reader in the same tick, but the physical hold was
    # 125 ms. Processing time must not misclassify it as a tap.
    manager._handle_grabbed_event(manager.scripted_device, MagicMock(), press)
    manager._handle_grabbed_event(manager.scripted_device, MagicMock(), release)
    assert state["recording"]


def test_zero_motion_does_not_cancel_but_another_button_does(stationary_mouse):
    manager, _, state, clock, send = stationary_mouse
    send(274, 1)
    send(0, 0, ev_type=2)
    clock[0] = .2
    send(274, 0)
    assert state["recording"]
    send(274, 1)
    send(272, 1)
    send(272, 0)
    send(274, 0)
    assert state["recording"]
    manager.callback_stop.assert_not_called()


def test_switching_mode_cancels_old_hold_timer(stationary_mouse):
    manager, _, _, _, _ = stationary_mouse
    manager.set_middle_click_latch(False)
    timer = MagicMock()
    manager._middle_click_timer = timer
    assert manager.set_middle_click_latch(True)
    timer.cancel.assert_called_once_with()
    assert manager._middle_click_timer is None


def test_stationary_grab_rechecks_buttons_after_clone_enumeration(stationary_mouse, monkeypatch):
    manager, _, _, _, _ = stationary_mouse
    if manager.virtual_keyboard is None:
        manager.virtual_keyboard = MagicMock()
    pointer = FakeDevice("relative pointer", [272, 273, 274])
    pointer.active_keys = MagicMock(side_effect=[[], [274]])
    pointer.grab = MagicMock()
    pointer.ungrab = MagicMock()
    virtual = MagicMock()
    monkeypatch.setattr(manager, "_create_virtual_mouse", lambda device: virtual)
    monkeypatch.setattr(hal.load_backend("linux", "hotkeys").time, "sleep", lambda delay: None)
    assert not manager._grab_mouse(pointer)
    pointer.grab.assert_called_once_with()  # Probe only; no final grab while held.
    virtual.destroy.assert_called_once_with()
    assert pointer.path not in manager._mouse_grab_failed  # Retry is allowed.


def test_stationary_mode_leaves_two_button_touchpad_mouse_interface_alone(stationary_mouse, monkeypatch):
    manager, _, _, _, _ = stationary_mouse
    monkeypatch.delenv("VT_GRAB_MOUSE", raising=False)
    assert not manager._can_grab_mouse(FakeDevice("touchpad auxiliary mouse", [272, 273]))
