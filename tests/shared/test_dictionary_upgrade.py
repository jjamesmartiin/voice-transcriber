"""An installed dictionary nobody edited follows the shipped one."""
from pathlib import Path

import pytest

from voice_transcriber import dictionary

BUNDLED = Path(dictionary.__file__).resolve().parent / "data" / "dictionary.yaml"


@pytest.fixture
def installed(monkeypatch, tmp_path):
    monkeypatch.setattr(dictionary, "find_repo_root", lambda: None)
    monkeypatch.setattr(dictionary.paths, "get_data_dir", lambda: str(tmp_path))
    path = tmp_path / "config" / "dictionary.yaml"
    path.parent.mkdir()
    return path


def test_the_current_dictionary_is_listed():
    assert dictionary._dictionary_digest(BUNDLED) in dictionary.SHIPPED_DICTIONARY_HASHES


def test_an_untouched_old_copy_is_replaced(installed, monkeypatch):
    installed.write_text("old: shipped\n")
    monkeypatch.setattr(dictionary, "SHIPPED_DICTIONARY_HASHES",
                        {dictionary._dictionary_digest(installed)})
    dictionary.get_common_dictionary_path()
    assert installed.read_bytes() == BUNDLED.read_bytes()


def test_an_edited_copy_is_left_alone(installed):
    installed.write_text("my: own words\n")
    dictionary.get_common_dictionary_path()
    assert installed.read_text() == "my: own words\n"
