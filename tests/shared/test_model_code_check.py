"""Model code that was changed must not be imported."""

import pytest

import transcribe_cohere
from voice_transcriber import model_download


@pytest.mark.parametrize("name", ["modeling_cohere_asr.py", "config.json", "extra.py"])
def test_changed_or_added_code_is_refused(tmp_path, monkeypatch, name):
    monkeypatch.delenv("VT_ALLOW_UNVERIFIED_MODEL", raising=False)
    (tmp_path / name).write_text("import os")
    assert model_download.untrusted_code_files(str(tmp_path)) == [name]
    with pytest.raises(RuntimeError, match="would run as code"):
        transcribe_cohere._refuse_changed_code(str(tmp_path))
    monkeypatch.setenv("VT_ALLOW_UNVERIFIED_MODEL", "1")
    transcribe_cohere._refuse_changed_code(str(tmp_path))


def test_data_files_are_not_hashed(tmp_path):
    (tmp_path / "model.safetensors").write_text("weights")
    assert model_download.untrusted_code_files(str(tmp_path)) == []
