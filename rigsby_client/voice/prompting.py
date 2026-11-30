"""What holding and tapping the Control key do, whatever the operating system: hold to talk, tap to type.

`Prompting` is shared by the macOS and the Windows/Linux listeners, which provide `overlay`, `hub`, `recorder`,
`busy`, `ui`, `link`, `_start_listening(answering)`, `_finish_listening()` and `_run_typed(text)`. Control is
pressed all day for other things, so a press that turns out not to be for Rigsby must leave no trace: nothing
on the panel is replaced until it is clear.
"""

from __future__ import annotations

import threading

from rigsby_client.voice.hotkey import USED_WITH_ANOTHER_KEY
from rigsby_client.voice.ui import OverlayUI


class Prompting:
    def _answering(self) -> OverlayUI | None:
        """The UI waiting for a spoken or typed answer: this laptop's run, or a run started elsewhere."""
        for ui in (self.ui, self.link.fallback_ui if self.link is not None else None):
            if ui is not None and ui.awaiting_answer:
                return ui
        return None

    def _blocked(self) -> str | None:
        """Why a prompt can't be taken now: "approval" (never cover one), "busy", or None."""
        if self._answering() is not None:
            return None
        pending = self.hub.snapshot()[1]["waiting"]
        if pending is not None and pending["kind"] == "approval":
            return "approval"
        return "busy" if self.busy else None

    def _say_busy(self) -> None:
        self.overlay.show("Rigsby is busy", "Click Stop to cancel the current task.", tone="info", hide_after=2.5)

    # Hold: talk -------------------------------------------------------------------

    def _on_hold_start(self) -> None:
        if not self.overlay.typing and self._blocked() is None:
            self._start_listening(self._answering() is not None)

    def _on_hold_end(self) -> None:
        if self.recorder.recording:
            self._finish_listening()
        elif not self.overlay.typing and self._blocked() == "busy":
            self._say_busy()  # only now: until it was let go this could have been a slow Ctrl+C

    def _on_hold_cancel(self, reason: str) -> None:
        if not self.recorder.recording:
            return
        threading.Thread(target=self.recorder.detach().finish, daemon=True).start()
        self.hub.set_phase("running" if self.busy else "idle")
        waiting = self._answering()
        if waiting is not None:
            waiting.show_question()
        elif reason.endswith(USED_WITH_ANOTHER_KEY):
            self.overlay.hide()
        elif reason == "Cancelled":
            print("· Cancelled (esc)")
            self.overlay.show("Cancelled", "", tone="info", hide_after=1.0)
        else:
            self.overlay.show(reason, "", tone="info", hide_after=1.5)

    # Tap: type --------------------------------------------------------------------

    def _on_tap(self) -> None:
        if self.overlay.typing:  # again: close it; what was typed is kept for the next time
            waiting = self._answering()
            self.overlay.hide()
            if waiting is not None:
                waiting.show_question()
            return
        blocked = self._blocked()
        if blocked is not None:
            if blocked == "busy":
                self._say_busy()
            return
        self.overlay.user_hidden = False
        waiting = self._answering()
        if waiting is not None:
            self.overlay.prompt("Rigsby asks", waiting.question, "Your answer",
                                on_submit=lambda text: self._typed_answer(waiting, text),
                                on_close=waiting.show_question)
        else:
            self.overlay.prompt("Ask Rigsby", "enter to run · shift-enter for a new line · esc to close",
                                "What should Rigsby do?", on_submit=self._typed, on_close=self.overlay.hide)

    def _typed_answer(self, ui: OverlayUI, text: str) -> None:
        if not ui.awaiting_answer:  # never run an answer as a command
            self.overlay.show("That question has closed", "", tone="info", hide_after=2.5)
            return
        self.overlay.show(f"“{text}”", "", tone="busy")
        ui.deliver_answer(text)

    def _typed(self, text: str) -> None:
        if self.busy:  # a run started elsewhere (portal) meanwhile
            self.overlay.keep_draft(text)
            self.overlay.show("Rigsby is busy", "What you typed is kept for the next time.", tone="info", hide_after=2.5)
            return
        self.busy = True  # claim it, so nothing else starts meanwhile
        self._run_typed(text)
