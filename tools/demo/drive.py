"""Speak TTS into the private null sink, drive the app over its control socket, record."""
import json
import os
import socket
import subprocess
import time

SENTENCES = [
    "Refactor the retry logic so that failed requests back off exponentially, and add a unit test for slow connections.",
    "Then open a pull request, and ask the team to review it before Friday.",
]


def ctl(cmd, **fields):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(200)
    s.connect(os.environ["VT_CONTROL_SOCKET"])
    s.sendall((json.dumps({"cmd": cmd, **fields}) + "\n").encode())
    reply = json.loads(s.makefile().readline())
    s.close()
    assert reply["ok"], reply
    return reply


def speak(path):
    subprocess.run(["paplay", "--device=tts", path], check=True)


wavs = []
for i, sentence in enumerate(SENTENCES):
    wav = f"/tmp/s{i}.wav"
    subprocess.run(["flite", "-voice", "slt", "--setf", "duration_stretch=1.05",
                    "-t", sentence, "-o", wav], check=True)
    wavs.append(wav)

for _ in range(120):
    try:
        ctl("ping")
        break
    except OSError:
        time.sleep(0.5)

# Warm-up so the model is loaded before the camera rolls (nothing is typed).
ctl("command-mode", value="on")
ctl("start"); time.sleep(0.5); speak(wavs[1]); ctl("stop", copy=False)
r = ctl("wait", value="180")
print("warm-up heard:", r.get("last_transcription"))
ctl("command-mode", value="off")
time.sleep(4)
subprocess.run(["xdotool", "mousemove", "875", "675"])

rec = subprocess.Popen(
    ["ffmpeg", "-y", "-loglevel", "error",
     "-f", "x11grab", "-framerate", "20", "-draw_mouse", "0", "-video_size", "880x680", "-i", ":99",
     "-f", "pulse", "-i", "tts.monitor",
     "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p",
     "-c:a", "aac", "-b:a", "96k", "/out/raw.mp4"],
    stdin=subprocess.PIPE)
try:
    time.sleep(1.5)
    for wav in wavs:
        ctl("start")
        time.sleep(0.4)
        speak(wav)
        time.sleep(0.7)
        ctl("stop", copy=False)
        r = ctl("wait", value="120")
        print("heard:", r.get("last_transcription"))
        time.sleep(2.8)
    time.sleep(1.5)
finally:
    rec.communicate(b"q", timeout=60)
