#!/usr/bin/env bash
# raw.mp4 -> vt-demo.mp4 (with the TTS audio) and vt-demo.gif (silent).
set -euo pipefail
unset LD_LIBRARY_PATH
OUT=${1:?usage: encode.sh <output dir>}
F=$(nix build github:NixOS/nixpkgs/832efc09b4caf6b4569fbf9dc01bec3082a00611#ffmpeg-full --no-link --print-out-paths | grep -- '-bin$')/bin
cp "$OUT/raw.mp4" "$OUT/vt-demo.mp4"
nice "$F/ffmpeg" -y -loglevel error -i "$OUT/raw.mp4" -filter_complex \
  "fps=10,split[a][b];[a]palettegen=max_colors=128:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" \
  -loop 0 "$OUT/vt-demo.gif"
"$F/ffprobe" -v error -show_entries format=duration,size -of compact "$OUT/vt-demo.mp4" "$OUT/vt-demo.gif" 2>/dev/null || true
ls -l "$OUT/vt-demo.mp4" "$OUT/vt-demo.gif"
