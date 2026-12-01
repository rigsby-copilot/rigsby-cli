"""Live state shared between the voice listener (`rigsby start`) and the portal.

`Hub` holds what Rigsby is doing right now (phase, the panel it shows, the current run) and
lets portal clients wait for changes. `MirrorSurface` sits in front of the overlay: every
panel goes to the hub too. The overlay shows whether or not the portal tab has focus.
No AppKit here, so it is unit-tested.
"""

from __future__ import annotations

import copy
import itertools
import threading
import time
from typing import Any, Callable, Protocol

from rigsby_core.models.task import Step, Task
from rigsby_client.voice.ui import Button

PRESENCE_TTL = 6.0  # seconds a "portal is focused" heartbeat stays valid


class Controller(Protocol):
    """What the portal can ask the running listener to do."""

    def start(self, objective: str) -> str | None: ...  # error message, or None when started
    def answer(self, text: str) -> bool: ...
    def stop(self) -> bool: ...


class Hub:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._cond = threading.Condition()
        self._version = 0
        self._state: dict[str, Any] = {
            "live": True,
            "phase": "idle",  # idle | listening | transcribing | running
            "panel": None,  # {title, body, tone, buttons: [{id, label, primary}]}
            "run": None,  # the current or last run, see run_started
            "waiting": None,  # {"kind": "question"|"approval", "text": ...} while blocked on the user
            "portal_focused": False,
            "jobs_version": 0,  # bumped whenever a Claude Code job changes on any laptop: the Jobs page reloads
        }
        self._buttons: dict[str, Callable[[], None]] = {}
        self._ids = itertools.count(1)
        self._presence: tuple[bool, float] = (False, 0.0)
        self.controller: Controller | None = None
        self.dispatch: Callable[[Callable[[], None]], None] = lambda fn: fn()  # e.g. onto the main thread
        self.on_focus_change: Callable[[bool], None] | None = None

    # Reading --------------------------------------------------------------------

    def snapshot(self) -> tuple[int, dict[str, Any]]:
        with self._cond:
            return self._version, copy.deepcopy(self._state)

    def wait(self, since: int, timeout: float) -> tuple[int, dict[str, Any]]:
        """Blocks until the state changes past version `since` (or the timeout), then snapshots."""
        with self._cond:
            self._cond.wait_for(lambda: self._version != since, timeout)
            return self._version, copy.deepcopy(self._state)

    def _changed(self) -> None:  # caller holds the lock
        self._version += 1
        self._cond.notify_all()

    def jobs_changed(self) -> None:
        with self._cond:
            self._state["jobs_version"] += 1
            self._changed()

    # Phase, panel and run -------------------------------------------------------

    def set_phase(self, phase: str) -> None:
        with self._cond:
            if self._state["phase"] != phase:
                self._state["phase"] = phase
                self._changed()

    def set_panel(self, title: str | None, body: str = "", tone: str = "info",
                  buttons: list[Button] | None = None) -> None:
        with self._cond:
            self._buttons = {}
            if title is None:
                self._state["panel"] = None
            else:
                specs = []
                for b in buttons or []:
                    bid = str(next(self._ids))
                    self._buttons[bid] = b.action
                    specs.append({"id": bid, "label": b.label, "primary": b.primary})
                self._state["panel"] = {"title": title, "body": body, "tone": tone, "buttons": specs}
            self._changed()

    def set_panel_title(self, title: str) -> None:
        with self._cond:
            if self._state["panel"] is not None:
                self._state["panel"]["title"] = title
                self._changed()

    def press(self, button_id: str) -> bool:
        with self._cond:
            action = self._buttons.get(button_id)
        if action is None:
            return False
        self.dispatch(action)
        return True

    def run_started(self, objective: str, source: str, selected_text: str | None = None) -> None:
        with self._cond:
            self._state["phase"] = "running"
            self._state["run"] = {
                "id": None, "objective": objective, "source": source, "selected_text": selected_text,
                "status": "running", "summary": None, "steps": [], "notes": [],
                "started_at": time.time(), "finished_at": None,
            }
            self._changed()

    def run_dir(self, run_id: str) -> None:
        with self._cond:
            if self._state["run"] is not None:
                self._state["run"]["id"] = run_id
                self._changed()

    def run_note(self, message: str) -> None:
        with self._cond:
            if self._state["run"] is not None:
                self._state["run"]["notes"].append(message)
                self._changed()

    def run_step(self, step: Step) -> None:
        data = step.to_json()
        with self._cond:
            run = self._state["run"]
            if run is None:
                return
            steps = run["steps"]
            if steps and steps[-1]["index"] == step.index:
                steps[-1] = data
            else:
                steps.append(data)
            self._changed()

    def run_finished(self, task: Task | None, status: str | None = None, summary: str | None = None) -> None:
        with self._cond:
            run = self._state["run"]
            if run is not None:
                run["status"] = task.status.value if task else (status or "failed")
                run["summary"] = task.summary if task else summary
                run["finished_at"] = time.time()
            self._state["phase"] = "idle"
            self._state["waiting"] = None
            self._changed()

    def set_waiting(self, kind: str | None, text: str = "") -> None:
        with self._cond:
            self._state["waiting"] = {"kind": kind, "text": text} if kind else None
            self._changed()

    # Portal focus -----------------------------------------------------------------

    def presence(self, focused: bool) -> None:
        """A heartbeat from the portal page: whether its tab is visible and focused."""
        with self._cond:
            self._presence = (focused, self.clock())
        self.check_presence()

    def check_presence(self) -> None:
        """Re-evaluates focus (heartbeats expire). Call periodically."""
        with self._cond:
            focused, at = self._presence
            now_focused = focused and self.clock() - at < PRESENCE_TTL
            if now_focused == self._state["portal_focused"]:
                return
            self._state["portal_focused"] = now_focused
            self._changed()
        if self.on_focus_change is not None:
            self.on_focus_change(now_focused)

    def start_presence_watch(self, interval: float = 1.0) -> None:
        def loop() -> None:
            while True:
                time.sleep(interval)
                self.check_presence()

        threading.Thread(target=loop, name="rigsby-portal-presence", daemon=True).start()


