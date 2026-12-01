import json
import threading
import urllib.error
import urllib.request

import pytest

from rigsby_core.models.action import Action
from rigsby_core.models.task import Step, StepResult, Task, TaskStatus
from rigsby_client.portal.hub import PRESENCE_TTL, Hub, MirrorSurface
from rigsby_client.portal.server import MemoryConflict, PortalServer
from rigsby_client.voice.ui import Button, OverlayUI


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class FakeOverlay:
    def __init__(self):
        self.calls = []

    def show(self, title, body="", *, tone="info", buttons=None, hide_after=None):
        self.calls.append(("show", title, hide_after))

    def set_title(self, title):
        self.calls.append(("title", title))

    def hide(self):
        self.calls.append(("hide",))


# Hub and mirror -----------------------------------------------------------------

def test_panel_is_mirrored_and_buttons_work_from_the_portal():
    hub, overlay = Hub(), FakeOverlay()
    surface = MirrorSurface(overlay, hub)
    pressed = []
    surface.show("Approve this?", "send message", tone="warn",
                 buttons=[Button("Deny", lambda: pressed.append("deny")), Button("Approve", lambda: pressed.append("ok"), True)])
    panel = hub.snapshot()[1]["panel"]
    assert panel["title"] == "Approve this?" and [b["label"] for b in panel["buttons"]] == ["Deny", "Approve"]
    assert overlay.calls == [("show", "Approve this?", None)]
    assert hub.press(panel["buttons"][1]["id"]) and pressed == ["ok"]
    surface.show("Next", "")
    assert not hub.press(panel["buttons"][0]["id"])  # stale buttons do nothing


def test_every_error_can_be_copied(monkeypatch):
    from rigsby_client import clipboard

    copied, done = [], threading.Event()
    monkeypatch.setattr(clipboard, "write", lambda text: (copied.append(text), done.set()))
    hub, overlay = Hub(), FakeOverlay()
    surface = MirrorSurface(overlay, hub)

    def press_copy():
        done.clear()
        button = hub.snapshot()[1]["panel"]["buttons"][0]
        assert button["label"] == "Copy error" and hub.press(button["id"]) and done.wait(5)
        return copied[-1]

    surface.show("Clipboard", "It's empty", tone="error", hide_after=3)
    assert press_copy() == "Clipboard: It's empty"
    assert surface._last[4] - surface.clock() > 10                 # time to click it
    surface.show("Microphone unavailable", "", tone="error")
    assert press_copy() == "Microphone unavailable"
    surface.show("Rigsby hit an error", "cut sho", tone="error", copy="ValueError: cut short", buttons=[Button("Dismiss", surface.hide)])
    assert press_copy() == "ValueError: cut short"
    assert [b["label"] for b in hub.snapshot()[1]["panel"]["buttons"]] == ["Copy error", "Dismiss"]
    surface.show("Done", "ok", tone="ok")
    assert hub.snapshot()[1]["panel"]["buttons"] == []


def test_a_failed_copy_does_not_break_the_panel(monkeypatch, capsys):
    from rigsby_client import clipboard
    from rigsby_client.portal import hub as hub_module

    def fail(_text):
        raise clipboard.ClipboardUnavailable("No clipboard tool found")

    monkeypatch.setattr(clipboard, "write", fail)
    hub_module.copy_text("x")
    for t in threading.enumerate():
        if t.name == "rigsby-copy":
            t.join(5)
    assert "Couldn't copy: No clipboard tool found" in capsys.readouterr().out


def test_overlay_still_shows_while_portal_focused():
    clock = Clock()
    hub, overlay = Hub(clock=clock), FakeOverlay()
    surface = MirrorSurface(overlay, hub, clock=clock)
    hub.presence(True)
    assert hub.snapshot()[1]["portal_focused"] is True
    surface.show("Rigsby asks", "Which account?", tone="warn")
    surface.set_title("Rigsby asks!")
    assert overlay.calls == [("show", "Rigsby asks", None), ("title", "Rigsby asks!")]
    assert hub.snapshot()[1]["panel"]["title"] == "Rigsby asks!"


