"""When the text box opens, and what happens with what was typed (no window, no keyboard)."""

import threading
import time

import pytest

from rigsby_client.portal.hub import Hub, MirrorSurface
from rigsby_client.voice.typebox import TypeBox
from rigsby_client.voice.ui import OverlayUI


class Panel:
    def __init__(self):
        self.typing, self.shown, self.draft, self.box, self.hidden = False, [], None, None, 0

    def show(self, title, body="", **_):
        self.typing = False
        self.shown.append(title)

    def hide(self):
        self.typing = False
        self.hidden += 1

    def prompt(self, title, body, placeholder, on_submit, on_close):
        self.typing, self.box = True, (title, body)
        self.submit, self.close = on_submit, on_close

    def keep_draft(self, text):
        self.draft = text


class Listener(TypeBox):
    def __init__(self):
        self.busy, self.ui, self.hub, self.panel, self.runs = False, None, Hub(), Panel(), []
        self.overlay = MirrorSurface(self.panel, self.hub)

    def _answering(self):
        return self.ui if self.ui is not None and self.ui.awaiting_answer else None

    def _run_typed(self, text):
        self.runs.append(text)


@pytest.fixture
def listener():
    return Listener()


def test_typed_text_runs(listener):
    listener._on_type()
    assert listener.panel.typing and listener.panel.box[0] == "Ask Rigsby"
    listener.panel.submit("do it")
    assert listener.runs == ["do it"] and listener.busy


def test_the_shortcut_again_closes_it(listener):
    listener._on_type()
    listener._on_type()
    assert not listener.panel.typing and listener.panel.hidden == 1


def test_it_never_covers_an_approval(listener):
    listener.hub.set_waiting("approval", "Send it?")
    listener._on_type()
    assert not listener.panel.typing and listener.panel.shown == []


def test_busy(listener):
    listener.busy = True
    listener._on_type()
    assert listener.panel.shown == ["Rigsby is busy"] and not listener.panel.typing


def test_a_run_that_started_meanwhile_keeps_the_text(listener):
    listener._on_type()
    listener.busy = True
    listener.panel.submit("later")
    assert listener.runs == [] and listener.panel.draft == "later"


def test_answers_go_to_the_question_and_never_run(listener):
    listener.busy = True
    listener.ui = OverlayUI(listener.overlay, threading.Event(), log=lambda m: None, hub=listener.hub)
    answers = []
    thread = threading.Thread(target=lambda: answers.append(listener.ui.ask("Which Ravi?")))
    thread.start()
    deadline = time.monotonic() + 2
    while not listener.panel.shown and time.monotonic() < deadline:
        time.sleep(0.01)
    listener._on_type()
    assert listener.panel.box == ("Rigsby asks", "Which Ravi?")
    listener.panel.close()   # Esc: the question is back
    assert listener.panel.shown[-1] == "Rigsby asks"
    listener._on_type()
    listener.panel.submit("Ravi K")
    thread.join(2)
    assert answers == ["Ravi K"]
    listener.panel.submit("too late")
    assert listener.panel.shown[-1] == "That question has closed" and listener.runs == []
