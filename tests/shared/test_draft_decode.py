"""Decoding with the live text as a draft must not change the transcript."""
import types

import numpy as np
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("transformers")

import transcribe2  # noqa: E402
from voice_transcriber import transcribe_cohere as tc  # noqa: E402

END = 0
SAID = [11, 12, 13, 14, 11, 12, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24]


class FakeModel:
    """Always wants to say SAID, whatever it is fed; counts decoder steps."""

    config = types.SimpleNamespace(max_audio_clip_s=35, overlap_chunk_second=5, min_energy_window_samples=1600)

    def __init__(self):
        self.steps = 0
        self.cached = 0

    def build_prompt(self, language):
        return language

    def encoder(self, features, length):
        return features, length

    def _prepare_segments(self, waves, rates, *_):
        return waves, rates, [(0, None)]

    def __call__(self, input_ids, positions, past_key_values, **_):
        self.steps += 1
        cache = past_key_values.self_attention_cache
        state = torch.zeros(1, 1, input_ids.shape[1], 1)
        start = cache.get_seq_length()
        assert positions[0].tolist() == list(range(start, start + input_ids.shape[1]))
        cache.update(state, state, 0)
        logits = torch.zeros(1, input_ids.shape[1], 64)
        for i, position in enumerate(positions[0].tolist()):
            at = position - 1  # the prompt is two tokens
            logits[0, i, SAID[at] if 0 <= at < len(SAID) else END] = 1
        return types.SimpleNamespace(logits=logits)


class FakeTokenizer:
    eos_token_id = END

    def encode(self, text, add_special_tokens=False):
        return [int(t) for t in text.split()]

    def batch_decode(self, rows, skip_special_tokens=True):
        return [" ".join(map(str, row)) for row in rows]


class FakeProcessor:
    tokenizer = FakeTokenizer()

    def __call__(self, **_):
        return {"input_ids": torch.tensor([[1, 2]]), "input_features": torch.zeros(1, 1, 1),
                "length": torch.tensor([1])}


def decode(draft):
    model = FakeModel()
    text = tc._transcribe_with_draft(model, FakeProcessor(), np.zeros(16000, "float32"), 16000, "en", draft)
    return [int(t) for t in text.split()], model.steps


def test_a_right_draft_gives_the_same_text_in_few_steps():
    text, steps = decode(" ".join(map(str, SAID)))
    assert text == SAID
    assert steps <= 3


@pytest.mark.parametrize("draft", [
    "40 41 42",                                     # nothing in common
    "11 12 15 16 17 40 18 19 20 21 22 23 24 30",    # skips and wrong words
    "11 12 13 14 11 12 13 14 11 12 13 14",          # a loop the model does not say
])
def test_a_wrong_draft_does_not_change_the_text(draft):
    assert decode(draft)[0] == SAID


def test_the_backend_gets_a_draft_only_when_there_is_one(monkeypatch):
    calls = []
    backend = types.SimpleNamespace(transcribe_audio=lambda **kwargs: calls.append(kwargs) or "")
    monkeypatch.setattr(transcribe2, "get_backend", lambda name=None: backend)
    transcribe2.transcribe_audio(audio_data=[], draft="hello")
    transcribe2.transcribe_audio(audio_data=[])
    assert ["draft" in call for call in calls] == [True, False]
