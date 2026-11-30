"""A message on the locked phone: the prompt, and what its click does and doesn't approve."""
import threading

import pytest

from rigsby_client import biometric
from rigsby_client.server_link import RemoteRun, ServerLink
from rigsby_client.voice.ui import SHOW_MESSAGE, UNLOCK_ACTION, UnlockOfferUI


class Surface:
    typing = False

    def __init__(self):
        self.panels, self.buttons = [], {}

    def show(self, title, body="", *, tone="info", buttons=None, hide_after=None):
        self.panels.append(title)
        self.buttons = {b.label: b.action for b in buttons or []}

    def hide(self):
        self.panels.append(None)


def ui():
    return UnlockOfferUI(Surface(), threading.Event(), log=lambda m: None)


def decline_when_shown(u):
    u._wait = lambda event, timeout: False
    return u


def test_the_click_approves_one_unlock_only():
    u = decline_when_shown(ui())
    assert u.confirm(UNLOCK_ACTION, []) is True and u.surface.panels == []
    assert u.confirm(UNLOCK_ACTION, []) is False and "Approve this?" in u.surface.panels


@pytest.mark.parametrize("action", ["send a message", "enter your saved pattern in com.bank.app's unlock prompt"])
def test_anything_else_is_asked(action):
    u = decline_when_shown(ui())
    assert u.confirm(action, []) is False and "Approve this?" in u.surface.panels


def test_a_stopped_run_is_not_unlocked():
    u = ui()
    u.cancel_event.set()
    assert u.confirm(UNLOCK_ACTION, []) is False


@pytest.mark.parametrize("match", [True, False])
def test_the_fingerprint_is_still_checked(monkeypatch, match):
    asked = []
    monkeypatch.setattr(biometric, "available", lambda: True)
    monkeypatch.setattr(biometric, "approve", lambda approved, reason, check_available=None: asked.append(reason) or (approved and match))
    link = ServerLink.__new__(ServerLink)
    link.active_run, link.fallback_ui = RemoteRun(ui()), None
    assert link._confirm({"action": UNLOCK_ACTION, "reasons": [], "biometric": True}) == {"approved": match}
    assert len(asked) == 1


def listener(busy=False):
    pytest.importorskip("numpy")   # the voice extras
    from rigsby_client.voice import desktop

    d = desktop.DesktopListener.__new__(desktop.DesktopListener)
    d.busy, d.overlay, d.started = busy, Surface(), []
    d.recorder = type("R", (), {"recording": False})()
    d._start_run = lambda objective, spoken=True, source="voice": d.started.append((objective, source))
    return d


def test_the_prompt_runs_only_after_unlock_is_clicked():
    d = listener()
    d._message_arrived("WhatsApp")
    assert d.overlay.panels == ["New WhatsApp message"] and d.started == []
    d.overlay.buttons["Unlock"]()
    assert d.started == [("Show my new WhatsApp message", SHOW_MESSAGE)]


def test_not_while_busy():
    d = listener(busy=True)
    d._message_arrived("WhatsApp")
    assert d.overlay.panels == []


def test_the_servers_event_reaches_the_listener():
    link = ServerLink.__new__(ServerLink)
    link.active_run, seen = None, []
    link.on_phone_message = seen.append
    link._event("phone.message", {"app": "WhatsApp"})
    assert seen == ["WhatsApp"]
