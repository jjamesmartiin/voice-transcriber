"""Setup asks the script whether the model is there; it must really look."""

import os
import subprocess
import sys

SRC = os.path.join(os.path.dirname(__file__), "..", "..", "src")


def test_verify_only_fails_on_an_empty_folder(tmp_path):
    result = subprocess.run(
        [sys.executable, os.path.join(SRC, "model_download.py"),
         "--verify-only", "--dest", str(tmp_path)],
        capture_output=True, timeout=60)
    assert result.returncode != 0
