"""Push-to-talk on Windows and Linux, run by `rigsby start` there (the macOS version is listener.py).

Hold Right Ctrl → the panel shows "Listening" and the mic records. Release → speech is transcribed on this
computer with Whisper → the command runs on the Rigsby server, with progress, approvals (buttons) and
questions (answered by holding Right Ctrl again) on the panel and in the portal. Tapping Right Ctrl + Right Alt
opens a text box in the panel, to type instead (typebox.py). Ctrl+Alt+C sends this
clipboard to your other devices. The panel is a small always-on-top Tk window; without Tk (or a display)
everything still shows in the portal.
"""

from __future__ import annotations

import heapq
import itertools
import os
import queue
import signal
import sys
import threading
import time
import traceback
from typing import Callable

from rigsby_client.portal.hub import Hub, MirrorSurface
from rigsby_client.portal.server import DEFAULT_PORT as PORTAL_PORT, PortalServer, RemoteBackend
from rigsby_client.server_link import ServerLink, load_settings, remote_run
from rigsby_client.voice import ui as ui_module
from rigsby_client import sites
from rigsby_client.voice.hotkey import USED_WITH_ANOTHER_KEY, FnHoldDetector
from rigsby_client.voice.keys import (CLIP_SHORTCUT_LABEL, HOLD_KEY_LABEL, TYPE_SHORTCUT_LABEL, KeyRouter,
                                      install_key_listener, wayland_warning)
from rigsby_client.voice.recorder import MAX_SECONDS, Recorder
from rigsby_client.voice.transcriber import WhisperTranscriber, clean_command
from rigsby_client.voice.typebox import TypeBox
from rigsby_client.voice.ui import SHOW_MESSAGE, Button, ElsewhereUI, OverlayUI, UnlockOfferUI, offer_message
from rigsby_client.watch.rules import extract_code
from rigsby_core.models.task import TaskStatus, recap

LEVEL_BARS = "▁▂▃▄▅▆▇█"
KEY = HOLD_KEY_LABEL


class Loop:
    """The main thread's work queue: `call_after` from any thread, `call_later` for timers. Also keeps a
    Tk window responsive when there is one."""

    def __init__(self):
        self._queue: queue.Queue = queue.Queue()
        self._timers: list = []
        self._lock = threading.Lock()
        self._ids = itertools.count()
        self._stopped = threading.Event()
        self.tk_root = None

    def call_after(self, fn: Callable, *args) -> None:
        self._queue.put((fn, args))

    def call_later(self, delay: float, fn: Callable, *args) -> None:
        with self._lock:
            heapq.heappush(self._timers, (time.monotonic() + delay, next(self._ids), fn, args))

    def stop(self) -> None:
        self._stopped.set()

    def run(self) -> None:
        while not self._stopped.is_set():
            due = []
            with self._lock:
                now = time.monotonic()
                while self._timers and self._timers[0][0] <= now:
                    due.append(heapq.heappop(self._timers))
            for _, _, fn, args in due:
                self._call(fn, args)
            while True:
                try:
                    fn, args = self._queue.get_nowait()
                except queue.Empty:
                    break
                self._call(fn, args)
            if self.tk_root is not None:
                try:
                    self.tk_root.update()
                except Exception:  # noqa: BLE001 - the window is gone; keep running without it
                    self.tk_root = None
            self._stopped.wait(0.02)

    @staticmethod
    def _call(fn: Callable, args: tuple) -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - one bad callback must not stop push-to-talk
            traceback.print_exc()


TONE_COLORS = {"listen": "#ff4545", "busy": "#599eff", "warn": "#ffbf33", "ok": "#4dd973", "error": "#ff6666",
               "info": "#bfbfc7"}
WIDTH = 330


class Foreground:
    """Windows doesn't let a background program take the keyboard by itself: joining the front window's input
    for a moment allows it. Elsewhere Tk's focus_force is enough, and the window manager gives focus back."""

    def __init__(self):
        self._before = 0

    def take(self, root) -> None:
        if sys.platform != "win32":
            return
        import ctypes

        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        self._before = user32.GetForegroundWindow()
        window = user32.GetAncestor(root.winfo_id(), 2) or root.winfo_id()  # GA_ROOT
        other = user32.GetWindowThreadProcessId(self._before, None) if self._before else 0
        mine = kernel32.GetCurrentThreadId()
        joined = bool(other) and other != mine and user32.AttachThreadInput(mine, other, True)
        try:
            user32.SetForegroundWindow(window)
        finally:
            if joined:
                user32.AttachThreadInput(mine, other, False)

    def give_back(self) -> None:
        if sys.platform == "win32" and self._before:
            import ctypes

            ctypes.windll.user32.SetForegroundWindow(self._before)
        self._before = 0


