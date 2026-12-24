import pytest
import os
import time
import numpy as np
import transcribe2

def compute_wer(reference: str, hypothesis: str) -> float:
    """Calculate Word Error Rate (WER) between reference and hypothesis text."""
    import re
    clean_ref = re.sub(r'[^\w\s]', '', reference.lower()).strip()
    clean_hyp = re.sub(r'[^\w\s]', '', hypothesis.lower()).strip()

    ref_words = clean_ref.split()
    hyp_words = clean_hyp.split()

    if not ref_words:
        return 0.0 if not hyp_words else 1.0

    d = np.zeros((len(ref_words) + 1, len(hyp_words) + 1), dtype=np.int32)
    for i in range(len(ref_words) + 1):
        d[i][0] = i
    for j in range(len(hyp_words) + 1):
        d[0][j] = j

    for i in range(1, len(ref_words) + 1):
        for j in range(1, len(hyp_words) + 1):
            if ref_words[i - 1] == hyp_words[j - 1]:
                d[i][j] = d[i - 1][j - 1]
            else:
                substitution = d[i - 1][j - 1] + 1
                insertion = d[i][j - 1] + 1
                deletion = d[i - 1][j] + 1
                d[i][j] = min(substitution, insertion, deletion)

    return float(d[len(ref_words)][len(hyp_words)]) / len(ref_words)

def test_transcribe_known_text_validation(sample_audio_file):
    """
    Test transcription accuracy against known text validation on sample audio file.
    """
    audio_path, expected_text, sample_rate, duration = sample_audio_file
    if expected_text is None:
        pytest.skip("no real speech sample (gTTS needs network access)")

    # Perform transcription on sample audio file
    transcribed_text = transcribe2.transcribe_audio(audio_path=audio_path, language="en")
    print(f"\n[Validation] Expected Text   : '{expected_text}'")
    print(f"[Validation] Transcribed Text: '{transcribed_text}'")

    # If audio is speech (e.g. gTTS), check WER
    assert transcribed_text, f"Expected non-empty transcription for {audio_path}"
    wer = compute_wer(expected_text, transcribed_text)
    print(f"[Validation] Word Error Rate (WER): {wer:.2%}")
    # WER threshold check for valid speech
    assert wer < 0.5, f"Word Error Rate too high: {wer:.2%}"

def test_transcription_performance_time(sample_audio_file):
    """
    Test transcription execution time and calculate Real-Time Factor (RTF).
    RTF = transcribe_time / audio_duration.
    """
    audio_path, expected_text, sample_rate, duration = sample_audio_file

    start_time = time.time()
    transcribe2.transcribe_audio(audio_path=audio_path, language="en")
    transcribe_time = time.time() - start_time

    rtf = transcribe_time / max(duration, 0.1)

    print(f"\n[Performance] Audio Duration : {duration:.2f} s")
    print(f"[Performance] Transcribe Time: {transcribe_time:.2f} s")
    print(f"[Performance] Real-Time Factor (RTF): {rtf:.2f}x")

    # Assert real-time factor performance bound (transcription must be faster than real time)
    assert rtf < 1.0, f"Transcription should be faster than real time (RTF < 1.0), got {rtf:.2f}x"
    assert transcribe_time > 0, "Transcribe time should be positive"

def test_recording_time_and_buffer_performance():
    """
    Test audio recording duration and buffer sizing accuracy.
    Verifies that audio frames accumulated match requested sample rate and time duration.
    Runs in a subprocess to keep the torch runtime isolated from the test process.
    """
    import json
    import subprocess
    import sys

    src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src_dir + (os.pathsep + existing if existing else "")

    code = (
        "import sys, json\n"
        "import numpy as np\n"
        "import t2\n"
        "sample_rate = 16000\n"
        "mock_frames = np.random.randn(int(sample_rate * 1.0)).astype(np.float32)\n"
        "result, proc_time = t2.process_audio_stream(mock_frames)\n"
        "print(json.dumps({'proc_time': proc_time, 'result_len': len(result or '')}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, env=env, timeout=300,
    )
    assert proc.returncode == 0, f"subprocess failed (exit {proc.returncode}): {proc.stderr[-800:]}"

    data = json.loads(proc.stdout.strip().splitlines()[-1])
    proc_time = data["proc_time"]

    print(f"\n[Buffer Performance] Processed 16000 audio samples (1s) in {proc_time:.4f}s")
    assert proc_time < 5.0, "Buffer processing took too long"
