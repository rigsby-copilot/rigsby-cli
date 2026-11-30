"""The Control key: hold it to talk, tap it to type. The same on macOS, Windows and Linux.

`HoldDetector` is pure logic (unit-tested) and knows no operating system. Control is also half of every
shortcut, so any other key, modifier, click or scroll while it is down makes that press somebody else's.

The rest is macOS: `ControlKeys` turns raw key events into the detector's calls, and `install_key_tap` /
`install_monitors` feed it. They need the Accessibility permission for the process running Rigsby (your
terminal app). keys.py is the Windows and Linux side.
"""

from __future__ import annotations

from typing import Callable

LEFT_CONTROL_KEY_CODE, RIGHT_CONTROL_KEY_CODE = 59, 62
ESCAPE_KEY_CODE = 53
C_KEY_CODE = 8
CONTROL, OPTION, SHIFT, COMMAND = 1 << 18, 1 << 19, 1 << 17, 1 << 20
FN_FLAG = 1 << 23
# Which of the two control keys is down (NX_DEVICELCTLKEYMASK, NX_DEVICERCTLKEYMASK).
CONTROL_BITS = {LEFT_CONTROL_KEY_CODE: 0x1, RIGHT_CONTROL_KEY_CODE: 0x2000}
OTHER_MODIFIERS = OPTION | SHIFT | COMMAND | FN_FLAG
USED_WITH_ANOTHER_KEY = "was used with another key"  # end of the cancel reason when the key was a modifier

START_DELAY = 0.4  # held this long: talking (longer than Control is usually down before the key of a shortcut)
TAP_MAX = 0.3      # let go within this: a tap. In between is neither.
MIN_SPEECH = 0.4


class HoldDetector:
    """Turns the key going down and up into: hold (start, then stop or cancel) or tap.

    - Held for `START_DELAY`: `on_start`. Let go: `on_stop`, or `on_cancel` if under `MIN_SPEECH`.
    - Let go within `TAP_MAX`: `on_tap`.
    - Anything else pressed meanwhile: no tap, and a hold that had started is cancelled. `activity` (optional)
      counts input seen by the system; if it moved, something was pressed that we weren't told about.
    """

    def __init__(
        self,
        on_start: Callable[[], None],
        on_stop: Callable[[], None],
        on_cancel: Callable[[str], None],
        on_tap: Callable[[], None],
        schedule: Callable[[float, Callable[[], None]], None],
        clock: Callable[[], float],
        activity: Callable[[], int] = lambda: 0,
        key_name: str = "control",
    ):
        self.on_start, self.on_stop, self.on_cancel, self.on_tap = on_start, on_stop, on_cancel, on_tap
        self.schedule, self.clock, self.activity = schedule, clock, activity
        self.key_name = key_name  # in the cancel messages
        self.held = False
        self.started = False
        self.spoiled = False
        self._press_id = 0
        self._pressed_at = self._started_at = 0.0
        self._activity = 0

    def press(self) -> None:
        if self.held:
            # A new press while we think the key is still down means its release was never delivered
            # (e.g. under Secure Input). Finish that press first, otherwise push-to-talk is stuck.
            self._end(tap=False)
        self.held, self.started, self.spoiled = True, False, False
        self._pressed_at, self._activity = self.clock(), self.activity()
        self._press_id += 1
        press_id = self._press_id
        self.schedule(START_DELAY, lambda: self._maybe_start(press_id))

    def _alone(self) -> bool:
        return not self.spoiled and self.activity() == self._activity

    def _maybe_start(self, press_id: int) -> None:
        if press_id != self._press_id or not self.held or self.started or not self._alone():
            return
        self.started = True
        self._started_at = self.clock()
        self.on_start()

    def escape(self) -> bool:
        """Esc pressed. While talking it cancels; True means it was used here (so it should not reach
        other apps). Before that it is a shortcut like any other (Ctrl+Esc)."""
        if not self.held or self.spoiled:
            return False
        self.spoiled = True
        if not self.started:
            return False
        self.on_cancel("Cancelled")
        return True

    def other_input(self) -> None:
        """Another key, a modifier, a click or a scroll while the key is down."""
        if not self.held or self.spoiled:
            return
        self.spoiled = True
        if self.started:
            self.on_cancel(f"{self.key_name} {USED_WITH_ANOTHER_KEY}")

    def release(self) -> None:
        """The key is up (from an event, or noticed by polling its real state)."""
        self._end(tap=True)

    def _end(self, tap: bool) -> None:
        if not self.held:
            return
        self.held = False
        if self.started:
            if self.spoiled:
                return
            if self.clock() - self._started_at < MIN_SPEECH:
                self.on_cancel(f"Hold {self.key_name} while you speak")
            else:
                self.on_stop()
        elif tap and self._alone() and self.clock() - self._pressed_at <= TAP_MAX:
            self.on_tap()


# macOS ----------------------------------------------------------------------------------


def is_clip_shortcut(key_code: int, flags: int) -> bool:
    """⌃⌥C: send this clipboard to your other devices."""
    return key_code == C_KEY_CODE and flags & (CONTROL | OPTION) == CONTROL | OPTION and not flags & (SHIFT | COMMAND)


