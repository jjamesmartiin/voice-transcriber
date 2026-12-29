#!/usr/bin/env bash
# Runs inside the sandbox started by run.sh.
set -euo pipefail
export PULSE_COOKIE=/tmp/cookie
SOCK=unix:/mnt/wslg/PulseServer
fail() { echo "FAIL: $*"; tail -30 "$HOME/.local/share/vt/vt.log" 2>/dev/null || true; exit 1; }

XDG_RUNTIME_DIR=/tmp/pulse pulseaudio -n --daemonize=no --exit-idle-time=-1 \
  -L "module-native-protocol-unix socket=/mnt/wslg/PulseServer auth-anonymous=1" \
  -L "module-null-sink sink_name=voice" \
  -L "module-remap-source master=voice.monitor source_name=RDPSource" \
  >/tmp/pulse.log 2>&1 &
for _ in $(seq 50); do pactl -s "$SOCK" set-default-source RDPSource 2>/dev/null && break; sleep 0.1; done
pactl -s "$SOCK" info | grep -q RDPSource || { cat /tmp/pulse.log; fail "fake WSLg audio did not start"; }

# The app's terminal has a runtime dir; the "wsl.exe" calls below do not.
mkdir -m 700 /tmp/run
XDG_RUNTIME_DIR=/tmp/run tmux -S /tmp/tmux new-session -d -x 110 -y 35 "$VT 2>/tmp/stderr"
for _ in $(seq 40); do
  "$VT" ping >/dev/null 2>&1 && break
  tmux -S /tmp/tmux has-session 2>/dev/null || { tail -20 /tmp/stderr; fail "the app exited"; }
  sleep 0.2
done
"$VT" ping >/dev/null || { tail -20 /tmp/stderr; fail "a separate session cannot reach the engine"; }
echo "ok: separate session reached the engine"
"$VT" mics
tmux -S /tmp/tmux capture-pane -p | grep -A3 -i 'wsl' || true

time "$VT" toggle
sleep 0.5
paplay -s "$SOCK" -d voice /clip.wav
sleep 0.3
"$VT" toggle
"$VT" wait 60 --json > /out/wait.json
for _ in $(seq 50); do [ -s /out/clipboard ] && break; sleep 0.1; done
[ -s /out/clipboard ] || { cat /out/wait.json; fail "nothing reached clip.exe"; }
echo "clipboard: $(iconv -f utf-16le -t utf-8 /out/clipboard)"
"$VT" doctor 2>&1 | grep -iE 'wsl|clip|hotkey' || true
"$VT" quit >/dev/null
echo PASS