def test_run_lifecycle_through_overlay_ui():
    hub, overlay = Hub(), FakeOverlay()
    ui = OverlayUI(MirrorSurface(overlay, hub), threading.Event(), log=lambda _m: None, hub=hub)
    hub.run_started("send this to Ravi", "voice", "hello")
    ui.info("Run log: /x/runs/20260101-101010")
    step = Step(1, "home", "open slack", Action("launch_app", {"app": "Slack"}), False)
    ui.decision(step, type("D", (), {"screen_summary": "home", "progress": "open slack"})())
    step.result = StepResult(True, "launched Slack")
    ui.result(step)
    state = hub.snapshot()[1]
    assert state["phase"] == "running" and state["run"]["id"] == "20260101-101010"
    assert len(state["run"]["steps"]) == 1 and state["run"]["steps"][0]["result"]["ok"]
    task = Task("send this to Ravi", 25)
    task.finish(TaskStatus.COMPLETED, "sent")
    hub.run_finished(task)
    state = hub.snapshot()[1]
    assert state["phase"] == "idle" and state["run"]["status"] == "completed"


# Server ---------------------------------------------------------------------------

class Controller:
    def __init__(self):
        self.started, self.answers = [], []

    def start(self, objective):
        self.started.append(objective)
        return None

    def answer(self, text):
        self.answers.append(text)
        return True

    def stop(self):
        return False


class FakeBackend:
    """What RemoteBackend returns from the server (runs.list/get/screenshot, memory.get/put)."""

    def __init__(self):
        self.runs: dict[str, dict] = {}
        self.shots: dict[str, dict[str, bytes]] = {}
        self.text = ""

    def list_runs(self):
        return [{"id": i, "objective": t["objective"], "status": t["status"], "step_count": len(t["steps"])}
                for i, t in sorted(self.runs.items(), reverse=True)]

    def read_run(self, run_id):
        task = self.runs.get(run_id)
        return None if task is None else {**task, "id": run_id, "screenshots": sorted(self.shots.get(run_id, {}))}

    def screenshot(self, run_id, name):
        return self.shots.get(run_id, {}).get(name)

    def memory(self):
        return {"text": self.text, "path": "~/.config/rigsby/memory.md"}

    conflict = None

    def memory_conflict(self):
        return self.conflict

    def resolve_memory(self, text):
        self.text, self.conflict = text, None
        return self.memory()

    def write_memory(self, text, base):
        if base is not None and base != self.text:
            raise MemoryConflict("The notes changed since you opened them.")
        self.text = text if text.endswith("\n") or not text else text + "\n"
        return self.memory()


@pytest.fixture
def server():
    hub = Hub()
    hub.controller = Controller()
    s = PortalServer(hub, FakeBackend(), port=0)
    s.start()
    yield s
    s.stop()


