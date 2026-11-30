"""Push-to-talk, run by `rigsby start` (client/rigsby_client/daemon.py) on macOS.

Press Fn + right ⌘ to type the command instead (Enter runs it, Esc closes).
Hold Fn → overlay shows "Listening" and the mic records. Release → speech is transcribed on
this Mac → the command runs on the Rigsby server, like `rigsby run`, with progress, approvals
(buttons) and questions (answered by holding Fn again) on the overlay.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
import traceback

from AppKit import NSApplication
from PyObjCTools import AppHelper

from rigsby_client.server_link import ServerLink, load_settings, remote_run
from rigsby_core import config
from rigsby_core.models.task import TaskStatus, recap
from rigsby_client import memory_repo, sites
from rigsby_client.portal.hub import Hub, MirrorSurface
from rigsby_client.portal.server import DEFAULT_PORT as PORTAL_PORT, PortalServer, RemoteBackend
from rigsby_client.voice.hotkey import (USED_WITH_ANOTHER_KEY, FnHoldDetector, accessibility_trusted, fn_is_down, install_escape_tap,
                                        install_fn_monitor)
from rigsby_client.voice.overlay import Overlay, copy_to_clipboard, play
from rigsby_client.voice.recorder import MAX_SECONDS, Recorder
from rigsby_client.voice.selection import selected_text as read_selection
from rigsby_client.watch.browser import BrowserWatcher
from rigsby_client.watch.rules import Match, MemoryRules, RuleMatcher, extract_code
from rigsby_client.voice.apple import AppleSpeechUnavailable
from rigsby_client.voice.transcriber import WhisperTranscriber, clean_command, make_transcriber
from rigsby_client.voice.ui import (SHOW_MESSAGE, TYPE_KEY, Button, ElsewhereUI, OverlayUI, UnlockOfferUI, offer_message)

# A dependency leaves a multiprocessing lock behind; its tracker process warns about it at
# exit. Harmless, so keep it out of the terminal (the tracker reads this when it starts).
os.environ.setdefault("PYTHONWARNINGS", "ignore::UserWarning:multiprocessing.resource_tracker")

_ACCESSORY_POLICY = 1  # no Dock icon, no menu bar
LEVEL_BARS = "▁▂▃▄▅▆▇█"
# Fn must read as released this many ticks in a row (0.1s each) before a missed release is assumed.
FN_RELEASE_TICKS = 2


class Listener:
    def __init__(self, whisper_model: str = "base.en", claude_model: str | None = None, max_steps: int = 25,
                 stt: str = "auto", locale: str = "en-US", watch_browser: bool = True,
                 portal_port: int | None = PORTAL_PORT, heartbeat=None):
        self.heartbeat = heartbeat  # daemon.Heartbeat: what `rigsby status` shows
        self.stt = stt
        self.whisper_model = whisper_model
        self.transcriber = make_transcriber(stt, whisper_model, locale)
        self.recorder = Recorder()
        self.claude_model = claude_model
        self.watch_browser = watch_browser
        self.max_steps = max_steps
        self.busy = False  # an agent run is in progress
        self.ui: OverlayUI | None = None
        self.overlay: MirrorSurface | None = None
        self.hub = Hub()
        self.portal_port = portal_port
        self._last_recap: str | None = None  # the previous run, so "that was wrong, remember…" makes sense
        self._listening_since = 0.0
        self._fn_up_ticks = 0
        self._stopping = False
        self.link: ServerLink | None = None

    def run(self) -> int:
        settings = load_settings()
        if settings is None:
            print("This laptop is not set up yet. Run: rigsby setup")
            return 1
        self.link = ServerLink(settings)
        from rigsby_client.run_history import RunHistory

        self.link.run_history = RunHistory()  # this laptop keeps the run history; the server relays it

        def on_state(connected: bool, message: str) -> None:
            print(("· " if connected else "! ") + message)
            if self.heartbeat is not None:
                self.heartbeat.update(connected=connected, message=message)

        self.link.on_state = on_state
        # Signed out by the server: stop, as `rigsby stop` would (the data stays on this laptop).
        self.link.on_signed_out = lambda: os.kill(os.getpid(), signal.SIGTERM)
        from rigsby_client import jobs, rooms, slack_agent

        self.jobs = jobs.attach(self.link, on_any_change=self.hub.jobs_changed)
        self.rooms = rooms.attach(self.link, open_url=self._open_room)
        # Talk to Rigsby in Slack; not while a voice or portal run is going (one run at a time).
        self.slack = slack_agent.attach(self.link, busy=lambda: self.busy or self.link.active_run is not None)
        self.link.keep_connected()
        # Show progress immediately even when output is piped or redirected to a log file.
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(line_buffering=True)
        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(_ACCESSORY_POLICY)
        self.overlay = MirrorSurface(Overlay(), self.hub)
        # Questions and approvals from runs started elsewhere (the phone, another laptop) are shown here too,
        # instead of being refused: answered with the panel's buttons, by holding fn, or in the portal.
        self.link.fallback_ui = ElsewhereUI(
            self.overlay, lambda run_id: self.link.request("run.cancel", {"run_id": run_id}, timeout=15), hub=self.hub)
        self._start_portal()

        if not accessibility_trusted(prompt=True):
            print(
                "Rigsby needs Accessibility access to notice the Fn key.\n"
                "  System Settings → Privacy & Security → Accessibility → enable your terminal app,\n"
                "  then run `rigsby stop` and `rigsby start`."
            )
        print(f"Loading speech model ({self.transcriber.model_name})…")
        threading.Thread(target=self._load_model, daemon=True).start()

        self.detector = FnHoldDetector(
            on_start=self._on_hold_start,
            on_stop=self._on_hold_end,
            on_cancel=self._on_hold_cancel,
            schedule=lambda delay, fn: AppHelper.callLater(delay, fn),
            clock=time.monotonic,
        )
        TYPE_KEY["label"] = "fn + right ⌘"
        self._monitor = install_fn_monitor(self.detector, on_clip_shortcut=self._send_clipboard,
                                           on_type_shortcut=self._on_type)
        self.link.on_clipboard = lambda sender, text: AppHelper.callAfter(self._clipboard_arrived, sender, text)
        self.link.on_phone_message = lambda app: AppHelper.callAfter(self._message_arrived, app)
        self._escape_tap = install_escape_tap(self.detector)
        if self._escape_tap is None:
            print("Esc cancels while fn is held, but also reaches the app in front (macOS refused the key tap).")
        if self.watch_browser:
            self._start_browser_watch()
        print("Rigsby is listening. Hold fn and speak; release to run. Or press fn + right ⌘ and type.")
        if self.heartbeat is not None:
            self.heartbeat.update(message="Listening (hold fn)")
        signal.signal(signal.SIGINT, self._on_signal)
        signal.signal(signal.SIGTERM, self._on_signal)
        self._keep_python_awake()
        AppHelper.runEventLoop(installInterrupt=False)
        return 130 if self._stopping else 0

    # Portal ---------------------------------------------------------------------

    def _start_portal(self) -> None:
        self.hub.dispatch = AppHelper.callAfter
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
        if self.link is not None:
            # A sync that needs the user opens the conflict editor here, served by this laptop.
            def open_resolver(url=f"{server.url}/#/memory"):
                import webbrowser

                print(f"! Your devices changed the same notes differently. Resolve it: {url}")
                webbrowser.open(url)

            self.link.on_memory_conflict = open_resolver

    # Shutdown -------------------------------------------------------------------

    def _keep_python_awake(self) -> None:
        """The Cocoa run loop is native code; Python only handles Ctrl-C when Python code
        runs. A cheap periodic tick makes signals take effect within a quarter second."""
        if not self._stopping:
            AppHelper.callLater(0.25, self._keep_python_awake)

    def _on_signal(self, signum, frame) -> None:
        if self._stopping:  # second Ctrl-C: quit now
            os._exit(130)
        self._stopping = True
        print("\nStopping Rigsby… (press Ctrl-C again to force)", flush=True)
        if self.ui is not None:
            self.ui.cancel_event.set()
        if getattr(self, "slack", None) is not None:
            self.slack.stop()
        if getattr(self, "jobs", None) is not None:
            self.jobs.stop()  # a running job is ended; it shows as interrupted after the restart
        self.recorder.detach()  # closing the stream can block; exiting closes it anyway
        if self.overlay is not None:
            self.overlay.hide()
        # Everything that matters is stopped; exit with the conventional Ctrl-C status.
        # (Stopping the Cocoa event loop instead would exit with 0 from inside AppKit.)
        sys.stdout.flush()
        if self.heartbeat is not None:
            self.heartbeat.close()
        os._exit(130)

    def _load_model(self) -> None:
        started = time.time()
        try:
            self.transcriber.load()
        except AppleSpeechUnavailable as e:
            if self.stt == "apple":
                print(f"Apple speech recognition is unavailable: {e}")
                return
            print(f"Apple speech recognition is unavailable ({e}); falling back to Whisper.")
            self.transcriber = WhisperTranscriber(self.whisper_model)
            try:
                self.transcriber.load()
            except Exception as e2:  # noqa: BLE001
                print(f"Could not load Whisper either: {e2}")
                return
        except Exception as e:  # noqa: BLE001
            print(f"Could not load the speech model: {e}")
            return
        print(f"Speech recognition ready: {self.transcriber.model_name} ({time.time() - started:.1f}s).")

    # Push-to-talk (main thread) ------------------------------------------------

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
        play("Tink")
        self.hub.set_phase("listening")
        self._listening_since = time.monotonic()
        self._fn_up_ticks = 0
        self.overlay.show("Listening…", "Release fn when you're done · esc to cancel" if not answering
                          else "Say your answer, then release fn · esc to cancel",
                          tone="listen")
        self._tick_level()

    def _tick_level(self) -> None:
        if not self.recorder.recording:
            return
        # The Fn-up event is not always delivered (e.g. under Secure Input, or when focus moves to
        # another app or Rigsby's panel mid-press). Check the key itself so listening always ends.
        self._fn_up_ticks = 0 if self._fn_held() else self._fn_up_ticks + 1
        if self._fn_up_ticks >= FN_RELEASE_TICKS or self.recorder.seconds >= MAX_SECONDS:
            self._release()
            return
        level = min(len(LEVEL_BARS) - 1, int(self.recorder.level * 60))
        seconds = time.monotonic() - self._listening_since
        self.overlay.set_title(f"Listening…  {LEVEL_BARS[: level + 1]:<8} {seconds:4.1f}s")
        AppHelper.callLater(0.1, self._tick_level)

    @staticmethod
    def _fn_held() -> bool:
        try:
            return fn_is_down()
        except Exception:  # noqa: BLE001 - if we can't tell, rely on events
            return True

    def _release(self) -> None:
        """End listening as if Fn had been released."""
        if self.detector.held:
            self.detector.fn_up()  # stop or cancel, like a real release
        if self.recorder.recording:  # the detector had already let go: don't keep the mic open
            self._on_hold_end()

    def _on_hold_end(self) -> None:
        if not self.recorder.recording:
            return
        recording = self.recorder.detach()  # closing the stream can block, so do it off the main thread
        play("Pop")
        self.hub.set_phase("transcribing")
        self.overlay.show("Transcribing…", "", tone="busy")
        answering = self._answering() is not None

        def work() -> None:
            audio = recording.finish()
            selection = None
            if not answering:
                try:  # after fn is up, so the ⌘C fallback can't cancel the recording
                    selection = read_selection(own_pid=os.getpid())
                except Exception as e:  # noqa: BLE001
                    print(f"Couldn't read the selected text: {e}")
            try:
                text = clean_command(self.transcriber.transcribe(audio))
            except Exception as e:  # noqa: BLE001
                text = ""
                print(f"Transcription failed: {e}")
            AppHelper.callAfter(self._handle_text, text, selection)

        threading.Thread(target=work, daemon=True).start()

    # Typing (fn + right ⌘, main thread) --------------------------------------------

    def _on_type(self) -> None:
        if self.overlay.typing:  # the shortcut again closes it; what was typed is kept for the next time
            self.overlay.hide()
            return
        waiting = self._answering()
        if waiting is None:
            pending = self.hub.snapshot()[1]["waiting"]
            if pending is not None and pending["kind"] == "approval":
                return  # don't cover an approval
            if self.busy:
                self.overlay.show("Rigsby is busy", "Click Stop to cancel the current task.", tone="info", hide_after=2.5)
                return
        self.overlay.user_hidden = False
        if waiting is not None:
            self.overlay.prompt("Rigsby asks", waiting.question, "Your answer",
                                on_submit=lambda text: self._typed_answer(waiting, text),
                                on_close=waiting.show_question)
        else:
            self.overlay.prompt("Ask Rigsby", "enter to run · shift-enter for a new line · esc to close",
                                "What should Rigsby do?", on_submit=self._typed, on_close=self.overlay.hide)

    def _typed_answer(self, ui: OverlayUI, text: str) -> None:
        if not ui.awaiting_answer:  # never run an answer as a command
            self.overlay.show("That question has closed", "", tone="info", hide_after=2.5)
            return
        self.overlay.show(f"“{text}”", "", tone="busy")
        ui.deliver_answer(text)

    def _typed(self, text: str) -> None:
        if self.busy:  # a run started elsewhere (portal) meanwhile
            self.overlay.keep_draft(text)
            self.overlay.show("Rigsby is busy", "What you typed is kept for the next time.", tone="info", hide_after=2.5)
            return
        self.busy = True  # claim it: the selection is read off the main thread first

        def work() -> None:
            selection = None
            time.sleep(0.15)  # the app in front has the keyboard again (for the ⌘C fallback)
            try:
                selection = read_selection(own_pid=os.getpid())
            except Exception as e:  # noqa: BLE001
                print(f"Couldn't read the selected text: {e}")
            AppHelper.callAfter(self._start_run, text, False, selection, "typed")

        threading.Thread(target=work, daemon=True, name="rigsby-typed").start()

    def _open_room(self, room_id: str) -> None:
        """A room's collaboration.md changed differently on two devices: open the editor in the portal."""
        import webbrowser

        if self.portal_port is not None:
            url = f"http://localhost:{self.portal_port}/#/rooms/{room_id}"
            print(f"! Room {room_id}: collaboration.md changed in the same place on two devices. Resolve it: {url}")
            webbrowser.open(url)

    # Shared clipboard -------------------------------------------------------------

    def _send_clipboard(self) -> None:
        """⌃⌥C: send this clipboard to your other online devices."""
        from rigsby_client import clipboard

        def work() -> None:
            try:
                text = clipboard.read()
                message = clipboard.sent_message(clipboard.send(self.link, text))
                tone = "info"
            except Exception as e:  # noqa: BLE001 - empty, too large, offline
                message, tone = str(e), "error"
            print(("· " if tone == "info" else "! ") + message)
            if not self.busy and not self.overlay.typing:
                AppHelper.callAfter(self.overlay.show, "Clipboard", message, tone=tone, hide_after=3)

        threading.Thread(target=work, daemon=True, name="rigsby-clipboard-send").start()

    def _clipboard_arrived(self, sender: str, text: str) -> None:
        from rigsby_client.clipboard import preview

        if not self.busy and not self.overlay.typing:
            self.overlay.show(f"Clipboard from {sender}", preview(text), tone="info", hide_after=2.5)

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

    def _answering(self) -> OverlayUI | None:
        """The UI waiting for a spoken or typed answer: this laptop's run, or a run started elsewhere."""
        for ui in (self.ui, self.link.fallback_ui if self.link is not None else None):
            if ui is not None and ui.awaiting_answer:
                return ui
        return None

    def _handle_text(self, text: str, selection: str | None = None) -> None:
        self.hub.set_phase("running" if self.busy else "idle")
        if (waiting := self._answering()) is not None:
            self.overlay.show(f"“{text}”" if text else "No answer heard", "", tone="busy")
            waiting.deliver_answer(text)
            return
        if not text:
            self.overlay.show(
                "Didn't catch that",
                "Hold fn while speaking. If this keeps happening, allow Microphone access for your terminal app.",
                tone="info", hide_after=3,
            )
            return
        self._start_run(text, selected_text=selection, source="voice")

    # Messages on the phone ---------------------------------------------------------

    def _message_arrived(self, app: str) -> None:
        if self.busy or self.recorder.recording or self.overlay.typing:
            return  # never interrupt
        print(f"\nNew {app} message on the phone")
        offer_message(self.overlay, app, lambda: self._show_message(app))

    def _show_message(self, app: str) -> None:
        if not self.busy:
            self._start_run(f"Show my new {app} message", spoken=False, source=SHOW_MESSAGE)

    # Browser rules (memory.md) -----------------------------------------------------

    def _start_browser_watch(self) -> None:
        self._rules = MemoryRules(lambda: memory_repo.repo_path() / memory_repo.FILE)
        self._matcher = RuleMatcher()
        self._browser_watcher = BrowserWatcher(on_url=self._on_browser_url, wanted=self._rules_wanted)
        self._browser_watcher.start()
        if (config.config_dir() / "triggers.json").exists():
            print("triggers.json is no longer used: write its sites as browser rules in memory.md (rigsby memory edit)")

    def _rules_wanted(self) -> bool:
        """Watcher thread, before each read: picks up edits to memory.md. Without rules the browser isn't read."""
        self._matcher.rules = self._rules.current()
        return bool(self._matcher.rules)

    def _on_browser_url(self, url: str | None) -> None:
        """Watcher thread. Matching is local; nothing is sent anywhere."""
        if os.environ.get("RIGSBY_WATCH_DEBUG"):
            print(f"[watch] front tab: {url}")
        match = self._matcher.observe(url)
        if match is not None:
            AppHelper.callAfter(self._offer, match)

    def _offer(self, match: Match) -> None:
        if self.busy or self.recorder.recording or self.overlay.typing:
            print(f"\n{match.host} is open, but rigsby is busy; will offer on the next visit")
            return  # never interrupt
        print(f"\n{match.host} is open: {match.rule.question}")
        self.overlay.show(
            match.rule.question,
            f"{match.host}\nFrom your notes (memory.md)",
            tone="warn",
            buttons=[Button("Not now", self.overlay.hide), Button("Yes", lambda: self._accept(match), primary=True)],
            hide_after=45,
        )

    def _accept(self, match: Match) -> None:
        if not self.busy:
            self._start_run(match.objective, spoken=False, source="trigger")

    @staticmethod
    def _front_tab() -> str | None:
        """The front browser tab's link, for "remember this site as …"."""
        return BrowserWatcher(on_url=lambda url: None).current_url()

    # Agent runs (worker thread) --------------------------------------------------

    def _start_run(self, objective: str, spoken: bool = True, selected_text: str | None = None,
                   source: str = "voice") -> None:
        self.busy = True
        cancel = threading.Event()
        ui_class = UnlockOfferUI if source == SHOW_MESSAGE else OverlayUI
        self.ui = ui_class(self.overlay, cancel, hub=self.hub)
        self.hub.run_started(objective, source, selected_text)
        detail = "Starting…"
        print(f"\nObjective: {objective}")
        if selected_text:
            preview = " ".join(selected_text.split())
            preview = preview if len(preview) <= 80 else preview[:79] + "…"
            detail = f"With selected text: “{preview}”\nStarting…"
            print(f"Selected text ({len(selected_text)} chars): {preview}")
        self.overlay.show(f"“{objective}”", detail, tone="busy", buttons=[self.ui.stop_button()])
        threading.Thread(target=self._run, args=(objective, cancel, spoken, selected_text, source),
                         daemon=True).start()

    def _run(self, objective: str, cancel: threading.Event, spoken: bool = True,
             selected_text: str | None = None, source: str = "voice") -> None:
        task = None
        error, status = "Rigsby hit an error", "failed"
        try:
            site = sites.for_listener(self.link, objective, source, current_url=self._front_tab)
            if site is not None:  # done here: no run
                error, status = site.message, "completed" if site.ok else "failed"
                print(site.message)
                self.overlay.show("Done" if site.ok else "Couldn't do that", site.message,
                                  tone="ok" if site.ok else "error", hide_after=6)
                return
            task = remote_run(self.link, objective, self.ui, cancel=cancel, spoken=spoken,
                              selected_text=selected_text, source=source, previous=self._last_recap,
                              model=self.claude_model, max_steps=self.max_steps)
            self._last_recap = recap(task)
            title, tone = {
                TaskStatus.COMPLETED: ("Done", "ok"),
                TaskStatus.CANCELLED: ("Stopped", "info"),
            }.get(task.status, ("Couldn't finish", "error"))
            summary = task.summary or ""
            print(f"{task.status.value.upper()}: {summary}")
            buttons = [Button("Dismiss", self.overlay.hide)]
            if summary and task.status == TaskStatus.COMPLETED:
                code = extract_code(summary)
                if code:  # e.g. a 2FA code: copy just the digits, ready to paste
                    buttons.insert(0, Button("Copy code", lambda: copy_to_clipboard(code)))
                else:
                    buttons.insert(0, Button("Copy", lambda: copy_to_clipboard(summary)))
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

    def __init__(self, listener: Listener):
        self.listener = listener

    def start(self, objective: str) -> str | None:
        if self.listener.busy:
            return "Rigsby is busy with another task. Stop it first."
        if self.listener.recorder.recording:
            return "Rigsby is listening to you right now."
        self.listener.busy = True  # claim it now so a double submit can't start two runs
        AppHelper.callAfter(self.listener._start_run, objective, False, None, "portal")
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
        AppHelper.callAfter(ui.stop)
        return True
