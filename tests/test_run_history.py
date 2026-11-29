"""Run history kept on the laptop (run_history.py), filled by the server's relay."""
from rigsby_core import crypto
from rigsby_core.channel import RemoteError
import pytest

from rigsby_client.run_history import MAX_RUNS, RunHistory


def history(tmp_path):
    return RunHistory(lambda: tmp_path / "runs")


def test_stored_runs_are_listed_newest_first_with_screenshots(tmp_path):
    h = history(tmp_path).handlers()
    h["runs.store"]({"id": "20261101-090000", "task": {"objective": "older", "steps": [{}]}})
    h["runs.store"]({"id": "20261102-090000", "task": {"objective": "newer"}})
    h["runs.shot"]({"id": "20261102-090000", "name": "step_01.png", "data_b64": crypto.b64(b"\x89PNG")})
    hist = history(tmp_path)
    assert [r["objective"] for r in hist.list_runs()] == ["newer", "older"]
    assert hist.list_runs()[1]["step_count"] == 1
    assert hist.read_run("20261102-090000")["screenshots"] == ["step_01.png"]
    assert h["runs.index"]({}) == {"ids": ["20261102-090000", "20261101-090000"]}
    assert h["runs.fetch"]({"id": "20261102-090000"}) == {"task": {"objective": "newer"}, "shots": ["step_01.png"]}
    assert crypto.unb64(h["runs.fetch_shot"]({"id": "20261102-090000", "name": "step_01.png"})["data_b64"]) == b"\x89PNG"


def test_paths_outside_the_history_are_refused(tmp_path):
    h = history(tmp_path).handlers()
    with pytest.raises(RemoteError):
        h["runs.store"]({"id": "../../etc", "task": {}})
    h["runs.store"]({"id": "20261102-090000", "task": {}})
    with pytest.raises(RemoteError):
        h["runs.shot"]({"id": "20261102-090000", "name": "../x.png", "data_b64": ""})
    assert history(tmp_path).screenshot("20261102-090000", "task.json") is None
    assert h["runs.fetch"]({"id": "nope"}) is None


def test_only_the_newest_runs_are_kept(tmp_path):
    hist = history(tmp_path)
    for i in range(MAX_RUNS + 2):
        hist.store(f"2026{(i // 28) % 12 + 1:02d}{i % 28 + 1:02d}-090000", {"objective": str(i)})
    assert len(hist.ids(10_000)) == MAX_RUNS
