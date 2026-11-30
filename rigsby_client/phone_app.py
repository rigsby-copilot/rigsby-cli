"""`rigsby install-app`: installs or updates Rigsby Android on a phone connected by adb.

The version comes from the latest release of rigsby-copilot/rigsby-android on GitHub. The APK is checked
against the SHA-256 GitHub reports before it reaches the phone. The app is never uninstalled unless you ask
for it (--replace) and confirm, because that deletes the app's data on the phone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPO = "rigsby-copilot/rigsby-android"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
APP_ID = "com.rigsby.android"


class InstallError(Exception):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    sha256: str


def parse_version(text: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)", text.strip())
    if not match:
        return None
    parts = [int(n) for n in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _get(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "rigsby-cli"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as res:
            return res.read()
    except urllib.error.HTTPError as e:
        hint = " (GitHub's hourly limit may be used up; try again later)" if e.code in (403, 429) else ""
        raise InstallError(f"GitHub answered {e.code} for {url}{hint}") from e
    except (urllib.error.URLError, OSError) as e:
        raise InstallError(f"Could not reach GitHub: {getattr(e, 'reason', e)}") from e


def latest_release() -> Release:
    """The latest published release (GitHub leaves out drafts and pre-releases)."""
    try:
        data = json.loads(_get(LATEST_URL, 20))
    except ValueError as e:
        raise InstallError("GitHub's answer about the latest release could not be read.") from e
    tag = str(data.get("tag_name") or "")
    if parse_version(tag) is None:
        raise InstallError(f"The latest release has an unexpected tag: {tag!r}")
    apks = [a for a in data.get("assets") or [] if str(a.get("name", "")).endswith(".apk")]
    if len(apks) != 1:
        raise InstallError(f"Release {tag} has {len(apks)} APKs; expected one (it may still be uploading).")
    url, digest = str(apks[0].get("browser_download_url") or ""), str(apks[0].get("digest") or "")
    if not url.startswith(DOWNLOAD_PREFIX):
        raise InstallError(f"Release {tag}'s APK has an unexpected address: {url}")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise InstallError(f"Release {tag}'s APK has no SHA-256 on GitHub, so it can't be checked.")
    return Release(tag.removeprefix("v"), url, digest.removeprefix("sha256:"))


def download(release: Release, directory: Path) -> Path:
    data = _get(release.url, 120)
    if hashlib.sha256(data).hexdigest() != release.sha256:
        raise InstallError("The downloaded APK doesn't match GitHub's SHA-256; not installing it.")
    path = directory / f"rigsby-android-{release.version}.apk"
    path.write_bytes(data)
    return path


# --- adb -------------------------------------------------------------------------------------------


def find_adb() -> str:
    exe = "adb.exe" if os.name == "nt" else "adb"
    sdks = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
            str(Path.home() / "Library/Android/sdk"), str(Path.home() / "Android/Sdk"),
            str(Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk") if os.environ.get("LOCALAPPDATA") else None]
    for found in [shutil.which("adb"), *(str(Path(s) / "platform-tools" / exe) for s in sdks if s)]:
        if found and Path(found).exists():
            return found
    raise InstallError("adb was not found. Install Android platform-tools: "
                       "https://developer.android.com/tools/releases/platform-tools")


def run_adb(adb: str, *args: str, timeout: float = 30) -> tuple[int, str]:
    try:
        done = subprocess.run([adb, *args], capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise InstallError(f"adb {' '.join(args[:3])} did not finish in {timeout:.0f} s.") from e
    except OSError as e:
        raise InstallError(f"Could not run adb: {e}") from e
    return done.returncode, (done.stdout + done.stderr).strip()


def pick_device(adb: str, serial: str | None) -> str:
    """The phone to use: --serial, else ANDROID_SERIAL, else the only one connected."""
    code, out = run_adb(adb, "devices")
    if code != 0:
        raise InstallError(f"adb devices failed: {out}")
    rows = [line.split() for line in out.splitlines() if "\t" in line]
    states = {row[0]: row[1] for row in rows if len(row) >= 2}
    serial = serial or os.environ.get("ANDROID_SERIAL")
    if serial:
        if states.get(serial) != "device":
            raise InstallError(f"Phone {serial} is not ready ({states.get(serial, 'not connected')}).")
        return serial
    ready = [s for s, state in states.items() if state == "device"]
    if len(ready) == 1:
        return ready[0]
    if ready:
        raise InstallError("Several phones are connected; pick one with --serial: " + ", ".join(ready))
    if "unauthorized" in states.values():
        raise InstallError("The phone hasn't allowed this laptop: unlock it and accept 'Allow USB debugging?'.")
    raise InstallError("No phone found. Connect it by USB with USB debugging on (Settings > Developer options).")


def installed_version(adb: str, serial: str) -> str | None:
    """None: not installed. Raises if the phone can't be asked."""
    code, out = run_adb(adb, "-s", serial, "shell", "dumpsys", "package", APP_ID)
    if code != 0:
        raise InstallError(f"Could not read the app's version from the phone: {out}")
    match = re.search(r"^\s*versionName=(\S+)", out, re.MULTILINE)
    return match.group(1) if match else None


