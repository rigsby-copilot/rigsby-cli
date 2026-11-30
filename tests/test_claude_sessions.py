"""Claude Code sessions the user started, read from transcripts like the ones Claude Code writes."""

import json
import os
import time
import uuid
from datetime import datetime, timezone

import pytest

from rigsby_core.channel import RemoteError
from rigsby_client import claude_sessions
from rigsby_client.claude_sessions import ClaudeSessions, job_sessions, new_session_id
from rigsby_client.jobs import LaptopJobs
from rigsby_client.portal.server import RemoteBackend

SID = "11111111-2222-4333-8444-555555555555"


class Transcript:
    def __init__(self, directory, session_id=SID, ago=0.0):
        self.path = directory / "projects" / "-code-app" / f"{session_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ago = ago

    def add(self, **record):
        at = datetime.fromtimestamp(time.time() - self.ago, timezone.utc).isoformat().replace("+00:00", "Z")
        with open(self.path, "a") as f:
            f.write(json.dumps({"timestamp": at, "cwd": "/code/app", "entrypoint": "claude-vscode",
                                "isSidechain": False, **record}, separators=(",", ":")) + "\n")
        return self

    def user(self, content, **extra):
        return self.add(type="user", message={"role": "user", "content": content}, **extra)

    def says(self, text, stop="end_turn"):
        return self.add(type="assistant", message={"content": [{"type": "text", "text": text}], "stop_reason": stop})

    def tool(self, command):
        return self.add(type="assistant", message={"stop_reason": "tool_use", "content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": command}}]})


def only(sessions):
    sessions.poll()
    entries = sessions.entries()
    assert len(entries) == 1
    return entries[0]


