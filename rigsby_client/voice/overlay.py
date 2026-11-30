"""The floating panel at the right edge of the screen (AppKit). Every public method is safe
to call from any thread; work is moved to the main thread."""

from __future__ import annotations

import json

import objc
from AppKit import (
    NSApp,
    NSAppearance,
    NSBackingStoreBuffered,
    NSButton,
    NSColor,
    NSFont,
    NSMakeRect,
    NSPanel,
    NSPasteboard,
    NSScreen,
    NSSound,
    NSTextField,
    NSVisualEffectView,
)
from Foundation import NSNotificationCenter, NSObject
from PyObjCTools import AppHelper

from rigsby_core import config
from rigsby_client.voice.ui import Button

WIDTH = 330
PAD = 16
GAP = 8
TONE_COLORS = {
    "listen": (1.0, 0.27, 0.27),  # red dot while the mic is open
    "busy": (0.35, 0.62, 1.0),
    "warn": (1.0, 0.75, 0.2),
    "ok": (0.3, 0.85, 0.45),
    "error": (1.0, 0.4, 0.4),
    "info": (0.75, 0.75, 0.78),
}

_STYLE_BORDERLESS = 0
_STYLE_NONACTIVATING_PANEL = 1 << 7
_STATUS_WINDOW_LEVEL = 25
_JOIN_ALL_SPACES = 1 << 0
_STATIONARY = 1 << 4
_FULLSCREEN_AUXILIARY = 1 << 8
_HUD_MATERIAL = 13
_BEHIND_WINDOW = 0
_ACTIVE = 1
_BEZEL_INLINE = 15  # NSBezelStyleInline: a small rounded "pill" button
_SMALL_CONTROL = 1  # NSControlSizeSmall
HIDE_W = 46


_WINDOW_DID_MOVE = "NSWindowDidMoveNotification"
EDGE = 14


def _position_file():
    return config.config_dir() / "overlay.json"


def load_anchor() -> tuple[float, float] | None:
    """Saved top-left corner of the panel (screen coordinates), if the user moved it."""
    try:
        data = json.loads(_position_file().read_text())
        return float(data["x"]), float(data["top"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_anchor(x: float, top: float) -> None:
    try:
        path = _position_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"x": round(x), "top": round(top)}))
    except OSError:
        pass


def clamp(x: float, top: float, width: float, height: float, area) -> tuple[float, float]:
    """Keep the panel fully inside `area` (a visible screen frame); returns (x, y bottom)."""
    left, bottom = area.origin.x, area.origin.y
    right, upper = left + area.size.width, bottom + area.size.height
    x = min(max(x, left), right - width)
    y = top - height
    y = min(max(y, bottom), upper - height)
    return x, y


FIELD_MIN_H, FIELD_MAX_H = 26, 150
_COMMAND, _SHIFT = 1 << 20, 1 << 17
_DEVICE_INDEPENDENT = 0xFFFF0000
_CAPS_LOCK = 1 << 16
_EDIT_KEYS = {"v": "paste:", "c": "copy:", "x": "cut:", "a": "selectAll:", "z": "undo:"}


class _Panel(NSPanel):
    """Takes the keyboard only while the user types a prompt. Otherwise Return would press an approval's
    default button while the user is typing somewhere else."""

    typing = False

    def canBecomeKeyWindow(self):
        return bool(self.typing)

    def performKeyEquivalent_(self, event):
        # Rigsby has no menu bar, and ⌘V and friends are menu shortcuts: do them here.
        flags = event.modifierFlags() & _DEVICE_INDEPENDENT & ~_CAPS_LOCK
        key = (event.charactersIgnoringModifiers() or "").lower()
        if self.typing and flags == _COMMAND and key in _EDIT_KEYS:
            return bool(NSApp.sendAction_to_from_(_EDIT_KEYS[key], None, self))
        return objc.super(_Panel, self).performKeyEquivalent_(event)


class _FieldDelegate(NSObject):
    def initWithOverlay_(self, overlay):
        self = objc.super(_FieldDelegate, self).init()
        if self is None:
            return None
        self.overlay = overlay
        return self

    def controlTextDidChange_(self, notification):
        self.overlay._layout()  # the field grows with the text

    def control_textView_doCommandBySelector_(self, control, view, command):
        name = command.decode() if isinstance(command, bytes) else str(command)
        if name == "insertNewline:":
            event = NSApp.currentEvent()
            if event is not None and event.modifierFlags() & _SHIFT:
                view.insertNewlineIgnoringFieldEditor_(None)
            else:
                self.overlay._submit_typed()
            return True
        if name == "cancelOperation:":
            self.overlay._cancel_typed()
            return True
        return False


