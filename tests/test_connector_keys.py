import json
import os
import stat

import pytest

from rigsby_client import connector_keys as keys

USER, BOT, APP = "xoxp-1111-2222-usersecret", "xoxb-1111-2222-botsecret", "xapp-1-A111-2222-appsecret"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGSBY_HOME", str(tmp_path))
    return tmp_path


def test_keys_are_kept_private_and_lent_as_saved():
    keys.set_slack(user_token=USER, bot_token=BOT, app_token=APP)
    keys.set_signoff("sent by Rigsby")
    keys.set_github(token="ghp_abc123", default_repo="o/r")
    keys.set_atlas("https://atlas.example.com/", "tok")
    assert stat.S_IMODE(os.stat(keys.path()).st_mode) == 0o600
    assert keys.for_server() == {
        "slack": {"user_token": USER, "bot_token": BOT, "signoff": "sent by Rigsby"},   # never the app token
        "github": {"token": "ghp_abc123", "default_repo": "o/r"},
        "atlas": {"url": "https://atlas.example.com", "token": "tok"},
    }
    assert keys.slack_app_token() == APP
    described = "\n".join(keys.describe())
    assert "user, bot, app tokens set" in described and "o/r" in described
    assert "secret" not in described and "ghp_abc123" not in described and "tok\n" not in described + "\n"


@pytest.mark.parametrize("call", [
    lambda: keys.set_slack(user_token=BOT),                    # the wrong kind
    lambda: keys.set_slack(app_token=APP),                     # nothing to send with
    lambda: keys.set_slack(bot_token="xoxb-short"),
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


def test_tokens_can_be_set_one_at_a_time_and_removed():
    keys.set_slack(bot_token=BOT)
    keys.set_slack(user_token=USER, bot_token="")              # Enter keeps the bot token
    assert keys.for_server()["slack"] == {"bot_token": BOT, "user_token": USER}
    assert keys.slack_app_token() == ""
    assert keys.remove("slack") and "slack" not in keys.for_server()
    keys.set_github(token="ghp_abc123")
    assert keys.forget() and keys.for_server() == {} and not keys.forget()


def test_a_damaged_file_lends_nothing(home):
    keys.path().parent.mkdir(parents=True, exist_ok=True)
    keys.path().write_text("{not json")
    assert keys.for_server() == {}
    keys.path().write_text(json.dumps({"slack": "x", "other": {"a": 1}}))
    assert keys.for_server() == {}