def live(directory, status):
    (directory / "sessions").mkdir(exist_ok=True)
    (directory / "sessions" / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": SID, "status": status}))


def test_a_session_runs_answers_and_runs_again(tmp_path):
    t, s = Transcript(tmp_path), ClaudeSessions(tmp_path)
    t.user([{"type": "text", "text": "<ide_opened_file>x.py</ide_opened_file>"}, {"type": "text", "text": "fix the login"}],
           origin={"kind": "human"})
    t.tool("pytest -q")
    e = only(s)
    assert (e["status"], e["prompt"], e["progress"]) == ("running", "fix the login", "Bash: pytest -q")
    assert e["created_by"] == "Claude Code · VS Code" and e["folder"] == "/code/app" and e["origin"] == "direct"
    t.user([{"type": "tool_result", "content": "ok"}]).says("Fixed.").add(type="ai-title", aiTitle="Login fix")
    e = only(s)
    assert (e["status"], e["result"], e["title"], e["prompts"]) == ("done", "Fixed.", "Login fix", 1) and e["finished_at"]
    t.user("now the docs")
    e = only(s)
    assert (e["status"], e["prompt"], e["last_prompt"]) == ("running", "fix the login", "now the docs")


def test_poll_says_when_something_changed(tmp_path):
    t, s = Transcript(tmp_path), ClaudeSessions(tmp_path)
    assert not s.poll()
    t.user("hi")
    assert s.poll() and not s.poll()
    t.says("hello")
    assert s.poll()


def test_a_half_written_line_is_read_once_complete(tmp_path):
    t, s = Transcript(tmp_path).user("hi"), ClaudeSessions(tmp_path)
    t.says("hello")
    whole = t.path.read_bytes()
    t.path.write_bytes(whole[:-20])
    assert only(s)["status"] == "running"
    t.path.write_bytes(whole)
    assert only(s)["status"] == "done"


def test_what_is_not_a_prompt(tmp_path):
    t, s = Transcript(tmp_path), ClaudeSessions(tmp_path)
    t.user("<system-reminder>x</system-reminder>").user("caveat", isMeta=True).user("summary", isCompactSummary=True)
    t.user("sub", isSidechain=True).user("report", origin={"kind": "peer"}).user("<command-name>/cost</command-name>")
    s.poll()
    assert s.entries() == []
    t.user("<command-name>/review</command-name><command-args>12</command-args>").says("Looks good.")
    assert (only(s)["prompt"], only(s)["status"]) == ("/review 12", "done")


def test_interrupted_failed_and_closed(tmp_path):
    t, s = Transcript(tmp_path).user("hi"), ClaudeSessions(tmp_path)
    t.user([{"type": "text", "text": "[Request interrupted by user]"}])
    assert only(s)["status"] == "interrupted"
    t.user("again").add(type="assistant", isApiErrorMessage=True,
                        message={"model": "<synthetic>", "content": [{"type": "text", "text": "API Error: 529"}]})
    assert (only(s)["status"], only(s)["error"]) == ("failed", "API Error: 529")


def test_a_session_that_just_stops_is_checked_against_what_is_open(tmp_path):
    Transcript(tmp_path, ago=20 * 60).user("long one").tool("sleep 9999")
    s = ClaudeSessions(tmp_path)
    assert only(s)["status"] == "interrupted"       # no such session is open
    live(tmp_path, "busy")
    assert only(s)["status"] == "running"
    live(tmp_path, "idle")
    assert only(s)["status"] == "interrupted"


def test_rigsbys_own_jobs_are_not_listed_twice(tmp_path):
    marked, old = new_session_id(), str(uuid.uuid4())
    assert str(uuid.UUID(marked)) == marked
    (tmp_path / "abc.log").write_text(json.dumps({"type": "system", "subtype": "init", "session_id": old}) + "\n")
    for sid in (marked, old, SID):
        Transcript(tmp_path, sid).user("hi")
    s = ClaudeSessions(tmp_path, ignore=job_sessions(tmp_path))
    assert only(s)["session_id"] == SID


def test_job_command_uses_a_recognisable_session(monkeypatch):
    from rigsby_core.models.job import Job

    cmd = LaptopJobs(access=lambda: (True, ""), binary=lambda: "claude").command(Job.new("x"))
    assert cmd[cmd.index("--session-id") + 1].startswith(claude_sessions.RIGSBY_PREFIX)


def test_what_was_said_stays_on_this_laptop(tmp_path):
    Transcript(tmp_path).user("secret plan " + "x" * 500).says("the secret answer").user("second secret").tool("cat secret")
    jobs = LaptopJobs(access=lambda: (True, ""), directory=tmp_path / "jobs")
    jobs.sessions = ClaudeSessions(tmp_path)
    jobs.sessions.poll()
    [sent] = jobs.h_list({})
    assert len(sent["prompt"]) <= 200 and "laptop" not in sent
    assert not (sent["result"] or sent["last_prompt"] or sent["progress"] or sent["error"])
    with pytest.raises(RemoteError) as e:
        jobs.h_cancel({"id": sent["id"]})
    assert e.value.kind == "direct_session"


def test_the_portal_shows_this_laptops_sessions_in_full_and_keeps_others(tmp_path):
    Transcript(tmp_path).user("the whole prompt").says("the answer").add(type="ai-title", aiTitle="Title")
    jobs = LaptopJobs(access=lambda: (True, ""), directory=tmp_path / "jobs")
    jobs.sessions = ClaudeSessions(tmp_path)
    jobs.sessions.poll()

    class Link:
        settings = type("S", (), {"key_id": "me"})()

        def request(self, method, params, timeout):
            mine = [{**j, "laptop": "me", "laptop_name": "mac"} for j in jobs.h_list({})]
            return {"jobs": mine + [{"id": "o1", "laptop": "other", "origin": "direct", "updated_at": 1}], "laptops": []}

    Link.jobs = jobs
    got = RemoteBackend(Link()).jobs()["jobs"]
    assert (got[0]["prompt"], got[0]["result"], got[0]["laptop_name"]) == ("the whole prompt", "the answer", "mac")
    assert [o["id"] for o in jobs.others()] == ["o1"]


def test_it_can_be_turned_off(monkeypatch):
    assert claude_sessions.enabled()
    monkeypatch.setenv("RIGSBY_CLAUDE_SESSIONS", "0")
    assert not claude_sessions.enabled()
