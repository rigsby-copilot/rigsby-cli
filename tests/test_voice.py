import threading
import time

import pytest

from rigsby_client.voice.hotkey import FnHoldDetector
from rigsby_client.voice.ui import OverlayUI

np = pytest.importorskip("numpy")
from rigsby_client.voice.transcriber import clean_command  # noqa: E402


class FakeScheduler:
    def __init__(self):
        self.now = 0.0
        self.pending = []

    def schedule(self, delay, fn):
        self.pending.append((self.now + delay, fn))

    def advance(self, seconds):
        self.now += seconds
        due = [p for p in self.pending if p[0] <= self.now]
        self.pending = [p for p in self.pending if p[0] > self.now]
        for _, fn in due:
            fn()


def detector():
    sched = FakeScheduler()
    events = []
    d = FnHoldDetector(
        on_start=lambda: events.append("start"),
        on_stop=lambda: events.append("stop"),
        on_cancel=lambda reason: events.append(f"cancel:{reason}"),
        schedule=sched.schedule,
        clock=lambda: sched.now,
    )
    return d, sched, events


def test_hold_speak_release():
    d, sched, events = detector()
    d.fn_down(); sched.advance(0.3)
    assert events == ["start"]
    sched.advance(1.5); d.fn_up()
    assert events == ["start", "stop"]


def test_quick_tap_never_starts():
    d, sched, events = detector()
    d.fn_down(); sched.advance(0.1); d.fn_up(); sched.advance(1)
    assert events == []


def test_fn_shortcut_never_starts_and_cancels_if_started():
    d, sched, events = detector()
    d.fn_down(); d.other_input(); sched.advance(1); d.fn_up()
    assert events == []
    d.fn_down(); sched.advance(0.3); d.other_input(); d.fn_up()
    assert events == ["start", "cancel:Fn was used with another key"]


def test_esc_while_speaking_cancels_and_is_kept_from_other_apps():
    d, sched, events = detector()
    d.fn_down(); sched.advance(0.3); sched.advance(2)
    assert d.escape() is True          # used here: the tap drops it
    assert d.escape() is True          # a repeat while still held cancels nothing more
    d.fn_up(); sched.advance(1)
    assert events == ["start", "cancel:Cancelled"]


def test_esc_before_recording_starts_means_it_never_starts():
    d, sched, events = detector()
    d.fn_down(); assert d.escape() is True
    sched.advance(1); d.fn_up()
    assert events == []


def test_esc_without_fn_is_left_alone():
    d, sched, events = detector()
    assert d.escape() is False
    d.fn_down(); sched.advance(0.3); sched.advance(2); d.fn_up()
    assert d.escape() is False and events == ["start", "stop"]


def test_the_next_press_after_esc_works():
    d, sched, events = detector()
    d.fn_down(); sched.advance(0.3); d.escape(); d.fn_up()
    d.fn_down(); sched.advance(0.3); sched.advance(2); d.fn_up()
    assert events == ["start", "cancel:Cancelled", "start", "stop"]


def test_too_short_recording_is_cancelled():
    d, sched, events = detector()
    d.fn_down(); sched.advance(0.3); sched.advance(0.1); d.fn_up()
    assert events == ["start", "cancel:Hold Fn while you speak"]


def test_stale_timer_from_previous_press_is_ignored():
    d, sched, events = detector()
    d.fn_down(); sched.advance(0.1); d.fn_up()
    d.fn_down(); sched.advance(0.16)  # first press's timer fires now, second's not yet
    assert events == []
    sched.advance(0.1)
    assert events == ["start"]


