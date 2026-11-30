"""Typing to Rigsby instead of speaking: when the text box opens and what happens with the text. Shared by the
macOS and the Windows/Linux listeners, which provide `overlay`, `hub`, `busy`, `_answering()` and `_run_typed()`."""

from __future__ import annotations

from rigsby_client.voice.ui import OverlayUI


class TypeBox:
    def _on_type(self) -> None:
        """The shortcut was pressed (main thread)."""
        if self.overlay.typing:  # again: close it; what was typed is kept for the next time
            self.overlay.hide()
            return
        waiting = self._answering()
        if waiting is None:
            pending = self.hub.snapshot()[1]["waiting"]
            if pending is not None and pending["kind"] == "approval":
                return  # don't cover an approval
            if self.busy:
                self.overlay.show("Rigsby is busy", "Click Stop to cancel the current task.", tone="info", hide_after=2.5)
                return
        self.overlay.user_hidden = False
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
