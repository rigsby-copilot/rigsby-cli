"""`rigsby update`: updates this laptop's Rigsby from PyPI with uv, and restarts it if it was running.

Only a `uv tool` install is updated. Windows can't replace programs that are running, so there the update
runs in its own window once this command and the background process have ended.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from importlib import metadata
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

PACKAGE = "rigsby"
CORE = "rigsby-core"
PYPI = f"https://pypi.org/pypi/{PACKAGE}/json"


class UpdateError(Exception):
    pass


def find_uv() -> str:
    exe = "uv.exe" if os.name == "nt" else "uv"
    for found in (shutil.which("uv"), Path.home() / ".local/bin" / exe, Path.home() / ".cargo/bin" / exe):
        if found and Path(found).exists():
            return str(found)
    raise UpdateError("uv was not found: https://docs.astral.sh/uv/getting-started/installation/")


def versions() -> dict[str, str]:
    """The installed versions, read from disk again (an update replaces them under this process)."""
    importlib.invalidate_caches()
    out = {}
    for name in (PACKAGE, CORE):
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            pass
    return out


def checkout() -> Path | None:
    """The source folder of an install from a checkout; None when installed from PyPI."""
    try:
        origin = json.loads(metadata.distribution(PACKAGE).read_text("direct_url.json") or "{}")
    except (metadata.PackageNotFoundError, ValueError):
        return None
    url = str(origin.get("url") or "")
    return Path(url2pathname(urlsplit(url).path)) if url.startswith("file:") else None


def receipt() -> str | None:
    """uv's record of this tool install; None when uv didn't install it as a tool."""
    path = Path(sys.prefix) / "uv-receipt.toml"
    return path.read_text(encoding="utf-8") if path.is_file() else None


def requirement(text: str) -> str:
    """What to give `uv tool install` to get this install again without a version pin, e.g. rigsby[voice]."""
    entry = re.search(r'\{[^}]*name = "%s"[^}]*\}' % re.escape(PACKAGE), text)
    extras = re.search(r"extras = \[([^\]]*)\]", entry.group(0)) if entry else None
    names = re.findall(r'"([A-Za-z0-9_-]+)"', extras.group(1)) if extras else []
    return PACKAGE + (f"[{','.join(names)}]" if names else "")


def upgrade_command(uv: str) -> list[str]:
    # --reinstall-package also refreshes what uv remembers of PyPI, so a release made minutes ago is seen.
    return [uv, "tool", "upgrade", PACKAGE, "--reinstall-package", PACKAGE, "--reinstall-package", CORE]


def latest() -> str | None:
    """PyPI's latest version; None if it can't be read (the update itself doesn't need it)."""
    try:
        request = urllib.request.Request(PYPI, headers={"User-Agent": PACKAGE})
        with urllib.request.urlopen(request, timeout=10) as res:
            return str(json.load(res)["info"]["version"])
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError):
        return None


def newer(a: str, b: str) -> bool:
    """Whether version a is newer than b (plain x.y.z; anything else never counts as newer)."""
    def key(v: str) -> tuple[int, ...] | None:
        return tuple(int(n) for n in v.split(".")) if re.fullmatch(r"\d+(\.\d+)*", v) else None
    ka, kb = key(a), key(b)
    return ka is not None and kb is not None and ka > kb


def run(cmd: list[str]) -> None:
    print("$ " + " ".join(cmd), flush=True)
    try:
        code = subprocess.call(cmd)
    except OSError as e:
        raise UpdateError(f"Could not run {cmd[0]}: {e}") from e
    if code != 0:
        raise UpdateError(f"`{' '.join(cmd)}` failed (exit {code}).")


def report(before: dict[str, str], after: dict[str, str]) -> bool:
    """Prints what changed; whether anything did."""
    changed = [f"{n} {before.get(n, '?')} -> {v}" for n, v in after.items() if before.get(n) != v]
    print("Updated: " + ", ".join(changed) + "." if changed else f"{PACKAGE} {after.get(PACKAGE, '?')}: nothing newer was installed.")
    return bool(changed)


def explain_pin(text: str, installed: str) -> None:
    available = latest()
    if available and newer(available, installed):
        print(f"{PACKAGE} {available} is on PyPI, but uv kept {installed}: this install is probably pinned to a version. "
              f'To update it: uv tool install --force "{requirement(text)}"')


def cmd_update(args: argparse.Namespace) -> int:
    try:
        return _update()
    except UpdateError as e:
        print(e)
        return 1


def _update() -> int:
    from rigsby_client import daemon

    if (folder := checkout()) is not None:
        raise UpdateError(f"Rigsby is installed from {folder}. Update it there: git pull, then python3 install.py")
    text = receipt()
    if text is None:
        raise UpdateError("This Rigsby wasn't installed with `uv tool install`. Update it the way it was installed, "
                          "e.g. pip install -U rigsby")
    uv = find_uv()
    state = daemon.running()
    if sys.platform == "win32":
        return _update_on_windows(uv, state)
    before = versions()
    run(upgrade_command(uv))
    after = versions()
    if not report(before, after):
        explain_pin(text, after.get(PACKAGE, ""))
        return 0
    if state is not None:
        daemon.stop()
        pid, message = daemon.spawn(list(state.get("args") or []))
        if pid is None:
            raise UpdateError(f"Rigsby was updated but didn't start again: {message}")
        print("Restarted Rigsby in the background.")
    return 0


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"   # a PowerShell literal


def windows_script(uv: str, state: dict | None, pids: list[int]) -> str:
    start = ""
    if state is not None:
        options = " ".join(_quote(str(a)) for a in state.get("args") or [])
        start = f"& {_quote(sys.executable)} -m rigsby_client start {options}; "
    command = " ".join(_quote(part) for part in upgrade_command(uv))
    return (f"Wait-Process -Id {','.join(map(str, pids))} -Timeout 30 -ErrorAction SilentlyContinue; Start-Sleep 1; "
            f"& {command}; {start}Read-Host 'Press Enter to close'")


def _update_on_windows(uv: str, state: dict | None) -> int:
    from rigsby_client import daemon

    # This process and the rigsby.exe that launched it must end first.
    script = windows_script(uv, state, [os.getpid(), os.getppid()] if _launched_by_rigsby_exe() else [os.getpid()])
    if state is not None:
        daemon.stop()
    shell = shutil.which("powershell") or "powershell"
    try:
        subprocess.Popen([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10))
    except OSError as e:
        raise UpdateError(f"Could not open a window for the update: {e}. Run: {' '.join(upgrade_command(uv))}") from e
    print("The update continues in a new window" + (", then Rigsby starts again." if state is not None else "."))
    return 0


def _launched_by_rigsby_exe() -> bool:
    return Path(sys.argv[0]).stem.lower() == "rigsby"


def add_parser(sub) -> None:
    sub.add_parser("update", help="update Rigsby on this laptop to the latest release (with uv), and restart it"
                   ).set_defaults(func=cmd_update)
