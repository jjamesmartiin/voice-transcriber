"""Opt-in local evaluation data; encoding and disk I/O stay off delivery threads."""
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import queue
import shutil
import tempfile
import threading
import uuid

from voice_transcriber.paths import _data_dir

logger = logging.getLogger(__name__)
SAMPLE_RATE = 16000
MAX_SAMPLES = SAMPLE_RATE * 5 * 60
MAX_BYTES = 1024 ** 3


def history_dir():
    """Resolve without creating anything, including when history is off."""
    override = os.environ.get("VT_HISTORY_DIR", "").strip()
    return Path(override).expanduser() if override else Path(_data_dir()) / "dictation-history"


class HistoryWriter:
    """One lazy encoder, at most two waiting captures, no automatic deletions.

    Queue overflow, >5-minute captures and the 1-GiB quota skip a record with a
    visible warning. A failed save never changes dictation output. Shutdown
    drains queued work within a bounded wait; a forced exit can lose that work.
    """

    def __init__(self, on_error=None):
        self._queue = queue.Queue(maxsize=2)
        self._lock = threading.Lock()
        self._thread = None
        self._closed = False
        self.last_error = None
        self.on_error = on_error

    def _error(self, message):
        self.last_error = message
        logger.warning("Dictation history: %s", message)
        if self.on_error:
            try:
                self.on_error(message)
            except Exception:
                logger.debug("History warning could not be displayed", exc_info=True)

    def submit(self, frames, metadata):
        """Retain immutable capture buffers; never encode or write here."""
        try:
            if frames is None or not len(frames):
                return False
            if sum(frame.size for frame in frames) > MAX_SAMPLES:
                self._error("Not saved: capture exceeds the five-minute history limit")
                return False
            with self._lock:
                if self._closed:
                    return False
                if self._thread is None:
                    self._thread = threading.Thread(target=self._run, daemon=True,
                                                    name="dictation-history")
                    self._thread.start()
                self._queue.put_nowait((tuple(frames), dict(metadata), history_dir()))
            return True
        except queue.Full:
            self._error("Not saved: history writer is busy")
        except Exception:
            self._error("Not saved: history could not be queued")
        return False

    def _run(self):
        while True:
            try:
                frames, metadata, directory = self._queue.get(timeout=0.1)
            except queue.Empty:
                with self._lock:
                    if self._closed and self._queue.empty():
                        return
                continue
            try:
                self._save(frames, metadata, directory)
            except Exception:
                self._error("Not saved: history storage or audio encoding failed")
                logger.debug("History save failed", exc_info=True)
            finally:
                self._queue.task_done()

    def _save(self, frames, metadata, directory):
        # Dependencies are imported only on the encoder thread after opt-in.
        import numpy as np
        import soundfile as sf
        from voice_transcriber import __version__
        from voice_transcriber.model_download import MODELS

        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        used = sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())
        if used >= MAX_BYTES:
            self._error("Not saved: history reached its 1 GiB limit; move or delete old records")
            return
        staging = Path(tempfile.mkdtemp(prefix=".pending-", dir=directory))
        try:
            audio = np.concatenate(frames).reshape(-1)
            if not np.isfinite(audio).all():
                raise ValueError("non-finite audio")
            # FLAC losslessly compresses PCM16. Float capture is rounded/clipped
            # to 16-bit; no additional resampling, silence trimming or lossy codec.
            pcm = np.clip(np.rint(audio * 32768), -32768, 32767).astype(np.int16)
            with (staging / "audio.flac").open("xb") as output:
                sf.write(output, pcm, SAMPLE_RATE, format="FLAC", subtype="PCM_16")
            metadata.update(schema_version=1, sample_rate=SAMPLE_RATE, channels=1,
                            audio_format="FLAC/PCM_16", samples=len(pcm),
                            duration_seconds=len(pcm) / SAMPLE_RATE,
                            corrected_text=None, engine_version=__version__,
                            model_revision=getattr(MODELS.get(metadata.get("model")),
                                                   "revision", None))
            (staging / "record.json").write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            for path in staging.iterdir():
                path.chmod(0o600)
            size = sum(p.stat().st_size for p in staging.iterdir())
            if used + size > MAX_BYTES:
                self._error("Not saved: history would exceed its 1 GiB limit")
                return
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            staging.rename(directory / f"{stamp}-{uuid.uuid4().hex[:8]}")
            self.last_error = None
        finally:
            # Only our unpublished temporary files are removed, never records.
            if staging.exists():
                shutil.rmtree(staging)

    def close(self, timeout=2):
        with self._lock:
            self._closed = True
        if self._thread is not None:
            self._thread.join(timeout=timeout)
