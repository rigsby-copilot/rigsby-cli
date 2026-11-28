"""Speech-to-text with Apple's on-device SpeechAnalyzer (macOS 26+).

SpeechAnalyzer is a Swift-only API, so a small helper (apple_stt.swift) is compiled on first
use and kept running; Rigsby sends it WAV files and reads back text. After a one-time warm-up,
a command transcribes in ~0.2s. Audio never leaves the Mac.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
import threading
import wave
from pathlib import Path

import numpy as np

from rigsby_client.voice.transcriber import SAMPLE_RATE

SOURCE = Path(__file__).with_name("apple_stt.swift")
MIN_MACOS = 26
# A command transcribes in well under a second; a helper this slow is stuck, so restart it.
TRANSCRIBE_TIMEOUT = 20.0


class AppleSpeechUnavailable(Exception):
    pass


def cache_dir() -> Path:
    if home := os.environ.get("RIGSBY_HOME"):
        return Path(home) / "cache"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "rigsby"


def _swiftc() -> str | None:
    if found := shutil.which("swiftc"):
        return found
    try:
        return subprocess.run(["xcrun", "--find", "swiftc"], capture_output=True, text=True, check=True).stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def unavailable_reason() -> str | None:
    """Why Apple speech can't be used here, or None if it can (cheap; no build)."""
    if platform.system() != "Darwin":
        return "Apple speech recognition needs macOS"
    major = int((platform.mac_ver()[0] or "0").split(".")[0])
    if major < MIN_MACOS:
        return f"Apple's SpeechAnalyzer needs macOS {MIN_MACOS}+ (this Mac has {platform.mac_ver()[0]})"
    if _swiftc() is None:
        return "building the speech helper needs the Swift compiler: run `xcode-select --install`"
    return None


def build_helper() -> Path:
    """Compiles the helper if this version of the source hasn't been built yet."""
    if reason := unavailable_reason():
        raise AppleSpeechUnavailable(reason)
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:12]
    binary = cache_dir() / f"rigsby-stt-{digest}"
    if binary.exists():
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    tmp = binary.with_suffix(".building")
    print("Building the Apple speech helper (one time)…", flush=True)
    result = subprocess.run(
        [_swiftc(), "-O", "-swift-version", "5", "-parse-as-library", str(SOURCE), "-o", str(tmp)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise AppleSpeechUnavailable(f"could not build the speech helper: {result.stderr.strip()[-500:]}")
    tmp.replace(binary)
    return binary


def write_wav(path: str, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


class AppleTranscriber:
    def __init__(self, locale: str = "en-US"):
        self.locale = locale
        self.model_name = f"Apple on-device speech ({locale})"
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def load(self) -> None:
        """Builds and starts the helper, waiting for its warm-up. Raises AppleSpeechUnavailable."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            binary = build_helper()
            proc = subprocess.Popen(
                [str(binary), "--locale", self.locale, "--serve"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
            )
            hello = self._read(proc)
            if "error" in hello:
                proc.kill()
                raise AppleSpeechUnavailable(hello["error"])
            self._proc = proc

    def transcribe(self, audio: np.ndarray) -> str:
        if audio.size < SAMPLE_RATE * 0.3:
            return ""
        self.load()
        fd, path = tempfile.mkstemp(prefix="rigsby-", suffix=".wav")
        os.close(fd)
        try:
            write_wav(path, audio)
            with self._lock:
                proc = self._proc
                # Without this, a stuck helper blocks this call, and every later one on the lock, forever.
                watchdog = threading.Timer(TRANSCRIBE_TIMEOUT, proc.kill)
                watchdog.daemon = True
                watchdog.start()
                try:
                    proc.stdin.write(json.dumps({"path": path}) + "\n")
                    proc.stdin.flush()
                    reply = self._read(proc)
                except (OSError, AppleSpeechUnavailable, ValueError) as e:
                    proc.kill()
                    self._proc = None  # the next call starts a fresh helper
                    raise RuntimeError(f"Apple speech recognition stopped responding ({e}); try again") from e
                finally:
                    watchdog.cancel()
        finally:
            os.unlink(path)
        if "error" in reply:
            raise RuntimeError(f"Apple speech recognition failed: {reply['error']}")
        return reply.get("text", "").strip()

    def close(self) -> None:
        if self._proc is not None:
            self._proc.kill()
            self._proc = None

    @staticmethod
    def _read(proc: subprocess.Popen) -> dict:
        line = proc.stdout.readline()
        if not line:
            raise AppleSpeechUnavailable("the speech helper exited unexpectedly")
        return json.loads(line)