class FakeSurface:
    def __init__(self):
        self.shown = []

    def show(self, title, body="", *, tone="info", buttons=None, hide_after=None):
        self.shown.append({"title": title, "body": body, "tone": tone, "buttons": buttons or []})

    def hide(self):
        pass

    def press(self, label, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for screen in reversed(self.shown):
                for button in screen["buttons"]:
                    if button.label == label:
                        button.action()
                        return
            time.sleep(0.01)
        raise AssertionError(f"no {label!r} button shown")


def run_in_thread(fn):
    result = {}
    thread = threading.Thread(target=lambda: result.setdefault("value", fn()))
    thread.start()
    return thread, result


@pytest.mark.parametrize("label,expected", [("Approve", True), ("Deny", False)])
def test_approval_needs_a_click(label, expected):
    surface = FakeSurface()
    ui = OverlayUI(surface, threading.Event(), log=lambda _m: None)
    thread, result = run_in_thread(lambda: ui.confirm("tap 'Place order'", ["places the order"]))
    surface.press(label)
    thread.join(2)
    assert result["value"] is expected
    assert any(s["title"] == "Approve this?" and "Place order" in s["body"] for s in surface.shown)


def test_stop_denies_pending_approval_and_sets_cancel():
    surface = FakeSurface()
    cancel = threading.Event()
    ui = OverlayUI(surface, cancel, log=lambda _m: None)
    thread, result = run_in_thread(lambda: ui.confirm("pay", ["payment"]))
    time.sleep(0.05)
    ui.stop()
    thread.join(2)
    assert result["value"] is False and cancel.is_set()


def test_spoken_answer_is_delivered():
    surface = FakeSurface()
    ui = OverlayUI(surface, threading.Event(), log=lambda _m: None)
    thread, result = run_in_thread(lambda: ui.ask("Which account?"))
    deadline = time.time() + 2
    while not ui.awaiting_answer and time.time() < deadline:
        time.sleep(0.01)
    ui.deliver_answer("the alaiy one")
    thread.join(2)
    assert result["value"] == "the alaiy one"
    assert not ui.awaiting_answer


@pytest.mark.parametrize("raw,clean", [
    ("Hey Rigsby, open settings.", "open settings"),
    ("Here Rigsby, get my GitHub code.", "get my GitHub code"),
    ("Rigsby: order a coke.", "order a coke"),
    ("open the rigsby app", "open the rigsby app"),
])
def test_wake_word_is_stripped(raw, clean):
    assert clean_command(raw) == clean


class Rect:
    class _P:
        def __init__(self, x, y): self.x, self.y = x, y

    class _S:
        def __init__(self, w, h): self.width, self.height = w, h

    def __init__(self, x, y, w, h):
        self.origin, self.size = Rect._P(x, y), Rect._S(w, h)


def test_panel_is_kept_on_screen():
    from rigsby_client.voice.overlay import clamp

    area = Rect(0, 0, 1440, 900)
    assert clamp(100, 800, 330, 120, area) == (100, 680)        # where the user put it
    assert clamp(1300, 800, 330, 120, area) == (1110, 680)      # pushed in from the right edge
    assert clamp(-50, 950, 330, 120, area) == (0, 780)          # above and left of the screen
    assert clamp(100, 60, 330, 120, area) == (100, 0)           # grew past the bottom


def test_panel_position_round_trips(tmp_path, monkeypatch):
    from rigsby_client.voice import overlay

    monkeypatch.setattr(overlay, "_position_file", lambda: tmp_path / "overlay.json")
    assert overlay.load_anchor() is None
    overlay.save_anchor(212.4, 640.6)
    assert overlay.load_anchor() == (212.0, 641.0)


def test_auto_engine_prefers_apple_when_available(monkeypatch):
    from rigsby_client.voice import apple, transcriber

    monkeypatch.setattr(apple, "unavailable_reason", lambda: None)
    assert type(transcriber.make_transcriber("auto")).__name__ == "AppleTranscriber"
    monkeypatch.setattr(apple, "unavailable_reason", lambda: "needs macOS 26")
    assert type(transcriber.make_transcriber("auto")).__name__ == "WhisperTranscriber"
    assert type(transcriber.make_transcriber("whisper")).__name__ == "WhisperTranscriber"
    assert type(transcriber.make_transcriber("apple")).__name__ == "AppleTranscriber"


def test_wav_written_for_apple_helper(tmp_path):
    import wave as wavmod

    from rigsby_client.voice.apple import write_wav

    audio = np.sin(np.linspace(0, 100, 16000)).astype(np.float32) * 1.5  # clipped above 1.0
    path = tmp_path / "a.wav"
    write_wav(str(path), audio)
    with wavmod.open(str(path)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (16000, 1, 2, 16000)


def test_missed_release_does_not_leave_push_to_talk_stuck():
    d, sched, events = detector()
    d.fn_down(); sched.advance(0.3); sched.advance(1.0)  # recording; the release event never arrives
    d.fn_down(); sched.advance(0.3)  # next press still works
    assert events == ["start", "stop", "start"]


def test_failed_mic_start_does_not_look_like_recording(monkeypatch):
    import sys
    import types

    from rigsby_client.voice.recorder import Recorder

    class BrokenStream:
        closed = False

        def __init__(self, **kwargs):
            pass

        def start(self):
            raise RuntimeError("device busy")

        def close(self):
            BrokenStream.closed = True

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(InputStream=BrokenStream))
    r = Recorder()
    with pytest.raises(RuntimeError):
        r.start()
    assert not r.recording and BrokenStream.closed


def test_detach_stops_recording_immediately_and_keeps_audio(monkeypatch):
    import sys
    import types

    from rigsby_client.voice.recorder import Recorder

    class Stream:
        def __init__(self, callback, **kwargs):
            self.callback = callback

        def start(self):
            self.callback(np.ones((160, 1), dtype=np.float32), 160, None, None)

        def stop(self):
            pass

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(InputStream=Stream))
    r = Recorder()
    r.start()
    recording = r.detach()
    assert not r.recording
    assert recording.finish().size == 160


