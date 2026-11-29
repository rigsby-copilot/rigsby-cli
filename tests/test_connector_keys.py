import json
import os
import stat

import pytest

from rigsby_client import connector_keys as keys

HOOK = "https://hooks.slack.com/services/T0001/B0001/abcdefghijklmnop"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGSBY_HOME", str(tmp_path))
    return tmp_path


def test_keys_are_kept_private_and_lent_as_saved():
    assert keys.add_slack("#Launch Updates", HOOK) == "launch-updates"
    keys.set_signoff("sent by Rigsby")
    keys.set_github(token="ghp_abc123", default_repo="o/r")
    keys.set_atlas("https://atlas.example.com/", "tok")
    assert stat.S_IMODE(os.stat(keys.path()).st_mode) == 0o600
    assert keys.for_server() == {
        "slack": {"webhooks": {"launch-updates": HOOK}, "signoff": "sent by Rigsby"},
        "github": {"token": "ghp_abc123", "default_repo": "o/r"},
        "atlas": {"url": "https://atlas.example.com", "token": "tok"},
    }
    described = "\n".join(keys.describe())
    assert "launch-updates" in described and "o/r" in described
    assert HOOK not in described and "ghp_abc123" not in described and "tok\n" not in described + "\n"


@pytest.mark.parametrize("call", [
    lambda: keys.add_slack("team", "https://example.com/hook"),
    lambda: keys.add_slack("team", "http://hooks.slack.com/services/T/B/xxxxxxxxxx"),
    lambda: keys.add_slack("bad name!", HOOK),
    lambda: keys.set_github(token="two words"),
    lambda: keys.set_github(default_repo="o/r"),            # no token yet
    lambda: keys.set_atlas("http://127.0.0.1:8000", "tok"),
    lambda: keys.set_atlas("https://192.168.1.4", "tok"),
    lambda: keys.set_signoff("hi"),                          # no Slack yet
])
def test_bad_keys_are_refused(call):
    with pytest.raises(keys.KeysError):
        call()
    assert keys.for_server() == {}


def test_removing_and_signing_out():
    keys.add_slack("team", HOOK)
    keys.add_slack("launch", HOOK)
    assert keys.remove_slack("Team") and not keys.remove_slack("team")
    assert list(keys.for_server()["slack"]["webhooks"]) == ["launch"]
    assert keys.remove_slack("launch") and "slack" not in keys.for_server()
    keys.set_github(token="ghp_abc123")
    assert keys.forget() and keys.for_server() == {} and not keys.forget()


def test_a_damaged_file_lends_nothing(home):
    keys.path().parent.mkdir(parents=True, exist_ok=True)
    keys.path().write_text("{not json")
    assert keys.for_server() == {}
    keys.path().write_text(json.dumps({"slack": "x", "other": {"a": 1}}))
    assert keys.for_server() == {}
