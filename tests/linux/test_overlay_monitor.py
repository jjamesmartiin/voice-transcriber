"""Exercise monitor selection and the actual spawned overlay's geometry."""
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from voice_transcriber import hal


@pytest.mark.parametrize("primary, expected", [(1, (1920, 0, 2560, 1440)),
                                               (None, (0, 0, 1920, 1080))])
def test_monitor_selection_and_native_resource_cleanup(monkeypatch, primary, expected):
    backend = hal.load_backend("linux", "display")
    from Xlib import display as xdisplay
    monitors = []
    for i, bounds in enumerate([(0, 0, 1920, 1080), (1920, 0, 2560, 1440)]):
        x, y, width, height = bounds
        monitors.append(SimpleNamespace(x=x, y=y, width_in_pixels=width,
                                       height_in_pixels=height, primary=i == primary))
    display = Mock()
    display.screen.return_value.root.xrandr_get_monitors.return_value.monitors = monitors
    monkeypatch.setattr(xdisplay, "Display", lambda: display)
    assert backend.primary_monitor_bounds() == expected
    display.close.assert_called_once_with()


def test_missing_randr_falls_back(monkeypatch):
    backend = hal.load_backend("linux", "display")
    from Xlib import display as xdisplay
    monkeypatch.setattr(xdisplay, "Display", Mock(side_effect=OSError("unavailable")))
    assert backend.primary_monitor_bounds() is None


def test_failed_monitor_query_closes_connection(monkeypatch):
    backend = hal.load_backend("linux", "display")
    from Xlib import display as xdisplay
    display = Mock()
    display.screen.return_value.root.xrandr_get_monitors.side_effect = AttributeError("RandR")
    monkeypatch.setattr(xdisplay, "Display", lambda: display)
    assert backend.primary_monitor_bounds() is None
    display.close.assert_called_once_with()


@pytest.mark.parametrize("bounds, expected", [
    ((0, 0, 1920, 1080), "440x60+740+170"),
    ((1920, 0, 2560, 1440), "440x60+2980+230"),
    ((0, 1080, 1920, 1080), "440x60+740+1250"),
    ((-1920, 0, 1920, 1080), "440x60-5220+170"),
    ((0, -1080, 1920, 1080), "440x60+740-2290"),
    (None, "440x60+2020+230"),
])
def test_spawned_overlay_geometry(monkeypatch, bounds, expected):
    import notifications

    # Execute the real child script with a fake Tk display; no window/config writes.
    root = Mock()
    root.winfo_screenwidth.return_value = 4480
    root.winfo_screenheight.return_value = 1440
    monkeypatch.setitem(sys.modules, "tkinter", SimpleNamespace(
        Tk=lambda: root, Frame=Mock(), Label=Mock()))
    monkeypatch.setattr(hal, "get_overlay_monitor_bounds", lambda: bounds)
    scripts = []
    monkeypatch.setattr(notifications.subprocess, "Popen",
                        lambda args, **kw: scripts.append(args[2]) or Mock())
    notifier = notifications.VisualNotification.__new__(notifications.VisualNotification)
    notifier.app_name = "Test"
    notifier.overlay_processes = []
    import threading
    notifier._overlay_lock = threading.Lock()
    notifier._create_tkinter_overlay("Recording", "#ff4444", False)
    exec(compile(scripts[0], "<overlay>", "exec"), {"__name__": "__main__"})
    root.geometry.assert_called_once_with(expected)
