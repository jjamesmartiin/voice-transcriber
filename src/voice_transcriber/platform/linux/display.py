"""Monitor bounds for the Tk status pill (including Tk under XWayland)."""
import logging
import os
import subprocess

logger = logging.getLogger(__name__)


def refresh_display_auth():
    """Adopt the desktop's current X key if the inherited one has been deleted.

    A terminal multiplexer outlives a logout, so an app started from one of its
    shells holds the old session's XAUTHORITY and can open no window.
    """
    current = os.environ.get("XAUTHORITY")
    if not current or os.path.exists(current):
        return
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"],
                             capture_output=True, text=True, timeout=2).stdout
    except Exception as exc:  # never at the cost of the recording box
        logger.debug("Could not ask for the session environment: %s", exc)
        return
    session = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    fresh = session.get("XAUTHORITY")
    if fresh and os.path.exists(fresh):
        os.environ["XAUTHORITY"] = fresh
        if session.get("DISPLAY"):
            os.environ["DISPLAY"] = session["DISPLAY"]
        logger.info("Display key had gone stale; using the current session's")


def primary_monitor_bounds():
    """Return (x, y, width, height), or None if RandR is unavailable.

    Query in the overlay child, never on the engine's hotkey/UI threads.
    Use the first active monitor when the desktop has not marked a primary.
    """
    display = None
    try:
        from Xlib.display import Display

        display = Display()
        monitors = display.screen().root.xrandr_get_monitors(True).monitors
        bounds = None
        for monitor in monitors:
            width, height = monitor.width_in_pixels, monitor.height_in_pixels
            if width <= 0 or height <= 0:
                continue
            if bounds is None or monitor.primary:
                bounds = (monitor.x, monitor.y, width, height)
            if monitor.primary:
                break
        return bounds
    except Exception as exc:
        # Missing extension/display must not suppress the indicator.
        logger.debug("Monitor discovery unavailable: %s", exc)
        return None
    finally:
        if display is not None:
            try:
                display.close()
            except Exception as exc:
                logger.debug("Display connection cleanup failed: %s", exc)
