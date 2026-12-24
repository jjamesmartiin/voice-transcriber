"""The history replay must ignore dictations that are not the test sentences."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "eval" / "devvocab" / "replay_history.py"


def _load():
    spec = importlib.util.spec_from_file_location("replay_history", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_attempts_at_a_sentence_are_matched():
    replay = _load()
    sentences = ["Run rsync from the Proxmox host to the NAS over SSH."]

    assert replay.match("run r sync from the Proxmox host. To the NAS over SSH", sentences)
    assert replay.match("can you book a table for Saturday night", sentences) is None
    assert replay.extra_stops(sentences[0], "Run rsync from the host. To the NAS.") == 1