# Windows / Linux keys (voice/keys.py) ----------------------------------------------------------

from rigsby_client.voice.keys import ALT, C, CTRL, ESC, HOLD, OTHER, RIGHT_ALT, SHIFT, KeyRouter  # noqa: E402


class _Detector:
    def __init__(self):
        self.events = []

    def fn_down(self):
        self.events.append("down")

    def fn_up(self):
        self.events.append("up")

    def escape(self):
        self.events.append("esc")

    def other_input(self):
        self.events.append("other")


def _router():
    detector, clips = _Detector(), []
    router = KeyRouter(detector, on_clip_shortcut=lambda: clips.append(1), dispatch=lambda fn: fn())
    return router, detector.events, clips


def test_right_ctrl_hold_ignores_key_repeat():
    router, events, _ = _router()
    for _ in range(5):
        router.press(HOLD)  # key repeat while held
    router.release(HOLD)
    assert events == ["down", "up"]


def test_other_keys_while_held_spoil_and_esc_cancels():
    router, events, _ = _router()
    router.press(OTHER)
    router.release(OTHER)
    router.press(HOLD)
    router.press(ESC)
    router.press(OTHER)
    router.release(HOLD)
    assert events == ["down", "esc", "other", "up"]


def test_ctrl_alt_c_sends_the_clipboard_once_per_press():
    router, _, clips = _router()
    router.press(CTRL)
    router.press(ALT)
    router.press(C)
    router.press(C)  # repeat
    router.release(C)
    router.press(C)
    assert clips == [1, 1]
    router.press(SHIFT)
    router.release(C)
    router.press(C)
    assert clips == [1, 1]  # Ctrl+Alt+Shift+C is something else


def test_ctrl_alt_c_with_right_ctrl_works_and_cancels_listening():
    router, events, clips = _router()
    router.press(HOLD)
    router.press(ALT)
    router.press(C)
    assert clips == [1] and events == ["down", "other", "other"]


def test_c_alone_or_ctrl_c_does_nothing():
    router, _, clips = _router()
    router.press(C)
    router.release(C)
    router.press(CTRL)
    router.press(C)
    assert clips == []


def test_hold_key_name_in_cancel_messages():
    events = []
    d = FnHoldDetector(on_start=lambda: None, on_stop=lambda: None, on_cancel=events.append,
                       schedule=lambda delay, fn: fn(), clock=lambda: 0.0, key_name="Right Ctrl")
    d.fn_down()
    d.fn_up()
    assert events == ["Hold Right Ctrl while you speak"]


