"""This laptop's clipboard (text), and sharing it with your other devices (server/rigsby_server/clipboard.py).

Sharing is explicit: `rigsby clip`, or ⌃⌥C (macOS) / Ctrl+Alt+C (Windows, Linux) while Rigsby runs (`rigsby start`). Text another device
sends lands on this clipboard while Rigsby runs here.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

MAX_CHARS = 100_000


class ClipboardUnavailable(Exception):
    pass


def _tools() -> tuple[list[str], list[str]]:
    """(read command, write command) for this system."""
    if sys.platform == "darwin":
        return ["pbpaste"], ["pbcopy"]
    if sys.platform == "win32":
        shell = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        utf8 = "[Console]::InputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        return ([shell, "-NoProfile", "-NonInteractive", "-Command", utf8 + "Get-Clipboard -Raw"],
                [shell, "-NoProfile", "-NonInteractive", "-Command",
                 utf8 + "Set-Clipboard -Value ([Console]::In.ReadToEnd())"])
    for read, write in ((["wl-paste", "--no-newline"], ["wl-copy"]),
                        (["xclip", "-selection", "clipboard", "-o"], ["xclip", "-selection", "clipboard"]),
                        (["xsel", "--clipboard", "--output"], ["xsel", "--clipboard", "--input"])):
        if shutil.which(read[0]):
            return read, write
    raise ClipboardUnavailable("No clipboard tool found (install wl-clipboard, xclip or xsel).")


def _env() -> dict | None:
    # pbcopy/pbpaste treat text as UTF-8 only under a UTF-8 locale (a background process may have none).
    return {**os.environ, "LANG": "en_US.UTF-8"} if sys.platform == "darwin" else None


def read() -> str:
    command, _ = _tools()
    result = subprocess.run(command, capture_output=True, timeout=5, env=_env())
    if result.returncode != 0:
        raise ClipboardUnavailable(result.stderr.decode(errors="replace").strip() or "Couldn't read the clipboard.")
    text = result.stdout.decode("utf-8", errors="replace")
    if sys.platform == "win32" and text.endswith("\r\n"):
        text = text[:-2]  # PowerShell ends its output with a newline
    return text


def write(text: str) -> None:
    _, command = _tools()
    result = subprocess.run(command, input=text.encode("utf-8"), capture_output=True, timeout=5, env=_env())
    if result.returncode != 0:
        raise ClipboardUnavailable(result.stderr.decode(errors="replace").strip() or "Couldn't set the clipboard.")


def preview(text: str, limit: int = 60) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1] + "…"


def sent_message(result: dict) -> str:
    to = [str(name) for name in result.get("to") or []]
    if not to:
        return ("No other device is online, so nothing was sent. Devices receive it while Rigsby runs on them "
                "(rigsby start, or Start Rigsby on the phone).")
    names = to[0] if len(to) == 1 else ", ".join(to[:-1]) + " and " + to[-1]
    return f"Clipboard sent to {names}."


def send(link, text: str) -> dict:
    """Broadcasts `text` to your other online devices; the server's answer ({delivered, to})."""
    if not text.strip():
        raise ValueError("The clipboard is empty (only text can be shared).")
    if len(text) > MAX_CHARS:
        raise ValueError(f"That's {len(text):,} characters; the shared clipboard takes up to {MAX_CHARS:,}.")
    return link.request("clip.send", {"text": text}, timeout=30) or {}
