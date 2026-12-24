"""The suite must never create or open real input devices."""
import glob
from unittest.mock import MagicMock

import pytest


def test_virtual_devices_are_faked():
    uinput = pytest.importorskip("uinput")
    evdev = pytest.importorskip("evdev")

    assert isinstance(uinput.Device, MagicMock)
    assert isinstance(evdev.UInput, MagicMock)
    assert evdev.list_devices() == []
    assert glob.glob("/dev/input/event*") == []
