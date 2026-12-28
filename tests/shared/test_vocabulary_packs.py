"""Field vocabularies switch on and off over the general dictionary."""

import pytest

import post_processor
import t2


@pytest.fixture(autouse=True)
def restore_packs():
    yield
    post_processor.set_vocabulary_packs(("tech",))
    post_processor.load_merged_dictionaries()


def cleaned(packs, text):
    post_processor.set_vocabulary_packs(packs)
    post_processor.load_merged_dictionaries()
    return post_processor.clean_speech_transcription(text, skip_slm=True)


@pytest.mark.parametrize("pack, spoken, expected", [
    ("tech", "Run pseudo apt update.", "Run sudo apt update."),
    ("medical", "Order an ekg today.", "Order an EKG today."),
    ("government", "File the foia request.", "File the FOIA request."),
])
def test_a_pack_applies_only_while_on(pack, spoken, expected):
    assert cleaned((pack,), spoken) == expected
    assert cleaned((), spoken) == spoken


def test_packs_combine():
    assert cleaned(("tech", "medical"), "Put the ekg on github.") == "Put the EKG on GitHub."


def test_setting(monkeypatch):
    assert t2.DEFAULT_SETTINGS["VOCABULARY"] == "tech"
    monkeypatch.setattr(t2, "save_audio_config", lambda: None)
    monkeypatch.setattr(t2, "VOCABULARY", "tech")
    assert t2.toggle_vocabulary_pack("medical") == "tech,medical"
    assert t2.toggle_vocabulary_pack("tech") == "medical"
    assert t2.toggle_vocabulary_pack("medical") == "none"
    assert t2.toggle_vocabulary_pack("government") == "government"
    with pytest.raises(ValueError):
        t2.set_vocabulary("astrology")


@pytest.mark.parametrize("sentence", [
    "Who can aid us with the cat scan of the old stat tab?",
    "Please bid on it, or ask Sam and Pa to sow the state plot.",
    "A doe ran past the ice while we had a snap decision to make.",
    "Show me the c diff and update the ACLs for the TPA.",
    "Erisa and Disa are meeting me at noon.",
    "I am going to rest after the raid, then eat a tart and a clip of toast.",
])
def test_field_packs_leave_ordinary_speech_alone(sentence):
    every = ("tech", "medical", "government")
    assert cleaned(every, sentence) == cleaned(("tech",), sentence)
