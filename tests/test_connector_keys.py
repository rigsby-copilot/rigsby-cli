import json
import os
import stat

import pytest

from rigsby_client import connector_keys as keys
from rigsby_client.server_link import forget_settings, save_settings

USER, BOT, APP = "xoxp-1111-2222-usersecret", "xoxb-1111-2222-botsecret", "xapp-1-A111-2222-appsecret"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGSBY_HOME", str(tmp_path))
    save_settings("wss://rigsby.example", b"k" * 32, "you@example.com", "Asha")   # signed in
    return tmp_path


def test_no_keys_before_signing_in_to_the_rigsby_server():
    forget_settings()
    for call in (lambda: keys.set_slack(bot_token=BOT), lambda: keys.set_github(token="ghp_abc123"),
                 lambda: keys.set_atlas("https://atlas.example.com", "tok")):
        with pytest.raises(keys.KeysError, match="rigsby setup"):
            call()
    assert keys.for_server() == {}


def test_the_slack_app_is_named_after_you():
    manifest = keys.slack_manifest("Asha")
    assert manifest["display_information"] == {"name": "Asha (rigsby)", "description": "Asha's Rigsby, co-pilot"}
    assert manifest["features"]["bot_user"]["display_name"] == "Asha (rigsby)"
    assert manifest["features"]["assistant_view"]["assistant_description"] == "Asha's Rigsby, co-pilot"
    assert manifest["settings"]["socket_mode_enabled"]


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


def test_setup_asks_your_name_and_cli_refuses_keys_before_it(capsys, monkeypatch):
    from rigsby_client import cli
    from rigsby_client.server_link import load_settings, set_user_name

    set_user_name("")
    assert cli.main(["slack", "manifest"]) == 1 and "your name" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda prompt="": "n" if "again" in prompt else "  Asha   Rao ")
    assert cli.main(["setup"]) == 0
    assert load_settings().user_name == "Asha Rao"
    assert cli.main(["slack", "manifest"]) == 0 and '"name": "Asha Rao (rigsby)"' in capsys.readouterr().out
    forget_settings()
    assert cli.main(["github", "token"]) == 1 and "rigsby setup" in capsys.readouterr().out


def test_server_addresses_for_setup():
    from rigsby_client.server_link import clean_server_url

    assert clean_server_url("https://rigsby.example.com/") == "wss://rigsby.example.com"
    assert clean_server_url("rigsby.example.com:8770") == "wss://rigsby.example.com:8770"   # encrypted by default
    assert clean_server_url("wss://rigsby.example.com/ws/laptop") == "wss://rigsby.example.com"
    for local in ("http://localhost:8770", "ws://127.0.0.1:8770", "http://192.168.1.5:8770", "ws://mac.local:8770"):
        assert clean_server_url(local).startswith("ws://")
    for bad in ("http://rigsby.example.com", "ws://8.8.8.8:8770", "", "https://user:pw@host", "https://host/path",
                "ftp://host"):
        with pytest.raises(ValueError):
            clean_server_url(bad)
