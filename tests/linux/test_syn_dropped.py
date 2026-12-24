"""K2: a release lost to an evdev buffer overflow must not stick a button."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def test_a_release_lost_in_a_dropped_buffer_is_delivered():
    pytest.importorskip("evdev")
    from voice_transcriber.platform.linux import hotkeys

    manager = hotkeys.LinuxHotkeyManager(MagicMock(), MagicMock())
    button = manager.MOUSE_BUTTON_KEYS[0]
    device = SimpleNamespace(path="/dev/input/event9", active_keys=lambda: [])
    forwarder = MagicMock()
    manager._record_key_state(device, button, 1)

    def feed(kind, code, value=0):
        manager._handle_grabbed_event(
            device, forwarder, SimpleNamespace(type=kind, code=code, value=value))

    feed(manager.EV_SYN, hotkeys.SYN_DROPPED)
    feed(manager.EV_KEY, button, 1)          # incomplete: must be ignored
    feed(manager.EV_SYN, hotkeys.SYN_REPORT)

    emitted = [c.args[:2] for c in forwarder.emit.call_args_list]
    assert ((manager.EV_KEY, button), 0) in emitted
    assert ((manager.EV_KEY, button), 1) not in emitted