# Panels that only report progress. After the user clicks Hide these stay off screen;
# anything else (an approval, a question, a result, an error, listening) brings the panel back.
QUIET_TONES = {"busy"}
MIN_ERROR_SECONDS = 12.0   # long enough to read an error and click Copy error


def copy_text(text: str) -> None:
    """Onto this laptop's clipboard, whichever screen the button was clicked on."""
    from rigsby_client import clipboard

    def work() -> None:
        try:
            clipboard.write(text)
        except Exception as e:  # noqa: BLE001 - no clipboard tool, or it failed
            print(f"! Couldn't copy: {e}", flush=True)

    threading.Thread(target=work, daemon=True, name="rigsby-copy").start()


class MirrorSurface:
    """The overlay plus the portal: shows every panel on both, also while the portal tab is focused.
    The overlay's Hide button keeps progress updates off screen until something needs the user."""

    def __init__(self, overlay, hub: Hub, clock: Callable[[], float] = time.monotonic):
        self.overlay = overlay
        self.hub = hub
        self.clock = clock
        self._lock = threading.Lock()
        self._token = 0
        self._last: tuple[str, str, str, list[Button], float | None] | None = None  # (..., deadline)
        self.user_hidden = False
        if hasattr(overlay, "on_user_hide"):
            overlay.on_user_hide = self.user_hide

    def user_hide(self) -> None:
        """The user clicked Hide on the overlay (the portal still shows everything)."""
        self.user_hidden = True
        print("Panel hidden. It comes back when Rigsby needs you. Follow along in the portal.")

    def _overlay_allows(self, tone: str) -> bool:
        if tone not in QUIET_TONES:
            self.user_hidden = False  # needs the user: bring the panel back
        return not self.user_hidden

    def show(self, title: str, body: str = "", *, tone: str = "info",
             buttons: list[Button] | None = None, hide_after: float | None = None, copy: str | None = None) -> None:
        """Every error gets a Copy error button: it copies `copy`, else the title and body."""
        buttons = list(buttons or [])
        if tone == "error":
            text = copy or (f"{title}: {body}" if body else title)
            buttons.insert(0, Button("Copy error", lambda: copy_text(text)))
            hide_after = max(hide_after, MIN_ERROR_SECONDS) if hide_after else hide_after
        with self._lock:
            self._token += 1
            token = self._token
            deadline = self.clock() + hide_after if hide_after else None
            self._last = (title, body, tone, buttons, deadline)
        self.hub.set_panel(title, body, tone, buttons)
        if self._overlay_allows(tone):
            self.overlay.show(title, body, tone=tone, buttons=buttons, hide_after=hide_after)
        if hide_after:
            timer = threading.Timer(hide_after, self._expire, args=(token,))
            timer.daemon = True
            timer.start()

    def set_title(self, title: str) -> None:
        with self._lock:
            if self._last is not None:
                self._last = (title, *self._last[1:])
        self.hub.set_panel_title(title)
        if not self.user_hidden:
            self.overlay.set_title(title)

    def hide(self) -> None:
        with self._lock:
            self._token += 1
            self._last = None
        self.hub.set_panel(None)
        self.overlay.hide()

    def _expire(self, token: int) -> None:
        with self._lock:
            if token != self._token:
                return
            self._last = None
        self.hub.set_panel(None)

    def __getattr__(self, name: str):  # anything else (e.g. reset_position) goes to the overlay
        return getattr(self.overlay, name)
