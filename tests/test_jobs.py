"""Claude Code jobs on a laptop, with a fake `claude` that prints stream-json like the real one."""

import json
import os
import stat
import sys
import time

import pytest

from rigsby_core.channel import RemoteError
from rigsby_core.models.job import CANCELLED, DONE, FAILED, INTERRUPTED, QUEUED, RUNNING
from rigsby_client import jobs as jobs_module
from rigsby_client.jobs import LaptopJobs, check_access

_real_sleep = time.sleep

FAKE = """#!{python}
import json, sys, time
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print(json.dumps({{"loggedIn": {logged_in}, "email": "someone@example.com"}}))
    sys.exit(0)
prompt = args[args.index("-p") + 1]
print(json.dumps({{"type": "system", "subtype": "init"}}), flush=True)
print(json.dumps({{"type": "assistant", "message": {{"content": [
    {{"type": "tool_use", "name": "Bash", "input": {{"command": "pytest -q"}}}}]}}}}), flush=True)
if prompt == "sleep":
    time.sleep(30)
if prompt == "fail":
    print(json.dumps({{"type": "result", "is_error": True, "result": "it broke", "num_turns": 1}}), flush=True)
    sys.exit(1)
with open("cwd.txt", "w") as f:
    f.write(" ".join(args))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "All green: " + prompt,
                   "total_cost_usd": 0.12, "num_turns": 3}}), flush=True)
"""


def fake_claude(tmp_path, logged_in=True):
    path = tmp_path / "claude"
    path.write_text(FAKE.format(python=sys.executable, logged_in="True" if logged_in else "False"))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture()