FIELD_MAX_LINES = 8


class TkOverlay:
    """The floating panel at the top right of the screen. Public methods are safe from any thread."""

    def __init__(self, loop: Loop):
        import tkinter as tk

        self.tk, self.loop = tk, loop
        self.on_user_hide: Callable[[], None] | None = None
        self._token = 0
        self.typing = False
        self._on_submit = self._on_close = None  # while the user types
        self._draft = ""  # what was typed when another panel took over; back the next time
        self._foreground = Foreground()
        root = tk.Tk()
        root.withdraw()
        root.title("Rigsby")
        root.overrideredirect(True)  # no title bar
        root.attributes("-topmost", True)
        bg, fg = "#1f1f24", "#f2f2f5"
        root.configure(bg=bg, padx=16, pady=12)
        head = tk.Frame(root, bg=bg)
        head.pack(fill="x")
        self.dot = tk.Label(head, text="●", bg=bg, fg=TONE_COLORS["info"], font=("TkDefaultFont", 11))
        self.dot.pack(side="left")
        self.title = tk.Label(head, text="", bg=bg, fg=fg, anchor="w", justify="left",
                              font=("TkDefaultFont", 11, "bold"), wraplength=WIDTH - 70)
        self.title.pack(side="left", padx=(6, 0), fill="x", expand=True)
        close = tk.Label(head, text="✕", bg=bg, fg="#9a9aa2", cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda _e: self._user_hide())
        self.body = tk.Label(root, text="", bg=bg, fg="#c8c8cf", anchor="w", justify="left", wraplength=WIDTH - 32)
        self.body.pack(fill="x", pady=(6, 0))
        self.buttons = tk.Frame(root, bg=bg)
        self.buttons.pack(fill="x", pady=(8, 0))
        self.field = tk.Text(root, height=1, width=1, wrap="word", undo=True, relief="flat", padx=6, pady=5,
                             bg="#2c2c33", fg=fg, insertbackground=fg, font="TkDefaultFont")
        self.field.bind("<Return>", self._submit_typed)
        self.field.bind("<KP_Enter>", self._submit_typed)
        self.field.bind("<Shift-Return>", lambda _e: None)  # Tk's own: a new line
        self.field.bind("<Escape>", self._cancel_typed)
        self.field.bind("<KeyRelease>", lambda _e: self._fit_field())
        self.root = root
        loop.tk_root = root

    # Public, any thread ---------------------------------------------------------------------

    def show(self, title: str, body: str = "", *, tone: str = "info", buttons: list[Button] | None = None,
             hide_after: float | None = None) -> None:
        self.loop.call_after(self._show, title, body, tone, list(buttons or []), hide_after)

    def set_title(self, title: str) -> None:
        self.loop.call_after(lambda: self.title.configure(text=title))

    def hide(self) -> None:
        self.loop.call_after(self._hide)

    def prompt(self, title: str, body: str, placeholder: str, on_submit, on_close) -> None:
        """Shows a text box with the keyboard in it. Enter: `on_submit(text)`; Esc: `on_close()`."""
        self.loop.call_after(self._prompt, title, body, on_submit, on_close)

    def keep_draft(self, text: str) -> None:
        self._draft = text

    def reset_position(self) -> None:
        pass

    # Main thread ----------------------------------------------------------------------------

    def _show(self, title: str, body: str, tone: str, buttons: list[Button], hide_after: float | None) -> None:
        self._end_typing(keep_draft=True)  # e.g. an approval: it must not inherit the keyboard
        self._token += 1
        token = self._token
        self._fill(title, body, tone, buttons)
        self._place()
        if hide_after:
            self.loop.call_later(hide_after, self._hide_if, token)

    def _fill(self, title: str, body: str, tone: str, buttons: list[Button]) -> None:
        self.dot.configure(fg=TONE_COLORS.get(tone, TONE_COLORS["info"]))
        self.title.configure(text=title)
        self.body.configure(text=body)
        if body:
            self.body.pack(fill="x", pady=(6, 0))
        else:
            self.body.pack_forget()
        for child in self.buttons.winfo_children():
            child.destroy()
        for b in reversed(buttons):
            self.tk.Button(self.buttons, text=b.label, command=b.action,
                           default="active" if b.primary else "normal").pack(side="right", padx=(6, 0))

    def _place(self) -> None:
        root = self.root
        root.update_idletasks()
        x = root.winfo_screenwidth() - max(WIDTH, root.winfo_reqwidth()) - 24
        root.geometry(f"{max(WIDTH, root.winfo_reqwidth())}x{root.winfo_reqheight()}+{x}+48")
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)

    def _prompt(self, title: str, body: str, on_submit, on_close) -> None:
        self._token += 1  # no pending hide_after may close it
        self._fill(title, body, "info", [])
        self._on_submit, self._on_close = on_submit, on_close
        self.typing = True
        self.field.delete("1.0", "end")
        self.field.insert("1.0", self._draft)
        self.field.edit_reset()
        self.field.pack(fill="x", pady=(8, 0), before=self.buttons)
        self._fit_field()
        self._foreground.take(self.root)
        self.root.focus_force()
        self.field.focus_force()
        self.field.mark_set("insert", "end-1c")

    def _typed_text(self) -> str:
        return self.field.get("1.0", "end-1c")

    def _fit_field(self) -> None:
        if not self.typing:
            return
        self.root.update_idletasks()
        lines = self.field.count("1.0", "end", "displaylines") or 1
        lines = lines[0] if isinstance(lines, tuple) else lines
        self.field.configure(height=min(max(1, lines), FIELD_MAX_LINES))
        self._place()

    def _end_typing(self, keep_draft: bool) -> None:
        """Stop typing and give the keyboard back to the app in front."""
        if not self.typing:
            return
        self._draft = self._typed_text() if keep_draft else ""
        self.typing = False
        self._on_submit = self._on_close = None
        self.field.delete("1.0", "end")
        self.field.pack_forget()
        self.root.withdraw()  # leaving the screen gives up the keyboard
        self._foreground.give_back()

    def _submit_typed(self, _event=None) -> str:
        text, submit = self._typed_text().strip(), self._on_submit
        if text and submit is not None:
            self._end_typing(keep_draft=False)
            submit(text)
        return "break"  # no new line

    def _cancel_typed(self, _event=None) -> str:
        close = self._on_close
        self._end_typing(keep_draft=False)
        self._token += 1
        if close is not None:
            close()
        return "break"

    def _hide_if(self, token: int) -> None:
        if token == self._token:
            self._hide()

    def _hide(self) -> None:
        self._end_typing(keep_draft=True)
        self._token += 1
        self.root.withdraw()

    def _user_hide(self) -> None:
        self._hide()
        if self.on_user_hide is not None:
            self.on_user_hide()


