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


@pytest.mark.parametrize("spoken, expected", [
    ("I am running codecs now.", "I am running Codex now."),
    ("The latest codecs versions.", "The latest Codex versions."),
    ("Use the deep sea harness or codecs.", "Use the deep sea harness or Codex."),
    ("Which video codecs are you using?", "Which video codecs are you using?"),
    ("We are using codecs for audio.", "We are using codecs for audio."),
    ("Install the codecs.", "Install the codecs."),
    ("We are using codecs from the browser.", "We are using codecs from the browser."),
    ("Chrome is using codecs in hardware.", "Chrome is using codecs in hardware."),
    ("We are running codecs like Opus.", "We are running codecs like Opus."),
    ("Check the codecs versions on the TV.", "Check the codecs versions on the TV."),
    ("The codec version is old.", "The codec version is old."),
])
def test_codex_is_only_fixed_beside_agent_wording(spoken, expected):
    assert cleaned(("tech",), spoken) == expected


@pytest.mark.parametrize("spoken, expected", [
    ("Open Cloud Code now.", "Open Claude Code now."),
    ("The latest Cloudcode release.", "The latest Claude Code release."),
    ("Act like clod code.", "Act like Claude Code."),
    ("Ask Cloud Code or codecs.", "Ask Claude Code or Codex."),
    ("Install Google Cloud Code today.", "Install Google Cloud Code today."),
    ("Deploy the code to the cloud.", "Deploy the code to the cloud."),
])
def test_claude_code_is_not_cloud_code(spoken, expected):
    assert cleaned(("tech",), spoken) == expected


@pytest.mark.parametrize("spoken, expected", [
    ("We fixed Sampa server.", "We fixed Samba server."),
    ("Open my Sama client.", "Open my Samba client."),
    ("We flew to Sampa.", "We flew to Sampa."),
])
def test_samba_is_only_fixed_before_a_file_sharing_word(spoken, expected):
    assert cleaned(("tech",), spoken) == expected


@pytest.mark.parametrize("spoken, expected", [
    ("I like that. The next step is testing.", "I like that. The next step is testing."),
    ("Turn it on. The light is off.", "Turn it on. The light is off."),
    ("Do not connect it. It should wait.", "Do not connect it. It should wait."),
    ("We meet in September. September is busy.", "We meet in September. September is busy."),
    ("Put it in the. The folder.", "Put it in the folder."),
    ("Can you open a. New tab.", "Can you open a new tab."),
])
def test_a_real_sentence_end_survives(spoken, expected):
    assert cleaned(("tech",), spoken) == expected


@pytest.mark.parametrize("spoken", ["chat GBT", "Chat GPT", "ChatGBT", "chatgpt"])
def test_chatgpt_is_spelled_one_way(spoken):
    assert cleaned(("tech",), f"Ask {spoken} about it.") == "Ask ChatGPT about it."


def test_a_personal_dictionary_created_while_running_applies(tmp_path, monkeypatch):
    import dictionary
    mine = tmp_path / "dictionary.local.yaml"
    monkeypatch.setattr(dictionary, "get_local_dictionary_path", lambda create=False: mine)
    assert cleaned(("tech",), "Ask jon smyth.") == "Ask jon smyth."
    mine.write_text("dictionary:\n  jon smyth: Jon Smythe\n", encoding="utf-8")
    assert post_processor.clean_speech_transcription("Ask jon smyth.", skip_slm=True) == "Ask Jon Smythe."


@pytest.mark.parametrize("spoken, expected", [
    ("any EDR or any kind of like\x1fAntivirus because", "any EDR or any kind of like antivirus because"),
    ("it seems like it's\x1fShowing me", "it seems like it's showing me"),
    ("we listened to\x1fIn Rainbows", "we listened to In Rainbows"),
    ("we met\x1fSarah there", "we met Sarah there"),
])
def test_a_forced_cut_does_not_leave_a_capital_behind(spoken, expected):
    assert post_processor.clean_speech_transcription(spoken, skip_slm=True).rstrip(".") == expected


@pytest.mark.parametrize("spoken, expected", [
    ("yeah, none of these are.", "Yeah, none of these are."),
    ("go ahead and merge.", "Go ahead and merge."),
    ("git status", "git status"),
    ("iPhone settings.", "iPhone settings."),
    ("and/or both.", "and/or both."),
])
def test_only_ordinary_openers_are_capitalised(spoken, expected):
    assert post_processor.capitalize_opening(spoken) == expected


@pytest.mark.parametrize("spoken", ["T-Mux", "t mux", "tea mux"])
def test_tmux_is_spelled_one_way(spoken):
    assert cleaned(("tech",), f"Open the {spoken} window.") == "Open the tmux window."


@pytest.mark.parametrize("spoken, expected", [
    ("Open the T-Max window.", "Open the tmux window."),
    ("Open the T Max window.", "Open the tmux window."),
    ("Open the T. Murks' window.", "Open the tmux window."),
    ("Open the Timurx window.", "Open the tmux window."),
    ("Say T-Mox one now.", "Say tmux one now."),
    ("T-Max is a great boot.", "T-Max is a great boot."),
    ("Say T-Mooks one now.", "Say tmux one now."),
    ("Say T-Marks one now.", "Say tmux one now."),
    ("Open the T Marks window.", "Open the tmux window."),
    ("At T marks the launch.", "At T marks the launch."),
])
def test_tmux_near_misses(spoken, expected):
    assert cleaned(("tech",), spoken) == expected


@pytest.mark.parametrize("spoken, expected", [
    ("Okay, cool. That's good.", "Okay, cool. That's good."),
    ("Always check. That one was wrong.", "Always check. That one was wrong."),
    ("We need a tool. that does this.", "We need a tool that does this."),
])
def test_that_with_a_capital_starts_a_sentence(spoken, expected):
    assert cleaned(("tech",), spoken) == expected


@pytest.mark.parametrize("spoken, expected", [
    ("Open a new TMX window.", "Open a new tmux window."),
    ("Put it in a new T-Max Wonder.", "Put it in a new tmux window."),
    ("Managing T-Bucks sessions.", "Managing tmux sessions."),
    ("How can I make this T-Mook session persist?", "How can I make this tmux session persist?"),
    ("Export the TMX file.", "Export the TMX file."),
    ("Start a Claude P session.", "Start a claude -p session."),
    ("It is on my Sanbu share.", "It is on my Samba share."),
    ("Renew the lots of Encrypt certificate.", "Renew the Let's Encrypt certificate."),
    ("We run interactive club nights.", "We run interactive club nights."),
])
def test_terms_misheard_in_real_dictation(spoken, expected):
    assert cleaned(("tech",), spoken) == expected