def test_desktop_loop_runs_calls_and_timers_in_order():
    from rigsby_client.voice.desktop import Loop

    loop, seen = Loop(), []
    loop.call_later(0.05, lambda: (seen.append("later"), loop.stop()))
    loop.call_after(seen.append, "now")
    loop.call_after(lambda: 1 / 0)  # an error doesn't stop the loop
    loop.run()
    assert seen == ["now", "later"]


# Typing (fn + right ⌘) ------------------------------------------------------------

def test_type_shortcut_is_fn_and_right_command_in_either_order():
    from rigsby_client.voice.hotkey import (COMMAND, FN_FLAG, FN_KEY_CODE, RIGHT_COMMAND_FLAG, RIGHT_COMMAND_KEY_CODE,
                                            SHIFT, is_type_shortcut)

    both = FN_FLAG | COMMAND | RIGHT_COMMAND_FLAG
    assert is_type_shortcut(RIGHT_COMMAND_KEY_CODE, both) and is_type_shortcut(FN_KEY_CODE, both)
    assert not is_type_shortcut(RIGHT_COMMAND_KEY_CODE, FN_FLAG)                    # released
    assert not is_type_shortcut(55, FN_FLAG | COMMAND | 0x08)                       # left ⌘
    assert not is_type_shortcut(RIGHT_COMMAND_KEY_CODE, COMMAND | RIGHT_COMMAND_FLAG)  # no fn
    assert not is_type_shortcut(RIGHT_COMMAND_KEY_CODE, both | SHIFT)


def test_question_says_how_to_type_and_can_be_shown_again(monkeypatch):
    from rigsby_client.voice import ui as ui_module

    monkeypatch.setitem(ui_module.TYPE_KEY, "label", "fn + right ⌘")
    surface = FakeSurface()
    ui = OverlayUI(surface, threading.Event(), log=lambda m: None)
    ui.show_question()
    assert surface.shown == []   # nothing asked
    thread, result = run_in_thread(lambda: ui.ask("Which Ravi?"))
    deadline = time.time() + 2
    while not surface.shown and time.time() < deadline:
        time.sleep(0.01)
    ui.show_question()
    assert len(surface.shown) == 2 and "Which Ravi?" in surface.shown[1]["body"] and "fn + right ⌘" in surface.shown[1]["body"]
    ui.deliver_answer("Ravi K")
    thread.join(2)
    assert result["value"] == "Ravi K"


# Typing on Windows and Linux (Right Ctrl + Right Alt) -----------------------------

def _type_router():
    typed, clips = [], []
    router = KeyRouter(_Detector(), on_clip_shortcut=lambda: clips.append(1), dispatch=lambda fn: fn(),
                       on_type_shortcut=lambda: typed.append(1))
    return router, typed, clips


@pytest.mark.parametrize("down", [(HOLD, RIGHT_ALT), (RIGHT_ALT, HOLD), (HOLD, CTRL, RIGHT_ALT)])  # last: AltGr
@pytest.mark.parametrize("backwards", [False, True])
def test_type_shortcut_fires_once_when_both_are_released(down, backwards):
    router, typed, _ = _type_router()
    for key in down:
        router.press(key)
        router.press(key)  # repeat
    up = list(reversed(down)) if backwards else list(down)
    for key in up[:-1]:
        router.release(key)
    if CTRL not in down:
        assert typed == []
    router.release(up[-1])
    assert typed == [1]


@pytest.mark.parametrize("extra", [C, OTHER, ESC, SHIFT])
def test_another_key_means_it_is_not_the_type_shortcut(extra):
    router, typed, clips = _type_router()
    for key in (HOLD, RIGHT_ALT, extra):
        router.press(key)
    for key in (extra, RIGHT_ALT, HOLD):
        router.release(key)
    assert typed == [] and clips == ([1] if extra == C else [])


def test_right_ctrl_or_right_alt_alone_is_not_the_type_shortcut():
    router, typed, _ = _type_router()
    for key in (HOLD, RIGHT_ALT):
        router.press(key)
        router.release(key)
    for key in (CTRL, RIGHT_ALT):
        router.press(key)
    for key in (RIGHT_ALT, CTRL):
        router.release(key)
    assert typed == []