class ControlKeys:
    """Raw macOS key events → the detector. Either control key works; the second one is just another key."""

    def __init__(self, detector: HoldDetector, on_clip_shortcut: Callable[[], None] | None = None):
        self.detector = detector
        self.on_clip_shortcut = on_clip_shortcut
        self._code: int | None = None  # the control key that is down

    def flags_changed(self, code: int, flags: int) -> None:
        if code not in CONTROL_BITS:
            self.detector.other_input()
        elif self._is_down(code, flags):
            if self._code not in (None, code) and self.detector.held:
                self.detector.other_input()
                return
            self._code = code
            self.detector.press()
            if flags & OTHER_MODIFIERS:  # ⌘ or ⇧ first, then ⌃: a shortcut
                self.detector.other_input()
        elif code == self._code:
            self._code = None
            self.detector.release()

    @staticmethod
    def _is_down(code: int, flags: int) -> bool:
        if not flags & CONTROL:
            return False
        sides = flags & (0x1 | 0x2000)
        return bool(sides & CONTROL_BITS[code]) if sides else True  # synthetic events may not say which side

    def key_down(self, code: int, flags: int, repeat: bool = False) -> bool:
        """True: the key was used here and should not reach other apps."""
        if code == ESCAPE_KEY_CODE:
            return self.detector.escape()
        self.detector.other_input()
        if self.on_clip_shortcut is not None and not repeat and is_clip_shortcut(code, flags):
            self.on_clip_shortcut()
        return False


_MOUSE_DOWNS = (1 << 1) | (1 << 3) | (1 << 25)  # left, right, other
_SCROLL_WHEEL = 22


def install_monitors(keys: ControlKeys, with_keys: bool) -> object:
    """Watches clicks and scrolls (⌃-click, ⌃-scroll); with `with_keys` also the keyboard, for when macOS
    refused the key tap (Esc then also reaches the app in front). Returns the handles to keep."""
    from AppKit import NSEvent

    key_down_type, flags_changed_type = 10, 12

    def handler(event) -> None:
        kind = event.type()
        if kind == flags_changed_type:
            keys.flags_changed(event.keyCode(), event.modifierFlags())
        elif kind == key_down_type:
            keys.key_down(event.keyCode(), event.modifierFlags(), event.isARepeat())
        elif kind != _SCROLL_WHEEL or not event.momentumPhase():  # a page still gliding is not the user scrolling
            keys.detector.other_input()

    def local_handler(event):
        handler(event)
        return event

    mask = _MOUSE_DOWNS | (1 << _SCROLL_WHEEL)
    if with_keys:
        mask |= (1 << key_down_type) | (1 << flags_changed_type)
    # The global monitor only sees events sent to other apps; the local one covers Rigsby's own panel.
    return (
        NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, handler),
        NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, local_handler),
    )


def install_key_tap(keys: ControlKeys) -> object | None:
    """An event tap on the main run loop that feeds `keys` every key, in order, and drops an Esc that cancelled
    talking (key down and key up), so it doesn't also close a dialog in the app in front. A tap, unlike an event
    monitor, also sees system shortcuts (⌃←, ⌘Tab). None if macOS refuses it."""
    import Quartz

    key_down, key_up, flags_changed = Quartz.kCGEventKeyDown, Quartz.kCGEventKeyUp, Quartz.kCGEventFlagsChanged
    swallowing = {"up": False}
    holder: dict = {}

    def callback(proxy, event_type, event, refcon):
        if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            keys.detector.other_input()  # we may have missed keys: this press can't be trusted
            Quartz.CGEventTapEnable(holder["tap"], True)  # macOS turns slow taps off; turn it back on
            return event
        code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
        if event_type == flags_changed:
            keys.flags_changed(code, Quartz.CGEventGetFlags(event))
            return event
        if event_type == key_down:
            repeat = bool(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat))
            if keys.key_down(code, Quartz.CGEventGetFlags(event), repeat):
                swallowing["up"] = True
            return None if code == ESCAPE_KEY_CODE and swallowing["up"] else event
        if event_type == key_up and code == ESCAPE_KEY_CODE and swallowing["up"]:
            swallowing["up"] = False
            return None
        return event

    mask = sum(Quartz.CGEventMaskBit(kind) for kind in (key_down, key_up, flags_changed))
    tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                  Quartz.kCGEventTapOptionDefault, mask, callback, None)
    if tap is None:
        return None
    holder["tap"] = tap
    source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
    Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetMain(), source, Quartz.kCFRunLoopCommonModes)
    Quartz.CGEventTapEnable(tap, True)
    return tap, source, callback  # keep the callback alive with the tap


def input_count() -> int:
    """How many keys and mouse buttons have been pressed, as the system counts them: also those no event
    reaches us for (Secure Input, shortcuts macOS takes). Modifier keys don't count."""
    import Quartz

    return sum(Quartz.CGEventSourceCounterForEventType(Quartz.kCGEventSourceStateHIDSystemState, kind) for kind in (
        Quartz.kCGEventKeyDown, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown, Quartz.kCGEventOtherMouseDown))


def control_is_down() -> bool:
    """The control key's state right now, read from the system rather than from events."""
    from AppKit import NSEvent

    return bool(NSEvent.modifierFlags() & CONTROL)


def accessibility_trusted(prompt: bool = True) -> bool:
    """Whether this process may observe global key events. With prompt=True macOS shows the
    'allow in Accessibility settings' dialog the first time."""
    from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

    return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: prompt}))
