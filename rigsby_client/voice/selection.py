"""Reads the text currently selected in the frontmost Mac app (macOS).

1. Accessibility: the focused element's AXSelectedText. Works in native apps, and in Electron
   apps (Slack, VS Code) once asked to enable their accessibility tree (AXManualAccessibility).
2. Fallback: press ⌘C, read the clipboard, then put the previous clipboard back. Only counts
   if the clipboard actually changed, so "nothing selected" stays nothing.

Needs the Accessibility permission (already required for the control key). Call it after control is
released: a synthetic ⌘C while control is held would read as "control used with another key".
"""

from __future__ import annotations

import time

MAX_CHARS = 4000
C_KEY_CODE = 8
COMMAND_FLAG = 1 << 20  # kCGEventFlagMaskCommand


def selected_text(own_pid: int | None = None) -> str | None:
    """The selection in the frontmost app, or None. Skips the app with pid `own_pid`."""
    from AppKit import NSWorkspace

    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None or (own_pid is not None and app.processIdentifier() == own_pid):
        return None
    pid = int(app.processIdentifier())
    found, text = _from_accessibility(pid)
    if not found:
        text = _from_copy()
    return _clean(text)


def _clean(text: str | None) -> str | None:
    if not text or not text.strip():
        return None
    text = text.strip("\n")
    return text[:MAX_CHARS]


def _from_accessibility(pid: int) -> tuple[bool, str | None]:
    """(answered, text). answered=False means the app didn't tell us, so try copying."""
    from ApplicationServices import (
        AXUIElementCopyAttributeValue,
        AXUIElementCreateApplication,
        AXUIElementSetAttributeValue,
        kAXErrorSuccess,
        kAXFocusedUIElementAttribute,
        kAXSelectedTextAttribute,
    )

    app = AXUIElementCreateApplication(pid)
    err, focused = AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute, None)
    if err != kAXErrorSuccess or focused is None:
        # Electron/Chromium build their accessibility tree only when asked.
        AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)
        time.sleep(0.05)
        err, focused = AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute, None)
        if err != kAXErrorSuccess or focused is None:
            return False, None
    err, role = AXUIElementCopyAttributeValue(focused, "AXRole", None)
    if err == kAXErrorSuccess and role == "AXSecureTextField":
        return True, None  # never read password fields
    err, text = AXUIElementCopyAttributeValue(focused, kAXSelectedTextAttribute, None)
    if err != kAXErrorSuccess:
        return False, None
    return True, str(text) if text else None


def _from_copy(timeout: float = 0.4) -> str | None:
    from AppKit import NSPasteboard, NSPasteboardTypeString
    from Quartz import CGEventCreateKeyboardEvent, CGEventPost, CGEventSetFlags, kCGHIDEventTap

    board = NSPasteboard.generalPasteboard()
    saved = _snapshot(board)
    before = board.changeCount()
    for down in (True, False):
        event = CGEventCreateKeyboardEvent(None, C_KEY_CODE, down)
        CGEventSetFlags(event, COMMAND_FLAG)
        CGEventPost(kCGHIDEventTap, event)
    deadline = time.monotonic() + timeout
    while board.changeCount() == before and time.monotonic() < deadline:
        time.sleep(0.02)
    if board.changeCount() == before:
        return None  # nothing was selected (or the app ignored ⌘C)
    text = board.stringForType_(NSPasteboardTypeString)
    _restore(board, saved)
    return str(text) if text else None


def _snapshot(board) -> list[dict]:
    items = []
    for item in board.pasteboardItems() or []:
        data = {}
        for kind in item.types():
            value = item.dataForType_(kind)
            if value is not None:
                data[kind] = value
        items.append(data)
    return items


def _restore(board, items: list[dict]) -> None:
    from AppKit import NSPasteboardItem

    board.clearContents()
    restored = []
    for data in items:
        item = NSPasteboardItem.alloc().init()
        for kind, value in data.items():
            item.setData_forType_(value, kind)
        restored.append(item)
    if restored:
        board.writeObjects_(restored)
