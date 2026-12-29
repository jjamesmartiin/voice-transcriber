#!/usr/bin/env bash
# Run the packaged app in a sandbox that looks like WSL, and dictate a clip.
#
#   nix shell nixpkgs#pulseaudio nixpkgs#bubblewrap nixpkgs#tmux \
#     -c tools/wsl_sim/run.sh "$(nix build . --no-link --print-out-paths)" clip.wav
#
# Fakes: a "microsoft" kernel name, WSLg's audio socket with the clip as the
# microphone, and clip.exe. There are no input devices and no network, and
# nothing touches the real desktop, settings or a running engine.
# It cannot prove that the real WSLg microphone or Windows clipboard work.
set -euo pipefail
VT="$1/bin/vt"
WAV="$(realpath "$2")"
MODELS="${VT_SIM_MODELS:-$HOME/.local/share/vt/models}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
echo "6.6.87.2-microsoft-standard-WSL2" > "$WORK/osrelease"
printf '#!/bin/sh\nexec cat > /out/clipboard\n' > "$WORK/clip.exe"
chmod +x "$WORK/clip.exe"
mkdir "$WORK/out"

timeout 110 bwrap --unshare-all --die-with-parent --clearenv \
  --ro-bind /nix /nix --ro-bind /etc /etc --ro-bind-try /bin /bin \
  --ro-bind-try /usr /usr --ro-bind-try /run/current-system /run/current-system \
  --proc /proc --ro-bind "$WORK/osrelease" /proc/sys/kernel/osrelease \
  --dev /dev --tmpfs /tmp --tmpfs /mnt --dir /mnt/wslg --dir /home/sim \
  --ro-bind "$WORK/clip.exe" /mnt/c/Windows/System32/clip.exe \
  --overlay-src "$MODELS" --tmp-overlay /home/sim/.local/share/vt/models \
  --ro-bind "$WAV" /clip.wav --ro-bind "$HERE/inside.sh" /inside.sh \
  --bind "$WORK/out" /out \
  --setenv HOME /home/sim --setenv PATH "$PATH" --setenv TERM xterm-256color \
  --setenv VT "$VT" \
  bash /inside.sh
