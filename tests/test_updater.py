"""`rigsby update` (updater.py)."""
import json
import sys

import pytest

from rigsby_client import updater as up
from rigsby_client.cli import build_parser

RECEIPT = '[tool]\nrequirements = [{ name = "rigsby", extras = ["voice", "whisper"], specifier = "==0.3.2" }]\n'


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A uv tool install whose `uv` sets the version to w.new."""
    class W:
        ran, version, new, folder, text, fail = [], "0.3.2", "0.3.9", None, RECEIPT, False
    w = W()
    w.ran = []

    def run(cmd):
        w.ran.append(cmd)
        if w.fail:
            raise up.UpdateError("failed")
        if cmd[0] == "uv":
            w.version = w.new
    monkeypatch.setattr(up, "find_uv", lambda: "uv")
    monkeypatch.setattr(up, "run", run)
    monkeypatch.setattr(up, "versions", lambda: {"rigsby": w.version})
    monkeypatch.setattr(up, "checkout", lambda: w.folder)
    monkeypatch.setattr(up, "receipt", lambda: w.text)
    monkeypatch.setattr(up, "latest", lambda: "0.3.9")
    return w


def update(*argv):
    args = build_parser().parse_args(["update", *argv])
    return args.func(args)


def test_not_a_uv_install_is_left_alone(world, capsys):
    world.text = None
    assert update() == 1 and world.ran == [] and "pip install -U rigsby" in capsys.readouterr().out


def test_a_pinned_install_is_explained(world, capsys):
    world.new = "0.3.2"
    assert update() == 0
    assert 'uv tool install --force "rigsby[voice,whisper]"' in capsys.readouterr().out


def test_up_to_date(world, capsys, monkeypatch):
    world.new = "0.3.2"
    monkeypatch.setattr(up, "latest", lambda: "0.3.2")
    assert update() == 0 and "--force" not in capsys.readouterr().out


def test_versions_compare_as_numbers():
    assert up.newer("0.3.10", "0.3.9") and not up.newer("0.3.9", "0.3.10") and not up.newer("0.4.0rc1", "0.3.0")


def test_requirement_without_extras():
    assert up.requirement('requirements = [{ name = "rigsby" }]') == "rigsby"


@pytest.fixture
def background(monkeypatch):
    from rigsby_client import daemon

    class B:
        state, calls, started = {"pid": 1, "args": ["--no-watch"]}, [], (2, "Started")
    b = B()
    b.calls = []
    monkeypatch.setattr(daemon, "running", lambda: b.state)
    monkeypatch.setattr(daemon, "stop", lambda: b.calls.append("stop"))
    monkeypatch.setattr(daemon, "spawn", lambda args: b.calls.append(args) or b.started)
    monkeypatch.setattr(sys, "platform", "darwin")
    return b


def test_updates_then_restarts_with_the_same_options(world, background, capsys):
    assert update() == 0
    assert world.ran[0][:4] == ["uv", "tool", "upgrade", "rigsby"]
    assert background.calls == ["stop", ["--no-watch"]] and "0.3.2 -> 0.3.9" in capsys.readouterr().out


def test_nothing_is_restarted_when_nothing_changed_or_it_failed(world, background):
    world.new = "0.3.2"
    assert update() == 0 and background.calls == []
    world.fail = True
    assert update() == 1 and background.calls == []


def test_not_started_if_it_wasnt_running(world, background):
    background.state = None
    assert update() == 0 and background.calls == []


def test_a_failed_restart_is_an_error(world, background):
    background.started = (None, "stopped right away")
    assert update() == 1


def test_a_checkout_is_told_how(world, background, tmp_path, capsys):
    world.folder = tmp_path
    assert update() == 1 and world.ran == [] and "git pull" in capsys.readouterr().out


def test_on_windows_the_update_waits_for_rigsby_to_end(world, background, monkeypatch):
    opened = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(up.shutil, "which", lambda name: None)
    monkeypatch.setattr(up.subprocess, "Popen", lambda cmd, **kw: opened.append(cmd))
    assert update() == 0
    assert world.ran == [] and background.calls == ["stop"]
    script = opened[0][-1]
    assert script.index("Wait-Process") < script.index("'upgrade'") < script.index("rigsby_client start '--no-watch'")


def test_windows_quoting():
    script = up.windows_script("C:\\it's\\uv.exe", None, [5])
    assert "'C:\\it''s\\uv.exe'" in script and "rigsby_client start" not in script


def test_the_checkout_comes_from_the_install_record(monkeypatch, tmp_path):
    class Dist:
        def __init__(self, text): self.text = text
        def read_text(self, name): return self.text
    monkeypatch.setattr(up.metadata, "distribution", lambda n: Dist(json.dumps({"url": tmp_path.as_uri()})))
    assert up.checkout() == tmp_path
    monkeypatch.setattr(up.metadata, "distribution", lambda n: Dist(None))
    assert up.checkout() is None
