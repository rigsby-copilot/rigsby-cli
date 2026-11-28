"""Shows a run on the overlay instead of the terminal. Independent of AppKit: it talks to a
`Surface` (the real overlay, or a fake in tests) and blocks the agent thread while waiting
for the user."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from rigsby_core.models.decision import Decision
from rigsby_core.models.task import Step

APPROVAL_TIMEOUT = 180.0
ANSWER_TIMEOUT = 180.0


@dataclass
class Button:
    label: str
    action: Callable[[], None]
    primary: bool = False


class Surface(Protocol):
    def show(self, title: str, body: str = "", *, tone: str = "info",
             buttons: list[Button] | None = None, hide_after: float | None = None) -> None: ...
    def hide(self) -> None: ...


class OverlayUI:
    """Implements the orchestrator's UserInterface on an overlay `Surface`."""

    def __init__(self, surface: Surface, cancel_event: threading.Event, log: Callable[[str], None] = print,
                 hub=None):
        self.surface = surface
        self.cancel_event = cancel_event
        self.log = log
        self.hub = hub  # rigsby_client.portal.hub.Hub, to show the run in the portal
        self._answer: list[str] | None = None
        self._answered = threading.Event()

    # Buttons ----------------------------------------------------------------

    def stop_button(self) -> Button:
        return Button("Stop", self.stop)

    def stop(self) -> None:
        self.cancel_event.set()
        self._answered.set()
        self.surface.show("Stopping…", "Rigsby stops after the current action.", tone="busy")

    # UserInterface ------------------------------------------------------------

    def info(self, message: str) -> None:
        self.log(f"  · {message}")
        if message.startswith("Run log:"):
            if self.hub is not None:
                self.hub.run_dir(message.rstrip("/").rsplit("/", 1)[-1])
            return
        if self.hub is not None:
            self.hub.run_note(message)
        self.surface.show("Rigsby", message, tone="busy", buttons=[self.stop_button()])

    def decision(self, step: Step, decision: Decision) -> None:
        self.log(f"[{step.index}] {decision.screen_summary}\n    → {step.action.describe()}")
        if self.hub is not None:
            self.hub.run_step(step)
        body = step.action.describe()
        if decision.progress:
            body += f"\n{decision.progress}"
        self.surface.show(f"Step {step.index}", body, tone="busy", buttons=[self.stop_button()])

    def result(self, step: Step) -> None:
        if step.result is None:
            return
        if self.hub is not None:
            self.hub.run_step(step)
        self.log(f"      {'ok' if step.result.ok else 'FAILED'}{': ' + step.result.message if step.result.message else ''}")

    def confirm(self, action: str, reasons: list[str]) -> bool:
        """Approval needs a click: a spoken "yes" could be misheard or come from someone else."""
        self.log(f"  ⚠  approval needed: {action} ({'; '.join(reasons)})")
        decided = threading.Event()
        verdict = [False]

        def choose(approved: bool) -> Callable[[], None]:
            def handler() -> None:
                verdict[0] = approved
                decided.set()
            return handler

        body = action + "".join(f"\n• {r}" for r in reasons)
        if self.hub is not None:
            self.hub.set_waiting("approval", body)
        self.surface.show(
            "Approve this?", body, tone="warn",
            buttons=[Button("Deny", choose(False)), Button("Approve", choose(True), primary=True)],
        )
        approved_in_time = self._wait(decided, APPROVAL_TIMEOUT)
        if self.hub is not None:
            self.hub.set_waiting(None)
        if not approved_in_time:
            self.log("     not approved (timed out or stopped)")
            return False
        self.log(f"     {'approved' if verdict[0] else 'denied'}")
        self.surface.show("Rigsby", "Approved" if verdict[0] else "Denied", tone="busy", buttons=[self.stop_button()])
        return verdict[0]

    def ask(self, question: str) -> str:
        """Shows the question; the user answers by holding Fn and speaking (see deliver_answer)."""
        self.log(f"  ?  {question}")
        self._answer = []
        self._answered.clear()
        if self.hub is not None:
            self.hub.set_waiting("question", question)
        self.surface.show(
            "Rigsby asks", f"{question}\n\nHold fn and say your answer, or type it in the portal.", tone="warn",
            buttons=[Button("Skip", lambda: self.deliver_answer("")), self.stop_button()],
        )
        self._wait(self._answered, ANSWER_TIMEOUT)
        if self.hub is not None:
            self.hub.set_waiting(None)
        answer = self._answer[0] if self._answer else ""
        self._answer = None
        self.log(f"     answer: {answer!r}")
        return answer

    # Voice answers --------------------------------------------------------------

    @property
    def awaiting_answer(self) -> bool:
        return self._answer is not None

    def deliver_answer(self, text: str) -> None:
        if self._answer is None:
            return
        self._answer.append(text)
        self._answered.set()

    def _wait(self, event: threading.Event, timeout: float) -> bool:
        """True if `event` fired before the timeout and the run was not stopped."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.cancel_event.is_set():
                return False
            if event.wait(0.2):
                return not self.cancel_event.is_set()
        return False
