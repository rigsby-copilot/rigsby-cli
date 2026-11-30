"""The Control key and the clipboard shortcut on Windows and Linux (the macOS side is in hotkey.py).

Hold **Ctrl** to talk, tap it to type, and press **Ctrl+Alt+C** to send this clipboard to your other devices.

`KeyRouter` is pure logic (unit-tested); `install_key_listener` feeds it from pynput, which sees global
keys on Windows and on Linux under X11 (under Wayland only keys typed into X11/XWayland apps).
"""

from __future__ import annotations

import os
import sys
from typing import Callable

from rigsby_client.voice.hotkey import HoldDetector

HOLD_KEY_LABEL = "Ctrl"
CLIP_SHORTCUT_LABEL = "Ctrl+Alt+C"

# Normalized key names that KeyRouter understands.
CTRL, RIGHT_CTRL, ESC, C, ALT, SHIFT, SUPER, OTHER = "ctrl", "right_ctrl", "esc", "c", "alt", "shift", "super", "other"
_CTRLS = {CTRL, RIGHT_CTRL}
_MODIFIERS = {ALT, SHIFT, SUPER}


class MouseWatch:
    """Tells `on_input` about the first click or scroll after `start`. Only runs while Ctrl is down, so that the
    mouse isn't slowed by a system-wide hook the rest of the time."""

    def __init__(self, on_input: Callable[[], None]):
        self.on_input = on_input
        self._listener = None

    def start(self) -> None:
        self.stop()
        try:
            from pynput import mouse

            self._listener = mouse.Listener(on_click=self._used, on_scroll=self._used)
            self._listener.daemon = True
            self._listener.start()
        except Exception as e:  # noqa: BLE001 - keys still work
            print(f"Can't watch the mouse: {e}", flush=True)

    def _used(self, *_args) -> bool:
        self.on_input()
        return False  # pynput: stop listening

    def stop(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.stop()


class KeyRouter:
    """Turns key presses and releases into the hold detector's events and the clipboard shortcut.

    Calls go through `dispatch` (onto the listener's main loop), since pynput calls back on its own thread.
    Key repeat sends more presses while a key is held; those are ignored. Either Ctrl works.
    """

    def __init__(self, detector: HoldDetector, on_clip_shortcut: Callable[[], None] | None,
                 dispatch: Callable[[Callable[[], None]], None], mouse: MouseWatch | None = None):
        self.detector = detector
        self.on_clip_shortcut = on_clip_shortcut
        self.dispatch = dispatch
        self.mouse = mouse
        self.down: set[str] = set()
        self._held: str | None = None  # the Ctrl key that is down

    def press(self, key: str) -> None:
        repeat = key in self.down and key != OTHER
        self.down.add(key)
        if repeat:
            return
        if key in _CTRLS and self._held is None:
            self._held = key
            if self.mouse is not None:
                self.mouse.start()
            self.dispatch(self.detector.press)
            if self.down & _MODIFIERS:  # Alt or Shift first, then Ctrl: a shortcut
                self.dispatch(self.detector.other_input)
        elif self._held is not None:  # anything else while Ctrl is down (AltGr also sends Ctrl, then Alt)
            self.dispatch(self.detector.escape if key == ESC else self.detector.other_input)
        if (key == C and self.on_clip_shortcut is not None and self.down & _CTRLS and ALT in self.down
                and not self.down & {SHIFT, SUPER}):
            self.dispatch(self.on_clip_shortcut)

    def release(self, key: str) -> None:
        self.down.discard(key)
        if key in _CTRLS and key == self._held:
            self._held = None
            if self.mouse is not None:
                self.mouse.stop()
            self.dispatch(self.detector.release)


def _name(key) -> str:
    """pynput key → a KeyRouter name."""
    from pynput.keyboard import Key

    if key == Key.ctrl_r:
        return RIGHT_CTRL
    if key in (Key.ctrl, Key.ctrl_l):
        return CTRL
    if key == Key.esc:
        return ESC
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
