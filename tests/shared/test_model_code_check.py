"""Model code that was changed must not be imported.

No torch here: the Windows and macOS CI jobs do not install it.
"""

import pytest

from voice_transcriber import model_download


@pytest.mark.parametrize("name", [
    "modeling_cohere_asr.py", "config.json", "generation_config.json",
    "extra.py", "extra.PY",
])
def test_changed_or_added_code_is_refused(tmp_path, monkeypatch, name):
    monkeypatch.delenv("VT_ALLOW_UNVERIFIED_MODEL", raising=False)
    path = tmp_path / name
    path.write_text("import os")
    assert model_download.untrusted_code_files(str(tmp_path)) == [name]
    assert "would run as code" in model_download.code_refusal(str(tmp_path))
    monkeypatch.setenv("VT_ALLOW_UNVERIFIED_MODEL", "1")
    assert model_download.code_refusal(str(tmp_path)) is None


@pytest.mark.parametrize("name", ["custom_generate", "Custom_Generate"])
def test_custom_generate_is_refused_in_any_case(tmp_path, monkeypatch, name):
    monkeypatch.delenv("VT_ALLOW_UNVERIFIED_MODEL", raising=False)
    (tmp_path / name).mkdir()
    assert model_download.code_refusal(str(tmp_path))


def test_other_subfolders_are_left_alone(tmp_path):
    (tmp_path / "_internal").mkdir()
    (tmp_path / "_internal" / "app.py").write_text("x")
    assert model_download.untrusted_code_files(str(tmp_path)) == []


def test_data_files_are_not_hashed(tmp_path):
    (tmp_path / "model.safetensors").write_text("weights")
    assert model_download.untrusted_code_files(str(tmp_path)) == []
