"""One profile's keys and name never reach another's; approvals survive a log that can't print them; `rigsby portal`."""
import io
import json
import os
import threading
import webbrowser

import pytest

from rigsby_client import cli, connector_keys as keys, daemon, profile_store
from rigsby_client.server_link import load_settings, save_settings
from rigsby_client.voice.ui import OverlayUI

KEY = b"k" * 32
USER = "xoxp-1111-2222-usersecret"


def sign_in(email, key=KEY):
    save_settings("wss://x", key, email, "Someone")


def written(seconds_before_sign_in):
    at = load_settings().paired_at - seconds_before_sign_in
    os.utime(keys.path(), (at, at))


def unowned():
    data = json.loads(keys.path().read_text())
    del data["owner"]
    keys.path().write_text(json.dumps(data))


def test_keys_are_only_used_by_the_profile_that_set_them():
    sign_in("rahul@example.com")
    keys.set_slack(user_token=USER)
    assert keys.for_server()["slack"]["user_token"] == USER
    assert "owner" not in keys.for_server()
    sign_in("priya@example.com")
    assert keys.for_server() == {} and "not set up" in keys.describe()[0]
    keys.set_github("ghp_priyas")
    assert set(keys.for_server()) == {"github"}


def test_older_keys_files_without_an_owner():
    sign_in("rahul@example.com")
    profile_store.root()
    keys.set_slack(user_token=USER)
    unowned()
    assert keys.load()                          # written since this sign-in
    sign_in("rahul@example.com")
    written(60)
    assert keys.load()                          # before it, but only one profile has used this laptop
    sign_in("priya@example.com")
    profile_store.root()
    written(60)
    assert keys.load() == {}                    # could be the other profile's


@pytest.mark.parametrize("email, kept, default_name", [
    ("priya@example.com", False, ""), ("Rahul@Example.com", True, "Someone")])
def test_setup_as_someone_else_drops_the_keys_and_the_name(monkeypatch, email, kept, default_name):
    from rigsby_client import server_link

    sign_in("rahul@example.com")
    keys.set_slack(user_token=USER)

    class Link:
        def request(self, *a, **k): return {}
        def close(self): pass

    offered = []
    monkeypatch.setattr(server_link, "enroll", lambda *a, **k: b"n" * 32)
    monkeypatch.setattr(cli.ServerLink, "open", lambda *a, **k: Link())
    monkeypatch.setattr(cli, "_ask_user_name", lambda given, current="": offered.append(current) or "New")
    monkeypatch.setattr(cli, "_phone_line", lambda status: "")
    monkeypatch.setattr(cli, "_server_forgets", lambda s: True)
    monkeypatch.setattr(cli, "_sync_memory", lambda **k: None)
    assert cli.main(["setup", "--email", email, "--server", "https://rigsby.example.com"]) == 0
    assert bool(keys.load()) is kept and keys.path().exists() is kept
    assert offered == [default_name]


def test_an_approval_is_shown_even_if_the_log_cant_print_it():
    log = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")   # what Windows gives a redirected log

    class Surface:
        shown = []

        def show(self, title, body="", *, tone="info", buttons=None, hide_after=None):
            self.shown.append(title)
            for b in buttons or []:
                if b.label == "Approve":
                    b.action()

        def hide(self): pass

    ui = OverlayUI(Surface(), threading.Event(), log=lambda m: print(m, file=log, flush=True))
    assert ui.confirm("github_run_workflow", ["starts a workflow"]) is True
    assert Surface.shown[0] == "Approve this?"


def test_output_never_raises_on_windows(monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(cli.sys, "stdout", out)
    cli._printable_output()
    print("⚠ → ✓", file=out, flush=True)
    assert "⚠ → ✓" in out.buffer.getvalue().decode("utf-8")


@pytest.mark.parametrize("state, opens, code", [
    ({"portal": "http://localhost:8766"}, True, 0),
    ({"portal": "http://localhost:8766"}, False, 1),
    ({"portal": None}, True, 1),
    (None, True, 1)])
def test_portal_command(monkeypatch, capsys, state, opens, code):
    opened = []
    monkeypatch.setattr(daemon, "running", lambda: state)
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or opens)
    assert cli.main(["portal"]) == code
    assert opened == ([state["portal"]] if state and state["portal"] else [])
    if opened:
        assert "http://localhost:8766" in capsys.readouterr().out
