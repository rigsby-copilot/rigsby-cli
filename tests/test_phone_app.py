"""`rigsby install-app` (phone_app.py): the latest GitHub release, adb, and never losing the app's data unasked."""
import hashlib
import json

import pytest

from rigsby_client import phone_app
from rigsby_client.cli import build_parser

APK = b"an apk"
SHA = hashlib.sha256(APK).hexdigest()
URL = phone_app.DOWNLOAD_PREFIX + "v0.3.10/rigsby-android-v0.3.10.apk"
INCOMPATIBLE = "adb: failed to install: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures do not match]"


def release_json(**asset):
    return {"tag_name": "v0.3.10", "assets": [
        {"name": "rigsby-android-v0.3.10.apk", "browser_download_url": URL, "digest": f"sha256:{SHA}", **asset}]}


class Phone:
    def __init__(self, version="0.3.9", devices="PHONE1\tdevice", incompatible=False):
        self.version, self.devices, self.incompatible, self.calls = version, devices, incompatible, []

    def adb(self, _adb, *args, timeout=30):
        if args == ("devices",):
            return 0, "List of devices attached\n" + self.devices
        rest = args[2:]
        self.calls.append(rest[0])
        if rest[0] == "shell":
            return 0, f"    versionName={self.version}" if self.version else "Unable to find package"
        if rest[0] == "uninstall":
            self.version, self.incompatible = None, False
            return 0, "Success"
        if self.incompatible:
            return 1, INCOMPATIBLE
        self.version = "0.3.10"
        return 0, "Success"


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.delenv("ANDROID_SERIAL", raising=False)

    def make(phone, data=None, apk=APK):
        monkeypatch.setattr(phone_app, "find_adb", lambda: "adb")
        monkeypatch.setattr(phone_app, "run_adb", phone.adb)
        monkeypatch.setattr(phone_app, "_get", lambda url, timeout: json.dumps(data or release_json()).encode()
                            if url == phone_app.LATEST_URL else apk)
        return phone
    return make


def run(*argv):
    args = build_parser().parse_args(["install-app", *argv])
    return args.func(args)


def test_updates_to_the_latest_release(setup, capsys):
    phone = setup(Phone("0.3.9"))  # 0.3.10 is newer, though it sorts before 0.3.9 as text
    assert run() == 0
    assert phone.version == "0.3.10"
    assert "Installed Rigsby Android 0.3.10" in capsys.readouterr().out


def test_installs_when_missing(setup):
    phone = setup(Phone(None))
    assert run() == 0 and phone.version == "0.3.10"


@pytest.mark.parametrize("version", ["0.3.10", "0.4.0"])
def test_up_to_date_or_newer_is_left_alone(setup, version):
    phone = setup(Phone(version))
    assert run() == 0 and "install" not in phone.calls


def test_force_reinstalls_the_same_version(setup):
    phone = setup(Phone("0.3.10"))
    assert run("--force") == 0 and "install" in phone.calls


def test_check_changes_nothing(setup):
    phone = setup(Phone("0.3.9"))
    assert run("--check") == 0 and "install" not in phone.calls


def test_a_corrupt_download_is_not_installed(setup, capsys):
    phone = setup(Phone(), apk=b"something else")
    assert run() == 1 and "install" not in phone.calls
    assert "SHA-256" in capsys.readouterr().out


@pytest.mark.parametrize("asset", [{"digest": None}, {"browser_download_url": "https://example.com/a.apk"},
                                   {"name": "notes.txt"}])
def test_an_unverifiable_release_is_refused(setup, asset):
    phone = setup(Phone(), release_json(**asset))
    assert run() == 1 and "install" not in phone.calls


def test_another_signing_key_never_uninstalls_unasked(setup, capsys):
    phone = setup(Phone(incompatible=True))
    assert run() == 1 and "uninstall" not in phone.calls
    assert "--replace" in capsys.readouterr().out


@pytest.mark.parametrize("answer, replaced", [("yes", True), ("", False), ("y", False)])
def test_replace_asks_before_uninstalling(setup, monkeypatch, answer, replaced):
    phone = setup(Phone(incompatible=True))
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)
    assert run("--replace") == (0 if replaced else 1)
    assert ("uninstall" in phone.calls) is replaced


def test_replace_doesnt_uninstall_when_an_update_works(setup):
    phone = setup(Phone("0.3.9"))
    assert run("--replace") == 0 and "uninstall" not in phone.calls


@pytest.mark.parametrize("devices, message", [
    ("", "No phone found"), ("A\tunauthorized", "Allow USB debugging"), ("A\tdevice\nB\tdevice", "--serial")])
def test_which_phone(setup, capsys, devices, message):
    setup(Phone(devices=devices))
    assert run() == 1 and message in capsys.readouterr().out


def test_serial_picks_the_phone(setup):
    setup(Phone(devices="A\tdevice\nB\tdevice"))
    assert run("--serial", "B") == 0
    assert run("--serial", "C") == 1
