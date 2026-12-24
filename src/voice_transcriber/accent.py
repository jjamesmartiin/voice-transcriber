"""What "auto" means, and the theme vocabulary behind it.

Three front ends draw in the same colour (the Rich TUI, the ratatui binary and
this package's settings modals), so the list of themes and the resolution of
``auto`` live here instead of being re-derived per front end -- the same reason
:mod:`keybinds` owns the chord vocabulary for every hotkey backend.

``auto`` resolves through this chain, first hit wins:

1. ``VT_UI_THEME`` -- the documented per-session override (concrete names only)
2. ``ACCENT_COLOR`` -- an accent set by a terminal profile or a wrapper
3. the desktop's own accent (see :func:`detect_desktop_accent`)
4. ``TERM_PROGRAM`` -- the terminal heuristic that predates the probe
5. ``green``

The ratatui binary cannot run the desktop probe, so the engine resolves the
chain once and hands the result to it as ``ACCENT_COLOR`` -- step 2 of the
binary's own identical chain (see ``RatatuiTui._child_env``).
"""
from __future__ import annotations

import os
import subprocess
from functools import lru_cache

#: Every theme a front end can render. ``auto`` is the only non-colour, and it is
#: never configured as a theme name: it is resolved by :func:`resolve`.
COLOR_PALETTES = ["auto", "green", "cyan", "blue", "magenta", "yellow", "red", "white"]

#: GNOME 47's accent palette, as ``gsettings`` reports it, mapped onto the
#: nearest colour above. Orange/purple/pink have no exact entry, so they take the
#: neighbour that reads the same way (amber, violet, magenta).
ACCENT_TO_THEME = {
    "blue": "blue",
    "teal": "cyan",
    "green": "green",
    "yellow": "yellow",
    "orange": "yellow",
    "red": "red",
    "pink": "magenta",
    "purple": "magenta",
    "slate": "white",
}

#: RGB anchors for the colours above, used to map KDE's arbitrary RGB accent
#: onto the nearest paintable terminal colour. The anchors are GNOME's nine
#: palette colours, so a desktop name and an RGB value for the same accent land
#: on the same theme. Duplicate targets (orange/yellow, pink/purple) keep the
#: same neighbour the name map uses.
_THEME_RGB_ANCHORS = (
    ((0x35, 0x84, 0xE4), "blue"),
    ((0x21, 0x90, 0xA4), "cyan"),
    ((0x26, 0xA2, 0x69), "green"),
    ((0xE5, 0xA5, 0x0A), "yellow"),
    ((0xE6, 0x61, 0x00), "yellow"),
    ((0xE0, 0x1B, 0x24), "red"),
    ((0xD5, 0x61, 0x99), "magenta"),
    ((0x91, 0x41, 0xAC), "magenta"),
    ((0x6A, 0x7A, 0x8C), "white"),
)


def parse_rgb(value: str) -> tuple[int, int, int] | None:
    """Parse KDE's ``r,g,b`` (optional alpha) or ``#rrggbb`` colour syntax."""
    raw = (value or "").strip().strip('"').strip("'")
    if not raw:
        return None
    if raw.startswith("#"):
        digits = raw[1:]
        if len(digits) not in (6, 8):
            return None
        try:
            return tuple(int(digits[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            return None
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) not in (3, 4):
        return None
    try:
        channels = [int(part) for part in parts[:3]]
    except ValueError:
        return None
    if not all(0 <= channel <= 255 for channel in channels):
        return None
    if len(parts) == 4:
        try:
            if int(parts[3]) <= 0:
                return None  # fully transparent
        except ValueError:
            return None
    return tuple(channels)


def nearest_theme(rgb: tuple[int, int, int]) -> str:
    """Map an RGB accent onto the nearest terminal palette colour."""
    r, g, b = rgb
    return min(
        _THEME_RGB_ANCHORS,
        key=lambda anchor: (
            (anchor[0][0] - r) ** 2
            + (anchor[0][1] - g) ** 2
            + (anchor[0][2] - b) ** 2
        ),
    )[1]


def _kdeglobals_path() -> str:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    if not config_home:
        config_home = os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(config_home, "kdeglobals")


def _detect_kde_accent() -> str | None:
    """Read KDE Plasma's ``[General] AccentColor`` from ``kdeglobals``."""
    try:
        with open(_kdeglobals_path(), encoding="utf-8", errors="replace") as handle:
            section = None
            for line in handle:
                stripped = line.strip()
                if not stripped or stripped.startswith(("#", ";")):
                    continue
                if stripped.startswith("[") and stripped.endswith("]"):
                    section = stripped[1:-1].strip()
                    continue
                if section != "General" or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                if key.strip() == "AccentColor":
                    rgb = parse_rgb(value)
                    return nearest_theme(rgb) if rgb else None
    except OSError:
        return None
    return None


def _detect_gnome_accent() -> str | None:
    """Read GNOME 47+'s accent name via ``gsettings``."""
    try:
        proc = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "accent-color"],
            capture_output=True, text=True, timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    # ``gsettings`` prints GVariant text: a quoted string, e.g. 'red'.
    return ACCENT_TO_THEME.get(proc.stdout.strip().strip("'").lower())


@lru_cache(maxsize=1)
def detect_desktop_accent() -> str | None:
    """The desktop's accent colour as a theme name, or ``None``.

    GNOME 47+ is asked through ``gsettings``; KDE Plasma's ``kdeglobals``
    ``AccentColor`` RGB triplet is mapped onto the nearest palette entry. When
    both could answer, the active desktop named by ``XDG_CURRENT_DESKTOP`` is
    tried first. No desktop, an older GNOME, no session bus and Windows/macOS
    end at ``None`` and the caller falls through.

    Cached: the answer cannot change while the app runs, and the call spawns a
    process. The timeout is there because ``gsettings`` talks to a session bus
    that can be wedged.
    """
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    if "KDE" in desktop:
        order = (_detect_kde_accent, _detect_gnome_accent)
    else:
        order = (_detect_gnome_accent, _detect_kde_accent)
    for probe in order:
        result = probe()
        if result:
            return result
    return None


def _explicit(var: str) -> str | None:
    """A concrete theme named by an environment variable, if it names one."""
    value = os.environ.get(var, "").strip().lower()
    if value in COLOR_PALETTES and value != "auto":
        return value
    return None


def resolve(configured: str | None) -> str:
    """The concrete colour to paint with, for a configured theme name."""
    theme = str(configured or "auto").strip().lower()
    if theme in COLOR_PALETTES and theme != "auto":
        return theme

    prog = os.environ.get("TERM_PROGRAM", "").lower()
    terminal = next((t for needle, t in (
        ("vscode", "cyan"), ("kitty", "magenta"),
        ("apple_terminal", "blue"), ("alacritty", "yellow"),
    ) if needle in prog), None)

    return (
        _explicit("VT_UI_THEME")
        or _explicit("ACCENT_COLOR")
        or detect_desktop_accent()
        or terminal
        or "green"
    )