def call(server, method, path, body=None, origin="same", host=None):
    headers = {"Host": host or f"localhost:{server.port}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if origin == "same":
        headers["Origin"] = f"http://localhost:{server.port}"
    elif origin:
        headers["Origin"] = origin
    req = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", method=method, headers=headers,
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def make_run(server, run_id, objective, status="completed"):
    server.backend.runs[run_id] = {"objective": objective, "status": status, "summary": "ok", "steps": [],
                                   "notes": [], "started_at": 1, "finished_at": 2, "source": "voice"}
    server.backend.shots[run_id] = {"step_01.png": b"\x89PNG fake"}


def test_state_runs_and_screenshots(server):
    make_run(server, "20260101-090000", "older")
    make_run(server, "20260102-090000", "newer")
    status, body = call(server, "GET", "/api/state")
    assert status == 200 and json.loads(body)["live"] is True
    runs = json.loads(call(server, "GET", "/api/runs")[1])
    assert [r["objective"] for r in runs] == ["newer", "older"]
    detail = json.loads(call(server, "GET", "/api/runs/20260102-090000")[1])
    assert detail["screenshots"] == ["step_01.png"]
    assert call(server, "GET", "/api/runs/20260102-090000/step_01.png")[1].startswith(b"\x89PNG")
    assert call(server, "GET", "/api/runs/..%2F..%2Fetc")[0] == 404
    assert call(server, "GET", "/api/runs/20260102-090000/task.json")[0] == 404


def test_memory_round_trip(server):
    status, body = call(server, "PUT", "/api/memory", {"text": "- Slack: use Acme"})
    assert status == 200 and server.backend.text == "- Slack: use Acme\n"
    assert json.loads(call(server, "GET", "/api/memory")[1])["text"] == "- Slack: use Acme\n"


def test_commands_reach_the_listener(server):
    assert call(server, "POST", "/api/run", {"objective": "open blinkit"})[0] == 200
    assert server.hub.controller.started == ["open blinkit"]
    assert call(server, "POST", "/api/answer", {"text": "Acme"})[0] == 200
    assert call(server, "POST", "/api/stop", {})[0] == 409
    assert call(server, "POST", "/api/run", {"objective": "  "})[0] == 400
    assert call(server, "POST", "/api/presence", {"focused": True})[0] == 200
    assert server.hub.snapshot()[1]["portal_focused"] is True


def test_other_websites_and_rebound_hosts_are_refused(server):
    assert call(server, "POST", "/api/run", {"objective": "pay"}, origin="https://evil.example")[0] == 403
    assert call(server, "PUT", "/api/memory", {"text": "x"}, origin="https://evil.example")[0] == 403
    assert call(server, "GET", "/api/runs", host="evil.example")[0] == 403
    # A cross-site form can't send JSON: anything else is refused.
    req_status = call(server, "POST", "/api/run", None)[0]
    assert req_status == 400
    assert server.hub.controller.started == []


def test_without_listener_history_and_memory_still_work():
    s = PortalServer(None, FakeBackend(), port=0)
    s.start()
    try:
        assert json.loads(call(s, "GET", "/api/state")[1]) == {"live": False}
        assert call(s, "GET", "/api/runs")[0] == 200
        assert call(s, "POST", "/api/run", {"objective": "x"})[0] == 503
    finally:
        s.stop()


def test_memory_save_refuses_to_overwrite_a_newer_note(server):
    server.backend.text = "- old\n- added by voice\n"   # changed on the server since the editor loaded it
    status, body = call(server, "PUT", "/api/memory", {"text": "- old\n- typed\n", "base": "- old\n"})
    assert status == 409 and "added by voice" in json.loads(body)["text"]
    assert server.backend.text == "- old\n- added by voice\n"
    current = server.backend.text
    assert call(server, "PUT", "/api/memory", {"text": current + "- typed\n", "base": current})[0] == 200
    assert server.backend.text == "- old\n- added by voice\n- typed\n"


def test_hide_keeps_progress_off_screen_until_rigsby_needs_you():
    hub, overlay = Hub(), FakeOverlay()
    overlay.on_user_hide = None
    surface = MirrorSurface(overlay, hub)
    assert overlay.on_user_hide == surface.user_hide
    surface.show("Step 1", "open Slack", tone="busy")
    surface.user_hide()                                # clicked Hide
    overlay.calls.clear()
    surface.show("Step 2", "tap Ravi", tone="busy")
    surface.set_title("Step 2…")
    assert overlay.calls == []                         # progress stays hidden
    assert hub.snapshot()[1]["panel"]["title"] == "Step 2…"  # but the portal sees it
    surface.show("Approve this?", "send message", tone="warn")
    assert overlay.calls == [("show", "Approve this?", None)]  # needs you: back on screen
    surface.show("Step 3", "", tone="busy")
    assert overlay.calls[-1] == ("show", "Step 3", None)       # and stays until hidden again


def test_memory_conflict_is_shown_and_resolved_in_the_portal(server):
    assert call(server, "GET", "/api/memory/conflict")[0] == 404
    server.backend.conflict = {"ours": "- a\n", "theirs": "- b\n", "base": "", "merged": "<<<<<<< x\n- a\n"}
    status, body = call(server, "GET", "/api/memory/conflict")
    assert status == 200 and json.loads(body)["theirs"] == "- b\n"
    assert call(server, "POST", "/api/memory/resolve", {"text": "- a and b\n"}, origin="https://evil.example")[0] == 403
    status, body = call(server, "POST", "/api/memory/resolve", {"text": "- a and b\n"})
    assert status == 200 and server.backend.text == "- a and b\n" and server.backend.conflict is None


def test_a_job_change_anywhere_tells_the_portal_to_reload_jobs(monkeypatch):
    from rigsby_client import jobs as jobs_module
    from rigsby_core.models.job import Job

    monkeypatch.setattr(jobs_module, "check_access", lambda: (False, "not here"))  # never the real `claude`

    hub = Hub()
    version, state = hub.snapshot()

    class Link:
        on_job_changed = None

        def take_jobs(self, jobs):
            jobs.on_change = lambda job: None

    link = Link()
    laptop_jobs = jobs_module.attach(link, on_any_change=hub.jobs_changed)
    link.on_job_changed({"id": "abc"})            # a job changed on another laptop
    laptop_jobs.on_change(Job.new("here"))         # and one on this laptop
    assert hub.snapshot()[1]["jobs_version"] == state["jobs_version"] + 2
    laptop_jobs.stop()


def test_windows_clipboard_uses_powershell(monkeypatch):
    from rigsby_client import clipboard

    monkeypatch.setattr(clipboard.sys, "platform", "win32")
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: None)
    read, write = clipboard._tools()
    assert "Get-Clipboard -Raw" in read[-1] and "Set-Clipboard" in write[-1]
