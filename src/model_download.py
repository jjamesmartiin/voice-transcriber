"""Backward-compatible shim for voice_transcriber.model_download."""
import sys

if __name__ == "__main__":
    # Run as a script (setup does this): the command line must actually run.
    import runpy

    runpy.run_module("voice_transcriber.model_download", run_name="__main__")
else:
    import voice_transcriber.model_download as _mod

    sys.modules[__name__] = _mod