def install(adb: str, serial: str, apk: Path) -> str | None:
    """None when installed, else adb's output."""
    code, out = run_adb(adb, "-s", serial, "install", "-r", str(apk), timeout=180)
    return None if code == 0 and "Failure" not in out else out


# --- the command -----------------------------------------------------------------------------------

DATA_LOSS = ("Uninstalling deletes Rigsby's data on the phone: its sign-in, the saved unlock pattern, the Atlas "
             "settings and any rides not uploaded yet. Accessibility has to be turned on again.")


def cmd_install_app(args: argparse.Namespace) -> int:
    try:
        return _install_app(args)
    except InstallError as e:
        print(e)
        return 1


def _install_app(args: argparse.Namespace) -> int:
    adb = find_adb()
    serial = pick_device(adb, args.serial)
    release = latest_release()
    current = installed_version(adb, serial)
    print(f"Phone {serial}: Rigsby Android {current or 'not installed'}; latest release {release.version}")
    if current is not None:
        have, latest = parse_version(current), parse_version(release.version)
        if have is not None and have > latest:
            print("The phone has a newer version than the latest release; leaving it.")
            return 0
        if have == latest and not args.force:
            print("Already up to date (--force installs it again).")
            return 0
    if args.check:
        print("Run `rigsby install-app` to install it.")
        return 0

    with tempfile.TemporaryDirectory(prefix="rigsby-apk-") as tmp:
        print("Downloading…")
        apk = download(release, Path(tmp))
        print("Installing…")
        problem = install(adb, serial, apk)
        if problem and "INSTALL_FAILED_UPDATE_INCOMPATIBLE" in problem:
            print("The app on the phone is signed with a different key than this release, so Android refuses "
                  "to update it. It has to be uninstalled first.")
            print(DATA_LOSS)
            if not args.replace:
                print("Nothing was changed. To go ahead: rigsby install-app --replace")
                return 1
            if input("Uninstall and install the new one? Type 'yes' to proceed: ").strip().lower() != "yes":
                print("Nothing was changed.")
                return 1
            code, out = run_adb(adb, "-s", serial, "uninstall", APP_ID, timeout=60)
            if code != 0 or "Success" not in out:
                raise InstallError(f"Could not uninstall the old app: {out}")
            problem = install(adb, serial, apk)
            if problem:
                raise InstallError(f"The old app was uninstalled, but installing the new one failed: {problem}")
        elif problem:
            raise InstallError(f"Installing failed: {problem}")

    now = installed_version(adb, serial)
    if now is None:
        raise InstallError("adb reported success, but the app is not on the phone.")
    print(f"Installed Rigsby Android {now}. Open Rigsby on the phone and check that its accessibility service is on.")
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("install-app", help="install or update Rigsby Android on a connected phone (adb), "
                                           "from the latest GitHub release")
    p.add_argument("--serial", help="which phone, as `adb devices` names it (default: ANDROID_SERIAL, or the only one)")
    p.add_argument("--check", action="store_true", help="only compare the phone's version with the latest release")
    p.add_argument("--force", action="store_true", help="install even if the phone already has the latest version")
    p.add_argument("--replace", action="store_true",
                   help="if the installed app is signed with a different key, uninstall it first (asks; deletes "
                        "the app's data)")
    p.set_defaults(func=cmd_install_app)
