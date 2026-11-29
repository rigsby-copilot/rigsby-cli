"""Push-to-talk and the clipboard shortcut on Windows and Linux.

macOS uses Fn (hotkey.py), but on Windows and most Linux laptops Fn is handled by the keyboard itself and
never reaches the system, so here you hold **Right Ctrl** to talk and press **Ctrl+Alt+C** to send this
clipboard to your other devices (the same keys as ⌃⌥C on a Mac).

`KeyRouter` is pure logic (unit-tested); `install_key_listener` feeds it from pynput, which sees global
keys on Windows and on Linux under X11 (under Wayland only keys typed into X11/XWayland apps).
"""

from __future__ import annotations

import os
import sys
from typing import Callable

from rigsby_client.voice.hotkey import FnHoldDetector

HOLD_KEY_LABEL = "Right Ctrl"
CLIP_SHORTCUT_LABEL = "Ctrl+Alt+C"

# Normalized key names that KeyRouter understands.
HOLD, ESC, C, CTRL, ALT, SHIFT, SUPER, OTHER = "hold", "esc", "c", "ctrl", "alt", "shift", "super", "other"
_MODIFIERS = {CTRL, ALT, SHIFT, SUPER}


class KeyRouter:
    """Turns key presses and releases into the hold detector's events and the clipboard shortcut.

    Calls go through `dispatch` (onto the listener's main loop), since pynput calls back on its own thread.
    Key repeat sends more presses while a key is held; those are ignored.
    """

    def __init__(self, detector: FnHoldDetector, on_clip_shortcut: Callable[[], None] | None,
                 dispatch: Callable[[Callable[[], None]], None]):
        self.detector = detector
        self.on_clip_shortcut = on_clip_shortcut
        self.dispatch = dispatch
        self.down: set[str] = set()

    def press(self, key: str) -> None:
        repeat = key in self.down and key != OTHER
        self.down.add(key)
        if repeat:
            return
        if key == HOLD:
            self.dispatch(self.detector.fn_down)
            return
        if HOLD in self.down:  # anything else while Right Ctrl is held
            self.dispatch(self.detector.escape if key == ESC else self.detector.other_input)
        if (key == C and self.on_clip_shortcut is not None
                and (CTRL in self.down or HOLD in self.down) and ALT in self.down
                and not self.down & {SHIFT, SUPER}):
            self.dispatch(self.on_clip_shortcut)

    def release(self, key: str) -> None:
        self.down.discard(key)
        if key == HOLD:
            self.dispatch(self.detector.fn_up)


def _name(key) -> str:
    """pynput key → a KeyRouter name."""
    from pynput.keyboard import Key

    if key == Key.ctrl_r:
        return HOLD
    if key == Key.esc:
        return ESC
    if key in (Key.ctrl, Key.ctrl_l):
        return CTRL
    if key in (Key.alt, Key.alt_l, Key.alt_r, getattr(Key, "alt_gr", Key.alt_r)):
        return ALT
    if key in (Key.shift, Key.shift_l, Key.shift_r):
        return SHIFT
    if key in (Key.cmd, Key.cmd_l, Key.cmd_r):
        return SUPER
    char = getattr(key, "char", None)
    vk = getattr(key, "vk", None)
    # With Ctrl held, Windows reports C as the control character \x03; its virtual-key code is 0x43.
    if char in ("c", "C", "\x03") or (sys.platform == "win32" and vk == 0x43):
        return C
    return OTHER


def install_key_listener(router: KeyRouter) -> object:
    """Starts pynput's global keyboard listener (its own thread). Returns it, to keep it alive."""
    from pynput import keyboard

    def on_press(key) -> None:
        try:
            router.press(_name(key))
        except Exception as e:  # noqa: BLE001 - never let the listener thread die
            print(f"Key handling error: {e}", flush=True)

    def on_release(key) -> None:
        try:
            router.release(_name(key))
        except Exception as e:  # noqa: BLE001
            print(f"Key handling error: {e}", flush=True)

    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.daemon = True
    listener.start()
    return listener


def wayland_warning() -> str | None:
    if sys.platform.startswith("linux") and (os.environ.get("XDG_SESSION_TYPE") == "wayland"
                                             or (os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"))):
        return (f"This is a Wayland session: {HOLD_KEY_LABEL} and {CLIP_SHORTCUT_LABEL} are only noticed while an "
                "X11 (XWayland) app is in front. For everywhere, log in with an X11 session (e.g. \"GNOME on Xorg\").")
    return None
