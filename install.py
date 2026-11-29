#!/usr/bin/env python3
"""Install the `rigsby` command from this checkout (an editable uv tool, so `git pull` updates it).

    python3 install.py        puts `rigsby` on your PATH (macOS: with voice), and builds the portal

Run it again after `git pull` when dependencies change. Standard library only. To install the
published package instead: pip install "rigsby[voice]".
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

ROOT = Path(__file__).resolve().parent
ASSUME_YES = False

# --- small helpers ---------------------------------------------------------------------------------


def say(text: str = "") -> None:
    print(text, flush=True)


def step(text: str) -> None:
    say(f"\n==> {text}")


def fail(text: str) -> NoReturn:
    say(f"\nError: {text}")
    raise SystemExit(1)


def ask(question: str, default: bool = True) -> bool:
    if ASSUME_YES:
        return default
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        answer = input(f"{question} {hint} ").strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


def choose(question: str, options: list[tuple[str, str]]) -> str:
    say(question)
    for i, (_, label) in enumerate(options, 1):
        say(f"  {i}) {label}")
    while True:
        answer = input(f"Choose 1-{len(options)}: ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1][0]
        for key, _ in options:
            if answer.lower() == key:
                return key


def run(cmd: list[str], *, cwd: Path | None = None, check: bool = True, env: dict | None = None,
        quiet: bool = False) -> int:
    say("   $ " + " ".join(cmd))
    sink = subprocess.DEVNULL if quiet else None
    code = subprocess.call(cmd, cwd=cwd, env=env, stdout=sink, stderr=sink)
    if check and code != 0:
        fail(f"`{' '.join(cmd)}` failed (exit {code}).")
    return code


def output(cmd: list[str], **kwargs) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs).stdout


# --- uv ---------------------------------------------------------------------------------------------


def find_uv() -> str:
    found = shutil.which("uv") or next((str(p) for p in (Path.home() / ".local/bin/uv", Path.home() / ".cargo/bin/uv")
                                        if p.exists()), None)
    if found:
        return found
    step("uv (the Python package manager Rigsby uses) is not installed")
    if not ask("Install uv now from astral.sh?"):
        fail("uv is required: https://docs.astral.sh/uv/getting-started/installation/")
    run(["sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"])
    found = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
    if not Path(found).exists():
        fail("uv was installed but cannot be found; open a new terminal and run this again.")
    return found


def install_tool(uv: str, package_dir: str, command: str) -> Path:
    """`uv tool install --editable` the package; returns the command's path."""
    run([uv, "tool", "install", "--force", "--editable", package_dir], cwd=ROOT)
    bin_dir = Path(output([uv, "tool", "dir", "--bin"]).strip() or Path.home() / ".local/bin")
    path = bin_dir / command
    if not path.exists():
        fail(f"{command} was not installed at {path}.")
    on_path = str(bin_dir) in os.environ.get("PATH", "").split(os.pathsep)
    if not on_path:
        step(f"Adding {bin_dir} to your PATH")
        run([uv, "tool", "update-shell"], check=False)
        say(f"   Open a new terminal (or run: export PATH=\"{bin_dir}:$PATH\") to use `{command}`.")
    return path


# --- client -------------------------------------------------------------------------------------


def install_client() -> None:
    uv = find_uv()
    extras = []
    if platform.system() == "Darwin":
        extras.append("voice")
        if ask("Also install Whisper speech recognition (larger download; Apple's recogniser is used without it)?",
               default=False):
            extras.append("whisper")
    elif platform.system() in ("Windows", "Linux"):
        # Push-to-talk here (hold Right Ctrl) transcribes with Whisper, and Ctrl+Alt+C shares the clipboard.
        if ask("Install push-to-talk (hold Right Ctrl, transcribed with Whisper on this computer) and the "
               "Ctrl+Alt+C clipboard shortcut?", default=True):
            extras += ["voice", "whisper"]
    spec = "." + (f"[{','.join(extras)}]" if extras else "")
    if shutil.which("git") is None:
        say("\n   Note: git is not installed; Rigsby keeps its memory in a git repository. "
            "Install it (macOS: xcode-select --install) before using `rigsby`.")
    step(f"Installing the `rigsby` command ({spec})")
    path = install_tool(uv, spec, "rigsby")
    build_portal()
    say(f"""
Done: `rigsby` is installed ({path}).

Next:
  rigsby setup      # once: your email, then the code emailed to it
  rigsby start      # Rigsby in the background (push-to-talk on macOS); rigsby stop to stop it
  rigsby status""")


def build_portal() -> None:
    web = ROOT / "web"
    built = ROOT / "rigsby_client" / "portal" / "static" / "index.html"
    npm = shutil.which("npm")
    if npm is None:
        say("\n   (Skipping the portal's web app: Node.js/npm is not installed. Install Node 20+ and run this "
            "again to build it." + (" The portal keeps the version built before.)" if built.exists() else ")"))
        return
    # Always rebuilt, so the portal matches the code just pulled (a minute the first time, seconds after).
    step("Building the portal")
    run([npm, "ci" if (web / "package-lock.json").exists() else "install", "--no-audit", "--no-fund"], cwd=web)
    run([npm, "run", "build"], cwd=web)


# --- main ---------------------------------------------------------------------------------------


def main() -> None:
    global ASSUME_YES
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-y", "--yes", action="store_true", help="accept the default answer to every question")
    ASSUME_YES = parser.parse_args().yes
    if sys.version_info < (3, 8):
        fail("Python 3.8 or newer is needed to run the installer.")
    install_client()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        say("\nCancelled.")
        raise SystemExit(130)
