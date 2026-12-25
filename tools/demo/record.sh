#!/usr/bin/env bash
# Host side: resolve tools, then run everything inside a sealed bwrap sandbox.
#   record.sh          record the demo into dist/demo/
#   record.sh check    only run the sandbox safety check
# Films the last commit. Linux with Nix only, and the model must already be
# downloaded. Copy dist/demo/vt-demo.gif to docs/assets/ to publish it.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); ROOT=$(cd "$HERE/../.." && pwd)
V=$ROOT/dist/demo; REPO=$V/repo
# A fresh clone, so personal config and dictionaries never reach the camera.
rm -rf "$REPO"; mkdir -p "$V"; git clone -q "$ROOT" "$REPO"
MODEL=$HOME/.local/share/vt/models/cohere
N=github:NixOS/nixpkgs/832efc09b4caf6b4569fbf9dc01bec3082a00611   # repo's flake.lock
p() { nix build "$N#$1" --no-link --print-out-paths | grep -v -- '-man$' | head -1; }
VT=$(nice nix build "$REPO#default" --no-link --print-out-paths)

TOOLPATH=
for pkg in xorg.xorgserver openbox mousepad xdotool ffmpeg-full flite pulseaudio alacritty xorg.xsetroot coreutils procps gnugrep gnused findutils bash xorg.xdpyinfo; do
  TOOLPATH+="$(p $pkg)/bin:"
done
ALSAPLUG=$(p alsa-plugins); ALSALIB=$(p alsa-lib)
FONTS="$(p dejavu_fonts)/share/fonts $(p noto-fonts-color-emoji)/share/fonts"
OPENBOX=$(p openbox); MESA=$(p mesa)

mkdir -p "$V/out"
env -i "$(command -v nice)" -n 10 "$(command -v bwrap)" \
  --unshare-all --die-with-parent --new-session --clearenv --cap-drop ALL \
  --ro-bind /nix/store /nix/store \
  --symlink "$(p bash)/bin/sh" /bin/sh \
  --proc /proc --dev /dev --tmpfs /tmp --tmpfs /run \
  --ro-bind "$REPO" /repo --ro-bind "$HERE" /scripts --ro-bind "$MODEL" /model \
  --bind "$V/out" /out \
  --dir /home/demo --dir /run/demo --chmod 0700 /run/demo \
  --setenv HOME /home/demo --setenv XDG_RUNTIME_DIR /run/demo \
  --setenv XDG_CONFIG_HOME /home/demo/.config --setenv XDG_DATA_HOME /home/demo/.local/share \
  --setenv XDG_CACHE_HOME /home/demo/.cache --setenv DISPLAY :99 \
  --setenv VT_CONTROL_SOCKET /run/demo/control.sock --setenv VT_MODEL_DIR /model \
  --setenv VT_CONFIG_FILE /home/demo/config.yaml --setenv VT_AUTO_DOWNLOAD_MODEL 0 \
  --setenv HF_HUB_OFFLINE 1 --setenv LANG C.UTF-8 --setenv USER demo \
  --setenv TOOLPATH "$TOOLPATH" --setenv VT "$VT" --setenv REAL_HOME "$HOME" \
  --setenv ALSAPLUG "$ALSAPLUG" --setenv ALSALIB "$ALSALIB" --setenv FONTS "$FONTS" \
  --setenv OPENBOX "$OPENBOX" --setenv MESA "$MESA" \
  "$(p bash)/bin/bash" /scripts/inside.sh "${1:-record}"
[ "${1:-record}" = check ] || bash "$HERE/encode.sh" "$V/out"
