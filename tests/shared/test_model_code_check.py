"""Model code that was changed must not be imported.

No torch here: the Windows and macOS CI jobs do not install it.
"""

import dataclasses
import hashlib

import pytest

from voice_transcriber import model_download

CODE = model_download._COHERE_CODE_FILES


@pytest.fixture
def model(tmp_path, monkeypatch):
    """A folder holding every code file, pinned to its stand-in contents."""
    monkeypatch.delenv("VT_ALLOW_UNVERIFIED_MODEL", raising=False)
    for name in CODE:
        (tmp_path / name).write_text("{}")
    spec = model_download.get_spec("cohere")
    stand_in = hashlib.sha256(b"{}").hexdigest()
    fake = dataclasses.replace(spec, digests={n: stand_in for n in CODE})
    monkeypatch.setattr(model_download, "get_spec", lambda name: fake)
    return tmp_path


def refused(folder):
    return model_download.untrusted_code_files(str(folder))


def test_the_published_files_are_accepted(model):
    (model / "model.safetensors").write_text("weights")
    (model / "SOURCE.json").write_text('{"revision": "x"}')
    (model / "_internal").mkdir()
    (model / "_internal" / "app.py").write_text("x")
    assert refused(model) == []


@pytest.mark.parametrize("name", CODE)
def test_a_changed_or_missing_file_is_refused(model, name):
    (model / name).write_text("import os")
    assert refused(model) == [name]
    (model / name).unlink()
    assert refused(model) == [name]


@pytest.mark.parametrize("name", ["extra.py", "extra.PY", "Adapter_Config.json"])
def test_added_code_is_refused(model, name):
    (model / name).write_text("import os")
    assert refused(model) == [name]


@pytest.mark.parametrize("name", ["custom_generate", "Custom_Generate"])
def test_custom_generate_is_refused_in_any_case(model, name):
    (model / name).mkdir()
    assert refused(model) == [f"{name}/"]


@pytest.mark.parametrize("body", [
    '{"auto_map": {"AutoProcessor": "sub/evil.P"}}',
    '{"inner": {"auto\\u005fmap": {}}}',
])
def test_an_added_json_naming_code_is_refused(model, body):
    (model / "video_preprocessor_config.json").write_text(body)
    assert refused(model) == ["video_preprocessor_config.json"]


def test_the_refusal_can_be_overridden(model, monkeypatch):
    (model / "extra.py").write_text("x")
    assert "unknown code could run" in model_download.code_refusal(str(model))
    monkeypatch.setenv("VT_ALLOW_UNVERIFIED_MODEL", "1")
    assert model_download.code_refusal(str(model)) is None
