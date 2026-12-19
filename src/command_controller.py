"""Backward-compatible shim for voice_transcriber.command_controller."""
import os
import sys

_src_dir = os.path.dirname(os.path.abspath(__file__))
if _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

import voice_transcriber.command_controller as _mod

sys.modules[__name__] = _mod
sys.modules["command_controller"] = _mod
sys.modules["voice_transcriber.command_controller"] = _mod

if __name__ == "__main__":
    sys.exit(_mod.main())
