import threading
import time

import pytest

from rigsby_client.voice.hotkey import HoldDetector
from rigsby_client.voice.ui import OverlayUI

np = pytest.importorskip("numpy")
from rigsby_client.voice.transcriber import clean_command  # noqa: E402


class FakeScheduler:
    def __init__(self):
        self.now = 0.0
        self.activity = 0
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
    d = HoldDetector(
        on_start=lambda: events.append("start"),
        on_stop=lambda: events.append("stop"),
        on_cancel=lambda reason: events.append(f"cancel:{reason}"),
        on_tap=lambda: events.append("tap"),
        activity=lambda: sched.activity,
        schedule=sched.schedule,
        clock=lambda: sched.now,
    )
    return d, sched, events


def test_hold_speak_release():
    d, sched, events = detector()
    d.press(); sched.advance(0.45)
    assert events == ["start"]
    sched.advance(1.5); d.release()
    assert events == ["start", "stop"]


def test_tap_types_and_never_listens():
    d, sched, events = detector()
    d.press(); sched.advance(0.1); d.release(); sched.advance(1)
    assert events == ["tap"]


def test_between_a_tap_and_a_hold_is_neither():
    d, sched, events = detector()
    d.press(); sched.advance(0.35); d.release(); sched.advance(1)
    assert events == []


def test_shortcuts_are_not_taps():
    d, sched, events = detector()
    d.press(); sched.advance(0.1); d.other_input(); d.release()     # Ctrl+C, Ctrl+click, Ctrl+scroll
    d.press(); sched.advance(0.1); sched.activity += 1; d.release()  # a key only the system saw (Ctrl+left)
    d.press(); d.escape(); d.release()                               # Ctrl+Esc
    sched.advance(1)
    assert events == []


def test_a_key_only_the_system_saw_means_no_listening():
    d, sched, events = detector()
    d.press(); sched.activity += 1; sched.advance(0.45); sched.advance(2); d.release()
    assert events == []


def test_a_press_whose_release_was_missed_is_not_a_tap():
    d, sched, events = detector()
    d.press(); sched.advance(0.1); d.press(); sched.advance(0.1)
    assert events == []


def test_shortcut_never_starts_and_cancels_if_started():
    d, sched, events = detector()
    d.press(); d.other_input(); sched.advance(1); d.release()
    assert events == []
    d.press(); sched.advance(0.45); d.other_input(); d.release()
    assert events == ["start", "cancel:control was used with another key"]


def test_esc_while_speaking_cancels_and_is_kept_from_other_apps():
    d, sched, events = detector()
    d.press(); sched.advance(0.45); sched.advance(2)
    assert d.escape() is True          # used here: the tap drops it
    assert d.escape() is False         # a repeat while still held cancels nothing more
    d.release(); sched.advance(1)
    assert events == ["start", "cancel:Cancelled"]


def test_esc_before_recording_starts_is_ctrl_esc_and_never_starts():
    d, sched, events = detector()
    d.press(); assert d.escape() is False
    sched.advance(1); d.release()
    assert events == []


def test_esc_without_control_is_left_alone():
    d, sched, events = detector()
    assert d.escape() is False
    d.press(); sched.advance(0.45); sched.advance(2); d.release()
    assert d.escape() is False and events == ["start", "stop"]


def test_the_next_press_after_esc_works():
    d, sched, events = detector()
    d.press(); sched.advance(0.45); d.escape(); d.release()
    d.press(); sched.advance(0.45); sched.advance(2); d.release()
    assert events == ["start", "cancel:Cancelled", "start", "stop"]


def test_too_short_recording_is_cancelled():
    d, sched, events = detector()
    d.press(); sched.advance(0.45); sched.advance(0.1); d.release()
    assert events == ["start", "cancel:Hold control while you speak"]


def test_stale_timer_from_previous_press_is_ignored():
    d, sched, events = detector()
    d.press(); d.other_input(); sched.advance(0.1); d.release()
    d.press(); sched.advance(0.31)  # first press's timer fires now, second's not yet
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
    d.press(); sched.advance(0.45); sched.advance(1.0)  # recording; the release event never arrives
    d.press(); sched.advance(0.45)  # next press still works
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

from rigsby_client.voice.keys import ALT, C, CTRL, ESC, OTHER, RIGHT_CTRL, SHIFT, KeyRouter  # noqa: E402


class _Detector:
    def __init__(self):
        self.events = []

    def press(self):
        self.events.append("down")

    def release(self):
        self.events.append("up")

    def escape(self):
        self.events.append("esc")

    def other_input(self):
        self.events.append("other")


def _router():
    detector, clips = _Detector(), []
    router = KeyRouter(detector, on_clip_shortcut=lambda: clips.append(1), dispatch=lambda fn: fn())
    return router, detector.events, clips