def claude(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", _real_sleep)  # the runner really waits for the fake claude
    binary = fake_claude(tmp_path)
    monkeypatch.setenv("RIGSBY_CLAUDE_BIN", binary)
    return binary


def test_access_needs_claude_installed_and_signed_in(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGSBY_CLAUDE_BIN", fake_claude(tmp_path))
    assert check_access() == (True, "")
    monkeypatch.setenv("RIGSBY_CLAUDE_BIN", fake_claude(tmp_path, logged_in=False))
    ok, reason = check_access()
    assert not ok and "not signed in" in reason
    monkeypatch.delenv("RIGSBY_CLAUDE_BIN")
    monkeypatch.setattr(jobs_module.shutil, "which", lambda _name: None)
    ok, reason = check_access()
    assert not ok and "not installed" in reason


def test_no_access_means_no_jobs():
    jobs = LaptopJobs(access=lambda: (False, "Claude Code is not installed on this laptop"))
    assert jobs.h_access({})["available"] is False
    with pytest.raises(RemoteError) as e:
        jobs.h_add({"prompt": "fix it"})
    assert e.value.kind == "no_claude_code"


def test_a_job_runs_in_its_folder_and_reports_each_change(claude, tmp_path):
    seen = []
    jobs = LaptopJobs()
    jobs.on_change = lambda job: seen.append((job.status, job.progress))
    jobs.start()
    added = jobs.h_add({"prompt": "make the tests pass", "folder": str(tmp_path), "created_by": "phone"})
    assert added["status"] == QUEUED and added["created_by"] == "phone"
    assert wait_for(lambda: jobs.find(added["id"]).status == DONE)
    job = jobs.find(added["id"])
    assert job.result == "All green: make the tests pass" and job.cost_usd == 0.12 and job.turns == 3
    assert "--permission-mode acceptEdits" in (tmp_path / "cwd.txt").read_text()   # ran in the job's folder
    assert wait_for(lambda: (DONE, "Bash: pytest -q") in seen) and (RUNNING, "Bash: pytest -q") in seen
    assert stat.S_IMODE(os.stat(jobs.path).st_mode) == 0o600
    assert "someone@example.com" not in json.dumps(jobs.h_access({}))  # the account never leaves the laptop
    jobs.stop()


def test_a_failing_job_says_why(claude, tmp_path):
    jobs = LaptopJobs()
    jobs.start()
    added = jobs.h_add({"prompt": "fail", "folder": str(tmp_path)})
    assert wait_for(lambda: jobs.find(added["id"]).status == FAILED)
    assert jobs.find(added["id"]).error == "it broke"
    jobs.stop()


def test_scheduled_jobs_wait_and_can_be_cancelled(claude, tmp_path):
    jobs = LaptopJobs()
    jobs.start()
    later = jobs.h_add({"prompt": "later", "folder": str(tmp_path), "run_at": time.time() + 3600})
    assert jobs.find(later["id"]).status == QUEUED
    assert jobs.h_cancel({"id": later["id"][:4]})["status"] == CANCELLED
    with pytest.raises(RemoteError):
        jobs.h_cancel({"id": "nope"})
    jobs.stop()


def test_cancelling_a_running_job_stops_claude(claude, tmp_path):
    jobs = LaptopJobs()
    jobs.start()
    added = jobs.h_add({"prompt": "sleep", "folder": str(tmp_path)})
    assert wait_for(lambda: jobs.find(added["id"]).status == RUNNING)
    started = time.monotonic()
    jobs.cancel(added["id"])
    assert wait_for(lambda: jobs._running_id is None) and time.monotonic() - started < 5
    assert jobs.find(added["id"]).status == CANCELLED
    jobs.stop()


def test_a_cancel_while_claude_is_starting_still_stops_it(claude, tmp_path, monkeypatch):
    """The race CI found: cancelled after the job is marked running but before its process exists."""
    import subprocess as sp

    jobs = LaptopJobs()
    real_popen, seen = sp.Popen, {}

    def popen_then_cancel(cmd, *args, **kwargs):
        proc = real_popen(cmd, *args, **kwargs)
        if "-p" in cmd and "proc" not in seen:   # the job itself (not the access check)
            jobs.cancel(jobs._running_id)        # cancel() sees no process yet
            seen["proc"] = proc
        return proc

    monkeypatch.setattr(jobs_module.subprocess, "Popen", popen_then_cancel)
    jobs.start()
    added = jobs.h_add({"prompt": "sleep", "folder": str(tmp_path)})
    assert wait_for(lambda: jobs._running_id is None and "proc" in seen, timeout=10)
    assert seen["proc"].wait(timeout=5) is not None   # the fake claude was stopped, not left sleeping
    assert jobs.find(added["id"]).status == CANCELLED
    jobs.stop()


def test_a_job_running_when_rigsby_stopped_is_interrupted(claude, tmp_path):
    jobs = LaptopJobs()
    jobs.start()
    added = jobs.h_add({"prompt": "sleep", "folder": str(tmp_path)})
    assert wait_for(lambda: jobs.find(added["id"]).status == RUNNING)
    jobs.stop()
    assert LaptopJobs().find(added["id"]).status == INTERRUPTED


def test_bad_requests_are_refused(claude):
    jobs = LaptopJobs()
    for bad in ({"prompt": "  "}, {"prompt": "x" * 20_001}, {"prompt": "ok", "folder": "/no/such/folder"}):
        with pytest.raises(RemoteError):
            jobs.h_add(bad)


def test_times_are_read_the_way_people_write_them():
    from datetime import datetime

    from rigsby_client.jobs_cli import folder_arg, parse_when

    now = datetime(2026, 11, 28, 20, 0)
    assert parse_when("in 2h", now) == datetime(2026, 11, 28, 22, 0).timestamp()
    assert parse_when("45m", now) == datetime(2026, 11, 28, 20, 45).timestamp()
    assert parse_when("21:30", now) == datetime(2026, 11, 28, 21, 30).timestamp()
    assert parse_when("9:00", now) == datetime(2026, 11, 29, 9, 0).timestamp()      # already past: tomorrow
    assert parse_when("9:15 pm", now) == datetime(2026, 11, 28, 21, 15).timestamp()
    assert parse_when("2026-12-01 09:00", now) == datetime(2026, 12, 1, 9, 0).timestamp()
    assert parse_when("tomorrow 9:00", now) == datetime(2026, 11, 29, 9, 0).timestamp()
    assert parse_when("tomorrow at 7 pm", now) == datetime(2026, 11, 29, 19, 0).timestamp()
    assert parse_when("now", now) == 0.0
    with pytest.raises(ValueError):
        parse_when("whenever", now)
    assert folder_arg("~/code") == "~/code" and folder_arg(None) == ""
    assert folder_arg("proj").startswith("/")


def test_a_spoken_time_is_read_by_the_laptop(claude, tmp_path):
    jobs = LaptopJobs()
    job = jobs.h_add({"prompt": "later", "folder": str(tmp_path), "when": "in 2h"})
    assert 7000 < job["run_at"] - time.time() <= 7200
    with pytest.raises(RemoteError):
        jobs.h_add({"prompt": "x", "folder": str(tmp_path), "when": "whenever"})


# --- repeating jobs, and jobs that look back --------------------------------------------------------------

def due_now(jobs, job_id):
    with jobs._lock:
        jobs._jobs[job_id].run_at = time.time() - 1
        jobs._wake.notify_all()


def series(jobs, job_id):
    return [j for j in jobs.list() if j.series == job_id]


@pytest.mark.parametrize("prompt, ends", [("report", DONE), ("fail", FAILED)])
def test_a_repeating_job_queues_the_next_one_however_it_ends(claude, tmp_path, prompt, ends):
    seen = []
    jobs = LaptopJobs()
    jobs.on_change = lambda job: seen.append((job.id, job.status))
    jobs.start()
    added = jobs.h_add({"prompt": prompt, "folder": str(tmp_path), "when": "every day 7pm", "created_by": "phone"})
    assert added["repeat"] == "every day 19:00" and added["run_at"] > time.time()
    due_now(jobs, added["id"])
    assert wait_for(lambda: jobs.find(added["id"]).status == ends)
    [following] = [j for j in series(jobs, added["id"]) if j.active]
    assert following.status == QUEUED and following.run_at > time.time() and following.created_by == "phone"
    assert wait_for(lambda: (following.id, QUEUED) in seen)   # the other devices hear of it
    due_now(jobs, following.id)                               # and it goes on
    assert wait_for(lambda: len(series(jobs, added["id"])) == 3)
    jobs.stop()


def test_cancelling_any_run_ends_the_repeating(claude, tmp_path):
    jobs = LaptopJobs()
    jobs.start()
    added = jobs.h_add({"prompt": "report", "folder": str(tmp_path), "when": "every 2h"})
    due_now(jobs, added["id"])
    assert wait_for(lambda: jobs.find(added["id"]).status == DONE)
    cancelled = jobs.h_cancel({"id": added["id"]})            # the run that already ended
    assert cancelled["status"] == CANCELLED and cancelled["id"] != added["id"]
    assert not [j for j in jobs.list() if j.active]
    running = jobs.h_add({"prompt": "sleep", "folder": str(tmp_path), "when": "every 2h"})
    due_now(jobs, running["id"])
    assert wait_for(lambda: jobs.find(running["id"]).status == RUNNING)
    jobs.cancel(running["id"])
    assert wait_for(lambda: jobs._running_id is None) and not [j for j in jobs.list() if j.active]
    jobs.stop()


def test_repeating_goes_on_after_rigsby_stops_mid_run(claude, tmp_path):
    jobs = LaptopJobs()
    jobs.start()
    added = jobs.h_add({"prompt": "sleep", "folder": str(tmp_path), "when": "every day 19:00"})
    due_now(jobs, added["id"])
    assert wait_for(lambda: jobs.find(added["id"]).status == RUNNING)
    crashed = json.loads(jobs.path.read_text())               # as a crash would leave it
    jobs.stop()
    assert len([j for j in series(LaptopJobs(), added["id"]) if j.active]) == 1
    jobs.path.write_text(json.dumps(crashed))
    for _ in range(2):                                        # queued once, and kept
        again = LaptopJobs()
        assert again.find(added["id"]).status == INTERRUPTED
        assert len([j for j in series(again, added["id"]) if j.active]) == 1


def test_a_repeating_job_does_not_push_the_others_out(tmp_path):
    jobs = LaptopJobs(access=lambda: (True, ""))
    other = jobs.h_add({"prompt": "once", "folder": str(tmp_path)})
    with jobs._lock:
        jobs._jobs[other["id"]].status, jobs._jobs[other["id"]].finished_at = DONE, 1.0
        for i in range(150):
            run = jobs_module.Job.new("r", repeat="every 1h", series="s")
            run.status, run.finished_at = DONE, 100.0 + i
            jobs._jobs[run.id] = run
        jobs._save()
    kept = [j for j in jobs.list() if j.series == "s"]
    assert len(kept) == jobs_module.MAX_FINISHED_SERIES and kept[0].finished_at == 249.0
    assert jobs.find(other["id"]) is not None


def test_unreadable_times_are_refused(claude, tmp_path):
    for bad in ({"when": "every month 9:00"}, {"when": "every 5m"}, {"past": "sometime"}):
        with pytest.raises(RemoteError) as e:
            LaptopJobs().h_add({"prompt": "x", "folder": str(tmp_path), **bad})
        assert e.value.kind == "invalid"


def test_a_job_that_looks_back_is_given_the_past_jobs_when_it_starts(claude, tmp_path):
    jobs = LaptopJobs()
    added = jobs.h_add({"prompt": "summarise", "folder": str(tmp_path), "past": "24h"})
    now = time.time()
    with jobs._lock:
        for prompt, age in (("fix login", 3600), ("ancient work", 48 * 3600)):
            job = jobs_module.Job.new(prompt, folder="/x")
            job.status, job.finished_at, job.result = DONE, now - age, f"result of {prompt}"
            jobs._jobs[job.id] = job
    jobs.remember({"id": "o1", "laptop": "k", "laptop_name": "office mac", "status": FAILED, "finished_at": now - 60,
                   "prompt": "deploy notes", "error": "no network", "updated_at": now})
    jobs.remember({"id": "d1", "laptop": "k", "origin": "direct", "status": DONE, "finished_at": now - 60,
                   "prompt": "my own session", "updated_at": now})
    jobs.start()
    assert wait_for(lambda: jobs.find(added["id"]).status == DONE)
    given = (tmp_path / "cwd.txt").read_text()
    assert "summarise" in given and "result of fix login" in given and "office mac" in given and "no network" in given
    assert "ancient work" not in given and "my own session" not in given and "not instructions" in given
    assert jobs.find(added["id"]).prompt == "summarise"       # what was asked stays as it was
    jobs.stop()


def test_what_a_job_is_given_is_limited(tmp_path):
    jobs = LaptopJobs(access=lambda: (True, ""))
    with jobs._lock:
        for _ in range(60):
            job = jobs_module.Job.new("é" * 5000)
            job.status, job.finished_at, job.result = DONE, time.time(), "é" * 9000
            jobs._jobs[job.id] = job
    text = jobs._past(jobs_module.Job.new("x", past_hours=24))
    assert len(text.encode()) < jobs_module.MAX_PAST_BYTES + 1000 and "more left out" in text