class LogSurface:
    """No Tk or no display: panels go to the log (and the portal, through MirrorSurface)."""

    typing = False

    def prompt(self, title: str, body: str, placeholder: str, on_submit, on_close) -> None:
        print("No on-screen panel to type in: type it in the portal (rigsby portal).", flush=True)

    def keep_draft(self, text: str) -> None:
        pass

    def show(self, title: str, body: str = "", *, tone: str = "info", buttons=None, hide_after=None) -> None:
        print(f"[{tone}] {title}" + (f": {body}" if body else ""), flush=True)

    def set_title(self, title: str) -> None:
        pass

    def hide(self) -> None:
        pass

    def reset_position(self) -> None:
        pass


def make_overlay(loop: Loop):
    try:
        return TkOverlay(loop)
    except Exception as e:  # noqa: BLE001 - no tkinter, or no display
        print(f"No on-screen panel ({e}); follow along in the portal.", flush=True)
        return LogSurface()


def copy_to_clipboard(text: str) -> None:
    from rigsby_client import clipboard

    threading.Thread(target=clipboard.write, args=(text,), daemon=True).start()


class DesktopListener(TypeBox):
    def __init__(self, whisper_model: str = "base.en", claude_model: str | None = None, max_steps: int = 25,
                 portal_port: int | None = PORTAL_PORT, heartbeat=None):
        self.heartbeat = heartbeat
        self.transcriber = WhisperTranscriber(whisper_model)
        self.recorder = Recorder()
        self.claude_model = claude_model
        self.max_steps = max_steps
        self.portal_port = portal_port
        self.busy = False
        self.ui: OverlayUI | None = None
        self.hub = Hub()
        self.loop = Loop()
        self.link: ServerLink | None = None
        self._last_recap: str | None = None
        self._listening_since = 0.0
        self._stopping = False

    def run(self) -> int:
        settings = load_settings()
        if settings is None:
            print("This laptop is not set up yet. Run: rigsby setup")
            return 1
        ui_module.HOLD_KEY["label"] = KEY
        self.link = ServerLink(settings)
        from rigsby_client.run_history import RunHistory

        self.link.run_history = RunHistory()  # this laptop keeps the run history; the server relays it

        def on_state(connected: bool, message: str) -> None:
            print(("· " if connected else "! ") + message, flush=True)
            if self.heartbeat is not None:
                self.heartbeat.update(connected=connected, message=message)

        self.link.on_state = on_state
        self.link.on_signed_out = lambda: self.loop.call_after(self._shutdown)
        from rigsby_client import jobs, rooms, slack_agent

        self.jobs = jobs.attach(self.link, on_any_change=self.hub.jobs_changed)
        self.rooms = rooms.attach(self.link, open_url=self._open_room)
        self.slack = slack_agent.attach(self.link, busy=lambda: self.busy or self.link.active_run is not None)
        self.link.keep_connected()
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(line_buffering=True)
        self.overlay = MirrorSurface(make_overlay(self.loop), self.hub)
        self.link.fallback_ui = ElsewhereUI(
            self.overlay, lambda run_id: self.link.request("run.cancel", {"run_id": run_id}, timeout=15), hub=self.hub)
        self._start_portal()

        print(f"Loading speech model ({self.transcriber.model_name})…")
        threading.Thread(target=self._load_model, daemon=True).start()

        self.detector = FnHoldDetector(
            on_start=self._on_hold_start, on_stop=self._on_hold_end, on_cancel=self._on_hold_cancel,
            schedule=lambda delay, fn: self.loop.call_later(delay, fn), clock=time.monotonic, key_name=KEY)
        router = KeyRouter(self.detector, on_clip_shortcut=self._send_clipboard, dispatch=self.loop.call_after,
                           on_type_shortcut=self._on_type)
        try:
            self._keys = install_key_listener(router)
            ui_module.TYPE_KEY["label"] = TYPE_SHORTCUT_LABEL
        except Exception as e:  # noqa: BLE001 - e.g. no X display
            print(f"! Can't watch the keyboard ({e}): no push-to-talk or {CLIP_SHORTCUT_LABEL}. "
                  "The portal and everything else still work.")
        if (warning := wayland_warning()) is not None:
            print("! " + warning)
        self.link.on_clipboard = lambda sender, text: self.loop.call_after(self._clipboard_arrived, sender, text)
        self.link.on_phone_message = lambda app: self.loop.call_after(self._message_arrived, app)
        print(f"Rigsby is listening. Hold {KEY} and speak; release to run. Or tap {TYPE_SHORTCUT_LABEL} "
              f"and type. {CLIP_SHORTCUT_LABEL} shares the clipboard.")
        if self.heartbeat is not None:
            self.heartbeat.update(message=f"Listening (hold {KEY})")
        signal.signal(signal.SIGINT, self._on_signal)
        signal.signal(signal.SIGTERM, self._on_signal)
        self.loop.run()
        return 130 if self._stopping else 0

    # Portal and shutdown ---------------------------------------------------------------------

    def _start_portal(self) -> None:
        self.hub.dispatch = self.loop.call_after
        self.hub.controller = _PortalController(self)
        self.hub.start_presence_watch()
        if self.portal_port is None:
            return
        try:
            server = PortalServer(self.hub, port=self.portal_port, backend=RemoteBackend(self.link))
        except OSError as e:
            print(f"Portal not started (port {self.portal_port}: {e}). Use --portal-port to pick another.")
            return
        server.start()
        print(f"Portal: {server.url}")
        if self.heartbeat is not None:
            self.heartbeat.update(portal=server.url)

        def open_resolver(url=f"{server.url}/#/memory"):
            import webbrowser

            print(f"! Your devices changed the same notes differently. Resolve it: {url}")
            webbrowser.open(url)

        self.link.on_memory_conflict = open_resolver

    def _open_room(self, room_id: str) -> None:
        import webbrowser

        if self.portal_port is not None:
            url = f"http://localhost:{self.portal_port}/#/rooms/{room_id}"
            print(f"! Room {room_id}: collaboration.md changed in the same place on two devices. Resolve it: {url}")
            webbrowser.open(url)

    def _on_signal(self, signum, frame) -> None:
        if self._stopping:
            os._exit(130)
        self._stopping = True
        print("\nStopping Rigsby… (press Ctrl-C again to force)", flush=True)
        self._shutdown()

    def _shutdown(self) -> None:
        self._stopping = True
        if self.ui is not None:
            self.ui.cancel_event.set()
        for part in ("slack", "jobs"):
            if getattr(self, part, None) is not None:
                getattr(self, part).stop()
        self.recorder.detach()
        sys.stdout.flush()
        if self.heartbeat is not None:
            self.heartbeat.close()
        os._exit(130)

    def _load_model(self) -> None:
        started = time.time()
        try:
            self.transcriber.load()
        except Exception as e:  # noqa: BLE001
            print(f"Could not load the speech model: {e}")
            return
        print(f"Speech recognition ready: {self.transcriber.model_name} ({time.time() - started:.1f}s).")

    # Push-to-talk (main loop) ---------------------------------------------------------------

    def _answering(self) -> OverlayUI | None:
        for ui in (self.ui, self.link.fallback_ui if self.link is not None else None):
            if ui is not None and ui.awaiting_answer:
                return ui
        return None

    def _on_hold_start(self) -> None:
        answering = self._answering() is not None
        if self.busy and not answering:
            self.overlay.show("Rigsby is busy", "Click Stop to cancel the current task.", tone="info", hide_after=2.5)
            return
        try:
            self.recorder.start()
        except Exception as e:  # noqa: BLE001
            self.overlay.show("Microphone unavailable", str(e), tone="error", hide_after=4)
            return
        self.hub.set_phase("listening")
        self._listening_since = time.monotonic()
        self.overlay.show("Listening…", f"Release {KEY} when you're done · esc to cancel" if not answering
                          else f"Say your answer, then release {KEY} · esc to cancel", tone="listen")
        self._tick_level()

    def _tick_level(self) -> None:
        if not self.recorder.recording:
            return
        if self.recorder.seconds >= MAX_SECONDS:
            if self.detector.held:
                self.detector.fn_up()
            if self.recorder.recording:
                self._on_hold_end()
            return
        level = min(len(LEVEL_BARS) - 1, int(self.recorder.level * 60))
        seconds = time.monotonic() - self._listening_since
        self.overlay.set_title(f"Listening…  {LEVEL_BARS[: level + 1]:<8} {seconds:4.1f}s")
        self.loop.call_later(0.1, self._tick_level)

    def _on_hold_end(self) -> None:
        if not self.recorder.recording:
            return
        recording = self.recorder.detach()
        self.hub.set_phase("transcribing")
        self.overlay.show("Transcribing…", "", tone="busy")

        def work() -> None:
            audio = recording.finish()
            try:
                text = clean_command(self.transcriber.transcribe(audio))
            except Exception as e:  # noqa: BLE001
                text = ""
                print(f"Transcription failed: {e}")
            self.loop.call_after(self._handle_text, text)

        threading.Thread(target=work, daemon=True).start()

    def _on_hold_cancel(self, reason: str) -> None:
        if self.recorder.recording:
            threading.Thread(target=self.recorder.detach().finish, daemon=True).start()
        self.hub.set_phase("running" if self.busy else "idle")
        if reason.endswith(USED_WITH_ANOTHER_KEY):
            if not self.busy:
                self.overlay.hide()
        elif reason == "Cancelled":
            print("· Cancelled (esc)")
            self.overlay.show("Cancelled", "", tone="info", hide_after=1.0)
        else:
            self.overlay.show(reason, "", tone="info", hide_after=1.5)

    def _handle_text(self, text: str) -> None:
        self.hub.set_phase("running" if self.busy else "idle")
        if (waiting := self._answering()) is not None:
            self.overlay.show(f"“{text}”" if text else "No answer heard", "", tone="busy")
            waiting.deliver_answer(text)
            return
        if not text:
            self.overlay.show("Didn't catch that", f"Hold {KEY} while speaking, and check the microphone.",
                              tone="info", hide_after=3)
            return
        self._start_run(text, source="voice")

    def _run_typed(self, text: str) -> None:
        self._start_run(text, spoken=False, source="typed")

    # Shared clipboard -----------------------------------------------------------------------

    def _send_clipboard(self) -> None:
        from rigsby_client import clipboard

        def work() -> None:
            try:
                message = clipboard.sent_message(clipboard.send(self.link, clipboard.read()))
                tone = "info"
            except Exception as e:  # noqa: BLE001 - empty, too large, offline
                message, tone = str(e), "error"
            print(("· " if tone == "info" else "! ") + message)
            if not self.busy and not self.overlay.typing:
                self.overlay.show("Clipboard", message, tone=tone, hide_after=3)

        threading.Thread(target=work, daemon=True, name="rigsby-clipboard-send").start()

    def _clipboard_arrived(self, sender: str, text: str) -> None:
        from rigsby_client.clipboard import preview

        if not self.busy and not self.overlay.typing:
            self.overlay.show(f"Clipboard from {sender}", preview(text), tone="info", hide_after=2.5)

    # Messages on the phone --------------------------------------------------------------------

    def _message_arrived(self, app: str) -> None:
        if self.busy or self.recorder.recording or self.overlay.typing:
            return  # never interrupt
        print(f"\nNew {app} message on the phone")
        offer_message(self.overlay, app, lambda: self._show_message(app))

    def _show_message(self, app: str) -> None:
        if not self.busy:
            self._start_run(f"Show my new {app} message", spoken=False, source=SHOW_MESSAGE)

    # Runs -----------------------------------------------------------------------------------

    def _start_run(self, objective: str, spoken: bool = True, source: str = "voice") -> None:
        self.busy = True
        cancel = threading.Event()
        ui_class = UnlockOfferUI if source == SHOW_MESSAGE else OverlayUI
        self.ui = ui_class(self.overlay, cancel, hub=self.hub)
        self.hub.run_started(objective, source, None)
        print(f"\nObjective: {objective}")
        self.overlay.show(f"“{objective}”", "Starting…", tone="busy", buttons=[self.ui.stop_button()])
        threading.Thread(target=self._run, args=(objective, cancel, spoken, source), daemon=True).start()

    def _run(self, objective: str, cancel: threading.Event, spoken: bool, source: str) -> None:
        task = None
        error, status = "Rigsby hit an error", "failed"
        try:
            site = sites.for_listener(self.link, objective, source)
            if site is not None:  # done here: no run
                error, status = site.message, "completed" if site.ok else "failed"
                print(site.message)
                self.overlay.show("Done" if site.ok else "Couldn't do that", site.message,
                                  tone="ok" if site.ok else "error", hide_after=6)
                return
            task = remote_run(self.link, objective, self.ui, cancel=cancel, spoken=spoken, selected_text=None,
                              source=source, previous=self._last_recap, model=self.claude_model,
                              max_steps=self.max_steps)
            self._last_recap = recap(task)
            title, tone = {TaskStatus.COMPLETED: ("Done", "ok"), TaskStatus.CANCELLED: ("Stopped", "info")}.get(
                task.status, ("Couldn't finish", "error"))
            summary = task.summary or ""
            print(f"{task.status.value.upper()}: {summary}")
            buttons = [Button("Dismiss", self.overlay.hide)]
            if summary and task.status == TaskStatus.COMPLETED:
                code = extract_code(summary)
                copied = code or summary
                buttons.insert(0, Button("Copy code" if code else "Copy", lambda: copy_to_clipboard(copied)))
            self.overlay.show(title, summary, tone=tone, buttons=buttons, hide_after=20)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            error = str(e)[:300]
            self.overlay.show("Rigsby hit an error", error, tone="error",
                              buttons=[Button("Dismiss", self.overlay.hide)], hide_after=15)
        finally:
            self.busy = False
            self.ui = None
            if task is not None:
                self.hub.run_finished(task)
            else:
                self.hub.run_finished(None, status, error)


class _PortalController:
    """What the portal may ask of the listener. Called from server threads."""

    def __init__(self, listener: DesktopListener):
        self.listener = listener

    def start(self, objective: str) -> str | None:
        if self.listener.busy:
            return "Rigsby is busy with another task. Stop it first."
        if self.listener.recorder.recording:
            return "Rigsby is listening to you right now."
        self.listener.busy = True
        self.listener.loop.call_after(self.listener._start_run, objective, False, "portal")
        return None

    def answer(self, text: str) -> bool:
        ui = self.listener._answering()
        if ui is None:
            return False
        ui.deliver_answer(text.strip())
        return True

    def stop(self) -> bool:
        ui = self.listener.ui
        if ui is None:
            return False
        self.listener.loop.call_after(ui.stop)
        return True
