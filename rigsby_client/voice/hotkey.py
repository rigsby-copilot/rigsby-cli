"""Fn/Globe push-to-talk detection.

`FnHoldDetector` is pure logic (unit-tested). `install_fn_monitor` feeds it from macOS
global event monitors, which need the Accessibility permission for the process running
Rigsby (your terminal app).
"""

from __future__ import annotations

from typing import Callable

FN_KEY_CODE = 63
FN_FLAG = 1 << 23  # NSEventModifierFlagFunction
OTHER_MODIFIERS = (1 << 17) | (1 << 18) | (1 << 19) | (1 << 20)  # shift, control, option, command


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
    ):
        self.on_start, self.on_stop, self.on_cancel = on_start, on_stop, on_cancel
        self.schedule, self.clock = schedule, clock
        self.start_delay, self.min_speech = start_delay, min_speech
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

    def other_input(self) -> None:
        """Another key or modifier while Fn is held: Fn is being used as a modifier."""
        if not self.held or self.spoiled:
            return
        self.spoiled = True
        if self.started:
            self.on_cancel("Fn was used with another key")

    def fn_up(self) -> None:
        """Fn released (from an event, or noticed by polling the real key state)."""
        if not self.held:
            return
        self.held = False
        if not self.started or self.spoiled:
            return
        if self.clock() - self._started_at < self.min_speech:
            self.on_cancel("Hold Fn while you speak")
        else:
            self.on_stop()


def install_fn_monitor(detector: FnHoldDetector) -> object:
    """Routes global keyboard events into the detector. Returns the monitor handle."""
    from AppKit import NSEvent

    flags_changed_mask = 1 << 12  # NSEventMaskFlagsChanged
    key_down_mask = 1 << 10  # NSEventMaskKeyDown
    flags_changed_type = 12  # NSEventTypeFlagsChanged

    def handler(event) -> None:
        if event.type() == flags_changed_type:
            flags = event.modifierFlags()
            if event.keyCode() == FN_KEY_CODE:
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


def fn_is_down() -> bool:
    """The Fn key's state right now, read from the system rather than from events."""
    from AppKit import NSEvent

    return bool(NSEvent.modifierFlags() & FN_FLAG)


def accessibility_trusted(prompt: bool = True) -> bool:
    """Whether this process may observe global key events. With prompt=True macOS shows the
    'allow in Accessibility settings' dialog the first time."""
    from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

    return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: prompt}))
