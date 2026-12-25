#!/usr/bin/env bash
set -euo pipefail
# Nix (NixOS, nix on Linux/macOS) - setup verb.
# The flake provides the interpreter and every dependency, so setup only has to
# acquire the model. --no-deps tells the shared runner to skip venv/pip.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
cd "$REPO"
# Tell tools/vt_dev.py to use the flake interpreter, not a stale .venv.
# Run from the flake, like run.sh does, so both use the same model folder.
export VT_TOOLCHAIN=nix
exec nix run .#setup -- "$@"
