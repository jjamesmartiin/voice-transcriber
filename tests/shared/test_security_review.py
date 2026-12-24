"""Regressions for the pre-publication security review."""
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "voice_transcriber"


def test_parakeet_never_loads_models_from_the_working_directory(tmp_path, monkeypatch):
    from voice_transcriber import transcribe_parakeet as parakeet

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VT_PARAKEET_MODELS", raising=False)
    planted = str(tmp_path / "models" / "parakeet")
    assert planted not in parakeet._search_bases()


def test_transcripts_are_not_logged_at_info():
    for host in ("macos", "windows"):
        source = (SRC / "platform" / host / "notifications.py").read_text(encoding="utf-8")
        assert 'logger.info(f"Transcription' not in source, host
