"""The recording bar's voice visualizers."""

import numpy as np
import pytest

import t2
from voice_transcriber import visualizer
from voice_transcriber.notifications import VisualNotification

QUIET = [0.0] * visualizer.HISTORY
LOUD = [1.0] * visualizer.HISTORY


@pytest.mark.parametrize("style", visualizer.STYLES)
def test_each_style_grows_with_the_voice_and_stays_in_the_bar(style):
    def height(levels):
        ys = [y for _, coords, _ in visualizer.shapes(style, levels, 3, 434, 54)
              for y in coords[1::2]]
        assert 0 <= min(ys) and max(ys) <= 54
        return max(ys) - min(ys)

    assert height(LOUD) > 3 * height(QUIET)


def test_level_is_bounded():
    assert visualizer.level_from_rms(0) == 0.0
    assert visualizer.level_from_rms(1e-6) == 0.0
    assert visualizer.level_from_rms(1.0) == 1.0
    assert 0 < visualizer.level_from_rms(0.03) < 1
    notification = VisualNotification.__new__(VisualNotification)
    tone = 0.5 * np.sin(np.arange(160, dtype=np.float32) / 3)
    notification.update_level(tone.reshape(-1, 1))
    assert notification._level == 1.0
    # A constant offset is not sound.
    notification.update_level(np.full((160, 1), 0.03, dtype=np.float32))
    assert notification._level == 0.0


def test_setting_defaults_off_cycles_and_rejects_junk(monkeypatch):
    assert t2.DEFAULT_SETTINGS["VISUALIZER"] == "off"
    monkeypatch.setattr(t2, "save_audio_config", lambda: None)
    monkeypatch.setattr(t2, "VISUALIZER", "off")
    assert [t2.cycle_visualizer() for _ in range(4)] == ["wave", "bars", "pulse", "off"]
    with pytest.raises(ValueError):
        t2.set_visualizer("sparkles")
