#!/usr/bin/env bash
# Runs INSIDE the bwrap sandbox only.
set -euo pipefail
export PATH="$TOOLPATH"

# ---- safety check: abort before anything starts if the host is reachable ----
fail=0
ok()  { echo "  ok   $1"; }
bad() { echo "  FAIL $1"; fail=1; }
absent() { if [ -e "$1" ]; then bad "$1 is present"; else ok "$1 absent"; fi; }
echo "sandbox safety check:"
absent /dev/input; absent /dev/uinput; absent /dev/snd; absent "$REAL_HOME"
absent /run/user; absent /run/dbus; absent /tmp/.X11-unix
for v in WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS PULSE_SERVER PIPEWIRE_REMOTE SSH_AUTH_SOCK TMUX; do
  if [ -n "${!v:-}" ]; then bad "$v set"; else ok "$v unset"; fi
done
n=$(($(wc -l < /proc/net/unix) - 1))
[ "$n" = 0 ] && ok "no unix sockets visible, abstract included" || bad "$n unix sockets visible"
ifs=$(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d ' ' | tr '\n' ' ')
[ "$ifs" = "lo " ] && ok "network: loopback only" || bad "interfaces: $ifs"
socks=$(for s in /run/* /run/demo/* /tmp/*; do [ -S "$s" ] && echo "$s"; done || true)
[ -z "$socks" ] && ok "no socket files under /run or /tmp" || bad "sockets: $socks"
procs=(/proc/[0-9]*)
pids=${#procs[@]}
[ "$pids" -lt 10 ] && ok "private PID namespace ($pids processes)" || bad "$pids processes visible"
[ "$fail" = 0 ] || { echo "SAFETY CHECK FAILED"; exit 1; }
[ "$1" = check ] && exit 0
trap 'tail -n 25 /tmp/*.log' ERR

# ---- private display, audio, window manager ----
mkdir -p /tmp/.X11-unix /home/demo/.config/{alacritty,openbox,glib-2.0/settings} /home/demo/.local/share
cat > /tmp/fonts.conf <<X
<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd"><fontconfig>
$(for d in $FONTS; do echo "<dir>$d</dir>"; done)
<alias><family>monospace</family><prefer><family>DejaVu Sans Mono</family></prefer></alias>
<alias><family>sans-serif</family><prefer><family>DejaVu Sans</family></prefer></alias>
<alias><family>Arial</family><prefer><family>DejaVu Sans</family></prefer></alias>
<cachedir>/tmp/fc</cachedir></fontconfig>
X
export FONTCONFIG_FILE=/tmp/fonts.conf
# Software OpenGL from the same nixpkgs revision as the terminal.
export LIBGL_ALWAYS_SOFTWARE=1 LIBGL_DRIVERS_PATH="$MESA/lib/dri" GBM_BACKENDS_PATH="$MESA/lib/gbm"
export __EGL_VENDOR_LIBRARY_DIRS="$MESA/share/glvnd/egl_vendor.d"
mkdir -p /etc
echo "demo:x:$(id -u):$(id -g):demo:/home/demo:/bin/sh" > /etc/passwd
echo "input:x:$(id -g):demo" > /etc/group
echo 0123456789abcdef0123456789abcdef > /etc/machine-id
cat > /tmp/asound.conf <<X
<$ALSALIB/share/alsa/alsa.conf>
pcm_type.pulse { lib "$ALSAPLUG/lib/alsa-lib/libasound_module_pcm_pulse.so" }
ctl_type.pulse { lib "$ALSAPLUG/lib/alsa-lib/libasound_module_ctl_pulse.so" }
pcm.!default { type pulse }
ctl.!default { type pulse }
X

Xvfb :99 -screen 0 880x680x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
pulseaudio -n --daemonize=no --exit-idle-time=-1 --use-pid-file=no \
  -L "module-null-sink sink_name=tts rate=48000" -L "module-native-protocol-unix" >/tmp/pulse.log 2>&1 &
for _ in $(seq 50); do pactl info >/dev/null 2>&1 && break; sleep 0.2; done
pactl set-default-sink tts; pactl set-default-source tts.monitor
echo "audio sources in sandbox:"; pactl list short sources
for _ in $(seq 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.2; done
xsetroot -solid '#2b3040' || { cat /tmp/xvfb.log; exit 1; }

sed 's#<name>Clearlooks</name>#<name>Onyx</name>#' "$OPENBOX/etc/xdg/openbox/rc.xml" > /home/demo/.config/openbox/rc.xml
XDG_DATA_DIRS="$OPENBOX/share" openbox >/tmp/openbox.log 2>&1 &
sleep 1

cat > /home/demo/config.yaml <<X
output_mode: type_fast
live_preview: "on"
visualizer: wave
is_muted: true
number_mode: auto
primary_device_name: default
X
cat > /home/demo/.config/glib-2.0/settings/keyfile <<X
[org/xfce/mousepad/preferences/view]
use-default-monospace-font=false
font-name='DejaVu Sans 14'
word-wrap=true
show-line-numbers=false


[org/xfce/mousepad/preferences/window]
menubar-visible=false
statusbar-visible=false
toolbar-visible=false
X
mkdir -p /home/demo/.config/Mousepad
cp /home/demo/.config/glib-2.0/settings/keyfile /home/demo/.config/Mousepad/settings.conf
export GSETTINGS_BACKEND=keyfile
cat > /home/demo/.config/alacritty/alacritty.toml <<X
[window]
padding = { x = 8, y = 6 }
[font]
size = 9
normal = { family = "DejaVu Sans Mono" }
[colors.primary]
background = "#14161c"
foreground = "#e6e6e6"
X

# ---- the real app, in a real terminal ----
PY=$(grep '^exec ' "$VT/bin/vt" | cut -d' ' -f2)
VT_TUI_BIN=$(grep 'export VT_TUI_BIN=' "$VT/bin/vt" | cut -d'"' -f2)
export VT_TUI_BIN
APPPATH=$(grep 'export PATH=' "$VT/bin/vt" | cut -d'"' -f2); APPPATH=${APPPATH%:\$PATH}
# No Wayland here: drop wl-copy so the app goes straight to xclip.
APPPATH=$(echo "$APPPATH" | tr ':' '\n' | grep -v wl-clipboard | paste -sd:)
LD_LIBRARY_PATH="$MESA/lib" __GLX_VENDOR_LIBRARY_NAME=mesa ALSA_CONFIG_PATH=/tmp/asound.conf PATH="$APPPATH:$PATH" \
  alacritty --title "Voice Transcriber" -e "$PY" /scripts/launcher.py >/tmp/term.log 2>&1 &

: > /home/demo/notes.md
mousepad /home/demo/notes.md >/tmp/mousepad.log 2>&1 &

win() { for _ in $(seq 100); do xdotool search --onlyvisible --name "$1" 2>/dev/null | head -1 | grep . && return; sleep 0.2; done; return 1; }
T=$(win "^Voice Transcriber$"); E=$(win notes.md)
xdotool windowsize "$E" 860 312 windowmove "$E" 9 4
xdotool windowsize "$T" 860 312 windowmove "$T" 9 341
sleep 1
xdotool windowactivate --sync "$E"; xdotool key ctrl+End

"$PY" /scripts/drive.py || { ffmpeg -y -loglevel error -f x11grab -video_size 880x680 -i :99 -frames:v 1 /out/fail.png; echo "--- app log"; tail -30 /tmp/term.log; find /home/demo -name '*.log' | xargs -r tail -30; exit 1; }
echo "--- app log highlights"
find /home/demo /run/demo /tmp -name '*.log' -exec grep -hiE 'typed|error|warn|model|device' {} + | tail -20 || true
