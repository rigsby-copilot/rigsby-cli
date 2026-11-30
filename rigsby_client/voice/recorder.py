"""Microphone capture. The mic is opened only while the key is held."""

from __future__ import annotations

import threading
import time

import numpy as np

from rigsby_client.voice.transcriber import SAMPLE_RATE

MAX_SECONDS = 60


class Recording:
    """A recording that has been detached from the recorder: closing its stream (which can block
    in CoreAudio, e.g. while a Bluetooth headset switches profiles) is left to the caller's thread."""

    def __init__(self, stream, chunks: list[np.ndarray]):
        self._stream = stream
        self._chunks = chunks

    def finish(self) -> np.ndarray:
        """Close the stream and return the audio. May block; call off the main thread."""
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:  # noqa: BLE001 - the audio we have is still usable
                pass
            self._stream = None
        if not self._chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(self._chunks)[: SAMPLE_RATE * MAX_SECONDS]


class Recorder:
    def __init__(self):
        self._chunks: list[np.ndarray] = []
        self._stream = None
        self._lock = threading.Lock()
        self.level = 0.0  # RMS of the latest chunk, for the overlay
        self.started_at = 0.0

    @property
    def recording(self) -> bool:
        return self._stream is not None

    @property
    def seconds(self) -> float:
        return time.monotonic() - self.started_at if self.recording else 0.0

    def start(self) -> None:
        import sounddevice as sd

        with self._lock:
            if self._stream is not None:
                return
            chunks: list[np.ndarray] = []

            def callback(indata, frames, time_info, status) -> None:
                # Bound to this recording's list, so a late callback from a stream being closed
                # never leaks into the next recording.
                chunk = indata[:, 0].copy()
                chunks.append(chunk)
                self.level = float(np.sqrt(np.mean(chunk**2))) if chunk.size else 0.0

            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=callback)
            try:
                stream.start()
            except Exception:
                stream.close()
                raise
            # Only now: a stream that failed to start must not look like a recording in progress.
            self._stream, self._chunks = stream, chunks
            self.level = 0.0
            self.started_at = time.monotonic()

    def detach(self) -> Recording:
        """Stop being 'recording' immediately (cheap, safe on the main thread)."""
        with self._lock:
            stream, chunks = self._stream, self._chunks
            self._stream, self._chunks = None, []
        return Recording(stream, chunks)

    def stop(self) -> np.ndarray:
        return self.detach().finish()
