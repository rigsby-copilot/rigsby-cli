"""Fn/Globe push-to-talk detection.

`FnHoldDetector` is pure logic (unit-tested). `install_fn_monitor` feeds it from macOS
global event monitors, which need the Accessibility permission for the process running
Rigsby (your terminal app). `install_escape_tap` lets Esc cancel while Fn is held without the
Esc also reaching the app in front (an event monitor can only watch; a tap can drop the key).
"""

from __future__ import annotations

from typing import Callable

FN_KEY_CODE = 63
ESCAPE_KEY_CODE = 53
C_KEY_CODE = 8
RIGHT_COMMAND_KEY_CODE = 54
CONTROL, OPTION, SHIFT, COMMAND = 1 << 18, 1 << 19, 1 << 17, 1 << 20
FN_FLAG = 1 << 23  # NSEventModifierFlagFunction
RIGHT_COMMAND_FLAG = 0x10  # NX_DEVICERCMDKEYMASK: which of the two command keys is down
OTHER_MODIFIERS = (1 << 17) | (1 << 18) | (1 << 19) | (1 << 20)  # shift, control, option, command
USED_WITH_ANOTHER_KEY = "was used with another key"  # end of the cancel reason when the hold key was a modifier


class FnHoldDetector:
    """Turns raw Fn down/up events into push-to-talk start/stop/cancel.

    - Recording starts only after Fn has been held for `start_delay` seconds, so quick taps
      and Fn shortcuts (Fn+F1, Fn+arrows) never open the mic or show the overlay.
    - Pressing any other key or modifier while Fn is held cancels.
    - Releasing before `min_speech` seconds of recording cancels.
    """

    def __init__(
        self,
        on_start: Callable[[], None],
        on_stop: Callable[[], None],
        on_cancel: Callable[[str], None],
        schedule: Callable[[float, Callable[[], None]], None],
        clock: Callable[[], float],
        start_delay: float = 0.25,
        min_speech: float = 0.4,
        key_name: str = "Fn",
    ):
        self.on_start, self.on_stop, self.on_cancel = on_start, on_stop, on_cancel
        self.schedule, self.clock = schedule, clock
        self.start_delay, self.min_speech = start_delay, min_speech
        self.key_name = key_name  # in the cancel messages ("Right Ctrl" on Windows and Linux)
        self.held = False
        self.started = False
        self.spoiled = False
        self._press_id = 0
        self._started_at = 0.0

    def fn_down(self) -> None:
        if self.held:
            # A new press while we think Fn is still held means its release was never delivered
            # (global monitors miss events, e.g. under Secure Input). Finish that press first,
            # otherwise every later press is ignored and push-to-talk is stuck.
            self.fn_up()
        self.held, self.started, self.spoiled = True, False, False
        self._press_id += 1
        press_id = self._press_id
        self.schedule(self.start_delay, lambda: self._maybe_start(press_id))

    def _maybe_start(self, press_id: int) -> None:
        if press_id != self._press_id or not self.held or self.spoiled or self.started:
            return
        self.started = True
        self._started_at = self.clock()
        self.on_start()

    def escape(self) -> bool:
        """Esc pressed. While Fn is held it cancels what's being said; True means it was used
        here (so it should not reach other apps)."""
        if not self.held:
            return False
        if not self.spoiled:
            self.spoiled = True
            if self.started:
                self.on_cancel("Cancelled")
        return True

    def other_input(self) -> None:
        """Another key or modifier while Fn is held: Fn is being used as a modifier."""
        if not self.held or self.spoiled:
            return
        self.spoiled = True
        if self.started:
            self.on_cancel(f"{self.key_name} {USED_WITH_ANOTHER_KEY}")

    def fn_up(self) -> None:
        """Fn released (from an event, or noticed by polling the real key state)."""
        if not self.held:
            return
        self.held = False
        if not self.started or self.spoiled:
            return
        if self.clock() - self._started_at < self.min_speech:
            self.on_cancel(f"Hold {self.key_name} while you speak")
        else:
            self.on_stop()


def is_clip_shortcut(key_code: int, flags: int) -> bool:
    """⌃⌥C: send this clipboard to your other devices."""
    return key_code == C_KEY_CODE and flags & (CONTROL | OPTION) == CONTROL | OPTION and not flags & (SHIFT | COMMAND)


