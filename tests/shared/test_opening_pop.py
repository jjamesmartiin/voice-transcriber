"""A silent recording from a popping, off-centre mic is not somebody saying "you"."""

import numpy as np

from micro_batcher import has_clear_speech

RATE = 16000
OFFSET = 0.031


def _silence(seconds=0.6):
    noise = np.random.default_rng(1).normal(0, 0.002, int(RATE * seconds))
    return (noise + OFFSET).astype(np.float32)


def _speech(samples):
    t = np.arange(samples, dtype=np.float32) / RATE
    return 0.1 * np.sin(2 * np.pi * 220 * t)


def test_an_opening_pop_over_silence_is_not_speech():
    audio = _silence()
    audio[:400] = 1.0
    assert not has_clear_speech(audio)


def test_offset_silence_is_not_speech():
    assert not has_clear_speech(_silence())


def test_a_short_word_after_the_pop_is_still_speech():
    audio = _silence()
    audio[:400] = 1.0
    audio[3200:6400] += _speech(3200)
    assert has_clear_speech(audio)
