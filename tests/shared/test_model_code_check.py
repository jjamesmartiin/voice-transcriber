"""Model code that was changed must not be imported.

No torch here: the Windows and macOS CI jobs do not install it.
"""

import pytest

from voice_transcriber import model_download


@pytest.mark.parametrize("name", [
    "modeling_cohere_asr.py", "config.json", "generation_config.json",
    "extra.py", "sub/extra.py",
])
def test_changed_or_added_code_is_refused(tmp_path, monkeypatch, name):
    monkeypatch.delenv("VT_ALLOW_UNVERIFIED_MODEL", raising=False)
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("import os")
    assert model_download.untrusted_code_files(str(tmp_path)) == [name]
    assert "would run as code" in model_download.code_refusal(str(tmp_path))
    monkeypatch.setenv("VT_ALLOW_UNVERIFIED_MODEL", "1")
    assert model_download.code_refusal(str(tmp_path)) is None


def test_custom_generate_folder_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("VT_ALLOW_UNVERIFIED_MODEL", raising=False)
    (tmp_path / "custom_generate").mkdir()
    assert model_download.code_refusal(str(tmp_path))


def test_data_files_are_not_hashed(tmp_path):
    (tmp_path / "model.safetensors").write_text("weights")
    assert model_download.untrusted_code_files(str(tmp_path)) == []
