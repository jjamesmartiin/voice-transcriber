"""The shipped dictionary must not change words or numbers the speaker meant."""

from pathlib import Path

import pytest

from voice_transcriber import post_processor

SHIPPED = Path(__file__).resolve().parents[2] / "config" / "dictionary.yaml"


@pytest.fixture(autouse=True)
def shipped_dictionary_only():
    post_processor.reset_custom_dictionary()
    post_processor.load_custom_dictionary_from_file(SHIPPED)
    yield
    post_processor.reset_custom_dictionary()
    post_processor._CUSTOM_DICT_INITIALIZED = False


def clean(text):
    return post_processor.clean_speech_transcription(text, skip_slm=True)


@pytest.mark.parametrize("sentence", [
    # Each of these was rewritten by an entry or rule that has since changed.
    "Watch my SQL query.",
    "I wrote a C pipeline.",
    "Put the handler in the IRAM section.",
    "Watch what happens when I ram into it.",
    "Check the server's ram usage.",
    "I'd ram it through.",
    "He poured a wee dram.",
    "It cost 130.90 at the shop.",
    "Ping 10.130.8.1 again.",
    "The value is 3735928559 today.",
    "I need to get hub caps.",
    "Let's go out and get tea.",
    "Let's get home and get tea.",
    "It was the final push to get home.",
    "How pure a scent.",
    "Please track nick's packages.",
    # Paths, URLs, filenames, flags and hyphenated commands keep their casing.
    "Open https://github.com/example today.",
    "Look in /etc/docker today.",
    "Browse to github.com today.",
    "Edit settings.yaml today.",
    "Pass the --url flag today.",
    "Run ssh-keygen again.",
    "Run docker-compose again.",
    # Ordinary sentences near the new terms.
    "I am going to rest after the raid.",
    "The engine x rays came back.",
    "Put a wire guard over the tail scale.",
    "Read their bios before the meeting.",
    "We had an elastic search party.",
    "Design versus code is a false choice.",
    "Cube the potatoes and roast them.",
    "Mac and cheese is on the menu.",
])
def test_ordinary_text_is_unchanged(sentence):
    assert clean(sentence) == sentence


@pytest.mark.parametrize("spoken,wanted", [
    ("set it to 0x deadbeef now", "set it to 0xDEADBEEF now."),
    ("write 0xdeadbeef there", "write 0xDEADBEEF there."),
    ("restart it with cube ctl", "restart it with kubectl."),
    ("the api returns json over http", "the API returns JSON over HTTP."),
    ("we moved from mongo db to sqlite", "we moved from MongoDB to SQLite."),
    ("put wireguard on the pf sense box", "put WireGuard on the pfSense box."),
    ("the ci cd job uses oauth", "the CI/CD job uses OAuth."),
    ("it needs an nvme drive on pcie", "it needs an NVMe drive on PCIe."),
    ("add an ipv6 record and check dnssec", "add an IPv6 record and check DNSSEC."),
    ("we use ssh.", "we use SSH."),
    ("push it to get hub actions", "push it to GitHub actions."),
])
def test_developer_terms_are_corrected(spoken, wanted):
    assert clean(spoken) == wanted


@pytest.mark.parametrize("spoken, written", [
    ("run r sync over the t mux session", "rsync"),
    ("check it with tcp dump", "tcpdump"),
    ("the vm ware host uses i scsi", "VMware"),
    ("open the uni fi controller", "UniFi"),
])
def test_networking_and_sysadmin_terms(spoken, written):
    assert written in clean(spoken)


@pytest.mark.parametrize("sentence", [
    "The nas in the hallway is loud.",
    "Trace the route on the map.",
    "She is in tune with the team.",
])
def test_sysadmin_terms_leave_ordinary_speech_alone(sentence):
    assert clean(sentence) == sentence


@pytest.mark.parametrize("spoken, written", [
    ("check the journal control for errors", "journalctl"),
    ("then restart engine x", "restart nginx"),
    ("look in tilde slash dot cube", "~/.kube"),
    ("edit tilde slash dot ssh slash config", "~/.ssh/config"),
])
def test_misses_from_dictation_comparison(spoken, written):
    assert written in clean(spoken)


def test_engine_x_stays_when_it_is_an_engine():
    assert "engine X" in clean("The engine X prototype failed.")


def test_ci_pipeline_is_restored_only_with_context():
    from micro_batcher import clean_hallucinations

    assert clean_hallucinations("Our C pipeline builds the image.", skip_slm=True) \
        == "Our CI pipeline builds the image."
    assert clean_hallucinations("I wrote a C pipeline.", skip_slm=True) == "I wrote a C pipeline."


@pytest.mark.parametrize("spoken, expected", [
    ("It could use pseudo if it needs it.", "It could use sudo if it needs it."),
    ("Then run pseudo apt update.", "Then run sudo apt update."),
    ("It asked for my pseudo password.", "It asked for my sudo password."),
])
def test_a_lone_pseudo_is_sudo(spoken, expected):
    assert clean(spoken) == expected


@pytest.mark.parametrize("sentence", [
    "Write it in pseudocode first.",
    "Write some pseudo code first.",
    "Pseudo code is fine here.",
    "It uses a pseudo-random seed.",
    "Style the pseudo element.",
    "Allocate a pseudo terminal.",
])
def test_real_pseudo_compounds_are_kept(sentence):
    assert clean(sentence) == sentence
