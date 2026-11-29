import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rigsby_client import daemon
from rigsby_client.memory_repo import MemoryRepo
from rigsby_client.server_link import DEFAULT_SERVER_URL, display_url, server_url

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hatch_build  # noqa: E402


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGSBY_HOME", str(tmp_path))
    monkeypatch.delenv("RIGSBY_SERVER_URL", raising=False)
    return tmp_path


def test_server_url_is_fixed_at_build_time_and_overridable(monkeypatch):
    built = Path(daemon.__file__).with_name("_build.py")
    if not built.exists():
        assert server_url() == "wss://server.rigsby.rahulbaradol.in"
    monkeypatch.setenv("RIGSBY_SERVER_URL", "http://127.0.0.1:8771/")
    assert server_url() == "ws://127.0.0.1:8771"
    assert display_url("wss://server.rigsby.rahulbaradol.in") == DEFAULT_SERVER_URL


def test_build_hook_reads_env_then_dotenv_then_default(tmp_path, monkeypatch):
    pkg = tmp_path / "rigsby-cli"
    pkg.mkdir()
    (tmp_path / ".env").write_text("RIGSBY_SERVER_URL=https://outside.example\n")   # not this repository's
    assert hatch_build.server_url(pkg) == hatch_build.DEFAULT
    (pkg / ".env").write_text("SECRET=x\nexport RIGSBY_SERVER_URL='https://a.example'\n")
    assert hatch_build.server_url(pkg) == "https://a.example"
    monkeypatch.setenv("RIGSBY_SERVER_URL", "https://b.example")
    assert hatch_build.server_url(pkg) == "https://b.example"


def test_heartbeat_is_what_status_reads():
    assert daemon.running() is None
    beat = daemon.Heartbeat("background", ["--no-voice"])
    beat.update(connected=True, message="Connected")
    state = daemon.running()
    assert state["pid"] == os.getpid() and state["connected"] and state["args"] == ["--no-voice"]
    beat.close()
    assert daemon.running() is None


def test_a_state_file_from_a_dead_process_is_ignored():
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    daemon.state_path().parent.mkdir(parents=True)
    daemon.state_path().write_text(json.dumps({"pid": dead.pid, "started_at": time.time()}))
    assert daemon.running() is None
    assert daemon.stop() is False


def test_memory_age_and_last_sync(tmp_path):
    repo = MemoryRepo(tmp_path / "m").ensure()
    assert repo.last_changed() is None and repo.last_synced() is None
    repo.add_note("tea, not coffee")
    assert time.time() - repo.last_changed() < 60
    repo.mark_synced()
    assert time.time() - repo.last_synced() < 5