class _MoveObserver(NSObject):
    def initWithCallback_(self, callback):
        self = objc.super(_MoveObserver, self).init()
        if self is None:
            return None
        self.callback = callback
        return self

    def windowMoved_(self, notification):
        self.callback()


class _ButtonTarget(NSObject):
    def initWithCallback_(self, callback):
        self = objc.super(_ButtonTarget, self).init()
        if self is None:
            return None
        self.callback = callback
        return self

    def fire_(self, sender):
        self.callback()


def play(sound: str) -> None:
    def _play():
        s = NSSound.soundNamed_(sound)
        if s is not None:
            s.play()
    AppHelper.callAfter(_play)


def copy_to_clipboard(text: str) -> None:
    board = NSPasteboard.generalPasteboard()
    board.clearContents()
    board.setString_forType_(text, "public.utf8-plain-text")


class Overlay:
    def __init__(self):
        self._token = 0
        self._targets: list[_ButtonTarget] = []
        self._buttons: list = []
        self._anchor = load_anchor()  # top-left corner once the user has dragged the panel
        self._placing = False  # our own frame changes, as opposed to the user dragging
        self._on_submit = self._on_close = None  # while the user types a prompt
        self._draft = ""  # what was typed when another panel took over; back the next time
        self.on_user_hide = None  # called (main thread) when the user clicks Hide
        self._build()

    # Thread-safe API ------------------------------------------------------------

    def show(self, title: str, body: str = "", *, tone: str = "info",
             buttons: list[Button] | None = None, hide_after: float | None = None) -> None:
        AppHelper.callAfter(self._show, title, body, tone, buttons or [], hide_after)

    def set_title(self, title: str) -> None:
        AppHelper.callAfter(self._title.setStringValue_, title)

    def hide(self) -> None:
        AppHelper.callAfter(self._hide)

    def prompt(self, title: str, body: str, placeholder: str, on_submit, on_close) -> None:
        """Shows a text box with the keyboard in it. Enter: `on_submit(text)`; Esc: `on_close()`."""
        AppHelper.callAfter(self._prompt, title, body, placeholder, on_submit, on_close)

    @property
    def typing(self) -> bool:
        return bool(self._panel.typing)

    def keep_draft(self, text: str) -> None:
        self._draft = text

    # Main thread ----------------------------------------------------------------

    def _build(self) -> None:
        panel = _Panel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, WIDTH, 100),
            _STYLE_BORDERLESS | _STYLE_NONACTIVATING_PANEL,
            NSBackingStoreBuffered,
            False,
        )
        panel.setLevel_(_STATUS_WINDOW_LEVEL)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setHidesOnDeactivate_(False)
        panel.setFloatingPanel_(True)
        panel.setBecomesKeyOnlyIfNeeded_(True)
        panel.setCollectionBehavior_(_JOIN_ALL_SPACES | _STATIONARY | _FULLSCREEN_AUXILIARY)
        panel.setAppearance_(NSAppearance.appearanceNamed_("NSAppearanceNameVibrantDark"))
        panel.setMovableByWindowBackground_(True)  # drag anywhere on the panel to move it
        self._move_observer = _MoveObserver.alloc().initWithCallback_(self._user_moved)
        NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self._move_observer, "windowMoved:", _WINDOW_DID_MOVE, panel,
        )

        effect = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, WIDTH, 100))
        effect.setMaterial_(_HUD_MATERIAL)
        effect.setBlendingMode_(_BEHIND_WINDOW)
        effect.setState_(_ACTIVE)
        effect.setWantsLayer_(True)
        effect.layer().setCornerRadius_(14.0)
        effect.layer().setMasksToBounds_(True)
        panel.setContentView_(effect)

        self._dot = NSTextField.labelWithString_("●")
        self._dot.setFont_(NSFont.systemFontOfSize_(13))
        self._title = NSTextField.labelWithString_("")
        self._title.setFont_(NSFont.boldSystemFontOfSize_(13))
        self._title.setTextColor_(NSColor.whiteColor())
        self._body = NSTextField.wrappingLabelWithString_("")
        self._body.setFont_(NSFont.systemFontOfSize_(12))
        self._body.setTextColor_(NSColor.colorWithWhite_alpha_(0.85, 1.0))
        self._body.setSelectable_(False)  # so dragging the text moves the panel
        self._body.setMaximumNumberOfLines_(10)
        self._hide_target = _ButtonTarget.alloc().initWithCallback_(self._user_hide)
        self._hide_button = NSButton.buttonWithTitle_target_action_("Hide", self._hide_target, "fire:")
        self._hide_button.setBezelStyle_(_BEZEL_INLINE)
        self._hide_button.setControlSize_(_SMALL_CONTROL)
        self._hide_button.setFont_(NSFont.systemFontOfSize_(11))
        self._hide_button.setToolTip_("Hide the panel. It comes back when Rigsby needs you; follow along in the portal.")
        self._field_delegate = _FieldDelegate.alloc().initWithOverlay_(self)
        self._field = NSTextField.textFieldWithString_("")
        self._field.setFont_(NSFont.systemFontOfSize_(13))
        self._field.cell().setWraps_(True)
        self._field.cell().setScrollable_(False)
        self._field.cell().setUsesSingleLineMode_(False)
        self._field.setMaximumNumberOfLines_(0)
        self._field.setDelegate_(self._field_delegate)
        self._field.setHidden_(True)
        self._measure = NSTextField.wrappingLabelWithString_("")  # sizes the field without touching the edit
        self._measure.setFont_(self._field.font())
        for view in (self._dot, self._title, self._body, self._hide_button, self._field):
            effect.addSubview_(view)
        self._panel = panel
        self._effect = effect

    def _show(self, title, body, tone, buttons, hide_after) -> None:
        self._end_typing(keep_draft=True)  # e.g. an approval: it must not inherit the keyboard
        self._token += 1
        token = self._token
        r, g, b = TONE_COLORS.get(tone, TONE_COLORS["info"])
        self._dot.setTextColor_(NSColor.colorWithRed_green_blue_alpha_(r, g, b, 1.0))
        self._title.setStringValue_(title)
        self._body.setStringValue_(body)
        self._set_buttons(buttons)
        self._layout()
        if not self._panel.isVisible():
            self._panel.setAlphaValue_(0.0)
            self._panel.orderFrontRegardless()
            self._panel.animator().setAlphaValue_(1.0)
        if hide_after:
            AppHelper.callLater(hide_after, lambda: self._token == token and self._hide())

    def _prompt(self, title, body, placeholder, on_submit, on_close) -> None:
        self._token += 1  # no pending hide_after may close it
        self._on_submit, self._on_close = on_submit, on_close
        self._panel.typing = True
        r, g, b = TONE_COLORS["info"]
        self._dot.setTextColor_(NSColor.colorWithRed_green_blue_alpha_(r, g, b, 1.0))
        self._title.setStringValue_(title)
        self._body.setStringValue_(body)
        self._set_buttons([])
        self._field.setPlaceholderString_(placeholder)
        self._field.setStringValue_(self._draft)
        self._field.setHidden_(False)
        self._layout()
        self._panel.setAlphaValue_(1.0)
        self._panel.makeKeyAndOrderFront_(None)
        self._panel.makeFirstResponder_(self._field)
        editor = self._field.currentEditor()
        if editor is not None:
            editor.setSelectedRange_((len(editor.string()), 0))  # after the draft, not over it

    def _typed_text(self) -> str:
        editor = self._field.currentEditor()
        return str(editor.string() if editor is not None else self._field.stringValue())

    def _end_typing(self, keep_draft: bool) -> None:
        """Stop typing and give the keyboard back to the app in front."""
        if not self._panel.typing:
            return
        self._draft = self._typed_text() if keep_draft else ""
        self._panel.typing = False
        self._on_submit = self._on_close = None
        self._panel.makeFirstResponder_(None)
        self._field.setStringValue_("")
        self._field.setHidden_(True)
        self._panel.orderOut_(None)  # leaving the screen is what hands the keyboard back

    def _submit_typed(self) -> None:
        text, submit = self._typed_text().strip(), self._on_submit
        if not text or submit is None:
            return
        self._end_typing(keep_draft=False)
        submit(text)

    def _cancel_typed(self) -> None:
        close = self._on_close
        self._end_typing(keep_draft=False)
        self._token += 1
        if close is not None:
            close()

    def _hide(self) -> None:
        self._end_typing(keep_draft=True)
        self._token += 1
        self._panel.orderOut_(None)

    def _user_hide(self) -> None:
        self._hide()
        if self.on_user_hide is not None:
            self.on_user_hide()

    def _set_buttons(self, buttons: list[Button]) -> None:
        for view in self._buttons:
            view.removeFromSuperview()
        self._buttons, self._targets = [], []
        for spec in buttons:
            target = _ButtonTarget.alloc().initWithCallback_(spec.action)
            view = NSButton.buttonWithTitle_target_action_(spec.label, target, "fire:")
            if spec.primary:
                view.setKeyEquivalent_("\r")
            self._effect.addSubview_(view)
            self._buttons.append(view)
            self._targets.append(target)  # keep targets alive

    def _layout(self) -> None:
        inner = WIDTH - 2 * PAD
        title_h = 18
        body_text = self._body.stringValue()
        self._body.setPreferredMaxLayoutWidth_(inner)
        body_h = self._body.cell().cellSizeForBounds_(NSMakeRect(0, 0, inner, 10_000)).height if body_text else 0
        button_h = 28 if self._buttons else 0
        field_h = 0
        if self._panel.typing:
            self._measure.setStringValue_(self._typed_text() or " ")
            wanted = self._measure.cell().cellSizeForBounds_(NSMakeRect(0, 0, inner - 8, 10_000)).height + 10
            field_h = min(max(FIELD_MIN_H, wanted), FIELD_MAX_H)
        height = PAD + title_h + (GAP + field_h if field_h else 0) + (GAP + body_h if body_h else 0) + (GAP + 4 + button_h if button_h else 0) + PAD

        if self._anchor is not None:
            # Where the user put it: keep the top edge fixed and grow downward.
            area = self._screen_area(*self._anchor)
            x, y = clamp(self._anchor[0], self._anchor[1], WIDTH, height, area)
        else:
            area = (NSScreen.mainScreen() or NSScreen.screens()[0]).visibleFrame()
            x = area.origin.x + area.size.width - WIDTH - EDGE
            y = area.origin.y + (area.size.height - height) / 2
        self._placing = True
        try:
            self._panel.setFrame_display_(NSMakeRect(x, y, WIDTH, height), True)
        finally:
            self._placing = False
        self._effect.setFrame_(NSMakeRect(0, 0, WIDTH, height))

        top = height - PAD - title_h
        self._dot.setFrame_(NSMakeRect(PAD, top, 16, title_h))
        self._title.setFrame_(NSMakeRect(PAD + 18, top, inner - 18 - HIDE_W - GAP, title_h))
        self._hide_button.setFrame_(NSMakeRect(WIDTH - PAD - HIDE_W, top, HIDE_W, title_h))
        self._body.setFrame_(NSMakeRect(PAD, top - GAP - body_h, inner, body_h))
        if field_h:
            self._field.setFrame_(NSMakeRect(PAD, PAD, inner, field_h))
        cursor = WIDTH - PAD
        for view in reversed(self._buttons):
            view.sizeToFit()
            w = max(76, view.frame().size.width)
            cursor -= w
            view.setFrame_(NSMakeRect(cursor, PAD - 2, w, button_h))
            cursor -= GAP

    def _screen_area(self, x: float, top: float):
        """Visible frame of the screen containing the point, else the main screen's."""
        for screen in NSScreen.screens():
            f = screen.frame()
            if f.origin.x <= x < f.origin.x + f.size.width and f.origin.y < top <= f.origin.y + f.size.height:
                return screen.visibleFrame()
        return (NSScreen.mainScreen() or NSScreen.screens()[0]).visibleFrame()

    def _user_moved(self) -> None:
        if self._placing:
            return
        frame = self._panel.frame()
        self._anchor = (frame.origin.x, frame.origin.y + frame.size.height)
        save_anchor(*self._anchor)

    def reset_position(self) -> None:
        """Back to the default spot at the right edge."""
        def _reset():
            self._anchor = None
            try:
                _position_file().unlink()
            except OSError:
                pass
            if self._panel.isVisible():
                self._layout()
        AppHelper.callAfter(_reset)
