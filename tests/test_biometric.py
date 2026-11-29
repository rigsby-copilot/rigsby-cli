"""Approving the phone's unlock pattern with a fingerprint on the laptop (biometric.py, server_link._confirm)."""
from rigsby_client import biometric
from rigsby_client.server_link import ServerLink


def quiet(_m):
    pass


def test_declined_never_asks_for_the_fingerprint():
    asked = []
    assert biometric.approve(False, "x", check_available=lambda: True, check=asked.append, log=quiet) is False
    assert asked == []


def test_approved_needs_a_matching_fingerprint_when_there_is_a_reader():
    assert biometric.approve(True, "x", check_available=lambda: True, check=lambda r: True, log=quiet)
    assert not biometric.approve(True, "x", check_available=lambda: True, check=lambda r: False, log=quiet)


def test_without_a_reader_the_approval_alone_counts():
    assert biometric.approve(True, "x", check_available=lambda: False, check=lambda r: False, log=quiet)


class UI:
    def __init__(self, approve):
        self.approve, self.seen = approve, []

    def confirm(self, action, reasons):
        self.seen.append((action, reasons))
        return self.approve


def handler(ui):
    link = ServerLink.__new__(ServerLink)
    link._ui_for = lambda run_id: ui
    return link._confirm


def test_pattern_approvals_go_through_the_fingerprint(monkeypatch):
    checked = []
    monkeypatch.setattr(biometric, "available", lambda: True)
    monkeypatch.setattr(biometric, "verify", lambda reason: checked.append(reason) or False)
    monkeypatch.setattr(biometric, "approve", lambda approved, reason, check_available: (
        approved and check_available() and biometric.verify(reason)))
    ui = UI(approve=True)
    params = {"run_id": "r", "action": "unlock the phone's lock screen with your saved pattern", "reasons": ["locked"]}
    assert handler(ui)({**params, "biometric": True}) == {"approved": False}  # no match: declined
    assert checked == ["Rigsby: unlock the phone's lock screen with your saved pattern"]
    assert "fingerprint" in ui.seen[0][1][-1]
    assert handler(ui)(params) == {"approved": True}  # other approvals: a click is enough
    assert len(checked) == 1
