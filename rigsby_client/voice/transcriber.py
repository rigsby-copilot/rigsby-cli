"""Speech-to-text engines. Both run on the Mac; audio never leaves it.

- "apple" (default on macOS 26+): Apple's on-device SpeechAnalyzer, see apple.py.
- "whisper": OpenAI Whisper via faster-whisper (`uv sync --extra whisper`).
"""

from __future__ import annotations

import logging
import re
import threading

import numpy as np

SAMPLE_RATE = 16_000

# Biases recognition toward words Rigsby commands tend to use.
VOCABULARY_HINT = "Rigsby, open, order, Blinkit, WhatsApp, Authenticator, Microsoft Authenticator, GitHub, Settings."

# "Rigsby, ...", "Hey Rigsby, ..." and mishearings of "hey" such as "Here Rigsby, ...".
_WAKE_WORDS = re.compile(r"^\s*(?:[a-z']+[\s,]+)?rigsby\b[\s,.!:]*", re.IGNORECASE)


def clean_command(text: str) -> str:
    """Drop a leading "Hey Rigsby," and surrounding punctuation."""
    text = _WAKE_WORDS.sub("", text.strip())
    return text.strip().strip(".").strip()


class WhisperTranscriber:
    def __init__(self, model: str = "base.en", language: str | None = "en"):
        self.model_name = f"Whisper {model}"
        self.whisper_model = model
        self.language = None if language == "auto" else language
        self._model = None
        self._lock = threading.Lock()

    def load(self) -> None:
        """Loads (and on first use downloads) the model. Slow; call from a background thread."""
        with self._lock:
            if self._model is None:
                try:
                    import ctranslate2
                    from faster_whisper import WhisperModel
                except ImportError as e:
                    raise RuntimeError("Whisper is not installed: run `uv sync --extra voice --extra whisper`") from e

                ctranslate2.set_log_level(logging.ERROR)

                self._model = WhisperModel(self.whisper_model, device="cpu", compute_type="int8")

    def transcribe(self, audio: np.ndarray) -> str:
        if audio.size < SAMPLE_RATE * 0.3:
            return ""
        self.load()
        # numpy's Accelerate backend emits spurious matmul warnings on silent frames.
        with np.errstate(all="ignore"):
            segments, _info = self._model.transcribe(
                audio.astype(np.float32),
                language=self.language,
                beam_size=1,
                vad_filter=True,
                initial_prompt=VOCABULARY_HINT,
            )
            return " ".join(segment.text.strip() for segment in segments).strip()


# Kept for callers that predate the engine choice.
Transcriber = WhisperTranscriber


def make_transcriber(engine: str = "auto", whisper_model: str = "base.en", locale: str = "en-US"):
    """"auto" picks Apple speech when this Mac supports it, else Whisper."""
    if engine == "whisper":
        return WhisperTranscriber(whisper_model)
    from rigsby_client.voice.apple import AppleTranscriber, unavailable_reason

    if engine == "apple" or unavailable_reason() is None:
        return AppleTranscriber(locale)
    return WhisperTranscriber(whisper_model)
