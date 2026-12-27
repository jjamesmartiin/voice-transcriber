"""Recording-bar visualizers: what to draw for a run of microphone levels.

Pure geometry with no toolkit import, so it is testable without a display.
"""

import math

STYLES = ("wave", "bars", "pulse")
HISTORY = 48  # levels kept: about 1.6 s at 30 per second


def level_from_rms(rms):
    """0..1 over -50 to -24 dBFS, the range ordinary dictation moves through.

    ``rms`` must exclude any DC offset, or a biased mic never reads as quiet.
    """
    if rms <= 0:
        return 0.0
    return min(1.0, max(0.0, (20 * math.log10(rms) + 50) / 26))


def shapes(style, levels, tick, width, height):
    """(kind, coordinates, colour) tuples to paint behind the label.

    ``levels`` is oldest first, each 0..1. ``kind`` is "polygon" or "rectangle".
    """
    mid, now = height / 2, levels[-1]
    reach = mid - 3
    if style == "wave":
        # A mirrored waveform scrolling right to left.
        step = width / (len(levels) - 1)
        top = [(i * step, mid - 1 - v * reach) for i, v in enumerate(levels)]
        bottom = [(x, height - y) for x, y in reversed(top)]
        return [("polygon", [c for point in top + bottom for c in point], "#c92a2a")]
    if style == "bars":
        # An equaliser: separate columns, tallest in the middle, each wobbling.
        count, out = 33, []
        slot = width / count
        for i in range(count):
            shape = 1 - abs(i - count // 2) / (count / 2 + 1)
            wobble = 0.65 + 0.35 * math.sin(tick * 0.45 + i * 1.9)
            half = 2 + now * reach * shape * wobble
            out.append(("rectangle", [i * slot + 2, mid - half, (i + 1) * slot - 2, mid + half],
                        "#b02525"))
        return out
    # "pulse": one horizontal beam that swells out from the centre with a glow.
    # Rises at once and falls a little slower, so single syllables show.
    smooth = max(now, 0.6 * levels[-2])
    out = []
    for scale, thick, colour in ((1.0, 1.0, "#f25555"), (0.8, 0.68, "#d63a3a"),
                                 (0.6, 0.38, "#a81f1f")):
        half_w = (0.06 + 0.94 * smooth) * scale * (width / 2 - 4)
        half_h = max(2.0, (0.1 + 0.9 * smooth) * thick * reach)
        x0, x1 = width / 2 - half_w, width / 2 + half_w
        y0, y1 = mid - half_h, mid + half_h
        cap = min(half_h, half_w)
        out.append(("polygon", [x0, mid, x0 + cap, y0, x1 - cap, y0, x1, mid,
                                x1 - cap, y1, x0 + cap, y1], colour))
    return out
