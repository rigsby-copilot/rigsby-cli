"""Hold to talk, tap to type: what each does in every state (no window, no keyboard, no microphone)."""

import threading
import time

import pytest

from rigsby_client.portal.hub import Hub, MirrorSurface
from rigsby_client.voice.prompting import Prompting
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


class Recorder:
    recording = False

    def detach(self):
        self.recording = False
        return self

    def finish(self):
        pass


class Listener(Prompting):
    def __init__(self):
        self.link, self.recorder, self.finished = None, Recorder(), 0
        self.busy, self.ui, self.hub, self.panel, self.runs = False, None, Hub(), Panel(), []
        self.overlay = MirrorSurface(self.panel, self.hub)

    def _start_listening(self, answering):
        self.recorder.recording = True
        self.overlay.show("Listening…", tone="listen")

    def _finish_listening(self):
        self.recorder.recording = False
        self.finished += 1

    def _run_typed(self, text):
        self.runs.append(text)


@pytest.fixture
def listener():
    return Listener()


def test_typed_text_runs(listener):
    listener._on_tap()
    assert listener.panel.typing and listener.panel.box[0] == "Ask Rigsby"
    listener.panel.submit("do it")
    assert listener.runs == ["do it"] and listener.busy


def test_the_shortcut_again_closes_it(listener):
    listener._on_tap()
    listener._on_tap()
    assert not listener.panel.typing and listener.panel.hidden == 1


def test_it_never_covers_an_approval(listener):
    listener.hub.set_waiting("approval", "Send it?")
    listener._on_tap()
    assert not listener.panel.typing and listener.panel.shown == []


def test_busy(listener):
    listener.busy = True
    listener._on_tap()
    assert listener.panel.shown == ["Rigsby is busy"] and not listener.panel.typing


def test_a_run_that_started_meanwhile_keeps_the_text(listener):
    listener._on_tap()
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
    listener._on_tap()
    assert listener.panel.box == ("Rigsby asks", "Which Ravi?")
    listener.panel.close()   # Esc: the question is back
    assert listener.panel.shown[-1] == "Rigsby asks"
    listener._on_tap()
    listener.panel.submit("Ravi K")
    thread.join(2)
    assert answers == ["Ravi K"]
    listener.panel.submit("too late")
    assert listener.panel.shown[-1] == "That question has closed" and listener.runs == []


# Holding -------------------------------------------------------------------------------

USED = "control was used with another key"


def test_hold_listens_and_finishes(listener):
    listener._on_hold_start()
    assert listener.recorder.recording
    listener._on_hold_end()
    assert listener.finished == 1


def test_a_slow_shortcut_leaves_no_panel(listener):
    listener._on_hold_start()
    listener._on_hold_cancel(USED)
    assert not listener.recorder.recording and listener.panel.hidden == 1


def test_while_busy_only_a_real_hold_says_so(listener):
    listener.busy = True
    listener._on_hold_start()
    listener._on_hold_cancel(USED)      # a slow Ctrl+C
    assert listener.panel.shown == [] and listener.panel.hidden == 0
    listener._on_hold_start()
    listener._on_hold_end()
    assert listener.panel.shown == ["Rigsby is busy"]


def test_holding_never_covers_an_approval(listener):
    listener.hub.set_waiting("approval", "Send it?")
    listener._on_hold_start()
    listener._on_hold_end()
    assert listener.panel.shown == [] and not listener.recorder.recording


def test_holding_control_for_an_edit_keeps_the_text_box(listener):
    listener._on_tap()
    listener._on_hold_start()
    listener._on_hold_cancel(USED)
    listener._on_hold_end()
    assert listener.panel.typing and listener.panel.shown == [] and listener.panel.hidden == 0


def test_a_slow_shortcut_during_a_question_puts_it_back(listener):
    listener.busy = True
    listener.ui = OverlayUI(listener.overlay, threading.Event(), log=lambda m: None, hub=listener.hub)
    listener.ui._answer, listener.ui.question = [], "Which Ravi?"
    listener._on_hold_start()
    assert listener.panel.shown == ["Listening…"]
    listener._on_hold_cancel(USED)
    assert listener.panel.shown[-1] == "Rigsby asks"
    listener._on_tap()
    listener._on_tap()                  # tapping again closes the box
    assert listener.panel.shown[-1] == "Rigsby asks" and not listener.panel.typing
