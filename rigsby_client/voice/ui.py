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

# The push-to-talk key as the panels name it: "fn" on macOS; the Windows/Linux listener sets "Right Ctrl".
HOLD_KEY = {"label": "fn"}
# How to type instead of speaking, where the listener offers it (macOS sets "fn + right ⌘").
TYPE_KEY = {"label": ""}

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


def _never_raises(log: Callable[[str], None]) -> Callable[[str], None]:
    """Logging must never stop an approval from being shown (e.g. a log that can't encode "⚠")."""
    def safe(message: str) -> None:
        try:
            log(message)
        except Exception:  # noqa: BLE001
            pass
    return safe


class OverlayUI:
    """Implements the orchestrator's UserInterface on an overlay `Surface`."""

    def __init__(self, surface: Surface, cancel_event: threading.Event, log: Callable[[str], None] = print,
                 hub=None):
        self.surface = surface
        self.cancel_event = cancel_event
        self.log = _never_raises(log)
        self.hub = hub  # rigsby_client.portal.hub.Hub, to show the run in the portal
        self._answer: list[str] | None = None
        self._answered = threading.Event()
        self.question = ""
        self.linger: float | None = None  # how long "Approved"/"Denied" stays (None: until the next update)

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
        self.surface.show("Rigsby", "Approved" if verdict[0] else "Denied", tone="busy", buttons=[self.stop_button()],
                          hide_after=self.linger)
        return verdict[0]

    def ask(self, question: str) -> str:
        """Shows the question; the user answers by holding the push-to-talk key and speaking (see deliver_answer)."""
        self.log(f"  ?  {question}")
        self._answer = []
        self._answered.clear()
        self.question = question
        if self.hub is not None:
            self.hub.set_waiting("question", question)
        self.show_question()
        self._wait(self._answered, ANSWER_TIMEOUT)
        if self.hub is not None:
            self.hub.set_waiting(None)
        answer = self._answer[0] if self._answer else ""
        self._answer = None
        self.log(f"     answer: {answer!r}")
        return answer

    def show_question(self) -> None:
        """The pending question (again, e.g. after the user closed the box they were typing the answer in)."""
        if not self.awaiting_answer:
            return
        how = f"Hold {HOLD_KEY['label']} and say your answer, "
        how += f"press {TYPE_KEY['label']} to type it, or use the portal." if TYPE_KEY["label"] else "or type it in the portal."
        self.surface.show(
            "Rigsby asks", f"{self.question}\n\n{how}", tone="warn",
            buttons=[Button("Skip", lambda: self.deliver_answer("")), self.stop_button()],
        )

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


# The server's words for drawing the pattern on the lock screen (orchestrator.py, UNLOCK_ACTION).
UNLOCK_ACTION = "unlock the phone's lock screen with your saved pattern"
SHOW_MESSAGE = "phone_message"   # the run's source


def offer_message(surface: Surface, app: str, accept: Callable[[], None]) -> None:
    """A message arrived on the locked phone: offer to unlock it and show its notifications."""
    surface.show(f"New {app or 'phone'} message", "Unlock your phone with your saved pattern and show its notifications?",
                 tone="warn", buttons=[Button("Not now", surface.hide), Button("Unlock", accept, primary=True)],
                 hide_after=45)


class UnlockOfferUI(OverlayUI):
    """A run started by clicking "Unlock" in `offer_message`: that click is the approval for the one lock-screen
    unlock, so it isn't asked twice. Anything else is asked as usual, and the fingerprint check after an
    approval (server_link._confirm) still happens."""

    _unlock_approved = True

    def confirm(self, action: str, reasons: list[str]) -> bool:
        if self._unlock_approved and action == UNLOCK_ACTION:
            self._unlock_approved = False
            self.log(f"  ⚠  {action}: approved when you clicked Unlock")
            return not self.cancel_event.is_set()
        return super().confirm(action, reasons)


class ElsewhereUI(OverlayUI):
    """Questions and approvals from a run started on another device (the phone, another laptop).

    This laptop doesn't follow that run's steps, so the panel must not wait for them: Stop cancels the
    run on the server (`cancel_run`), "Approved" and an answer show briefly, and when the run finishes
    (`finished`, from the server's run.finished) the panel says so and clears. Each question starts with
    a fresh stop flag, so stopping one run never declines the next run's questions.
    """

    def __init__(self, surface: Surface, cancel_run: Callable[[str], None], log: Callable[[str], None] = print,
                 hub=None):
        super().__init__(surface, threading.Event(), log=log, hub=hub)
        self.cancel_run = cancel_run
        self.run_id: str | None = None
        self.linger = 4.0

    def begin(self, run_id: str | None) -> None:
        """A question or approval from `run_id` is about to be shown."""
        if run_id != self.run_id or not self.cancel_event.is_set():
            self.cancel_event = threading.Event()
        self.run_id = run_id

    def stop(self) -> None:
        self.cancel_event.set()
        self._answered.set()
        run_id = self.run_id
        if run_id:
            threading.Thread(target=self._cancel, args=(run_id,), daemon=True, name="rigsby-cancel-elsewhere").start()
        # Cleared by finished(); hidden anyway if the end never arrives (e.g. the connection dropped).
        self.surface.show("Stopping…", "Rigsby stops after the current action.", tone="busy", hide_after=30)

    def _cancel(self, run_id: str) -> None:
        try:
            self.cancel_run(run_id)
        except Exception as e:  # noqa: BLE001 - offline: the run goes on, say so
            self.log(f"! Couldn't stop the run: {e}")
            self.surface.show("Couldn't stop it", str(e)[:200], tone="error", hide_after=6)

    def ask(self, question: str) -> str:
        answer = super().ask(question)
        if not self.cancel_event.is_set():
            self.surface.show("Rigsby", "Answered" if answer else "Skipped", tone="busy", hide_after=self.linger)
        return answer

    def finished(self, run_id: str | None, status: str, summary: str) -> None:
        """That run ended: if this panel is showing it, say how and clear."""
        if run_id is None or run_id != self.run_id:
            return
        self.run_id = None
        self.cancel_event = threading.Event()
        title = {"completed": "Done", "cancelled": "Stopped"}.get(status, "Couldn't finish")
        self.surface.show(title, summary, tone="ok" if status == "completed" else "info", hide_after=6)