def test_ctrl_hold_ignores_key_repeat():
    router, events, _ = _router()
    for _ in range(5):
        router.press(CTRL)  # key repeat while held
    router.release(CTRL)
    assert events == ["down", "up"]


def test_other_keys_while_held_spoil_and_esc_cancels():
    router, events, _ = _router()
    router.press(OTHER)
    router.release(OTHER)
    router.press(CTRL)
    router.press(ESC)
    router.press(OTHER)
    router.release(CTRL)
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


def test_ctrl_alt_c_is_not_for_listening():
    router, events, clips = _router()
    router.press(CTRL)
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
    d = HoldDetector(on_start=lambda: None, on_stop=lambda: None, on_cancel=events.append, on_tap=lambda: None,
                     schedule=lambda delay, fn: fn(), clock=lambda: 0.0, key_name="Ctrl")
    d.press()
    d.release()
    assert events == ["Hold Ctrl while you speak"]


def test_desktop_loop_runs_calls_and_timers_in_order():
    from rigsby_client.voice.desktop import Loop

    loop, seen = Loop(), []
    loop.call_later(0.05, lambda: (seen.append("later"), loop.stop()))
    loop.call_after(seen.append, "now")
    loop.call_after(lambda: 1 / 0)  # an error doesn't stop the loop
    loop.run()
    assert seen == ["now", "later"]


def test_question_says_how_to_type_and_can_be_shown_again():
    surface = FakeSurface()
    ui = OverlayUI(surface, threading.Event(), log=lambda m: None)
    ui.show_question()
    assert surface.shown == []   # nothing asked
    thread, result = run_in_thread(lambda: ui.ask("Which Ravi?"))
    deadline = time.time() + 2
    while not surface.shown and time.time() < deadline:
        time.sleep(0.01)
    ui.show_question()
    assert len(surface.shown) == 2 and "Which Ravi?" in surface.shown[1]["body"] and "tap it to type" in surface.shown[1]["body"]
    ui.deliver_answer("Ravi K")
    thread.join(2)
    assert result["value"] == "Ravi K"


class _Mouse:
    def __init__(self):
        self.calls = []

    def start(self):
        self.calls.append("start")

    def stop(self):
        self.calls.append("stop")


def test_either_ctrl_works_and_the_mouse_is_watched_only_meanwhile():
    for key in (CTRL, RIGHT_CTRL):
        d, mouse = _Detector(), _Mouse()
        router = KeyRouter(d, None, dispatch=lambda fn: fn(), mouse=mouse)
        router.press(OTHER); router.release(OTHER)
        assert mouse.calls == []
        router.press(key); router.release(key)
        assert d.events == ["down", "up"] and mouse.calls == ["start", "stop"]


def test_modifiers_first_both_ctrls_and_altgr_are_shortcuts():
    for keys in ((SHIFT, CTRL), (CTRL, RIGHT_CTRL), (CTRL, ALT)):   # AltGr sends Ctrl, then Alt
        router, events, _ = _router()
        for key in keys:
            router.press(key)
        assert events == ["down", "other"]


# macOS key events ------------------------------------------------------------------------

def _mac():
    from rigsby_client.voice.hotkey import ControlKeys

    d, clips = _Detector(), []
    return ControlKeys(d, on_clip_shortcut=lambda: clips.append(1)), d, clips


def test_mac_either_control_key_goes_down_and_up():
    from rigsby_client.voice.hotkey import CONTROL

    for code, bit in ((59, 0x1), (62, 0x2000)):
        keys, d, _ = _mac()
        d.held = True
        keys.flags_changed(code, CONTROL | bit)
        keys.flags_changed(code, 0)
        assert d.events == ["down", "up"]


def test_mac_other_modifiers_and_the_second_control_are_shortcuts():
    from rigsby_client.voice.hotkey import COMMAND, CONTROL

    keys, d, _ = _mac()
    d.held = True
    keys.flags_changed(59, CONTROL | 0x1 | COMMAND)     # ⌘ was already down
    assert d.events == ["down", "other"]
    keys, d, _ = _mac()
    d.held = True
    keys.flags_changed(59, CONTROL | 0x1)
    keys.flags_changed(62, CONTROL | 0x1 | 0x2000)
    keys.flags_changed(62, CONTROL | 0x1)               # the right one up: the left is still down
    assert d.events == ["down", "other"]
    keys.flags_changed(59, 0)
    assert d.events[-1] == "up"


def test_mac_keys_while_held_and_the_clipboard_shortcut():
    from rigsby_client.voice.hotkey import CONTROL, OPTION

    keys, d, clips = _mac()
    assert keys.key_down(8, CONTROL | OPTION) is False and clips == [1]
    keys.key_down(8, CONTROL | OPTION, repeat=True)
    assert clips == [1] and d.events == ["other", "other"]
    keys.key_down(53, 0)
    assert d.events[-1] == "esc"
