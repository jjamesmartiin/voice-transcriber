"""Backward-compatible shim for voice_transcriber.setup_window."""
import sys
import voice_transcriber.setup_window as _mod

sys.modules[__name__] = _mod