def is_type_shortcut(key_code: int, flags: int) -> bool:
    """fn + right ⌘, pressed in either order and with no other modifier: type to Rigsby instead of speaking.
    For a flags-changed event; releasing either key, or any other key changing, is not the shortcut."""
    return (key_code in (FN_KEY_CODE, RIGHT_COMMAND_KEY_CODE) and bool(flags & FN_FLAG)
            and bool(flags & RIGHT_COMMAND_FLAG) and not flags & (CONTROL | OPTION | SHIFT))


def install_fn_monitor(detector: FnHoldDetector, on_clip_shortcut: Callable[[], None] | None = None,
                       on_type_shortcut: Callable[[], None] | None = None) -> object:
    """Routes global keyboard events into the detector (⌃⌥C to `on_clip_shortcut`, fn + right ⌘ to
    `on_type_shortcut`). Returns the monitor handle."""
    from AppKit import NSEvent

    flags_changed_mask = 1 << 12  # NSEventMaskFlagsChanged
    key_down_mask = 1 << 10  # NSEventMaskKeyDown
    flags_changed_type = 12  # NSEventTypeFlagsChanged

    def handler(event) -> None:
        if event.type() != flags_changed_type and event.keyCode() == ESCAPE_KEY_CODE:
            detector.escape()  # only reached when the Esc tap isn't installed (it drops Esc while Fn is held)
            return
        if (event.type() != flags_changed_type and on_clip_shortcut is not None and not event.isARepeat()
                and is_clip_shortcut(event.keyCode(), event.modifierFlags())):
            on_clip_shortcut()
            return
        if event.type() == flags_changed_type:
            flags = event.modifierFlags()
            if on_type_shortcut is not None and is_type_shortcut(event.keyCode(), flags):
                if event.keyCode() == FN_KEY_CODE:
                    detector.fn_down()
                detector.other_input()  # this press is not push-to-talk (drops a recording that just began)
                on_type_shortcut()
            elif event.keyCode() == FN_KEY_CODE:
                detector.fn_down() if flags & FN_FLAG else detector.fn_up()
            elif flags & OTHER_MODIFIERS:
                detector.other_input()
        else:
            detector.other_input()

    def local_handler(event):
        handler(event)
        return event

    # The global monitor only sees events sent to other apps; the local one covers Rigsby's own panel
    # having focus (e.g. after clicking one of its buttons), so a release there is not lost.
    mask = flags_changed_mask | key_down_mask
    return (
        NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, handler),
        NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, local_handler),
    )


def install_escape_tap(detector: FnHoldDetector) -> object | None:
    """An event tap on the main run loop that hands Esc to the detector and drops it (key down and
    its key up) while Fn is held, so cancelling doesn't also close a dialog in the app in front.
    None if macOS refuses the tap; Esc then still cancels through the event monitor, but also
    reaches the front app."""
    import Quartz

    key_down, key_up = Quartz.kCGEventKeyDown, Quartz.kCGEventKeyUp
    swallowing = {"up": False}
    holder: dict = {}

    def callback(proxy, event_type, event, refcon):
        if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            Quartz.CGEventTapEnable(holder["tap"], True)  # macOS turns slow taps off; turn it back on
            return event
        code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
        if code != ESCAPE_KEY_CODE:
            return event
        if event_type == key_down and (detector.escape() or swallowing["up"]):
            swallowing["up"] = True
            return None
        if event_type == key_up and swallowing["up"]:
            swallowing["up"] = False
            return None
        return event

    mask = Quartz.CGEventMaskBit(key_down) | Quartz.CGEventMaskBit(key_up)
    tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                  Quartz.kCGEventTapOptionDefault, mask, callback, None)
    if tap is None:
        return None
    holder["tap"] = tap
    source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
    Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetMain(), source, Quartz.kCFRunLoopCommonModes)
    Quartz.CGEventTapEnable(tap, True)
    return tap, source, callback  # keep the callback alive with the tap


def fn_is_down() -> bool:
    """The Fn key's state right now, read from the system rather than from events."""
    from AppKit import NSEvent

    return bool(NSEvent.modifierFlags() & FN_FLAG)


def accessibility_trusted(prompt: bool = True) -> bool:
    """Whether this process may observe global key events. With prompt=True macOS shows the
    'allow in Accessibility settings' dialog the first time."""
    from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

    return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: prompt}))
